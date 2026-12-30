"""What a compose project asks for on the server, and whether an admin allowed it.

A compose file is a request for the whole host: it can mount ``/`` or the Docker
socket, run privileged, or join another tenant's network. The people who can
change one (through the repository, or an image and its settings) are not all
panel admins. So before anything creates containers or builds images:

* When only admins can change the app, everything it asks for counts as allowed
  and is remembered.
* Otherwise the project as Compose itself resolves it is compared with what was
  allowed. Anything new is refused and stored, for an admin to allow on the
  service page. What passed is then run from the resolved copy that was checked,
  so a file edited in between changes nothing.

An allowed item is tied to the service's image, build, command and user. Allowing
the Docker socket for one image does not allow it for the next one.

Leaving a service attribute out of ``_PLAIN_KEYS`` means it needs an admin, so an
attribute Compose adds later is refused, not missed.
"""
import hashlib
import json
import logging
import os
import tempfile

import yaml

logger = logging.getLogger(__name__)

# Service attributes that stay inside the container's own limits.
_PLAIN_KEYS = frozenset({
    'attach', 'blkio_config', 'cap_drop', 'command', 'container_name', 'cpu_count',
    'cpu_percent', 'cpu_period', 'cpu_quota', 'cpu_shares', 'cpus', 'cpuset', 'depends_on',
    'deploy', 'develop', 'dns', 'dns_opt', 'dns_search', 'domainname', 'entrypoint', 'environment',
    'expose', 'extra_hosts', 'group_add', 'healthcheck', 'hostname', 'image', 'init', 'labels', 'links',
    'mac_address', 'mem_limit', 'mem_reservation', 'mem_swappiness', 'memswap_limit', 'networks',
    'pids_limit', 'platform', 'ports', 'profiles', 'pull_policy', 'read_only', 'restart', 'scale',
    'shm_size', 'stdin_open', 'stop_grace_period', 'stop_signal', 'sysctls', 'tmpfs', 'tty',
    'ulimits', 'user', 'working_dir',
})
_PLAIN_BUILD_KEYS = frozenset({
    'args', 'cache_from', 'dockerfile_inline', 'labels', 'no_cache', 'platforms', 'provenance',
    'pull', 'sbom', 'secrets', 'shm_size', 'tags', 'target', 'ulimits',
})
_NAMESPACES = ('network_mode', 'pid', 'ipc', 'uts', 'userns_mode', 'cgroup')
_READABLE = ('/etc/localtime', '/etc/timezone')
_LOGGING = (None, 'json-file', 'local', 'none')
# Read next to the base file when no file is named.
_OVERRIDES = ('compose.override.yml', 'compose.override.yaml',
              'docker-compose.override.yml', 'docker-compose.override.yaml')
# Folders of a project the panel itself trusts.
PANEL_FOLDERS = ('.git', '.serverkit-slots')


class ComposeAccessError(ValueError):
    """The project asks for something no admin has allowed."""


class _Loader(yaml.SafeLoader):
    """Reads Compose's own tags (``!reset``, ``!override``) as plain values."""


def _plain(loader, _suffix, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)


_Loader.add_multi_constructor('!', _plain)


