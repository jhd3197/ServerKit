"""The template catalog: bundled, local, extension and remote-repository templates, their caches, and repository management.

Mixed into TemplateService; callers keep using TemplateService."""
import copy
import hashlib
import json
import os
import re
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from packaging.version import InvalidVersion, Version
import requests
import time
import yaml
from typing import Any, Dict, List, Optional
from datetime import datetime


# SHA-256 values from the last published catalog before sync tracked ownership
# (serverkit-templates ff1befba). Only exact matches can be adopted.
_LEGACY_REGISTRY = json.loads(
    Path(__file__).with_name('legacy_template_hashes.json').read_text(encoding='utf-8'))


class TemplateCatalogMixin:
    _sync_lock = threading.Lock()
    _config_lock = threading.RLock()
    _template_slug = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]*')

    @staticmethod
    def _atomic_write(path, data):
        fd, temporary = tempfile.mkstemp(dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, 'wb') as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    @classmethod
    def install_identity(cls, template):
        """Freeze the non-secret connection contract, never rendered credentials."""
        identity = {key: template.get(key) for key in ('id', 'name', 'icon', 'version')}
        services = (template.get('compose') or {}).get('services') or {}
        identity.update({
            'revision': template.get('revision', 1),
            'source': template.get('_origin', 'local'),
            'sha256': template.get('_sha256'),
            'definition_sha256': template.get('_definition_sha256'),
            'retain_data': bool(template.get('engine') or template.get('retain_data')
                                or any(service.get('volumes') for service in services.values())),
        })
        if template.get('connection') or template.get('engine'):
            identity['compose'] = {'services': {
                name: {k: svc[k] for k in ('image', 'ports') if k in svc}
                for name, svc in services.items()
            }}
            if template.get('connection'):
                identity['connection'] = template['connection']
            if template.get('engine'):
                identity['engine'] = {**template['engine'], **cls.engine_metadata(template)}
        return identity

    @classmethod
    def update_conflict(cls, installed, template):
        """Used by both discovery and execution, including pre-snapshot installs."""
        previous = installed.get('template_identity') or {}
        current = cls.install_identity(template)
        old = str(installed.get('template_version') or '')
        new = str(template.get('version') or '')
        if template.get('installable') is False:
            return template.get('unavailable_reason') or 'Template is currently unavailable.'
        if previous.get('source') and previous['source'] != current['source']:
            return 'Template source changed. Review the new source before migrating.'
        if current['id'] and current['id'] != installed.get('template_id'):
            return 'Template ID changed.'
        if old in (template.get('manual_upgrade_from') or []) and (
                old != new or previous.get('revision', 1) < current['revision']):
            return 'This release requires a manual data migration and a verified backup.'
        if previous.get('engine') or current.get('engine'):
            if not current.get('engine') or (previous and not previous.get('engine')):
                return 'Database classification changed. Review the installed definition.'
            if old != new or (previous and (
                    previous['engine'] != current['engine']
                    or previous.get('compose') != current.get('compose'))):
                return 'Database changes require a reviewed data migration and a verified backup.'
        if old and new and old != new:
            try:
                if Version(new) <= Version(old):
                    return 'Refusing a downgrade or an equivalent version.'
            except InvalidVersion:
                return 'Cannot establish version order. Review this release manually.'
        if old == new:
            revision = previous.get('revision', 1)
            if current['revision'] < revision:
                return 'Refusing a template revision downgrade.'
            if (current['revision'] == revision and previous.get('sha256')
                    and previous['sha256'] != current['sha256']
                    and (not previous.get('definition_sha256')
                         or previous['definition_sha256'] != current['definition_sha256'])):
                return 'Template contents changed without a revision bump.'
        return None

    @classmethod
    def extension_dirs(cls) -> List[str]:
        """Where extension YAMLs are looked for, highest precedence first.

        The synced/operator directory shadows the bundled one, exactly like
        :meth:`list_local_templates` does for app templates.
        """
        return [os.path.join(cls.TEMPLATES_DIR, cls.EXTENSIONS_SUBDIR),
                os.path.join(cls.LOCAL_TEMPLATES_DIR, cls.EXTENSIONS_SUBDIR)]

    @classmethod
    def validate_extension(cls, document: Dict) -> Dict:
        """Validate an extension document (the whole file, not just the block)."""
        errors = []
        if not isinstance(document, dict):
            return {'valid': False, 'errors': ['extension file must be a mapping']}
        for field in ('name', 'version', 'description'):
            if not document.get(field):
                errors.append(f'Missing required field: {field}')
        if 'extension' not in document:
            errors.append("Missing required 'extension' block")
        else:
            errors.extend(cls._extension_block_errors(document['extension']))
        if 'compose' in document or 'dockerfile' in document:
            errors.append('An extension installs into a running engine and must '
                          'not declare a compose/dockerfile of its own')
        if errors:
            return {'valid': False, 'errors': errors}
        return {'valid': True, 'errors': []}

    @classmethod
    def _extension_block_errors(cls, extension: Any) -> List[str]:
        """Hard errors in an ``extension:`` block (shape only, never opinions)."""
        if not isinstance(extension, dict):
            return ["'extension' must be a mapping"]
        errors = []
        protocol = extension.get('protocol')
        if not protocol:
            errors.append('extension.protocol is required (which engines can host it)')
        elif protocol not in cls.ENGINE_PROTOCOLS:
            errors.append(
                f"extension.protocol '{protocol}' is not one of: "
                f"{', '.join(cls.ENGINE_PROTOCOLS)}")
        elif protocol == 'none':
            errors.append("extension.protocol 'none' cannot host an extension: "
                          'there is no client to execute the statement with')
        statement = extension.get('statement')
        if not statement or not isinstance(statement, str) or not statement.strip():
            errors.append('extension.statement is required and must be a non-empty string')
        for key in ('available_query', 'installed_query', 'image_hint', 'size', 'unit'):
            value = extension.get(key)
            if value is not None and not isinstance(value, str):
                errors.append(f'extension.{key} must be a string')
        for key in ('images', 'templates', 'versions'):
            value = extension.get(key)
            if value is None:
                continue
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                errors.append(f'extension.{key} must be a list of strings')
        return errors

    @classmethod
    def extension_metadata(cls, document: Dict, extension_id: str = None) -> Optional[Dict]:
        """Normalized extension record, or ``None`` when the document is not one.

        Everything a consumer needs is read off the YAML; nothing about any
        particular extension is hardcoded here.
        """
        if not isinstance(document, dict) or not isinstance(document.get('extension'), dict):
            return None
        block = document['extension']
        versions = block.get('versions')
        if not isinstance(versions, list) or not versions:
            versions = [document.get('version')] if document.get('version') else []
        images = [i for i in (block.get('images') or []) if isinstance(i, str)]
        return {
            'id': extension_id or document.get('id'),
            'name': document.get('name'),
            'version': document.get('version'),
            'description': document.get('description'),
            'icon': document.get('icon'),
            'website': document.get('website'),
            'documentation': document.get('documentation'),
            'family': cls.EXTENSION_FAMILY,
            'protocol': block.get('protocol'),
            'statement': block.get('statement'),
            'available_query': block.get('available_query'),
            'installed_query': block.get('installed_query'),
            # [] means "any engine template speaking `protocol`".
            'templates': [t for t in (block.get('templates') or []) if isinstance(t, str)],
            'images': images,
            'image_hint': block.get('image_hint'),
            # An extension with no declared images makes no image claim, so it
            # is never blocked on one.
            'requires_image': bool(images),
            'size': block.get('size'),
            'unit': block.get('unit'),
            'versions': [str(v) for v in versions],
        }

    @classmethod
    def list_extension_templates(cls) -> List[Dict]:
        """Every extension declared under a ``templates/extensions/`` directory.

        Derived from the files, like the engine catalog: dropping a YAML in
        makes the extension appear, with no code change anywhere.
        """
        found: List[Dict] = []
        seen = set()
        for directory in cls.extension_dirs():
            if not os.path.isdir(directory):
                continue
            for filename in sorted(os.listdir(directory)):
                if not filename.endswith(('.yaml', '.yml')):
                    continue
                extension_id = filename.rsplit('.', 1)[0]
                if extension_id in seen:
                    continue
                record = cls._load_extension_file(os.path.join(directory, filename),
                                                  extension_id)
                if record:
                    seen.add(extension_id)
                    found.append(record)
        return found

    @classmethod
    def _load_extension_file(cls, path: str, extension_id: str) -> Optional[Dict]:
        """Parse + validate one extension file, or ``None`` (logged) if broken."""
        try:
            with open(path, 'r', encoding='utf-8') as fh:
                document = yaml.safe_load(fh)
        except Exception:
            return None
        validation = cls.validate_extension(document if isinstance(document, dict) else {})
        if not validation['valid']:
            return None
        return cls.extension_metadata(document, extension_id=extension_id)

    @classmethod
    def get_extension_template(cls, extension_id: str) -> Optional[Dict]:
        """One normalized extension by id, or ``None``."""
        if not extension_id:
            return None
        for record in cls.list_extension_templates():
            if record['id'] == extension_id:
                return record
        return None

    @classmethod
    def list_local_templates(cls) -> List[Dict]:
        """List locally available templates.

        Deliberately NOT provider-gated: this is the raw "what is bundled on
        disk" view, which ``build_repo_index`` needs to describe the bundle
        faithfully for publishing. Provider-owned templates are hidden from
        the *catalog* instead — :meth:`list_all_templates` and
        :meth:`get_template` apply the availability gate, so an
        absent extension means hidden cards and refused installs even though
        the YAML remains bundled.

        Parsing is memoized per file (see the cache block near the top of the
        class); a repeat listing stats each file instead of re-parsing it.
        """
        templates = {}
        seen_paths = set()

        for templates_dir in [cls.LOCAL_TEMPLATES_DIR, cls.TEMPLATES_DIR]:
            seen_ids = set()
            if not os.path.isdir(templates_dir):
                continue

            try:
                with os.scandir(templates_dir) as scan:
                    # Sorted so a same-id collision (foo.yaml vs foo.yml)
                    # resolves the same way on every platform; os.listdir order
                    # is filesystem-dependent.
                    dir_entries = sorted(scan, key=lambda e: e.name)
            except OSError:
                continue

            for dir_entry in dir_entries:
                if not dir_entry.name.endswith(('.yaml', '.yml')):
                    continue
                seen_paths.add(dir_entry.path)

                template_id = dir_entry.name.rsplit('.', 1)[0]
                if template_id in seen_ids:
                    continue
                try:
                    # DirEntry.stat() reuses the data the directory scan
                    # already returned where the platform provides it, so this
                    # is cheaper than a separate os.stat per file.
                    info = dir_entry.stat()
                except OSError:
                    continue

                entry = cls._local_entry(dir_entry.path, template_id,
                                         (info.st_mtime_ns, info.st_size))
                if entry is not None:
                    # A file that fails to parse deliberately does NOT claim
                    # the id, so a valid file of the same name in the fallback
                    # directory can still supply it.
                    seen_ids.add(template_id)
                    # Bundled engine IDs are reserved. Already-synced legacy
                    # files and operator overrides remain untouched on disk.
                    bundled = templates.get(template_id)
                    if (bundled and _LEGACY_REGISTRY.get(template_id) == entry.get('sha256')
                            and bundled.get('revision', 1) > entry.get('revision', 1)):
                        continue
                    if not cls._reserved(bundled):
                        templates[template_id] = entry

        cls._prune_local_cache(seen_paths)
        return list(templates.values())

    @staticmethod
    def _reserved(entry):
        return entry and (entry.get('engine') or entry.get('installable') is False)

    @classmethod
    def invalidate_local_cache(cls) -> None:
        """Drop the parsed-template cache.

        Ordinary writes do not need this -- the cache is keyed on
        (mtime_ns, size), so syncing or editing a template invalidates exactly
        that file on the next listing. Provided for tests and any out-of-band
        mutation that could defeat mtime comparison."""
        with cls._local_cache_lock:
            cls._local_cache = {}

    @classmethod
    def _prune_local_cache(cls, seen_paths: set) -> None:
        """Forget files that are no longer on disk, so a long-running panel
        that churns templates does not grow the cache without bound."""
        with cls._local_cache_lock:
            stale = [p for p in cls._local_cache if p not in seen_paths]
            for path in stale:
                del cls._local_cache[path]

    @classmethod
    def _local_entry(cls, filepath: str, template_id: str,
                     stat_key: tuple) -> Optional[Dict]:
        """Catalog projection for one bundled template, memoized on ``stat_key``.

        Returns None when the file does not parse -- and caches that negative
        result too, so one malformed YAML does not cost a parse on every
        render. Returns a deep copy so a caller mutating the result (or its
        nested ``repo``/``engine``/``categories``) cannot corrupt the cache."""
        with cls._local_cache_lock:
            cached = cls._local_cache.get(filepath)
            if cached is not None and cached['key'] == stat_key:
                return copy.deepcopy(cached['entry'])

        entry = cls._parse_local_entry(filepath, template_id)

        with cls._local_cache_lock:
            cls._local_cache[filepath] = {'key': stat_key, 'entry': entry}
        return copy.deepcopy(entry)

    @classmethod
    def _parse_local_entry(cls, filepath: str, template_id: str) -> Optional[Dict]:
        """Parse one template file into its catalog projection, or None."""
        result = cls.parse_template(filepath)
        if not result.get('success'):
            return None

        template = result['template']
        if template.get('id', template_id) != template_id:
            return None
        kind = template.get('kind', 'compose')
        entry = {
            'sha256': result.get('sha256'),
            'revision': template.get('revision', 1),
            'installable': template.get('installable', True),
            'unavailable_reason': template.get('unavailable_reason'),
            'id': template_id,
            'name': template.get('name'),
            'version': template.get('version'),
            'description': template.get('description'),
            'icon': template.get('icon'),
            'categories': template.get('categories', []),
            'featured': bool(template.get('featured')),
            'kind': kind,
            'source': 'local',
            'filepath': filepath
        }
        # Repo templates surface a minimal repo summary so the catalog grid
        # can badge them and link to the wizard without a second fetch.
        if kind == 'repo' and isinstance(template.get('repo'), dict):
            repo = template['repo']
            entry['repo'] = {
                'url': repo.get('url'),
                'branch': repo.get('branch', 'main'),
            }
        # A database engine declares itself with a top-level `engine:` block.
        # This listing is a fixed projection, so without carrying the block
        # through, the Databases catalog could never see an engine without
        # re-parsing every YAML file.
        engine = cls.engine_metadata(template)
        if engine:
            entry['engine'] = engine
        return entry

    @classmethod
    def list_engine_templates(cls) -> List[Dict]:
        """Every available template carrying an ``engine:`` block.

        This is what the Databases engine catalog renders. It is derived
        entirely from the template sources -- drop a new engine YAML into
        ``backend/templates/`` (or sync a repository that ships one) and it
        appears here with no code change.
        """
        return [t for t in cls.list_all_templates()
                if isinstance(t.get('engine'), dict)]

    @classmethod
    def build_repo_index(cls, repo_name: str = 'serverkit-official') -> Dict:
        """Build the ``index.json`` document that describes the locally-bundled
        templates as a publishable repository.

        This is the exact shape :meth:`fetch_remote_templates` / :meth:`sync_templates`
        consume from ``<repo_url>/index.json`` (templates served at
        ``<repo_url>/templates/<id>.yaml``). Publishing a repo is then just:
        host the ``templates/*.yaml`` files plus this ``index.json``. Lets
        Prompture Hub & friends ship template updates without a panel release.
        """
        templates = []
        for t in cls.list_local_templates():
            entry = {
                'id': t['id'],
                'name': t.get('name'),
                'version': t.get('version'),
                'description': t.get('description'),
                'icon': t.get('icon'),
                'categories': t.get('categories', []),
            }
            entry.update({k: t[k] for k in ('sha256', 'kind', 'revision')})
            if t.get('installable') is False:
                entry.update(installable=False, unavailable_reason=t['unavailable_reason'])
            if t.get('featured'):
                entry['featured'] = True
            # Carried in the index so a panel that syncs this repo can list the
            # engine catalog without fetching all 100+ template files first.
            if isinstance(t.get('engine'), dict):
                entry['engine'] = t['engine']
            templates.append(entry)
        return {
            'name': repo_name,
            'schema_version': cls.SCHEMA_VERSION,
            'updated': datetime.now().date().isoformat(),
            'count': len(templates),
            'templates': templates,
        }

    @classmethod
    def export_repo_index(cls, dest_path: str = None) -> Dict:
        """Write :meth:`build_repo_index` to ``dest_path`` (defaults to
        ``index.json`` alongside the bundled templates). Returns a status dict."""
        index = cls.build_repo_index()
        path = dest_path or os.path.join(cls.LOCAL_TEMPLATES_DIR, 'index.json')
        try:
            with open(path, 'w', encoding='utf-8', newline='\n') as f:
                json.dump(index, f, indent=2)
                f.write('\n')
            return {'success': True, 'path': path, 'count': index['count']}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    @classmethod
    def invalidate_remote_cache(cls, repo_url: str = None) -> None:
        """Drop cached remote indexes -- all of them, or just ``repo_url``.

        Called whenever the repo list changes so a freshly added repo appears
        immediately instead of after the TTL, and a removed one stops being
        served from cache."""
        with cls._remote_cache_lock:
            if repo_url is None:
                cls._remote_cache = {}
            else:
                cls._remote_cache.pop(repo_url, None)

    @classmethod
    def _cached_remote(cls, repo_url: str) -> Optional[List[Dict]]:
        """Unexpired cache entry for ``repo_url``, or None. Returns copies so a
        caller mutating an entry cannot corrupt the cache."""
        with cls._remote_cache_lock:
            entry = cls._remote_cache.get(repo_url)
            if entry and entry['expires'] > time.monotonic():
                return [dict(t) for t in entry['templates']]
        return None

    @classmethod
    def _last_good_remote(cls, repo_url: str) -> Optional[List[Dict]]:
        """Last payload this repo successfully served, regardless of expiry."""
        with cls._remote_cache_lock:
            entry = cls._remote_cache.get(repo_url) or {}
            last_good = entry.get('last_good')
            return [dict(t) for t in last_good] if last_good else None

    @classmethod
    def _store_remote(cls, repo_url: str, templates: List[Dict], ok: bool) -> None:
        """Cache ``templates`` for ``repo_url``. A successful payload also
        becomes the last-good; a failure carries the previous last-good
        forward, so repeated failures keep serving it instead of decaying to
        an empty catalog on the second one."""
        ttl = cls._REMOTE_TTL_SECONDS if ok else cls._REMOTE_ERROR_TTL_SECONDS
        with cls._remote_cache_lock:
            previous = cls._remote_cache.get(repo_url) or {}
            cls._remote_cache[repo_url] = {
                'templates': [dict(t) for t in templates],
                'expires': time.monotonic() + ttl,
                'ok': ok,
                'last_good': ([dict(t) for t in templates] if ok
                              else previous.get('last_good')),
            }

    @classmethod
    def fetch_remote_templates(cls, repo_url: str, force: bool = False) -> List[Dict]:
        """Fetch a repository's template index, memoized (see the cache block
        near the top of the class). ``force=True`` bypasses the cache, which is
        what an explicit sync wants."""
        if not force:
            cached = cls._cached_remote(repo_url)
            if cached is not None:
                return cached

        templates = []
        try:
            index_url = f"{repo_url}/index.json"
            response = requests.get(index_url, timeout=cls._REMOTE_TIMEOUT_SECONDS)
            response.raise_for_status()

            index = response.json()
            for template_info in index.get('templates', []):
                template_info['source'] = 'remote'
                template_info['repo_url'] = repo_url
                templates.append(template_info)

        except Exception as e:
            print(f"Failed to fetch templates from {repo_url}: {e}")
            # Keep serving the last good index rather than blanking a catalog
            # the operator has already seen, but still back off so a dead repo
            # is not retried on every single page load.
            last_good = cls._last_good_remote(repo_url)
            cls._store_remote(repo_url, last_good or [], ok=False)
            return last_good or []

        cls._store_remote(repo_url, templates, ok=True)
        return [dict(t) for t in templates]

    @classmethod
    def list_all_templates(cls, category: str = None, search: str = None) -> List[Dict]:
        """List all available templates from all sources, deduped by id.

        Bundled and registry templates deliberately overlap -- the bundle is the
        offline floor and the registry is the growth path (docs/REGISTRIES.md) --
        so the same id legitimately arrives from both. Concatenating them listed
        every bundled template twice. **Local wins**, matching
        :meth:`get_template`, which already resolves local directories before
        any repo; among repos, the first enabled one to claim an id keeps it.
        """
        by_id = {}

        def _claim(entry):
            """First source to claim an id keeps it."""
            template_id = entry.get('id')
            if template_id and template_id not in by_id:
                by_id[template_id] = entry

        # Local templates first -- they outrank every repo.
        for entry in cls.list_local_templates():
            _claim(entry)

        # Remote templates fill in ids the bundle does not carry.
        config = cls.get_config()
        for repo in config.get('repos', []):
            if repo.get('enabled', True):
                for entry in cls.fetch_remote_templates(repo['url']):
                    _claim(entry)

        templates = list(by_id.values())

        # Filter by category
        if category:
            templates = [t for t in templates if category in t.get('categories', [])]

        # Provider-owned templates from any source (incl. synced remote repos)
        # are hidden while their extension is absent.
        templates = [t for t in templates if cls.template_available(t.get('id'))]

        # Search filter
        if search:
            search_lower = search.lower()
            templates = [
                t for t in templates
                if search_lower in t.get('name', '').lower()
                or search_lower in t.get('description', '').lower()
            ]

        return templates

    @classmethod
    def get_template(cls, template_id: str) -> Dict:
        """Get full template details."""
        if not cls.template_available(template_id):
            owner = cls.PROVIDER_OWNED_TEMPLATES.get(template_id)
            return {
                'success': False,
                'error': f"Template '{template_id}' is provided by the "
                         f"'{owner}' extension, which is not installed or not active",
            }
        if not isinstance(template_id, str) or not cls._template_slug.fullmatch(template_id):
            return {'success': False, 'error': 'Invalid template ID'}
        local = cls.local_template(template_id)
        if local:
            return {'success': True, 'template': local}
        for repo in cls.get_config().get('repos', []):
            if repo.get('enabled', True):
                for entry in cls.fetch_remote_templates(repo['url']):
                    if entry.get('id') == template_id:
                        try:
                            template, _ = cls._download(repo['url'], entry)
                            return {'success': True, 'template': template}
                        except Exception as exc:
                            return {'success': False, 'error': str(exc)}
        return {'success': False, 'error': 'Template not found'}

    @classmethod
    def local_template(cls, template_id):
        """Same precedence as the catalog, with no network fallback."""
        if not isinstance(template_id, str) or not cls._template_slug.fullmatch(template_id):
            return None
        chosen = None
        for folder in (cls.LOCAL_TEMPLATES_DIR, cls.TEMPLATES_DIR):
            for ext in ('.yaml', '.yml'):
                path = os.path.join(folder, template_id + ext)
                if not os.path.isfile(path):
                    continue
                result = cls.parse_template(path)
                template = result.get('template')
                if not template or template.get('id', template_id) != template_id:
                    continue
                origin = 'bundle'
                if folder == cls.TEMPLATES_DIR:
                    managed = cls.get_config().get('synced', {}).get(template_id, {})
                    origin = (managed.get('source') if managed.get('sha256') == result['sha256']
                              else 'operator')
                    if _LEGACY_REGISTRY.get(template_id) == result['sha256'] and (
                            not managed or origin == 'bundle'):
                        if chosen and chosen.get('revision', 1) > template.get('revision', 1):
                            return chosen
                        origin = 'bundle'
                chosen = dict(template, id=template_id, filepath=path, source='local',
                              _origin=origin, _sha256=result['sha256'],
                              _definition_sha256=cls._definition_hash(template))
                if cls._reserved(chosen):
                    return chosen
                break
        return chosen

    @staticmethod
    def _definition_hash(template):
        # A second, semantic comparison avoids false changes when a published
        # copy has different comments or line endings. It NEVER verifies bytes.
        return hashlib.sha256(yaml.safe_dump(template, sort_keys=True).encode()).hexdigest()

    @classmethod
    def _origin(cls, url):
        # Bundled and official synced releases belong to the same publisher.
        # Do not copy repository credentials into the install marker.
        if url.rstrip('/') == cls.DEFAULT_REPOS[0]['url']:
            return 'bundle'
        return 'registry:' + hashlib.sha256(url.rstrip('/').encode()).hexdigest()

    @classmethod
    def _download(cls, url, entry):
        template_id = entry['id']
        if not cls._template_slug.fullmatch(template_id):
            raise ValueError('Invalid template ID')
        response = requests.get(f"{url}/templates/{template_id}.yaml", timeout=30)
        response.raise_for_status()
        raw = response.content
        actual = hashlib.sha256(raw).hexdigest()
        expected = (entry.get('sha256') or '').strip().lower()
        if expected and expected != actual:
            raise ValueError(f"Checksum mismatch for {template_id}")
        if not expected and cls._origin(url) == 'bundle':
            raise ValueError('Missing official template checksum')
        template = yaml.safe_load(raw)
        validation = cls.validate_template(template)
        if not validation['valid']:
            raise ValueError(', '.join(validation['errors']))
        if 'compose' in template and not template['compose']['services']:
            raise ValueError('Remote Compose templates must declare at least one service')
        if template.get('id') != template_id:
            raise ValueError('Template ID does not match index')
        for field, default in (('version', None), ('revision', 1), ('kind', 'compose'),
                               ('installable', True)):
            if field in entry and str(entry[field]) != str(template.get(field, default)):
                raise ValueError(f'Template {field} does not match index')
        template.update(source='remote', repo_url=url, _sha256=actual,
                        _origin=cls._origin(url), _verified=bool(expected),
                        _definition_sha256=cls._definition_hash(template))
        return template, raw

    @classmethod
    def add_repository(cls, name: str, url: str) -> Dict:
        """Add a template repository."""
        with cls._config_lock:
            config = cls.get_config()

            # Check if already exists
            for repo in config.get('repos', []):
                if repo['url'] == url:
                    return {'success': False, 'error': 'Repository already exists'}

            config.setdefault('repos', []).append({
                'name': name,
                'url': url.rstrip('/'),
                'enabled': True,
                'added_at': datetime.now().isoformat()
            })

            return cls.save_config(config)

    @classmethod
    def remove_repository(cls, url: str) -> Dict:
        """Remove a template repository."""
        with cls._config_lock:
            config = cls.get_config()
            config['repos'] = [r for r in config.get('repos', []) if r['url'] != url]
            return cls.save_config(config)

    @classmethod
    def list_repositories(cls) -> List[Dict]:
        """List configured template repositories."""
        config = cls.get_config()
        return config.get('repos', cls.DEFAULT_REPOS)

    @classmethod
    def sync_templates(cls) -> Dict:
        """Refresh changed definitions, keeping local edits and last-good bytes."""
        with cls._sync_lock:
            return cls._sync_catalog()

    @classmethod
    def _sync_catalog(cls):
        folder = Path(cls.TEMPLATES_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        config = cls.get_config()
        owned = dict(config.get('synced', {}))
        claimed = {}
        errors, conflicts = [], []
        counts = dict(synced=0, unchanged=0, unverified=0)
        for repo in config.get('repos', []):
            if not repo.get('enabled', True):
                continue
            try:
                response = requests.get(f"{repo['url']}/index.json", timeout=30)
                response.raise_for_status()
                index = response.json()
                if not isinstance(index.get('templates'), list):
                    raise ValueError('Invalid template index')
                for entry in index['templates']:
                    tid = entry.get('id') if isinstance(entry, dict) else None
                    if not isinstance(tid, str) or not cls._template_slug.fullmatch(tid):
                        errors.append('Invalid template ID in index')
                    else:
                        claimed.setdefault(tid, (repo['url'], entry))
            except Exception as exc:
                errors.append(f"Failed to sync from {repo.get('name', 'repository')}: {exc}")

        def refresh(item):
            tid, (url, entry) = item
            try:
                path = folder / (tid + '.yaml')
                expected = (entry.get('sha256') or '').strip().lower()
                origin = cls._origin(url)
                for ext in ('.yaml', '.yml'):
                    bundled = Path(cls.LOCAL_TEMPLATES_DIR) / (tid + ext)
                    if bundled.is_file():
                        result = cls.parse_template(str(bundled))
                        if cls._reserved(result.get('template')):
                            if expected == result.get('sha256'):
                                return 'unchanged', None
                            return 'conflict', 'Bundled definition is reserved'
                if path.is_symlink() or path.with_suffix('.yml').exists():
                    return 'conflict', 'Local override'
                before = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
                legacy = (origin == 'bundle' and tid not in owned
                          and before and _LEGACY_REGISTRY.get(tid) == before)
                if before and not legacy and owned.get(tid) != {'sha256': before, 'source': origin}:
                    if before != expected:
                        return 'conflict', 'Local edits or different publisher'
                    # Files of unknown origin stay operator-owned.
                    return 'unchanged', None
                if expected and expected == before:
                    return 'unchanged', {'sha256': before, 'source': origin}
                template, raw = cls._download(url, entry)
                if before != (hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None):
                    return 'conflict', 'File changed during refresh'
                cls._atomic_write(str(path), raw)
                return 'synced', {'sha256': template['_sha256'], 'source': origin}
            except Exception as exc:
                return 'error', str(exc)

        with ThreadPoolExecutor(max_workers=4) as pool:
            for tid, (status, detail) in zip(claimed, pool.map(refresh, claimed.items())):
                if status == 'error':
                    errors.append(f'{tid}: {detail}')
                elif status == 'conflict':
                    conflicts.append(f'{tid}: {detail}')
                else:
                    counts[status] += 1
                    if detail:
                        owned[tid] = detail
                        if not (claimed[tid][1].get('sha256') or '').strip():
                            counts['unverified'] += 1
        with cls._config_lock:
            config = cls.get_config()
            config.update(last_sync=datetime.now().isoformat(), synced=owned)
            saved = cls.save_config(config)
        if not saved.get('success'):
            errors.append(saved.get('error') or 'Unable to save sync state')
        return dict(counts, success=not errors and not conflicts, partial=bool(errors or conflicts),
                    failed=len(errors), conflicted=len(conflicts), conflicts=conflicts, errors=errors)

    @classmethod
    def get_categories(cls) -> List[str]:
        """Get all available template categories."""
        templates = cls.list_all_templates()
        categories = set()
        for template in templates:
            categories.update(template.get('categories', []))
        return sorted(categories)

    @classmethod
    def create_local_template(cls, template_data: Dict) -> Dict:
        """Create a local template."""
        validation = cls.validate_template(template_data)
        if not validation['valid']:
            return {'success': False, 'errors': validation['errors']}

        os.makedirs(cls.TEMPLATES_DIR, exist_ok=True)

        template_id = template_data['name'].lower().replace(' ', '-')
        filepath = os.path.join(cls.TEMPLATES_DIR, f"{template_id}.yaml")

        if os.path.exists(filepath):
            return {'success': False, 'error': 'Template with this name already exists'}

        try:
            with open(filepath, 'w') as f:
                yaml.dump(template_data, f, default_flow_style=False, sort_keys=False)

            return {'success': True, 'template_id': template_id, 'filepath': filepath}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    @classmethod
    def delete_local_template(cls, template_id: str) -> Dict:
        """Delete a local template."""
        for ext in ['.yaml', '.yml']:
            filepath = os.path.join(cls.TEMPLATES_DIR, f"{template_id}{ext}")
            if os.path.exists(filepath):
                os.remove(filepath)
                return {'success': True}

        return {'success': False, 'error': 'Template not found'}
