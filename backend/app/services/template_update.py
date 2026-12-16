"""A template release owns its rendered files, never the app's data volumes."""
import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
from uuid import uuid4

import yaml
from dotenv import dotenv_values

from app.services import deploy_settings, health_gate
from app.services.compose_env_service import ComposeEnvService
from app.services.docker_service import DockerService
from app.services.template_readiness import readiness_spec, wait_for_readiness

logger = logging.getLogger(__name__)

COMPOSE = 'docker-compose.yml'
MARKER = '.serverkit-template.json'
ENV = '.env'
OVERLAY = ComposeEnvService.OVERRIDE_NAME


def _check(result, action):
    if not result.get('success'):
        raise RuntimeError(result.get('error') or f'{action} failed')


def _signature(path):
    if path.is_symlink():
        raise ValueError(f'Cannot update a symlink: {path.name}')
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f'Expected a regular file: {path.name}')
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_mode


def _companions(template):
    # The existing renderer flattens absolute container paths to basenames.
    # A collision must fail before it can overwrite another release input.
    reserved = {name.casefold() for name in (*ComposeEnvService.BASE_CANDIDATES,
                                            MARKER, ENV, OVERLAY)}
    for item in template.get('files') or []:
        name = os.path.basename(item['path'])
        if (name in ('', '.', '..') or name.casefold() in reserved
                or ':' in name or '\\' in name or name != name.rstrip(' .')):
            raise ValueError(f'Invalid or duplicate template file name: {name}')
        reserved.add(name.casefold())
        yield name


def _check_storage(old, candidate, engine):
    """File rollback cannot undo a database upgrade or a volume remap."""
    for name, service in old.get('services', {}).items():
        image = service.get('image', '').split('/')[-1].split(':')[0]
        if not engine and image not in (
                'postgres', 'mysql', 'mariadb', 'mongo', 'redis', 'valkey',
                'influxdb', 'meilisearch', 'clickhouse-server', 'cockroach',
                'couchdb', 'neo4j', 'pgvector'):
            continue
        updated = candidate.get('services', {}).get(name, {})
        if (any(service.get(k) != updated.get(k) for k in ('image', 'volumes'))
                or old.get('volumes') != candidate.get('volumes')):
            raise ValueError(f'{name} requires a tested data migration and restore plan '
                             'before changing its image or volumes')


