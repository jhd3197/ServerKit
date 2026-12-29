"""Answer "can I use this host port?" for the panel's port inputs.

The deploy paths already pick and check host ports through
TemplateService (app rows, slot rows, Docker mappings, then a bind test).
This module asks the same sources on behalf of one typed port and adds
*who* holds it, so the UI can say "taken by shop-api" instead of "invalid".
"""
import re

from app.services.template_service import TemplateService

# Ports below this need root to bind and are never handed to an app.
PRIVILEGED_PORT_LIMIT = 1024

# Loopback services an operator commonly runs beside the panel: Docker's API,
# databases, caches, brokers and search. Not something to publish by typing its
# port into a service.
HOST_SERVICE_PORTS = frozenset({
    2375, 2376, 3306, 33060, 5432, 5672, 6379, 9200, 9300, 11211, 15672, 27017,
})


def port_holder(port: int):
    """The app or container holding ``port``, as ``{'kind', 'name', 'id'}``,
    or None when nothing ServerKit knows about holds it."""
    try:
        from app import db
        from app.models import Application
        from app.models.app_slot import AppSlot
        # Unfiltered on purpose, like TemplateService: a soft-deleted app keeps
        # its port so restoring it from the recycle bin cannot collide.
        app = Application.query.filter_by(port=port).first()
        if app is None:
            slot = AppSlot.query.filter_by(host_port=port).first()
            app = db.session.get(Application, slot.application_id) if slot else None
        if app is not None:
            return {'kind': 'app', 'name': app.name, 'id': app.id}
    except Exception:
        pass
    if port in TemplateService._get_docker_used_ports():
        return {'kind': 'container', 'name': None, 'id': None}
    return None


def foreign_port_reason(port: int, user, app=None):
    """Why *user*, who is not an admin, may not point a service at ``port``, or
    None when they may.

    nginx publishes ``127.0.0.1:<port>`` for a service's domain, so naming the
    port of someone else's container or of a host-only tool would put that on
    the internet.
    """
    from app.models import Application
    from app.models.app_slot import AppSlot
    from app.services.cli_api_client import resolve_port
    from app.services.docker_service import DockerService
    from app.services.docker_visibility_service import OwnDockerObjects
    from app.services.resource_grant_service import ResourceGrantService

    if port < PRIVILEGED_PORT_LIMIT or port in HOST_SERVICE_PORTS or port == resolve_port():
        return f'Port {port} is reserved for the server itself'

    holder_ids = {row.id for row in Application.query.filter_by(port=port)}
    holder_ids |= {row.application_id for row in AppSlot.query.filter_by(host_port=port)}
    for holder in Application.query.filter(Application.id.in_(holder_ids)):
        if (app is None or holder.id != app.id) and not ResourceGrantService.can_edit_app(user, holder):
            return f'Port {port} is used by another service'

    if app is not None and app.server_id:
        return None
    try:
        rows = DockerService.list_containers()
    except Exception:  # noqa: BLE001 - no Docker, so no container holds it
        return None
    publishing = [r for r in rows if _publishes(r.get('ports'), port)]
    if publishing and len(OwnDockerObjects(_editable_apps(user)).containers(publishing)) < len(publishing):
        return f'Port {port} is used by another container'
    return None


def _publishes(ports, port) -> bool:
    """Whether a `docker ps` ports column ("127.0.0.1:8000-8003->80-83/tcp")
    maps host port *port*."""
    return any(int(low) <= port <= int(high or low)
               for low, high in re.findall(r':(\d+)(?:-(\d+))?->', ports or ''))


def _editable_apps(user):
    from app.models import Application
    from app.services.resource_grant_service import ResourceGrantService
    from app.services.workspace_service import WorkspaceService
    return [a for a in WorkspaceService.scope_query(
        Application.query_active(), Application, user,
        owner_attr='user_id', grant_resource_type='application')
        if ResourceGrantService.can_edit_app(user, a)]


def check_port(port) -> dict:
    """Validity, availability and holder of one host port."""
    try:
        port = int(port)
    except (TypeError, ValueError):
        return {'port': None, 'valid': False, 'free': False, 'reason': 'not_a_number'}
    if not 1 <= port <= 65535:
        return {'port': port, 'valid': False, 'free': False, 'reason': 'out_of_range'}
    holder = port_holder(port)
    free = holder is None and TemplateService._port_is_free(port)
    reason = None
    if holder is not None:
        reason = 'in_use'
    elif not free:
        reason = 'bound'  # something outside ServerKit is listening
    return {
        'port': port,
        'valid': True,
        'free': free,
        'privileged': port < PRIVILEGED_PORT_LIMIT,
        'holder': holder,
        'reason': reason,
    }


def suggest_port(start: int = 8000) -> int:
    """The next free host port at or above ``start``."""
    try:
        start = max(PRIVILEGED_PORT_LIMIT, min(int(start), 65535))
    except (TypeError, ValueError):
        start = 8000
    return TemplateService._find_available_port(start_port=start)
