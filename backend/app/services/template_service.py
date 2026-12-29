"""
Template Service - Manages application templates for one-click deployment.

Supports:
- YAML-based template schema
- Docker Compose compatibility
- Variable substitution
- Post-install scripts
- Template repositories (local + remote)
- Update mechanism
"""

import hashlib
import os
import re
import time
import yaml
import json
import shutil
import threading
import subprocess
from datetime import datetime
from typing import Callable, Dict, List, Optional, Any

from app import paths
from app.utils.system import app_process_env, run_checked
from app.services.deploy_lock import with_deploy_lock
from app.services.template_catalog import TemplateCatalogMixin
from app.services.template_magic import TemplateMagicMixin
from app.services.template_ports import TemplatePortsMixin
from app.services.template_readiness import (
    fixed_host_listener, readiness_spec, wait_for_readiness, web_endpoint,
)


class TemplateService(TemplateCatalogMixin, TemplateMagicMixin, TemplatePortsMixin):
    """Service for managing and deploying application templates."""

    CONFIG_DIR = paths.SERVERKIT_CONFIG_DIR
    TEMPLATES_DIR = paths.TEMPLATES_DIR
    LOCAL_TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'templates')
    INSTALLED_DIR = paths.APPS_DIR
    TEMPLATE_CONFIG = os.path.join(CONFIG_DIR, 'templates.json')

    # Default template repository.
    #
    # serverkit.ai proxies the serverkit-templates registry and is built for
    # exactly this consumer: it serves <repo_url>/index.json and the
    # <repo_url>/templates/<id>.yaml path this class derives below, behind a
    # TTL cache with last-good fallback. Pointing at the product domain rather
    # than raw.githubusercontent also means a branch rename upstream cannot
    # silently empty every panel's catalog.
    DEFAULT_REPOS = [
        {
            'name': 'serverkit-official',
            'url': 'https://serverkit.ai/templates',
            'enabled': True
        }
    ]

    # Remote index cache.
    #
    # `list_all_templates()` runs on every Templates page load and used to call
    # `fetch_remote_templates()` inline for every enabled repo, with a 30s
    # timeout and no memoization -- so a single unreachable repo stalled the
    # whole catalog on every render, and a reachable one was refetched for no
    # reason. Successes are cached for _REMOTE_TTL. Failures fall back to the
    # last good payload when there is one (a transient blip must never blank a
    # catalog the panel has already shown) and are otherwise negatively cached
    # for the shorter _REMOTE_ERROR_TTL, so a dead repo is retried soon but not
    # hammered. Same TTL + last-good shape as the serverkit.ai proxy that
    # DEFAULT_REPOS points at.
    _REMOTE_TTL_SECONDS = 300
    _REMOTE_ERROR_TTL_SECONDS = 60
    _REMOTE_TIMEOUT_SECONDS = 10
    # url -> {'templates': [...], 'expires': monotonic float, 'ok': bool}
    _remote_cache = {}
    _remote_cache_lock = threading.Lock()

    # Parsed-template cache for the bundled catalog.
    #
    # With the remote fetch memoized above, the remaining cost of a Templates
    # page load was `list_local_templates()` re-reading and re-parsing every
    # bundled YAML on every call (118 files, ~0.4s). Entries are memoized per
    # file and keyed on (st_mtime_ns, st_size), so a sync or an edit
    # invalidates exactly the file that changed and nothing else -- which is
    # why the writers need no explicit invalidation call. A deleted template
    # disappears because the listing only returns what the directory scan
    # finds. (Caveat: a filesystem with coarse mtime granularity could serve a
    # stale card if a file were rewritten to the identical size within the
    # same clock tick; ns-resolution local filesystems do not have this
    # problem.)
    # filepath -> {'key': (mtime_ns, size), 'entry': dict|None}
    _local_cache = {}
    _local_cache_lock = threading.Lock()

    # Repo URLs that never worked and should be healed on read rather than
    # left to rot in an operator's templates.json. `serverkit/templates` was a
    # guess at the org name -- the registry is `jhd3197/serverkit-templates` --
    # so this URL has 404'd for its entire existence and no panel has ever
    # fetched a template through it. Nothing is lost by replacing it.
    DEAD_REPO_URLS = {
        'https://raw.githubusercontent.com/serverkit/templates/main',
        'https://raw.githubusercontent.com/serverkit/templates',
    }

    # Provider-owned templates (hook inversion): these ids are
    # listed and installable ONLY while the owning extension has registered as
    # their provider (i.e. it is installed + active this boot — registration
    # happens via the manifest ``core_hooks`` seam). The map itself is core;
    # the extension supplies availability and any variable-validation hook at
    # load. Absent extension = the cards vanish from the catalog and installs
    # refuse with a clear "provider missing" error, never a half-broken deploy.
    PROVIDER_OWNED_TEMPLATES = {
        'wordpress': 'serverkit-wordpress',
        'wordpress-external-db': 'serverkit-wordpress',
    }
    # slug -> {'validate': callable(template_id, variables) -> error-dict|None,
    #          'registrant': str|None  # extension that claimed the slug (F5)
    #          }
    _TEMPLATE_PROVIDERS = {}

    @classmethod
    def register_template_provider(cls, slug, validate=None, registrant=None):
        """Register extension ``slug`` as the provider of its
        ``PROVIDER_OWNED_TEMPLATES`` entries. Idempotent; the optional
        ``validate(template_id, variables)`` hook may veto a variable set by
        returning a ``{'success': False, 'error': ...}`` dict (this replaces
        hardcoded per-template checks in core — e.g. the WordPress external-DB
        preflight now lives in the WP extension).

        ``registrant`` is the claiming extension's slug (self-asserted, like
        every extension seam). Once a slug has an owner, a DIFFERENT
        registrant can never claim it (audit F5 — defense-in-depth against an
        extension hijacking another's provider slot)."""
        providers = dict(cls._TEMPLATE_PROVIDERS)
        existing = providers.get(slug)
        if (existing and existing.get('registrant') and registrant
                and existing['registrant'] != registrant):
            raise ValueError(
                f"template provider '{slug}' is already registered by "
                f"'{existing['registrant']}'")
        providers[slug] = {'validate': validate,
                           'registrant': registrant or slug}
        cls._TEMPLATE_PROVIDERS = providers

    @classmethod
    def unregister_template_provider(cls, slug):
        """Drop a provider registration (disable/uninstall teardown, audit
        F1)."""
        providers = dict(cls._TEMPLATE_PROVIDERS)
        providers.pop(slug, None)
        cls._TEMPLATE_PROVIDERS = providers

    @classmethod
    def provider_for_template(cls, template_id):
        """The registered provider dict for ``template_id``, or None when the
        template is core-owned or its owning extension is absent."""
        slug = cls.PROVIDER_OWNED_TEMPLATES.get(template_id)
        if not slug:
            return None
        return cls._TEMPLATE_PROVIDERS.get(slug)

    @classmethod
    def template_available(cls, template_id):
        """False only for provider-owned templates whose provider extension is
        not registered this boot."""
        slug = cls.PROVIDER_OWNED_TEMPLATES.get(template_id)
        if slug is None:
            return True
        return slug in cls._TEMPLATE_PROVIDERS

    @classmethod
    def _run_provider_validate(cls, template_id, variables):
        """Dispatch to the provider's validate hook, if any. Returns an error
        dict to veto the install, or None."""
        provider = cls.provider_for_template(template_id)
        if provider and callable(provider.get('validate')):
            return provider['validate'](template_id, variables)
        return None


    # Template schema version
    SCHEMA_VERSION = 1

    # ==================================================================
    # The `engine:` block — what makes a template a database engine
    # ------------------------------------------------------------------
    # A template becomes installable from the Databases page purely by
    # carrying a top-level ``engine:`` mapping. Presence of the block is the
    # ONLY marker; there is no allow-list of engine ids anywhere in Python, so
    # shipping a new engine (CockroachDB, DuckDB, whatever) is dropping a YAML
    # file into ``backend/templates/`` or syncing a template repository.
    #
    #   engine:
    #     family: Relational              # see ENGINE_FAMILIES
    #     protocol: postgresql            # see ENGINE_PROTOCOLS
    #     default_port: 26257
    #     admin_user: root
    #     admin_password_var: DB_PASSWORD # which `variables` entry is the secret
    #     database_var: DB_NAME           # optional: seeds an initial database
    #     port_var: PORT                  # optional: which variable is the port
    #     bind_var: BIND_ADDRESS          # optional: private-vs-public bind
    #     unit: tables
    #     client: cockroach sql
    #     data_path: /cockroach/cockroach-data
    #
    # ``protocol: none`` is legitimate: the engine installs and is listed, but
    # the database tree offers no introspection for it. That is honest — better
    # than pretending we can browse it.
    # ==================================================================
    ENGINE_FAMILIES = (
        'Relational', 'Document', 'Key-value', 'Time-series',
        'Analytics', 'Search', 'Graph',
    )
    # Which client adapter (if any) can introspect the engine once it is up.
    ENGINE_PROTOCOLS = ('postgresql', 'mysql', 'mongodb', 'redis', 'none')

    # Conventional variable names, used when the block does not name its own.
    ENGINE_DEFAULT_PORT_VAR = 'PORT'
    ENGINE_DEFAULT_BIND_VAR = 'BIND_ADDRESS'
    # Safety rule 1: an engine is reachable only from the host unless the
    # operator explicitly opts out.
    ENGINE_PRIVATE_BIND = '127.0.0.1'
    ENGINE_PUBLIC_BIND = '0.0.0.0'

    @classmethod
    def get_config(cls) -> Dict:
        """Get template configuration.

        A panel that has ever saved this file keeps whatever repos were in it,
        so fixing DEFAULT_REPOS alone would only help fresh installs. Dead URLs
        are therefore corrected on read (see DEAD_REPO_URLS). Not written back
        here -- a getter should not have a disk side effect -- so the repair
        re-applies each read until something saves the config normally."""
        if os.path.exists(cls.TEMPLATE_CONFIG):
            try:
                with open(cls.TEMPLATE_CONFIG, 'r') as f:
                    config = json.load(f)
                return cls._heal_dead_repos(config)
            except (OSError, ValueError, AttributeError):
                # Do not let a subsequent install or sync overwrite the
                # only inventory when its contents could not be recovered.
                return {'repos': [], 'installed': {}, 'last_sync': None, '_unreadable': True}
        return {
            'repos': [dict(repo) for repo in cls.DEFAULT_REPOS],
            'installed': {},
            'last_sync': None
        }

    @classmethod
    def _heal_dead_repos(cls, config: Dict) -> Dict:
        """Point any known-dead repo URL at the current default."""
        repos = config.get('repos')
        if not isinstance(repos, list):
            return config
        default_url = cls.DEFAULT_REPOS[0]['url']
        for repo in repos:
            if isinstance(repo, dict) and repo.get('url', '').rstrip('/') in cls.DEAD_REPO_URLS:
                repo['url'] = default_url
        return config

    @classmethod
    def save_config(cls, config: Dict) -> Dict:
        """Save template configuration.

        This is the single choke point for repo mutations (add/remove/enable),
        so the remote index cache is dropped here -- a repo added now must show
        up on the next listing, not after the TTL."""
        if config.get('_unreadable'):
            return {'success': False, 'error': 'Restore the unreadable template inventory before saving.'}
        try:
            os.makedirs(cls.CONFIG_DIR, exist_ok=True)
            cls._atomic_write(cls.TEMPLATE_CONFIG, json.dumps(config, indent=2).encode())
            cls.invalidate_remote_cache()
            return {'success': True}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    @classmethod
    def validate_template(cls, template: Dict) -> Dict:
        """Validate a template against the schema."""
        errors = []

        if not isinstance(template, dict):
            return {'valid': False, 'errors': ['Template must be a mapping']}
        revision = template.get('revision', 1)
        if type(revision) is not int or revision < 1:
            errors.append('revision must be a positive integer')
        if not isinstance(template.get('installable', True), bool):
            errors.append('installable must be true or false')

        # Required fields
        required = ['name', 'version', 'description']
        for field in required:
            if field not in template:
                errors.append(f"Missing required field: {field}")

        # A template is either a one-click compose/dockerfile stack (the default,
        # kind: compose) or a deployable Git repository (kind: repo). Repo
        # templates carry a `repo` block with a `url` instead of a compose stack;
        # they are deployed through the New Service wizard, not installed here.
        kind = template.get('kind', 'compose')
        if kind == 'repo':
            repo = template.get('repo')
            if not isinstance(repo, dict) or not repo.get('url'):
                errors.append("Repo template must have a 'repo' block with a 'url'")
        elif kind == 'compose':
            # Must have either compose or dockerfile
            if 'compose' not in template and 'dockerfile' not in template:
                errors.append("Template must have either 'compose' or 'dockerfile'")
        else:
            errors.append(f"Unknown template kind: {kind}")

        # Validate compose structure
        if 'compose' in template:
            compose = template['compose']
            if not isinstance(compose, dict) or not isinstance(compose.get('services'), dict):
                errors.append("Compose section must have 'services'")

        # Validate variables (support both list and dict formats)
        if 'variables' in template:
            variables = template['variables']
            if isinstance(variables, list):
                # List format: [{name: 'PORT', type: 'port', ...}, ...]
                for var in variables:
                    if not isinstance(var, dict):
                        errors.append("Each variable in list must be a dictionary")
                    elif 'name' not in var:
                        errors.append("Each variable must have a 'name' field")
            elif isinstance(variables, dict):
                # Dict format: {PORT: {type: 'port', ...}, ...}
                for var_name, var_config in variables.items():
                    if not isinstance(var_config, dict):
                        errors.append(f"Variable {var_name} must be a dictionary")

        # Validate the optional `engine:` block. Unknown top-level keys were
        # already tolerated (this validator checks required fields, it does not
        # reject extras) -- what was missing is that a MALFORMED engine block
        # went unnoticed and then silently produced a broken catalog card.
        if 'engine' in template:
            errors.extend(cls._engine_block_errors(template['engine']))
        if 'manual_upgrade_from' in template:
            versions = template['manual_upgrade_from']
            if not isinstance(versions, list) or not all(isinstance(v, str) for v in versions):
                errors.append('manual_upgrade_from must list version strings')
        if 'compose' in template and not errors:
            services = template['compose']['services']
            if not all(isinstance(svc, dict) for svc in services.values()):
                errors.append('Compose services must be a mapping of service definitions')

        if errors:
            return {'valid': False, 'errors': errors}
        return {'valid': True}

    @classmethod
    def _engine_block_errors(cls, engine: Any) -> List[str]:
        """Hard errors in an ``engine:`` block (shape only, never opinions)."""
        if not isinstance(engine, dict):
            return ["'engine' must be a mapping"]
        errors = []
        family = engine.get('family')
        if family is not None and family not in cls.ENGINE_FAMILIES:
            errors.append(
                f"engine.family '{family}' is not one of: {', '.join(cls.ENGINE_FAMILIES)}")
        protocol = engine.get('protocol')
        if protocol is not None and protocol not in cls.ENGINE_PROTOCOLS:
            errors.append(
                f"engine.protocol '{protocol}' is not one of: {', '.join(cls.ENGINE_PROTOCOLS)}")
        port = engine.get('default_port')
        if port is not None:
            try:
                if not 1 <= int(port) <= 65535:
                    raise ValueError
            except (TypeError, ValueError):
                errors.append('engine.default_port must be a port number (1-65535)')
        if 'extensions' in engine and not isinstance(engine['extensions'], bool):
            errors.append('engine.extensions must be true or false')
        return errors

    @classmethod
    def is_engine_template(cls, template: Dict) -> bool:
        """True when a template declares itself a database engine."""
        return isinstance(template, dict) and isinstance(template.get('engine'), dict)

    @classmethod
    def engine_metadata(cls, template: Dict) -> Optional[Dict]:
        """Normalized ``engine:`` block, or ``None`` for a non-engine template.

        Fills in the conventional variable names so every consumer sees the same
        keys, and resolves ``versions`` from the template's own ``version`` plus
        any ``engine.versions`` the author offers. Nothing here is hardcoded per
        engine -- it is all read off the YAML.
        """
        if not cls.is_engine_template(template):
            return None
        engine = dict(template['engine'])
        versions = engine.get('versions')
        if not isinstance(versions, list) or not versions:
            versions = [template.get('version')] if template.get('version') else []
        return {
            'family': engine.get('family'),
            'protocol': engine.get('protocol') or 'none',
            'default_port': engine.get('default_port'),
            'admin_user': engine.get('admin_user'),
            'admin_password_var': engine.get('admin_password_var'),
            'database_var': engine.get('database_var'),
            'port_var': engine.get('port_var') or cls.ENGINE_DEFAULT_PORT_VAR,
            'bind_var': engine.get('bind_var') or cls.ENGINE_DEFAULT_BIND_VAR,
            'unit': engine.get('unit'),
            'client': engine.get('client'),
            'data_path': engine.get('data_path'),
            # Opt-in, because speaking a protocol is not the same as supporting
            # its extensions: CockroachDB answers on the PostgreSQL wire and has
            # no `CREATE EXTENSION` to speak of. An engine that can load them
            # says so, so nothing has to special-case the ones that cannot.
            'supports_extensions': engine.get('extensions') is True,
            'versions': [str(v) for v in versions],
        }

    # ==================================================================
    # The `extension:` block — an add-on that installs INTO a running engine
    # ------------------------------------------------------------------
    # An engine is a template because an engine gets a container. An
    # extension does NOT: installing pgvector means executing one statement
    # against a PostgreSQL that is already running. It therefore has no
    # compose, no port, no volume and no app row -- so it is not an app
    # template and is deliberately kept out of the app catalog. It lives in
    # its own namespace, ``<templates>/extensions/*.yaml``:
    #
    #   id: pgvector                       # == the filename stem
    #   name: pgvector
    #   version: "0.8.0"
    #   description: ...
    #   extension:
    #     protocol: postgresql             # which engines can host it
    #     statement: CREATE EXTENSION IF NOT EXISTS vector;
    #     available_query: SELECT 1 FROM pg_available_extensions WHERE ...
    #     installed_query: SELECT extversion FROM pg_extension WHERE ...
    #     images: [pgvector/pgvector]      # images that SHIP it (see below)
    #     image_hint: "pgvector/pgvector:pg{version}"
    #     templates: [postgresql]          # optional: narrow beyond protocol
    #
    # ``images:`` is the load-bearing field. `CREATE EXTENSION vector`
    # against stock ``postgres:16`` fails with "could not open extension
    # control file" -- the statement is right, the image simply does not
    # carry the shared library. Declaring which images provide the extension
    # lets the catalog say so BEFORE the operator clicks, and lets the
    # installer refuse with a remedy instead of a cryptic engine error.
    # ==================================================================
    EXTENSIONS_SUBDIR = 'extensions'
    # Extensions are one family by definition, so it is not a YAML field --
    # nothing can declare it wrong.
    EXTENSION_FAMILY = 'Extension'


    @classmethod
    def parse_template(cls, template_path: str) -> Dict:
        """Parse a template file."""
        try:
            with open(template_path, 'rb') as f:
                raw = f.read()
            template = yaml.safe_load(raw)

            validation = cls.validate_template(template)
            if not validation['valid']:
                return {'success': False, 'errors': validation['errors']}

            return {'success': True, 'template': template,
                    'sha256': hashlib.sha256(raw).hexdigest()}
        except yaml.YAMLError as e:
            return {'success': False, 'error': f"YAML parse error: {e}"}
        except Exception as e:
            return {'success': False, 'error': str(e)}


    # ==================================================================
    # Magic variables
    # ------------------------------------------------------------------
    # "Magic variables" let template authors use industry-standard
    # placeholders that ServerKit auto-resolves at install time, instead of
    # declaring an explicit ``variables:`` entry for every generated secret.
    #
    # Supported tokens (used as ``${SERVICE_<KIND>_<NAME>}`` in compose / files /
    # scripts), where ``<NAME>`` is an author-chosen identifier that groups
    # related tokens (the same ``<NAME>`` resolves to a consistent value):
    #
    #   SERVICE_PASSWORD_<NAME>  -> a generated strong password
    #   SERVICE_USER_<NAME>      -> a generated service username (svc_<name>_<rand>)
    #   SERVICE_FQDN_<NAME>      -> the app's auto-assigned hostname (best-effort)
    #   SERVICE_URL_<NAME>       -> full URL derived from the FQDN (+ scheme)
    #   SERVICE_BASE64_<NAME>    -> base64 of a freshly generated secret
    #   SERVERKIT_METRICS_TOKEN  -> the panel's Prometheus scrape token, so a
    #                               monitoring template can scrape
    #                               /api/v1/fleet-monitor/prometheus
    #
    # Resolution is PURE and unit-testable: no Docker, no network. The only
    # contextual input is an optional ``context`` dict (app_name / fqdn / scheme).
    # ==================================================================

    # Order matters: longer prefixes (BASE64) must be matched before shorter
    # ones so they are not mis-parsed. Each entry maps the wire prefix to an
    # internal "kind".
    MAGIC_PREFIXES = [
        ('SERVICE_PASSWORD_', 'password'),
        ('SERVICE_USER_', 'user'),
        ('SERVICE_FQDN_', 'fqdn'),
        ('SERVICE_URL_', 'url'),
        ('SERVICE_BASE64_', 'base64'),
    ]

    # Whole-name magic tokens (no ``<NAME>`` suffix) -> internal kind. One
    # table so the resolver and the catalog validator agree on what exists.
    MAGIC_EXACT_TOKENS = {
        'SERVER_PUBLIC_IP': 'server_public_ip',       # appliance tier
        'SERVERKIT_METRICS_TOKEN': 'metrics_token',
    }

    # Matches ``${SERVICE_...}`` magic tokens specifically (a subset of the
    # generic ``${VAR}`` substitution pattern). ``<NAME>`` may be empty-safe:
    # we require at least one trailing char after the prefix.
    MAGIC_TOKEN_PATTERN = (
        r'\$\{(SERVICE_(?:PASSWORD|USER|FQDN|URL|BASE64)_[A-Z0-9_]+|SERVER_PUBLIC_IP'
        r'|SERVERKIT_METRICS_TOKEN)\}'
    )

    # Default password length for magic SERVICE_PASSWORD_* tokens.
    MAGIC_PASSWORD_LENGTH = 32


    @classmethod
    def validate_catalog_entry(cls, entry: Dict) -> Dict:
        """Lightweight validation of a declarative catalog entry (the YAML
        template shape documented in ``docs/TEMPLATE_CATALOG_SCHEMA.md``).

        Complements :meth:`validate_template` (which the loader uses) with a few
        catalog-level checks: an ``id`` slug, declared variable ``type`` values,
        and well-formed magic tokens. Returns ``{'valid': bool, 'errors': [...],
        'warnings': [...]}``. Non-fatal issues are reported as warnings so the
        loader stays permissive.
        """
        errors: List[str] = []
        warnings: List[str] = []

        if not isinstance(entry, dict):
            return {'valid': False, 'errors': ['Catalog entry must be a mapping'], 'warnings': []}

        # Reuse the canonical template validation for required fields/compose.
        base = cls.validate_template(entry)
        if not base.get('valid'):
            errors.extend(base.get('errors', []))

        # id should be a DNS/file-safe slug when present.
        entry_id = entry.get('id')
        if entry_id is not None:
            if not isinstance(entry_id, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]*', entry_id or ''):
                errors.append("Field 'id' must be a lowercase slug (a-z, 0-9, dashes)")

        # Validate declared variable types (list or dict form).
        known_types = {'string', 'password', 'port', 'uuid', 'random', 'boolean', 'select'}
        raw_vars = entry.get('variables', [])
        var_items = []
        if isinstance(raw_vars, list):
            var_items = [(v.get('name'), v) for v in raw_vars if isinstance(v, dict)]
        elif isinstance(raw_vars, dict):
            var_items = list(raw_vars.items())
        for var_name, var_config in var_items:
            if not isinstance(var_config, dict):
                continue
            vtype = var_config.get('type', 'string')
            if vtype not in known_types:
                warnings.append(f"Variable '{var_name}' uses unknown type '{vtype}'")

        # Validate any magic tokens embedded in compose/files/scripts.
        scan_target = {
            'compose': entry.get('compose', {}),
            'files': entry.get('files', []),
            'scripts': entry.get('scripts', {}),
        }

        def _check_tokens(node):
            if isinstance(node, str):
                for match in re.finditer(r'\$\{(SERVICE_[A-Z0-9_]+)\}', node):
                    token = match.group(1)
                    kind, name = cls._classify_magic_token(token)
                    if kind is None:
                        warnings.append(f"Unrecognized magic token '${{{token}}}'")
                    elif not name:
                        warnings.append(f"Magic token '${{{token}}}' is missing a <NAME> suffix")
            elif isinstance(node, dict):
                for value in node.values():
                    _check_tokens(value)
            elif isinstance(node, list):
                for item in node:
                    _check_tokens(item)

        _check_tokens(scan_target)

        # Engine templates: shape errors already came from validate_template
        # above. Here we add the soft checks -- a block that names variables
        # which don't exist would install, but the Databases UI could not find
        # the password field or the port field.
        if cls.is_engine_template(entry):
            engine = entry['engine']
            declared = {name for name, _ in var_items if name}
            for key in ('admin_password_var', 'database_var', 'port_var', 'bind_var'):
                var_name = engine.get(key)
                if var_name and var_name not in declared:
                    warnings.append(
                        f"engine.{key} references '{var_name}', which is not a declared variable")
            if not engine.get('family'):
                warnings.append('engine block has no family; it will not match a family filter')

        return {'valid': not errors, 'errors': errors, 'warnings': warnings}

    @classmethod
    def validate_mysql_connection(cls, host: str, port: int, user: str,
                                   password: str, database: str) -> Dict:
        """Validate MySQL database connection.

        Args:
            host: Database host
            port: Database port
            user: Database username
            password: Database password
            database: Database name

        Returns:
            Dict with 'success' and optional 'error' or 'warning' message
        """
        import ipaddress
        import socket

        # The same answer whether a port is closed or speaks something else, so
        # this cannot be used to map what listens on the network.
        failed = {'success': False,
                  'error': f'Could not connect to a MySQL database at {host}:{port}'}
        try:
            # First check if host:port is reachable
            address = socket.getaddrinfo(host, int(port), socket.AF_INET, socket.SOCK_STREAM)[0][4]
            ip = ipaddress.ip_address(address[0])
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
                return {
                    'success': False,
                    'error': 'Use an address the new service can reach. This one only '
                             'works on the panel host itself.'
                }
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(5)
                if sock.connect_ex(address) != 0:
                    return failed
                # A MySQL server speaks first: packet number 0, protocol 10, or
                # an error packet when it refuses this host.
                greeting = sock.recv(5)
            if len(greeting) < 5 or greeting[3] != 0 or greeting[4] not in (0x0a, 0xff):
                return failed

            # Try MySQL connection if pymysql available
            try:
                import pymysql
                conn = pymysql.connect(
                    host=address[0],
                    port=int(port),
                    user=user,
                    password=password,
                    database=database,
                    connect_timeout=5
                )
                conn.close()
                return {'success': True}
            except ImportError:
                # pymysql not available: a MySQL server is there, and no more.
                return {
                    'success': True,
                    'warning': 'A MySQL server answered. The user and password were not checked.'
                }
            except pymysql.err.OperationalError as e:
                # A MySQL server answered and said why (access denied, no such
                # database). Client-side codes start at 2000 and mean it did not.
                if e.args and isinstance(e.args[0], int) and e.args[0] < 2000:
                    return {'success': False, 'error': f'Database connection failed: {e.args[1]}'}
                return failed
            except Exception:
                return failed

        except Exception:
            return failed


    @classmethod
    def generate_compose(cls, template: Dict, variables: Dict) -> str:
        """Generate docker-compose.yml from template."""
        compose = template.get('compose', {})

        # Substitute variables
        compose = cls.substitute_in_dict(compose, variables)

        # Remove obsolete version field (not needed in modern Docker Compose)
        if 'version' in compose:
            del compose['version']

        return yaml.dump(compose, default_flow_style=False, sort_keys=False)


    @classmethod
    def build_template_hints(cls, template: Dict) -> Dict:
        """Build a manifest-shaped payload from a repo template's declared
        ``repo`` hints, used as an honest fallback when the public repo cannot be
        inspected live. Mirrors ``RepositoryManifestService`` output so the wizard
        renders it with the same code path; the caller tags ``source`` so the UI
        can label confidence.
        """
        repo = template.get('repo') if isinstance(template.get('repo'), dict) else {}
        build_method = repo.get('build_method')
        recommended = {
            'app_type': repo.get('app_type'),
            'build_method': build_method,
            'port': repo.get('port'),
            'dockerfile_path': repo.get('dockerfile_path')
            or ('Dockerfile' if build_method == 'dockerfile' else None),
            'custom_build_cmd': repo.get('build_command'),
            'custom_start_cmd': repo.get('start_command'),
            'healthcheck_path': repo.get('healthcheck_path'),
        }
        manifests = [
            {
                'type': 'template-hint',
                'file': file_name,
                'label': file_name,
                'summary': 'Declared by template',
            }
            for file_name in (repo.get('manifest_files') or [])
        ]
        env = []
        for item in (repo.get('env') or []):
            if isinstance(item, dict) and item.get('key'):
                env.append({
                    'key': item['key'],
                    'value': None if item.get('secret') else item.get('value'),
                    'required': bool(item.get('required')),
                    'secret': bool(item.get('secret')),
                    'source': 'template-hints',
                    'description': item.get('description', ''),
                })
        return {
            'success': True,
            'strategy': repo.get('strategy')
            or ('docker_compose' if build_method else None),
            'recommended': recommended,
            'manifests': manifests,
            'env': env,
            'ports': [repo['port']] if repo.get('port') else [],
            'detected_files': list(repo.get('manifest_files') or []),
            'warnings': [],
        }

    @classmethod
    def build_install_plan(cls, template_id: str, app_name: str,
                           user_variables: Dict = None, user_id: int = None,
                           server_id: str = None,
                           auto_domain: bool = None) -> Dict:
        """Build a reusable deployment plan for installing a template.

        The returned plan can be executed locally or by a connected agent.

        ``auto_domain=True`` opts this install into subdomain publishing even
        when the template YAML doesn't — the deploy drawer shows the operator
        the exact <name>.<base> hostname before they click Deploy, and a
        promise shown on screen must not silently depend on a per-template
        flag they can't see (the install landed on host:port instead, which a
        default firewall doesn't even expose). ``None`` keeps the template's
        own say.
        """
        result = cls.get_template(template_id)
        if not result.get('success'):
            return result

        template = result['template']
        can_publish = web_endpoint(template)
        publish = bool(can_publish and not server_id and (auto_domain or template.get('auto_domain')))
        if publish != bool(template.get('auto_domain')):
            # Copy, not mutate — get_template may serve this dict to others.
            # Downstream (FQDN magic context, plan flag, finalizer) all read
            # the template flag, so opting in here opts in everywhere.
            template = {**template, 'auto_domain': publish}
        variables_result = cls._prepare_install_variables(
            template_id,
            template,
            app_name,
            user_variables or {},
            remote=bool(server_id),
        )
        if not variables_result.get('success'):
            return variables_result

        variables = variables_result['variables']
        app_path = os.path.join(cls.INSTALLED_DIR, app_name)
        compose_file = os.path.join(app_path, 'docker-compose.yml')

        compose_result = cls._render_compose_and_files(template, variables, app_path)
        if not compose_result.get('success'):
            return compose_result

        install_info = {
            'template_id': template_id,
            'template_version': template.get('version'),
            'template_identity': cls.install_identity(template),
            'template_name': template.get('name'),
            'installed_at': datetime.now().isoformat(),
            'variables': variables,
            'user_id': user_id,
            'server_id': server_id,
        }

        env_content = ''.join(f"{key}={value}\n" for key, value in variables.items())

        try:
            readiness = readiness_spec(template, variables)
        except (TypeError, ValueError) as exc:
            return {'success': False, 'error': str(exc)}
        install_info['readiness'] = readiness
        app_port = readiness['port']

        files = [
            {
                'path': compose_file,
                'content': compose_result['compose_content'],
                'mode': 0o644,
            },
            {
                'path': os.path.join(app_path, '.serverkit-template.json'),
                'content': json.dumps(install_info, indent=2),
                'mode': 0o600,
            },
            {
                'path': os.path.join(app_path, '.env'),
                'content': env_content,
                'mode': 0o600,
            },
        ]
        files.extend(compose_result.get('files', []))

        steps = []
        for file_def in files:
            steps.append({
                'type': 'file.write',
                'name': f"Write {os.path.basename(file_def['path'])}",
                'path': file_def['path'],
                'content': file_def['content'],
                'mode': file_def.get('mode', 0o644),
                'create_dirs': True,
            })

        steps.append({
            'type': 'docker.compose.up',
            'name': 'Start Docker Compose stack',
            'project_dir': app_path,
            'compose_file': compose_file,
            'detach': True,
            'build': True,
            'timeout': 300,
        })
        steps.append({
            'type': 'docker.compose.ready',
            'name': f"Wait for {readiness['service']} to become ready",
            'project_dir': app_path,
            'compose_file': compose_file,
            'readiness': readiness,
        })

        return {
            'success': True,
            'plan': {
                'kind': 'template_install',
                'setup_instructions': cls.setup_instructions(template),
                'template_id': template_id,
                'template_name': template.get('name'),
                'template_version': template.get('version'),
                'template_identity': cls.install_identity(template),
                'app_name': app_name,
                'app_path': app_path,
                'compose_file': compose_file,
                'variables': variables,
                'port': app_port,
                'server_id': server_id,
                'auto_domain': publish,
                'web_endpoint': can_publish,
                'steps': steps,
            },
            'template': template,
            'variables': variables,
            'app_path': app_path,
            'port': app_port,
        }

    @staticmethod
    def setup_instructions(template):
        """Plain text only, independent of executable scripts and install values."""
        text = template.get('post_install')
        if not isinstance(text, str):
            return None
        lines = []
        for line in text[:4096].splitlines():
            line = line.strip()
            if re.search(r'(?i)\b(password|passwd|secret|credential\w*|token|private key|api[ _-]?key)\b|://\S+@', line):
                continue
            if re.search(r'(?i)^(?:#\!|echo\b|sudo\b|docker\b|curl\b|wget\b|sh\b|bash\b)|[<>\x00-\x08]', line):
                continue
            if line:
                lines.append(re.sub(r'\$\{[^}]*\}', '[configured value]', line))
        return '\n'.join(lines) or None

    @classmethod
    def _prepare_install_variables(cls, template_id: str, template: Dict,
                                    app_name: str, user_variables: Dict, *,
                                    remote=False, allow_requested_ports=True) -> Dict:
        """Prepare template variables for installation."""
        if template.get('installable') is False:
            return {'success': False, 'error': template.get('unavailable_reason')
                    or 'This template is temporarily unavailable for new installations.'}

        variables = {
            'APP_NAME': app_name,
        }
        template_vars = template.get('variables', {})

        if isinstance(template_vars, list):
            template_vars = {v['name']: v for v in template_vars if isinstance(v, dict) and 'name' in v}

        try:
            fixed = fixed_host_listener(template)
        except ValueError as exc:
            return {'success': False, 'error': str(exc)}
        for var_name, var_config in template_vars.items():
            var_type = var_config.get('type', 'string')

            if var_name == fixed:
                port = str(var_config.get('default', ''))
                if not re.fullmatch(r'[0-9]{1,5}', port) or not 1 <= int(port) <= 65535:
                    return {'success': False, 'error': f'{fixed} requires a valid fixed host port'}
                requested = (user_variables or {}).get(fixed)
                if requested not in (None, '') and str(requested) != port:
                    return {'success': False, 'error': f'{fixed} is fixed at host port {port}'}
                # A local availability check says nothing about an agent's host.
                if not remote and not cls._port_is_free(int(port)):
                    return {'success': False, 'error': f'Required host port {port} is unavailable'}
                variables[var_name] = port
            elif var_type == 'port':
                # Ports are auto-assigned by default (template defaults are
                # never trusted). An explicitly REQUESTED port is honored, but
                # only after confirming it is actually free -- so the caller
                # still can never be handed a port that is already bound. The
                # Databases engine installer relies on this to make its
                # documented `port` parameter real rather than advisory.
                requested = (user_variables or {}).get(var_name)
                if allow_requested_ports and requested and cls._port_is_free(requested):
                    variables[var_name] = str(requested)
                else:
                    variables[var_name] = cls.generate_value(var_config)
            elif user_variables and var_name in user_variables and user_variables[var_name]:
                variables[var_name] = user_variables[var_name]
            elif var_config.get('required', False) and var_name not in user_variables:
                return {'success': False, 'error': f"Required variable not provided: {var_name}"}
            else:
                variables[var_name] = cls.generate_value(var_config)

        # Provider-owned templates validate through their provider's hook
        # (the WordPress external-DB preflight lives in the WP
        # extension now), never through hardcoded per-template branches here.
        veto = cls._run_provider_validate(template_id, variables)
        if veto:
            return veto

        # Resolve magic variables (${SERVICE_PASSWORD_*} etc.) used in the
        # template's compose/files/scripts and merge the generated values into the
        # install variables. A template with no magic tokens gets {} here, so this
        # is a no-op for existing templates. User-supplied values win.
        magic = cls._collect_magic_for_install(template, app_name, variables)
        for key, value in magic.items():
            variables.setdefault(key, value)

        return {'success': True, 'variables': variables}

    @classmethod
    def _render_compose_and_files(cls, template: Dict, variables: Dict, app_path: str) -> Dict:
        """Render compose YAML and any template-defined files in memory."""
        try:
            compose = cls.substitute_in_dict(template.get('compose', {}), variables)
            if 'version' in compose:
                del compose['version']

            rendered_files = []
            bind_mounts = []

            for file_def in template.get('files', []) or []:
                container_path = file_def.get('path')
                content = file_def.get('content', '')
                if not container_path:
                    continue

                content = cls.substitute_variables(content, variables)
                filename = os.path.basename(container_path)
                rendered_files.append({
                    'path': os.path.join(app_path, filename),
                    'content': content,
                    'mode': int(file_def.get('mode', 0o644)),
                })
                # Only absolute container paths are bind-mounted into the
                # container (e.g. /app/config.yaml). A relative path like
                # 'Dockerfile' is a build-context file: it is written into the
                # app directory only — mounting it would produce an invalid
                # './Dockerfile:Dockerfile' volume spec and compose up fails.
                if container_path.startswith('/'):
                    bind_mounts.append({
                        'local': f'./{filename}',
                        'container': container_path,
                        'container_dir': os.path.dirname(container_path),
                    })

            if bind_mounts:
                cls._apply_bind_mounts_to_compose(compose, bind_mounts)

            return {
                'success': True,
                'compose_content': yaml.dump(compose, default_flow_style=False, sort_keys=False),
                'files': rendered_files,
            }
        except Exception as e:
            return {'success': False, 'error': f'Failed to render template: {str(e)}'}

    @classmethod
    def _apply_bind_mounts_to_compose(cls, compose: Dict, bind_mounts: List[Dict]) -> None:
        """Apply file bind mounts to a compose dictionary."""
        volumes_to_remove = set()

        for service in compose.get('services', {}).values():
            volumes = service.get('volumes', [])
            new_volumes = []

            for vol in volumes:
                if isinstance(vol, str):
                    parts = vol.split(':')
                    if len(parts) >= 2:
                        mount_target = parts[1].rstrip('/')
                        should_replace = any(
                            mount_target == mount['container_dir'].rstrip('/')
                            for mount in bind_mounts
                        )
                        if should_replace:
                            volumes_to_remove.add(parts[0])
                            continue
                new_volumes.append(vol)

            for mount in bind_mounts:
                bind_mount = f"{mount['local']}:{mount['container']}"
                if bind_mount not in new_volumes:
                    new_volumes.append(bind_mount)

            service['volumes'] = new_volumes

        if 'volumes' in compose:
            for volume_name in volumes_to_remove:
                compose['volumes'].pop(volume_name, None)
            if not compose['volumes']:
                del compose['volumes']

    @classmethod
    def install_template(cls, template_id: str, app_name: str,
                        user_variables: Dict = None, user_id: int = None) -> Dict:
        """Install a template as a new application."""
        from app import db
        from app.models import Application
        from app.services.docker_service import DockerService

        # Get template
        result = cls.get_template(template_id)
        if not result.get('success'):
            return result

        template = result['template']

        # Share fixed host-port checks with queued installs. The legacy
        # entry point still auto-assigns ordinary mapped ports.
        prepared = cls._prepare_install_variables(
            template_id, template, app_name, user_variables or {}, allow_requested_ports=False)
        if not prepared.get('success'):
            return prepared
        variables = prepared['variables']

        # Create app directory
        app_path = os.path.join(cls.INSTALLED_DIR, app_name)
        if os.path.exists(app_path):
            return {'success': False, 'error': f"A service directory already exists at {app_path}. Choose another name."}

        try:
            readiness = readiness_spec(template, variables)
        except (TypeError, ValueError) as exc:
            return {'success': False, 'error': str(exc)}
        started = False
        try:
            os.makedirs(app_path, exist_ok=False)

            # Generate docker-compose.yml
            compose_content = cls.generate_compose(template, variables)
            compose_path = os.path.join(app_path, 'docker-compose.yml')
            with open(compose_path, 'w') as f:
                f.write(compose_content)

            # Save installation info
            install_info = {
                'template_id': template_id,
                'template_version': template.get('version'),
                'template_identity': cls.install_identity(template),
                'template_name': template.get('name'),
                'readiness': readiness,
                'installed_at': datetime.now().isoformat(),
                'variables': variables,
                'user_id': user_id
            }
            info_path = os.path.join(app_path, '.serverkit-template.json')
            with open(info_path, 'w') as f:
                json.dump(install_info, f, indent=2)

            # Save .env file with variables
            env_path = os.path.join(app_path, '.env')
            with open(env_path, 'w') as f:
                for key, value in variables.items():
                    f.write(f"{key}={value}\n")
            if os.name != 'nt':
                os.chmod(info_path, 0o600)
                os.chmod(env_path, 0o600)

            # Process template files section - create files and update compose for bind mounts
            if 'files' in template:
                files_result = cls._process_template_files(
                    template['files'],
                    app_path,
                    compose_path,
                    variables
                )
                if not files_result.get('success'):
                    shutil.rmtree(app_path)
                    return files_result

            # Run pre-install script if exists
            if 'scripts' in template and 'pre_install' in template['scripts']:
                script_result = cls._run_script(
                    template['scripts']['pre_install'],
                    app_path,
                    variables
                )
                if not script_result.get('success'):
                    shutil.rmtree(app_path)
                    return script_result

            # Start the app with docker compose
            started = True
            compose_result = DockerService.compose_up(app_path, detach=True, build=True)
            if not compose_result.get('success'):
                DockerService.compose_down(app_path, volumes=False)
                return compose_result

            # Run post-install script if exists
            if 'scripts' in template and 'post_install' in template['scripts']:
                hook = cls._run_script(
                    template['scripts']['post_install'],
                    app_path,
                    variables
                )
                if not hook.get('success'):
                    raise RuntimeError(hook.get('error') or 'Post-install script failed')

            app_port = readiness['port']
            outcome = wait_for_readiness(readiness, lambda: DockerService.compose_ps(
                app_path, strict=True, include_stopped=True))

            app = Application(
                name=app_name,
                app_type='docker',
                status='running' if outcome['readiness'] == 'ready' else 'degraded',
                root_path=app_path,
                docker_image=template.get('name'),
                user_id=user_id or 1,
                port=app_port,
                healthcheck_path=readiness['path'] if readiness['protocol'] == 'http' else None,
            )
            db.session.add(app)
            db.session.flush()

            # Update installed config
            with cls._config_lock:
                config = cls.get_config()
                config.setdefault('installed', {})[str(app.id)] = {
                    'template_id': template_id,
                    'template_version': template.get('version'),
                    'template_identity': cls.install_identity(template),
                    'app_id': app.id,
                    'app_name': app_name,
                    'installed_at': datetime.now().isoformat()
                }
                saved = cls.save_config(config)
            if saved and not saved.get('success'):
                raise RuntimeError(saved.get('error') or 'Failed to save template installation')
            db.session.commit()
            from app.services.compose_access_service import ComposeAccessService
            ComposeAccessService.remember_install(app, user_id)

            result = {
                'success': True,
                'app_id': app.id,
                'app_name': app_name,
                'app_path': app_path,
                'variables': variables,
                'port': app_port,
                **outcome,
            }
            return result

        except Exception as e:
            db.session.rollback()
            if started:
                DockerService.compose_down(app_path, volumes=False)
            return {'success': False, 'readiness': 'failed', 'error': str(e)}

    @classmethod
    def _process_template_files(cls, files: List[Dict], app_path: str,
                                 compose_path: str, variables: Dict) -> Dict:
        """Process template files section - create files and update compose for bind mounts.

        This method:
        1. Creates files defined in the template's 'files' section
        2. Updates docker-compose.yml to bind mount these files into containers

        Args:
            files: List of file definitions from template (path, content)
            app_path: Path to the app directory
            compose_path: Path to the docker-compose.yml file
            variables: Variables dict for substitution

        Returns:
            Dict with success status
        """
        try:
            created_files = []
            bind_mounts = []  # Track files that need to be bind mounted

            for file_def in files:
                container_path = file_def.get('path')
                content = file_def.get('content', '')

                if not container_path:
                    continue

                # Substitute variables in content
                content = cls.substitute_variables(content, variables)

                # Determine local filename (use basename of container path)
                filename = os.path.basename(container_path)
                local_path = os.path.join(app_path, filename)

                # Write file locally
                with open(local_path, 'w') as f:
                    f.write(content)

                created_files.append(filename)

                # Relative files (e.g. Dockerfiles) are build inputs, not
                # absolute container paths to mount into every service.
                if not container_path.startswith('/'):
                    continue

                # Track for bind mount: local file -> container path
                # Get the container directory from the path
                container_dir = os.path.dirname(container_path)
                bind_mounts.append({
                    'local': f'./{filename}',
                    'container': container_path,
                    'container_dir': container_dir
                })

            # Update docker-compose.yml to use bind mounts instead of named volumes
            if bind_mounts:
                cls._update_compose_with_bind_mounts(compose_path, bind_mounts)

            return {
                'success': True,
                'files_created': created_files,
                'bind_mounts': len(bind_mounts)
            }

        except Exception as e:
            return {'success': False, 'error': f'Failed to process template files: {str(e)}'}

    @classmethod
    def _update_compose_with_bind_mounts(cls, compose_path: str, bind_mounts: List[Dict]) -> None:
        """Update docker-compose.yml to use bind mounts for template files.

        Replaces named volume mounts with bind mounts for specific container paths.

        Args:
            compose_path: Path to docker-compose.yml
            bind_mounts: List of bind mount definitions
        """
        with open(compose_path, 'r') as f:
            compose = yaml.safe_load(f)

        # Group bind mounts by container directory
        dir_to_files = {}
        for mount in bind_mounts:
            dir_to_files.setdefault(mount['container_dir'], []).append(mount)

        # Process each service
        for service_name, service in compose.get('services', {}).items():
            volumes = service.get('volumes', [])
            new_volumes = []
            volumes_to_remove = set()

            for vol in volumes:
                if isinstance(vol, str):
                    # Parse volume string: "name:/path" or "./local:/path"
                    parts = vol.split(':')
                    if len(parts) >= 2:
                        mount_target = parts[1].rstrip('/')

                        # Check if this volume's target directory matches any of our file paths
                        should_replace = False
                        for mount in bind_mounts:
                            container_dir = mount['container_dir'].rstrip('/')
                            if mount_target == container_dir:
                                # This named volume covers a directory where we need to place files
                                should_replace = True
                                volumes_to_remove.add(parts[0])  # Track volume name to remove
                                break

                        if not should_replace:
                            new_volumes.append(vol)
                    else:
                        new_volumes.append(vol)
                else:
                    new_volumes.append(vol)

            # Add bind mounts for our files
            for mount in bind_mounts:
                bind_mount_str = f"{mount['local']}:{mount['container']}"
                if bind_mount_str not in new_volumes:
                    new_volumes.append(bind_mount_str)

            service['volumes'] = new_volumes

        # Remove unused named volumes from top-level volumes section
        if 'volumes' in compose and volumes_to_remove:
            for vol_name in volumes_to_remove:
                if vol_name in compose['volumes']:
                    del compose['volumes'][vol_name]
            # Remove volumes section if empty
            if not compose['volumes']:
                del compose['volumes']

        # Write updated compose file
        with open(compose_path, 'w') as f:
            yaml.dump(compose, f, default_flow_style=False, sort_keys=False)

    @classmethod
    def _run_script(cls, script: str, cwd: str, variables: Dict) -> Dict:
        """Run a script with variable substitution."""
        try:
            script = cls.substitute_variables(script, variables)

            env = app_process_env(variables)

            result = run_checked(['bash', '-c', script], cwd=cwd, env=env, timeout=300)

            if not result['success']:
                return {
                    'success': False,
                    'error': f"Script failed: {result['error']}",
                    'output': result['output'],
                }

            return {'success': True, 'output': result['output']}

        except subprocess.TimeoutExpired:
            return {'success': False, 'error': 'Script timed out'}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    @classmethod
    def check_updates(cls, app_id: int) -> Dict:
        """Check if an installed app has template updates available."""
        config = cls.get_config()
        installed = config.get('installed', {}).get(str(app_id))

        if not installed:
            return {'success': False, 'error': 'This service was not installed from a template'}

        template_id = installed['template_id']
        installed_version = installed['template_version']

        # Get latest template
        result = cls.get_template(template_id)
        if not result.get('success'):
            return result

        template = result['template']
        latest_version = template.get('version')
        # Pre-snapshot engines have no safe baseline for a recipe-only
        # replacement. Discovery may still report a migration conflict.
        baseline = template.get('revision', 1) if template.get('engine') else 1
        revision = (installed.get('template_identity') or {}).get('revision', baseline)
        conflict = cls.update_conflict(installed, template)
        changed = str(latest_version) != str(installed_version)
        return {
            'success': True,
            'installed_version': installed_version,
            'latest_version': latest_version,
            'installed_revision': revision,
            'latest_revision': template.get('revision', 1),
            'conflict': conflict,
            'update_available': not conflict and (changed or template.get('revision', 1) > revision),
        }

    @classmethod
    def _update_slot_app(cls, app, template, user_id, log_callback):
        """The slot engine owns readiness, traffic switching and reversion."""
        from app.services.deployment_service import DeploymentService

        return DeploymentService._deploy_locked(
            app.id, user_id, False, 'template_update',
            f"template-{template.get('version')}", log_callback)

    @classmethod
    @with_deploy_lock('template update')
    def update_app(cls, app_id: int, user_id: int = None,
                   log_callback: Callable[[str], None] = None) -> Dict:
        """Stage and validate a complete release, then switch under the deploy lock."""
        from app.models import Application
        from app.services import deploy_preflight_service as preflight
        from app.services.docker_service import DockerService
        from app.services.template_update import COMPOSE, TemplateRelease, _check

        config = cls.get_config()
        installed = config.get('installed', {}).get(str(app_id))
        if not installed:
            return {'success': False, 'error': 'This service was not installed from a template'}

        app = Application.query_active().filter_by(id=app_id).first()
        if not app:
            return {'success': False, 'error': 'Service not found'}
        if app.server_id:
            return {'success': False, 'error': 'Template updates require access to the target host. '
                    'The remote installation was left unchanged.'}

        template_id = installed['template_id']
        result = cls.get_template(template_id)
        if not result.get('success'):
            return result
        template = result['template']

        try:
            with TemplateRelease(app, template) as release:
                info = release.snapshot()
                for key in ('template_id', 'template_version', 'template_identity'):
                    if key in info and key in installed and info[key] != installed[key]:
                        raise ValueError(f'Installed {key} disagrees with the local marker')
                conflict = cls.update_conflict({**info, **installed}, template)
                if conflict:
                    return {'success': False, 'error': conflict}

                declarations = template.get('variables') or {}
                if declarations and not isinstance(info.get('variables'), dict):
                    raise ValueError('Restore the installation marker before updating. '
                                     'Existing credentials cannot be regenerated safely.')
                if isinstance(declarations, list):
                    declarations = {entry['name']: entry for entry in declarations}
                variables = info.setdefault('variables', {})
                variables.setdefault('APP_NAME', app.name)
                for key, spec in declarations.items():
                    if key not in variables:
                        variables[key] = cls.generate_value(spec)
                for key, value in cls._collect_magic_for_install(template, app.name, variables).items():
                    variables.setdefault(key, value)
                changes = {
                    'template_id': template_id,
                    'template_version': template.get('version'),
                    'template_identity': cls.install_identity(template),
                    'updated_at': datetime.now().isoformat(),
                }
                info.update(changes)
                release.render(cls, template, info)
                if not app.slot_deploys_enabled:
                    release.pin_images()

                checks = preflight.preflight_compose_project(
                    str(release.stage), compose_file=COMPOSE, log=log_callback,
                    label=f'the new {template.get("name", template_id)} compose',
                )
                if not checks.ok:
                    return {'success': False, 'error': checks.error, 'preflight': checks.to_dict()}
                if 'image_resolution' in checks.skipped:
                    raise RuntimeError('Could not verify the images for this update')
                release.check_unchanged()

                started = False
                try:
                    if not app.slot_deploys_enabled:
                        _check(DockerService.compose_down(app.root_path), 'Stopping Compose')
                    release.promote()
                    if app.slot_deploys_enabled:
                        result = cls._update_slot_app(app, template, user_id, log_callback)
                        if not result.get('success'):
                            return release.recover(result, user_id=user_id)
                    else:
                        started = True
                        _check(DockerService.compose_up(app.root_path, detach=True,
                                                        compose_file=COMPOSE), 'Starting Compose')
                        release.ready()

                    script = (template.get('scripts') or {}).get('post_update')
                    if script:
                        _check(cls._run_script(script, app.root_path, variables), 'Post-update script')
                    # Read again after the potentially long build to retain unrelated changes.
                    with cls._config_lock:
                        current = cls.get_config()
                        if current.get('installed', {}).get(str(app_id)) != installed:
                            raise RuntimeError('Installation metadata changed during the update')
                        current = {**current, 'installed': {
                            **current['installed'], str(app_id): {**installed, **changes},
                        }}
                        saved = cls.save_config(current)
                    if saved is not None:
                        _check(saved, 'Saving template metadata')
                except Exception as exc:
                    return release.recover({'error': str(exc)}, started=started, user_id=user_id)

                response = {'success': True, 'version': changes['template_version'], 'app_id': app_id}
                if app.slot_deploys_enabled:
                    response['slot'] = result.get('deployment', {}).get('id')
                return response
        except Exception as exc:
            return {'success': False, 'error': str(exc)}

    @classmethod
    def get_installed_info(cls, app_id: int) -> Optional[Dict]:
        """Get template installation info for an app."""
        config = cls.get_config()
        return config.get('installed', {}).get(str(app_id))

    @classmethod
    def propagate_db_credentials(cls, source_app_id: int, target_app_id: int,
                                  target_prefix: str = None) -> Dict:
        """Propagate database credentials from source app to target app.

        Reads source app's .env file for DB credentials, updates target app's
        .env with same credentials but different table prefix.

        Args:
            source_app_id: ID of the app with existing DB credentials
            target_app_id: ID of the app to receive credentials
            target_prefix: Table prefix for target app (default: wp_dev_)

        Returns:
            Dict with success status and propagated config
        """
        from app.models import Application

        source_app = Application.query_active().filter_by(id=source_app_id).first()
        target_app = Application.query_active().filter_by(id=target_app_id).first()

        if not source_app or not target_app:
            return {'success': False, 'error': 'Service not found'}

        if not source_app.root_path or not target_app.root_path:
            return {'success': False, 'error': 'Both services need a root path'}

        # Read source app's .env file
        source_env_path = os.path.join(source_app.root_path, '.env')
        if not os.path.exists(source_env_path):
            return {'success': False, 'error': 'The source service has no .env file'}

        try:
            env_vars = {}
            with open(source_env_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, value = line.split('=', 1)
                        env_vars[key.strip()] = value.strip()

            # Extract DB credentials
            db_config = {}
            db_keys = ['DB_HOST', 'DB_PORT', 'DB_NAME', 'DB_USER', 'DB_PASSWORD',
                       'WORDPRESS_DB_HOST', 'WORDPRESS_DB_NAME', 'WORDPRESS_DB_USER',
                       'WORDPRESS_DB_PASSWORD', 'MYSQL_HOST', 'MYSQL_DATABASE',
                       'MYSQL_USER', 'MYSQL_PASSWORD']

            for key in db_keys:
                if key in env_vars:
                    db_config[key] = env_vars[key]

            if not db_config:
                return {'success': False, 'error': 'No database credentials found in the source service'}

            # Set target table prefix (default different from source)
            source_prefix = env_vars.get('TABLE_PREFIX', env_vars.get('WORDPRESS_TABLE_PREFIX', 'wp_'))
            if target_prefix is None:
                if source_prefix == 'wp_':
                    target_prefix = 'wp_dev_'
                else:
                    target_prefix = 'wp_'

            # Update target app's .env file
            target_env_path = os.path.join(target_app.root_path, '.env')

            # Read existing target .env or create new
            target_env = {}
            if os.path.exists(target_env_path):
                with open(target_env_path, 'r') as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith('#') and '=' in line:
                            key, value = line.split('=', 1)
                            target_env[key.strip()] = value.strip()

            # Update with source DB credentials
            for key, value in db_config.items():
                target_env[key] = value

            # Set different table prefix
            target_env['TABLE_PREFIX'] = target_prefix
            target_env['WORDPRESS_TABLE_PREFIX'] = target_prefix

            # Write updated .env
            with open(target_env_path, 'w') as f:
                for key, value in target_env.items():
                    f.write(f"{key}={value}\n")

            # Also update docker-compose.yml if it exists
            compose_path = os.path.join(target_app.root_path, 'docker-compose.yml')
            if os.path.exists(compose_path):
                try:
                    with open(compose_path, 'r') as f:
                        compose = yaml.safe_load(f)

                    # Update environment variables in services
                    for service_name, service in compose.get('services', {}).items():
                        env_list = service.get('environment', [])
                        if isinstance(env_list, list):
                            new_env = []
                            for env_item in env_list:
                                if isinstance(env_item, str) and '=' in env_item:
                                    key = env_item.split('=')[0]
                                    if key in target_env:
                                        new_env.append(f"{key}={target_env[key]}")
                                    else:
                                        new_env.append(env_item)
                                else:
                                    new_env.append(env_item)
                            service['environment'] = new_env

                    with open(compose_path, 'w') as f:
                        yaml.dump(compose, f, default_flow_style=False)
                except Exception as e:
                    # Non-fatal, continue
                    pass

            # Store shared config in both apps
            shared_config = {
                'db_host': db_config.get('DB_HOST', db_config.get('WORDPRESS_DB_HOST', '')),
                'db_name': db_config.get('DB_NAME', db_config.get('WORDPRESS_DB_NAME', '')),
                'source_prefix': source_prefix,
                'target_prefix': target_prefix,
                'propagated_at': datetime.now().isoformat()
            }

            return {
                'success': True,
                'shared_config': shared_config,
                'source_prefix': source_prefix,
                'target_prefix': target_prefix
            }

        except Exception as e:
            return {'success': False, 'error': str(e)}