class TemplateRelease:
    """Keep the old files and images until the candidate passes readiness."""

    def __init__(self, app, template):
        self.app = app
        self.live_slot = app.active_slot
        self.root = Path(app.root_path)
        self.names = [COMPOSE, *_companions(template), ENV, MARKER]
        self.before = {name: _signature(self.root / name) for name in [*self.names, OVERLAY]}
        if not self.before[COMPOSE]:
            raise ValueError('The installed Compose file is missing')
        self.images = {}
        self.tags = {}
        self.promoted = []
        self.keep = False
        # Same filesystem for atomic file replacement. Keep the original leaf
        # name so Compose derives the same project, build tags and owned ports.
        self.work = Path(tempfile.mkdtemp(prefix='.serverkit-update-', dir=self.root.parent))
        self.stage = self.work / 'candidate' / self.root.name
        self.previous = self.work / 'previous'

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if not self.keep:
            for tag in self.tags.values():
                try:
                    DockerService.remove_image(tag)
                except Exception:
                    logger.warning('Could not remove temporary image tag %s', tag, exc_info=True)
            shutil.rmtree(self.work, ignore_errors=True)

    def snapshot(self):
        self.stage.mkdir(parents=True)
        self.previous.mkdir()
        for name, signature in self.before.items():
            if signature:
                shutil.copy2(self.root / name, self.previous / name)
        info = {}
        if self.before[MARKER]:
            info = json.loads((self.previous / MARKER).read_text(encoding='utf-8'))
        self.old_readiness = info.get('readiness')
        self.old_version = info.get('template_version')
        return info

    def _advance_wordpress_default(self, template, info, env, existing):
        # Older markers only recorded the resolved VERSION. Change exactly
        # the default emitted by the previous WordPress recipe, never a pin.
        if info['template_id'] not in ('wordpress', 'wordpress-external-db') or not self.old_version:
            return
        old = f'{self.old_version}-php8.3-apache'
        declarations = template.get('variables') or []
        if isinstance(declarations, list):
            declarations = {item['name']: item for item in declarations}
        new = declarations.get('VERSION', {}).get('default')
        if (not isinstance(new, str) or not re.fullmatch(r'\d+(?:\.\d+)+-php8\.3-apache', new)
                or new == old or info['variables'].get('VERSION') != old
                or existing.get('VERSION', old) != old):
            return
        if 'VERSION' in existing:
            data = env.read_bytes()
            updated, count = re.subn(rb'(?m)^VERSION=' + re.escape(old.encode()) + rb'(?=\r?$)',
                                     lambda _: f'VERSION={new}'.encode(), data)
            if count != 1:
                return
            env.write_bytes(updated)
        info['variables']['VERSION'] = new

    def render(self, service, template, info):
        variables = info['variables']
        env = self.stage / ENV
        if self.before[ENV]:
            shutil.copy2(self.previous / ENV, env)
        existing = dotenv_values(env, interpolate=False) if env.exists() else {}
        self._advance_wordpress_default(template, info, env, existing)
        # Keep comments, extra keys and operator overrides byte-for-byte.
        additions = []
        for key, value in variables.items():
            if key not in existing:
                if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key) or re.search(r'[\r\n]', str(value)):
                    raise ValueError(f'Invalid environment entry: {key}')
                additions.append(f'{key}={value}\n')
        with env.open('ab') as handle:
            if additions and handle.tell() and not env.read_bytes().endswith(b'\n'):
                handle.write(b'\n')
            handle.write(''.join(additions).encode())
        compose = self.stage / COMPOSE
        compose.write_text(service.generate_compose(template, variables), encoding='utf-8')
        if template.get('files'):
            _check(service._process_template_files(
                template['files'], str(self.stage), str(compose), variables), 'Rendering files')
        script = (template.get('scripts') or {}).get('pre_update')
        if script:
            _check(service._run_script(script, str(self.stage), variables), 'Pre-update script')
        self.old = yaml.safe_load((self.previous / COMPOSE).read_text(encoding='utf-8'))
        candidate = yaml.safe_load(compose.read_text(encoding='utf-8'))
        _check_storage(self.old, candidate, template.get('engine'))
        self.readiness = readiness_spec(
            {**template, 'compose': template.get('compose') or candidate}, variables)
        if self.app.port and not self.readiness['port']:
            self.readiness.update(port=self.app.port, protocol='tcp')
        if self.app.port and self.readiness['port'] != self.app.port:
            raise ValueError('The primary port changed. Review the service mapping before updating.')
        info['readiness'] = self.readiness
        (self.stage / MARKER).write_text(json.dumps(info, indent=2), encoding='utf-8')
        for name in self.names:
            path = self.stage / name
            if not _signature(path):
                raise ValueError(f'Missing staged file: {name}')
            if os.name != 'nt':
                if name in (ENV, MARKER):
                    path.chmod(0o600)
                elif self.before[name]:
                    shutil.copymode(self.previous / name, path)

    def pin_images(self):
        """Tag the actual image IDs before a build or pull can move a tag."""
        rows = DockerService.compose_ps(self.app.root_path, strict=True)
        if rows is None or (not rows and self.app.status == 'running'):
            raise RuntimeError('Cannot identify the running release for recovery')
        prefix = f'serverkit-rollback-{uuid4().hex}'
        for row in rows:
            name = row['Service']
            image = (DockerService.get_container(row['ID']) or {}).get('Image')
            if not image or self.images.get(name, image) != image:
                raise RuntimeError(f'Cannot pin a single running image for {name}')
            if name not in self.images:
                tag = f'{prefix}:{len(self.images)}'
                _check(DockerService.tag_image(image, tag), f'Pinning {name}')
                self.images[name] = image
                self.tags[name] = tag
        # Resolve mutable tags locally during recovery, even for built images.
        for name, service in self.old['services'].items():
            if name in self.tags:
                service.pop('build', None)
                service.update(image=self.tags[name], pull_policy='never')
        (self.work / 'recovery.yml').write_text(yaml.safe_dump(self.old), encoding='utf-8')

    def check_unchanged(self):
        for name, signature in self.before.items():
            if signature != _signature(self.root / name):
                raise RuntimeError(f'{name} changed during preflight. Retry the update.')

    def promote(self):
        # Replacing files leaves running containers' file bind mounts on
        # their original inodes while the new slot starts.
        for name in self.names:
            os.replace(self.stage / name, self.root / name)
            self.promoted.append(name)
        # compose up can regenerate or remove this ServerKit-owned overlay.
        self.promoted.append(OVERLAY)

    def ready(self, *, restoring=False):
        """Require serving containers, passing health checks and a listening port."""
        app = self.app
        spec = self.readiness
        if restoring:
            spec = self.old_readiness or {
                'services': list(self.images) or list(self.old['services']),
                'service': next(iter(self.images or self.old['services'])),
                'one_shot_services': [], 'protocol': 'tcp', 'port': app.port,
                'timeout': deploy_settings.get(app, 'healthcheck_timeout'),
            }
        if app.port and app.healthcheck_path and spec.get('protocol') != 'https':
            health_gate.gate_for_app(app)
            spec = {**spec, 'protocol': 'tcp'}

        def containers():
            rows = DockerService.compose_ps(app.root_path, strict=True, include_stopped=True)
            if restoring:
                seen = set()
                for row in rows or []:
                    name = row['Service']
                    if name in self.images:
                        image = (DockerService.get_container(row['ID']) or {}).get('Image')
                        if image != self.images[name]:
                            raise RuntimeError(f'{name} did not restore its previous image')
                        seen.add(name)
                if seen != set(self.images):
                    raise RuntimeError('Some services could not be restored')
            return rows

        outcome = wait_for_readiness(spec, containers)
        if outcome['readiness'] != 'ready':
            raise RuntimeError(outcome['warning'])

    def _restart_previous(self):
        # Keep relative mounts and project identity anchored at the live root.
        with tempfile.NamedTemporaryFile(dir=self.root, prefix='.serverkit-recovery-',
                                         suffix='.yml', delete=False) as handle:
            recovery = Path(handle.name)
        try:
            shutil.copyfile(self.work / 'recovery.yml', recovery)
            _check(DockerService.compose_up(self.app.root_path, detach=True,
                                            compose_file=recovery.name), 'Restoring Compose')
            self.ready(restoring=True)
        finally:
            recovery.unlink(missing_ok=True)
            # compose_up regenerates this override, even during recovery.
            self._restore_file(OVERLAY)

    def _restore_slot(self, user_id):
        from app.models.app_slot import AppSlot
        from app.services.deployment_service import DeploymentService

        if self.app.active_slot != self.live_slot:
            # A post-update script or metadata write can fail after the switch.
            _check(DeploymentService.rollback(self.app.id, user_id=user_id), 'Restoring slot')
        slot = AppSlot.query.filter_by(application_id=self.app.id, slot=self.live_slot).first()
        if not slot or self.app.active_slot != self.live_slot:
            raise RuntimeError('The previous slot is not live')
        health_gate.gate_for_app(self.app, port=slot.host_port, container=slot.container_name,
                                 consecutive=1)

    def _restore_file(self, name):
        if self.before[name]:
            replacement = self.work / 'restore'
            shutil.copy2(self.previous / name, replacement)
            os.replace(replacement, self.root / name)
        else:
            (self.root / name).unlink(missing_ok=True)

    def recover(self, failure, *, started=False, user_id=None):
        """Roll back partial promotions too. Preserve recovery inputs on disk on failure."""
        errors = []
        if started:
            try:
                _check(DockerService.compose_down(self.app.root_path), 'Stopping candidate')
            except Exception as exc:
                errors.append(str(exc))
        for name in reversed(self.promoted):
            try:
                self._restore_file(name)
            except Exception as exc:
                errors.append(f'{name}: {exc}')
        try:
            if self.app.slot_deploys_enabled:
                self._restore_slot(user_id)
            else:
                self._restart_previous()
        except Exception as exc:
            errors.append(f'{exc} — the app is down or could not be verified')
        result = dict(failure, success=False, restored=not errors)
        if errors:
            self.keep = True
            result['recovery_error'] = '; '.join(errors)
            result['recovery_path'] = str(self.work)
            result['error'] = (f"{failure.get('error') or 'Update failed'}. "
                               f"Recovery failed: {result['recovery_error']}")
            logger.error('Template recovery incomplete for app %s. Retained %s', self.app.id, self.work)
        return result
