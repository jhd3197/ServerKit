"""Per-app access for routes: the one way a view loads "the app this caller
may touch". Raises the typed 404/403 the global error handler renders."""
from flask import request

from app import db
from app.exceptions import not_found
from app.models import Application, User
from app.models.workspace import WorkspaceMember
from app.services.resource_grant_service import ResourceGrantService
from app.services.workspace_service import WorkspaceService
from app.middleware.rbac import get_current_user


def require_app(app_id, *, write=False, conceal=False):
    """The live application the current user may read, or edit with ``write``.

    ``conceal`` answers a denied caller with the same 404 as a missing app.
    """
    return ResourceGrantService.get_app_for(
        get_current_user(), app_id, write=write, conceal=conceal)


def visible_app_ids(user):
    """Ids of the live services the caller may open, or None for an admin, who
    sees them all. For cross-service lists that carry one row per service."""
    if user.is_admin:
        return None
    rows = WorkspaceService.scope_query(
        Application.query_active(), Application, user,
        owner_attr='user_id', grant_resource_type='application')
    return {row.id for row in rows.with_entities(Application.id)}


def require_known_user(caller, user_id):
    """The account *user_id*, if *caller* may know who that is; 404 otherwise.

    Adding an account to a workspace or sharing a service with it answers with
    its name and email, so counting through the ids would list every account.
    Someone who cannot read the user list may only name people they already
    share a workspace with.
    """
    try:
        user = db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        user = None
    if user is None:
        raise not_found('user')
    if caller.has_permission('users', 'read') or user.id == caller.id:
        return user
    mine = [m.workspace_id for m in WorkspaceMember.query.filter_by(user_id=caller.id)]
    if not WorkspaceMember.query.filter(WorkspaceMember.user_id == user.id,
                                        WorkspaceMember.workspace_id.in_(mine)).first():
        raise not_found('user')
    return user


def visible_workspace_ids(user):
    """Workspace ids the caller may see, honouring the active workspace
    context (``X-Workspace-Id`` header or ``workspace_id`` query param)."""
    requested = request.headers.get('X-Workspace-Id') or request.args.get('workspace_id')
    return WorkspaceService.visible_workspace_ids(
        user, WorkspaceService.resolve_workspace_id(user, requested))
