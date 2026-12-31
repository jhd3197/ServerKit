"""Resolve manifest env references at injection time.

`fromSecret` -> a vault secret's value; `fromService` -> a sibling service's
connection property. The resolved value never lands in the env-var row — it is
computed here whenever the effective env is built, so rotating a vault secret or
changing a db password propagates on the next deploy/restart.

Names come from a repository file, so whoever can push to it picks them. A
reference therefore only ever finds what belongs to the service's own workspace,
plus what someone attached to the service in the panel.
"""

import logging
from typing import Any, Dict, Optional, Tuple

from app import db

logger = logging.getLogger(__name__)

# fromService properties by kind
_DB_PROPERTIES = ('connectionString', 'host', 'port', 'database', 'username', 'password')
_APP_PROPERTIES = ('host', 'port', 'url')

# Vaults the panel keeps its own keys in, across workspaces. An attachment's key
# is readable by the service it was made for; nothing else here is.
_ATTACHMENT_VAULT = 'serverkit-attachments'
_PANEL_VAULTS = (_ATTACHMENT_VAULT, 'serverkit-observability', 'recipe-runs')


class EnvReferenceResolver:

    @classmethod
    def resolve(cls, app, ref: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
        """Resolve a reference for ``app``. Returns (value, error)."""
        if not isinstance(ref, dict):
            return None, 'invalid reference'
        kind = ref.get('kind')
        if kind == 'secret':
            return cls._resolve_secret(ref.get('secret'), cls.workspace_of(app), app)
        if kind == 'service':
            return cls._resolve_service(app, ref.get('service'), ref.get('property'))
        if kind == 'server':
            return cls._resolve_server(app, ref.get('property'))
        return None, f'unknown reference kind: {kind}'

    # -- workspace boundary --------------------------------------------------

    @classmethod
    def workspace_of(cls, app) -> Optional[int]:
        """The workspace an application belongs to. Services a manifest creates
        carry only their project."""
        from app.services.workspace_service import WorkspaceService
        workspace_id = getattr(app, 'workspace_id', None)
        project_id = getattr(app, 'project_id', None)
        if workspace_id is None and project_id is not None:
            from app.models.project import Project
            project = Project.query.get(project_id)
            workspace_id = project.workspace_id if project else None
        return WorkspaceService.home_id(workspace_id)

    @classmethod
    def database_workspace(cls, managed) -> Optional[int]:
        """The workspace of a managed database: its own, else its owner app's."""
        from app.services.workspace_service import WorkspaceService
        if managed.workspace_id is None and managed.owner_application_id:
            from app.models.application import Application
            owner = Application.query_active().filter_by(id=managed.owner_application_id).first()
            if owner is not None:
                return cls.workspace_of(owner)
        return WorkspaceService.home_id(managed.workspace_id)

    @classmethod
    def find_database(cls, workspace_id: Optional[int], name: Optional[str],
                      engine: Optional[str] = None):
        """The managed database ``name`` in a workspace, or None."""
        from app.models.managed_database import ManagedDatabase
        query = ManagedDatabase.query_active().filter_by(name=name)
        if engine:
            query = query.filter_by(engine=engine)
        return next((row for row in query.order_by(ManagedDatabase.id)
                     if cls.database_workspace(row) == workspace_id), None)

    @classmethod
    def find_app(cls, workspace_id: Optional[int], name: Optional[str]):
        """The live application ``name`` in a workspace, or None."""
        from app.models.application import Application
        return next((row for row in Application.query_active().filter_by(name=name)
                     .order_by(Application.id)
                     if cls.workspace_of(row) == workspace_id), None)

    @staticmethod
    def _attachments(app):
        app_id = getattr(app, 'id', None)
        if app_id is None:
            return []
        from app.models.app_attachment import AppAttachment
        return AppAttachment.query.filter_by(app_id=app_id).all()

    # -- fromServer (appliance tier) -------------------------------

    @classmethod
    def _resolve_server(cls, app, prop: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
        """The service's own advertised identity — the WebRTC/NAT need. Resolves
        against the app's target server, or the panel host when unassigned."""
        prop = prop or 'publicIp'
        server_id = getattr(app, 'server_id', None)
        if server_id:
            from app.models.server import Server
            srv = Server.query.get(server_id)
            if not srv:
                return None, 'target server not found'
            if prop == 'publicIp':
                return (srv.ip_address, None) if srv.ip_address \
                    else (None, 'target server has no recorded IP')
            if prop == 'hostname':
                return (getattr(srv, 'hostname', None) or srv.name or None), None
            return None, f'unknown server property `{prop}`'
        # panel host
        if prop == 'publicIp':
            from app.services.site_domain_service import SiteDomainService
            ip = SiteDomainService.server_ip()
            return (ip, None) if ip else (None, 'panel host public IP is not configured')
        if prop == 'hostname':
            import socket
            return socket.gethostname(), None
        return None, f'unknown server property `{prop}`'

    # -- fromSecret ---------------------------------------------------------

    @classmethod
    def find_secret(cls, name: str, workspace_id: Optional[int], app=None):
        """The secret a reference means: ``name`` in any vault of the workspace,
        or ``vault/name`` in one of them. None when there is no such secret there,
        whether or not another workspace has one."""
        from app.models.secret_vault import Secret, SecretVault
        from app.services.workspace_service import WorkspaceService
        vault_slug, secret_name = name.split('/', 1) if '/' in name else (None, name)
        query = db.session.query(Secret, SecretVault).join(
            SecretVault, Secret.vault_id == SecretVault.id).filter(Secret.name == secret_name)
        if vault_slug == _ATTACHMENT_VAULT:
            if not any(row.details.get('secret_name') == secret_name
                       for row in cls._attachments(app)):
                return None
            found = query.filter(SecretVault.slug == vault_slug).first()
            return found[0] if found else None
        query = query.filter(SecretVault.slug.notin_(_PANEL_VAULTS))
        if vault_slug:
            query = query.filter(SecretVault.slug == vault_slug)
        return next((secret for secret, vault in query.order_by(Secret.id)
                     if WorkspaceService.home_id(vault.workspace_id) == workspace_id), None)

    @classmethod
    def _resolve_secret(cls, name: Optional[str], workspace_id: Optional[int],
                        app=None) -> Tuple[Optional[str], Optional[str]]:
        if not name:
            return None, 'missing secret name'
        secret = cls.find_secret(name, workspace_id, app)
        if not secret:
            return None, f'secret `{name}` not found'
        try:
            return secret.value, None
        except Exception as exc:  # decryption failure
            return None, f'secret `{name}` unreadable: {exc}'

    @classmethod
    def secret_exists(cls, name: Optional[str], workspace_id: Optional[int], app=None) -> bool:
        value, error = cls._resolve_secret(name, workspace_id, app)
        return error is None

    # -- fromService --------------------------------------------------------

    @classmethod
    def _resolve_service(cls, app, service_name: Optional[str],
                         prop: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
        if not service_name or not prop:
            return None, 'missing service/property'

        # db sibling first (ManagedDatabase by name within the workspace)
        managed = cls.find_database(cls.workspace_of(app), service_name)
        if managed is not None:
            return cls._db_property(managed, prop)

        sibling = cls.find_sibling_app(app, service_name)
        if sibling is not None:
            # An installed engine / connection-declaring template offers real
            # connection properties (redis:// url, S3 endpoint...) reachable
            # over the shared network; a plain app keeps the
            # generic host/port/url.
            from app.services.service_connection_service import ServiceConnectionService
            if ServiceConnectionService.is_connectable(sibling):
                return ServiceConnectionService.resolve(sibling, prop)
            return cls._app_property(sibling, service_name, prop)

        return None, f'service `{service_name}` not found'

    @classmethod
    def find_sibling_app(cls, app, service_name: Optional[str]):
        """The live Application ``service_name`` names: in ``app``'s project
        first, then attached to it in the panel, then anywhere in its workspace.
        Name-keyed, so live rows only — a tombstone
        sharing the name would shadow the live app and the wrong app's
        host/port/secrets would get baked into a live container's env."""
        if not service_name:
            return None
        from app.models.application import Application
        project_id = getattr(app, 'project_id', None)
        sibling = None
        if project_id is not None:
            sibling = Application.query_active().filter_by(project_id=project_id, name=service_name).first()
            # A service moved to another workspace keeps its project.
            if sibling is not None and cls.workspace_of(sibling) != cls.workspace_of(app):
                sibling = None
        if sibling is None:
            attached = [row.service_app_id for row in cls._attachments(app)]
            if attached:
                sibling = Application.query_active().filter(
                    Application.id.in_(attached), Application.name == service_name).first()
        if sibling is None:
            sibling = cls.find_app(cls.workspace_of(app), service_name)
        return sibling

    @classmethod
    def _db_property(cls, managed, prop: str) -> Tuple[Optional[str], Optional[str]]:
        from app.services.managed_database_service import ManagedDatabaseService
        if prop == 'connectionString':
            return ManagedDatabaseService.build_connection_uri(managed, reveal=True), None
        if prop == 'host':
            return managed.host, None
        if prop == 'port':
            return str(managed.effective_port()), None
        if prop == 'database':
            return managed.name, None
        if prop == 'username':
            return managed.admin_username or '', None
        if prop == 'password':
            return (managed.admin_secret or ''), None
        return None, f'property `{prop}` not valid for a database service'

    @classmethod
    def _app_property(cls, sibling, service_name: str, prop: str) -> Tuple[Optional[str], Optional[str]]:
        # in-cluster addressing: the service name resolves on the compose/docker network
        host = service_name
        port = sibling.port
        if prop == 'host':
            return host, None
        if prop == 'port':
            return str(port) if port else '', None
        if prop == 'url':
            return f'http://{host}:{port}' if port else f'http://{host}', None
        return None, f'property `{prop}` not valid for an app service'