def _inside(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _real(path, root):
    return os.path.realpath(os.path.join(root, str(path)))


def _is_remote(source):
    """Whether a build source is fetched by the builder rather than read here."""
    return str(source).startswith(('http://', 'https://', 'git://', 'git@', 'ssh://',
                                   'docker-image://', 'service:'))


def is_compose_file(path):
    """Whether *path* names a file Compose or the panel would run."""
    name = os.path.basename(str(path)).lower()
    return name.endswith(('.yml', '.yaml')) and name.startswith(('docker-compose', 'compose'))


def _binds(service, root):
    for mount in service.get('volumes') or []:
        if isinstance(mount, dict) and mount.get('type') == 'bind':
            yield mount, _real(mount.get('source') or '', root)


def _mount_findings(mount, real, root, writable):
    source = str(mount.get('source') or '')
    read_only = bool(mount.get('read_only'))
    propagation = (mount.get('bind') or {}).get('propagation')
    if propagation not in (None, '', 'private', 'rprivate'):
        yield f'mount propagation {propagation} on {source}'
    if read_only and (source in _READABLE or source.startswith('/usr/share/zoneinfo')):
        return
    if not _inside(real, root):
        yield f'the server path {real}' if real == os.path.normpath(source) else (
            f'the server path {real} (through {source})')
        return
    if any(real != other and _inside(real, other) for other in writable):
        yield f'the folder {real}, which another mount can replace'
    if read_only:
        return
    inner = os.path.relpath(real, root).split(os.sep)[0]
    if real == root:
        yield 'write access to its whole project folder'
    elif inner in PANEL_FOLDERS or is_compose_file(real):
        yield f'write access to {real}, which the panel runs'


def _service_findings(name, service, root, writable, volumes, networks):
    """What one service asks for, in words an admin can judge."""
    for key, value in service.items():
        if value in (None, False, '', [], {}):
            continue
        if key in _PLAIN_KEYS:
            continue
        if key == 'privileged':
            yield 'privileged mode'
        elif key == 'cap_add':
            for capability in value:
                yield f'the capability {capability}'
        elif key == 'devices':
            for device in value:
                yield 'the device %s' % (device.get('source') if isinstance(device, dict) else device)
        elif key == 'security_opt':
            for option in value:
                if str(option).replace('=', ':') not in ('no-new-privileges', 'no-new-privileges:true'):
                    yield f'the security option {option}'
        elif key in _NAMESPACES:
            value = str(value)
            if value == 'host' or value.startswith(('container:', 'ns:')):
                yield f'{key} {value}'
        elif key == 'logging':
            if value.get('driver') not in _LOGGING:
                yield f"the log driver {value.get('driver')}"
        elif key in ('secrets', 'configs'):
            continue  # Their files are checked where the project declares them.
        elif key == 'env_file':
            for entry in value if isinstance(value, list) else [value]:
                path = entry.get('path') if isinstance(entry, dict) else entry
                if not _inside(_real(path, root), root):
                    yield f'the server file {_real(path, root)}'
        elif key == 'build':
            yield from _build_findings(value, root)
        elif key == 'volumes':
            for mount in value:
                kind = mount.get('type') if isinstance(mount, dict) else None
                if kind == 'bind':
                    yield from _mount_findings(mount, _real(mount.get('source') or '', root),
                                               root, writable)
                elif kind == 'volume':
                    if mount.get('source') in volumes:
                        yield volumes[mount['source']]
                elif kind != 'tmpfs':
                    yield f'the mount {mount}'
        else:
            yield f'the setting {key}'
    for network in service.get('networks') or {}:
        if network in networks:
            yield networks[network]


def _build_findings(build, root):
    if not isinstance(build, dict):
        build = {'context': build}
    context = build.get('context') or '.'
    if not _is_remote(context):
        folder = _real(context, root)
        if not _inside(folder, root):
            yield f'a build from the server path {folder}'
        dockerfile = build.get('dockerfile')
        if dockerfile and not _inside(_real(dockerfile, folder), root):
            yield f'a Dockerfile at the server path {_real(dockerfile, folder)}'
    contexts = build.get('additional_contexts') or {}
    if isinstance(contexts, list):
        contexts = dict(str(item).partition('=')[::2] for item in contexts)
    for source in contexts.values():
        if not _is_remote(source) and not _inside(_real(source, root), root):
            yield f'a build from the server path {_real(source, root)}'
    for key, value in build.items():
        if value in (None, False, '', [], {}) or key in _PLAIN_BUILD_KEYS or key in (
                'context', 'dockerfile', 'additional_contexts'):
            continue
        if key == 'network' and value in ('default', 'none'):
            continue
        if key == 'cache_to' and not any('type=local' in str(item) for item in value):
            continue
        yield f'the build setting {key}'


def _file_findings(kind, entries, root):
    for name, entry in (entries or {}).items():
        path = (entry or {}).get('file')
        if path and not _inside(_real(path, root), root):
            yield f'{kind} {name}: the server file {_real(path, root)}'


def _include_findings(files, root):
    """``include`` and ``extends`` pull in files the resolved project no longer
    names. They are read before they can be checked, so each needs an admin."""
    for path in files:
        try:
            with open(path, encoding='utf-8') as handle:
                data = yaml.load(handle, _Loader) or {}  # noqa: S506 - a SafeLoader
        except (OSError, yaml.YAMLError) as exc:
            raise ComposeAccessError(f'Could not read {os.path.basename(path)}: {exc}') from exc
        if not isinstance(data, dict):
            continue
        if data.get('include'):
            yield 'the project', f"the included files {data['include']}"
        services = data.get('services')
        for name, service in (services if isinstance(services, dict) else {}).items():
            extends = service.get('extends') if isinstance(service, dict) else None
            if isinstance(extends, dict) and extends.get('file'):
                yield name, f"settings from the file {extends['file']}"
            env_files = service.get('env_file') if isinstance(service, dict) else None
            for entry in env_files if isinstance(env_files, list) else [env_files]:
                source = entry.get('path') if isinstance(entry, dict) else entry
                if source and ('$' in str(source)
                               or not _inside(_real(source, os.path.dirname(path)), root)):
                    yield name, f'the env file {source}'


def _digest(service):
    """What an allowed item is tied to: the code that will hold the access."""
    held = {key: service.get(key) for key in ('image', 'build', 'command', 'entrypoint', 'user')}
    return hashlib.sha256(json.dumps(held, sort_keys=True, default=str).encode()).hexdigest()[:16]


def findings(config, root, *, files=(), foreign=None):
    """``{item: digest}`` for everything *config* asks for beyond itself.

    *foreign* maps ``('project'|'volume'|'network', name)`` to a reason, for
    names that already belong to something else.
    """
    root = os.path.realpath(root)
    foreign = foreign or {}
    services = {name: service or {} for name, service in (config.get('services') or {}).items()}
    writable = {real for service in services.values() for mount, real in _binds(service, root)
                if not mount.get('read_only')}
    volumes, networks = {}, {}
    for key, entry in (config.get('volumes') or {}).items():
        entry = entry or {}
        reason = foreign.get(('volume', entry.get('name') or key))
        if reason:
            volumes[key] = reason
        elif entry.get('driver_opts') or entry.get('driver') not in (None, '', 'local'):
            volumes[key] = f'the volume {key} with its own driver settings'
    for key, entry in (config.get('networks') or {}).items():
        entry = entry or {}
        reason = foreign.get(('network', entry.get('name') or key))
        if reason:
            networks[key] = reason
        elif entry.get('driver') not in (None, '', 'bridge'):
            networks[key] = f"the network driver {entry['driver']}"

    found = {}
    if ('project', config.get('name')) in foreign:
        found[foreign[('project', config['name'])]] = ''
    for name, service in services.items():
        label = f"{name} ({service.get('image') or 'built here'})"
        for item in _service_findings(name, service, root, writable, volumes, networks):
            found[f'{label}: {item}'] = _digest(service)
    for kind in ('secrets', 'configs'):
        for item in _file_findings(kind[:-1], config.get(kind), root):
            found[item] = ''
    for name, item in _include_findings(files, root):
        found[f'{name}: {item}'] = _digest(services.get(name, {}))
    return found


class ComposeAccessService:
    """Decides whether a project may start, and keeps what was allowed."""

    # The checked copy, out of reach of the project's own containers.
    COPY_DIR = 'compose-checked'

    @staticmethod
    def others_can_change(app):
        """Whether somebody who is not a panel admin can change what *app* runs."""
        from app.models.user import User
        from app.models.workspace import ResourceGrant, WorkspaceMember
        owner = User.query.get(app.user_id) if app.user_id else None
        if owner is not None and not owner.is_admin:
            return True
        editors = {row.user_id for row in ResourceGrant.query.filter_by(
            resource_type='application', resource_id=app.id, role='editor')}
        if app.workspace_id:
            editors.update(row.user_id for row in WorkspaceMember.query.filter(
                WorkspaceMember.workspace_id == app.workspace_id, WorkspaceMember.role != 'viewer'))
        editors.discard(app.user_id)
        return any(not user.is_admin for user in User.query.filter(User.id.in_(editors))) \
            if editors else False

    @staticmethod
    def _app_for(project_path):
        from app.models.application import Application
        root = os.path.realpath(project_path)
        found = [app for app in Application.query_active().filter(
            Application.root_path.isnot(None), Application.server_id.is_(None))
            if os.path.realpath(app.root_path) == root]
        # Two services can share a folder. The one others can change decides.
        return next((app for app in found if ComposeAccessService.others_can_change(app)),
                    found[0] if found else None)

    @staticmethod
    def _resolve(cmd, project_path):
        """The project as Compose resolves it, as text and parsed."""
        from app.services.docker_service import DockerService
        # Env files stay paths, so they can be checked, and the copy keeps the
        # config hash: containers are not recreated. Older versions inline them.
        result = DockerService.run_compose(cmd + ['config', '--no-env-resolution'],
                                           cwd=project_path, timeout=120)
        if not result.get('success'):
            result = DockerService.run_compose(cmd + ['config'], cwd=project_path, timeout=120)
        if not result.get('success'):
            raise ComposeAccessError(result.get('error') or 'docker compose config failed')
        try:
            config = yaml.safe_load(result.get('output') or '')
        except yaml.YAMLError as exc:
            raise ComposeAccessError(f'Could not read the compose config: {exc}') from exc
        if not isinstance(config, dict) or not isinstance(config.get('services'), dict):
            raise ComposeAccessError('The compose config has no services')
        return result['output'], config

    @staticmethod
    def _named(cmd, project_path):
        """*cmd* with its files spelled out, and those files. Without ``-f``
        Compose also looks at ``COMPOSE_FILE`` in the project's ``.env``."""
        from app.services.compose_env_service import ComposeEnvService
        files = [cmd[i + 1] for i, word in enumerate(cmd[:-1]) if word == '-f']
        if not files:
            base = ComposeEnvService.find_base_compose(project_path)
            if not base:
                raise ComposeAccessError('No compose file found in the project folder')
            files = [base] + [name for name in _OVERRIDES
                              if os.path.exists(os.path.join(project_path, name))]
            cmd = cmd + [word for name in files for word in ('-f', name)]
        # The overlay the panel adds after them is its own and is in the result.
        return cmd, [os.path.join(project_path, name) for index, name in enumerate(files)
                     if not index or os.path.basename(name) != ComposeEnvService.OVERRIDE_NAME]

    @staticmethod
    def _foreign(app, config, project_path):
        """The project name, volumes and networks it uses that belong to
        something else."""
        from app.models.app_volume import AppVolume
        from app.models.application import Application
        from app.services.docker_service import DockerService
        from app.services.service_connection_service import SHARED_NETWORK
        from app.services.slot_compose_service import original_project
        own = {row.docker_volume_name for row in AppVolume.query.filter_by(application_id=app.id)}
        own.add(SHARED_NETWORK)
        foreign = {}
        root, project = os.path.realpath(project_path), config.get('name')
        others = [row for row in Application.query_active().filter(
            Application.id != app.id, Application.root_path.isnot(None),
            Application.server_id.is_(None)) if os.path.realpath(row.root_path) != root]
        running = DockerService.run(
            ['ps', '-a', '--filter', f'label=com.docker.compose.project={project}', '--format',
             '{{.Label "com.docker.compose.project.working_dir"}}'], timeout=30)
        lines = (running.get('output') or '').splitlines() if running.get('success') else []
        # A folder that is gone was this service's own, from before it moved.
        folders = [folder for folder in map(str.strip, lines) if os.path.isdir(folder)]
        # Starting a project replaces the containers of any other with its name.
        if any(original_project(row) == project for row in others) or any(
                not _inside(os.path.realpath(folder), root) for folder in folders):
            foreign[('project', project)] = (
                f'the project name {project}, which another service uses')
        for kind in ('volume', 'network'):
            for key, entry in (config.get(f'{kind}s') or {}).items():
                name = (entry or {}).get('name') or key
                if name in own:
                    continue
                result = DockerService.run(
                    [kind, 'inspect', '--format',
                     '{{index .Labels "com.docker.compose.project"}}', name], timeout=30)
                if result.get('success'):
                    if (result.get('output') or '').strip() != project:
                        foreign[(kind, name)] = f'the {kind} {name}, which is not its own'
                elif (entry or {}).get('external'):
                    foreign[(kind, name)] = f'the {kind} {name} from outside the project'
        return foreign

    @classmethod
    def _inspect(cls, app, cmd, project_path):
        cmd, files = cls._named(cmd, project_path)
        text, config = cls._resolve(cmd, project_path)
        found = findings(config, project_path, files=files,
                         foreign=cls._foreign(app, config, project_path))
        return text, config, found

    @classmethod
    def checked(cls, cmd, project_path):
        """*cmd* (a compose command without its verb) if the project may start.

        Returns the command to run, which reads the checked copy when others can
        change the app. Raises :class:`ComposeAccessError` when it may not.
        """
        from app.services.slot_compose_service import original_project
        app = cls._app_for(project_path)
        if app is None:
            return cmd
        if not cls.others_can_change(app):
            cls._remember(app, cmd, project_path)
            return cmd
        text, config = cls.check(app, cmd, project_path)
        program = cmd[:cmd.index('-f')] if '-f' in cmd else cmd
        # The name is given too: the project's .env could set another one.
        return program + ['-p', config.get('name') or original_project(app),
                          '-f', cls._write_copy(app, text),
                          '--project-directory', os.path.realpath(project_path)]

    @classmethod
    def check(cls, app, cmd, project_path):
        """The resolved project, as ``(text, config)``. Raises when it asks for
        something new, and stores that for an admin."""
        if app.host_access is None:
            # From before the check, and the first run has not reached it yet.
            cls._remember(app, cmd, project_path)
        text, config, found = cls._inspect(app, cmd, project_path)
        state = app.host_access_state()
        new = {item: digest for item, digest in found.items()
               if state['allowed'].get(item) != digest}
        cls._store(app, {**state, 'requested': new})
        if new:
            raise ComposeAccessError(
                'This service asks for access to the server itself: ' + '; '.join(new)
                + '. An admin can allow it on the service page.')
        return text, config

    @classmethod
    def _remember(cls, app, cmd, project_path):
        """Best effort: a project that cannot be read is not held up by this."""
        try:
            found = cls._inspect(app, cmd, project_path)[2]
        except Exception as exc:  # noqa: BLE001
            logger.debug('could not read what app %s asks for: %s', app.id, exc)
            return False
        cls._store(app, {'allowed': found, 'requested': {}})
        return True

    @staticmethod
    def _store(app, state):
        from app import db
        if app.host_access is None or app.host_access_state() != state:
            app.host_access = json.dumps(state)
            db.session.commit()

    @classmethod
    def allow(cls, app, items):
        """Allow exactly *items*, the ones the admin was shown."""
        state = app.host_access_state()
        if not items or set(items) != set(state['requested']):
            return False
        cls._store(app, {'allowed': {**state['allowed'], **state['requested']}, 'requested': {}})
        return True

    @classmethod
    def remember_install(cls, app, user_id):
        """An admin who installs a template allows what that template asks for."""
        from app.models.user import User
        from app.services.docker_service import DockerService
        user = User.query.get(user_id) if user_id else None
        if user is not None and user.is_admin and app.root_path and not app.server_id:
            cls._remember(app, DockerService._compose_cmd_with_overlay(
                app.root_path, app.compose_file), app.root_path)

    @classmethod
    def _write_copy(cls, app, text):
        from app import paths
        folder = os.path.join(paths.SERVERKIT_CONFIG_DIR, cls.COPY_DIR)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        path = os.path.join(folder, f'app-{app.id}.yml')
        # It holds the app's variables; mkstemp creates it 0600.
        handle, temporary = tempfile.mkstemp(dir=folder, suffix='.tmp')
        with os.fdopen(handle, 'w', encoding='utf-8') as copy:
            copy.write(text)
        os.replace(temporary, path)
        return path

    @classmethod
    def allow_what_is_installed(cls):
        """Run once after the update that added this check: whatever a service
        already asks for counts as allowed, so nothing installed stops working.

        Returns how many services are left because Docker does not answer."""
        from app.models.application import Application
        from app.services.docker_service import DockerService
        # Deleted services too: they can be restored with their files.
        rows = Application.query.filter(Application.host_access.is_(None)).all()
        if rows and not DockerService.run(['version'], timeout=30).get('success'):
            return len(rows)
        for app in rows:
            read = False
            if app.root_path and not app.server_id and os.path.isdir(app.root_path):
                read = cls._remember(app, DockerService._compose_cmd_with_overlay(
                    app.root_path, app.compose_file), app.root_path)
            if not read:
                cls._store(app, {'allowed': {}, 'requested': {}})
        return 0


def start_first_run(app):
    """:meth:`ComposeAccessService.allow_what_is_installed` off the boot path:
    it asks Docker about every service."""
    import threading
    import time

    def _run():
        # Docker can come up after the panel does.
        for _attempt in range(30):
            with app.app_context():
                try:
                    if not ComposeAccessService.allow_what_is_installed():
                        return
                except Exception:  # noqa: BLE001
                    logger.exception('Could not record what installed services ask for')
                    return
            time.sleep(60)

    threading.Thread(target=_run, name='compose-access-first-run', daemon=True).start()
