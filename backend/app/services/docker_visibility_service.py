"""The host's Docker objects that belong to a person's own services.

`docker ps`, `docker volume ls` and the rest list the whole machine: every
tenant's container names, ports, images and volumes. An admin gets those lists
as they are. Anyone else gets the rows that belong to a service they can open,
which is what this module works out.
"""
import re

from app.models import Application
from app.models.app_slot import AppSlot
from app.services.docker_service import QUICK_TIMEOUT, DockerService

# What docker itself accepts as a container name or id. Anything else, a
# leading dash above all, would reach the docker command line as an option.
CONTAINER_REF_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,254}$')

_PROJECT_LABEL = '{{.Label "com.docker.compose.project"}}'


def is_container_ref(value) -> bool:
    return isinstance(value, str) and CONTAINER_REF_RE.fullmatch(value) is not None


class OwnDockerObjects:
    """The containers, compose projects and volumes of *apps*."""

    def __init__(self, apps):
        from app.services.container_status_service import (
            _ContainerIndex, _norm_path, _real_path)

        apps = [a for a in apps if not a.server_id]
        rows = DockerService.list_compose_containers(all_containers=True) or []
        index = _ContainerIndex(rows)
        app_ids = [a.id for a in apps]
        slots = AppSlot.query.filter(AppSlot.application_id.in_(app_ids)).all() if app_ids else []
        slot_names = {s.container_name for s in slots if s.container_name}

        self.projects = {s.project_name.lower() for s in slots if s.project_name}
        # Names the panel generates carry the service id, so they cannot be
        # claimed by naming another service the same.
        self._names = {f'serverkit-app-{i}' for i in app_ids} | slot_names
        self._prefixes = tuple(f'serverkit-app-{i}-' for i in app_ids)

        own = [r for r in rows
               if self._generated(r.get('name')) or (r.get('project') or '').lower() in self.projects]
        for app in apps:
            # By directory or by recorded container only. The status page also
            # falls back to the folder's bare name, which two tenants can share.
            for key in (_norm_path(app.root_path), _real_path(app.root_path)):
                own += index.by_dir.get(key, [])
            if app.container_id in index.by_id:
                own.append(index.by_id[app.container_id])

        self._ids = {r['id'][:12] for r in own if r.get('id')}
        self._own_names = {r['name'] for r in own if r.get('name')}
        self.projects |= {r['project'].lower() for r in own if r.get('project')}
        self.projects -= {(r.get('project') or '').lower() for r in rows
                          if (r.get('id') or '')[:12] not in self._ids}

    def _generated(self, name) -> bool:
        name = (name or '').lstrip('/')
        return name in self._names or (bool(self._prefixes) and name.startswith(self._prefixes))

    def owns(self, ref) -> bool:
        """Whether *ref*, an id or a name, is one of these containers."""
        return ref in self._own_names or (len(ref) >= 12 and ref[:12] in self._ids)

    def containers(self, rows):
        return [r for r in rows if self.owns(r.get('id') or '') or self.owns(r.get('name') or '')]

    def images(self, rows, containers):
        """The image rows that these *containers* run."""
        used = {c.get('image') for c in self.containers(containers)}
        return [r for r in rows
                if f"{r.get('repository')}:{r.get('tag')}" in used
                or (r.get('tag') == 'latest' and r.get('repository') in used)
                or r.get('id') in used]

    def compose_projects(self, rows):
        return [r for r in rows if str(r.get('Name') or '').lower() in self.projects]

    def networks(self, rows):
        return self._labelled(rows, 'network')

    def volumes(self, rows):
        return self._labelled(rows, 'volume')

    def _labelled(self, rows, kind):
        result = DockerService.run([kind, 'ls', '--format', '{{.Name}}\t' + _PROJECT_LABEL],
                                   timeout=QUICK_TIMEOUT)
        project_of = {}
        if result.get('success'):
            for line in result['output'].splitlines():
                name, _, project = line.partition('\t')
                project_of[name.strip()] = project.strip().lower()
        return [r for r in rows
                if project_of.get(r.get('name')) in self.projects or self._generated(r.get('name'))]


def own_docker_objects(user) -> OwnDockerObjects:
    """*user*'s own objects: the services they own plus the ones shared with them."""
    from app.services.workspace_service import WorkspaceService
    return OwnDockerObjects(WorkspaceService.scope_query(
        Application.query_active(), Application, user,
        owner_attr='user_id', grant_resource_type='application').all())
