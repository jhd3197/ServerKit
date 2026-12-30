"""Enforce what an admin switched off for one person.

Settings > Users lets an admin take areas of the panel away from an account.
Most routes only check the role, so the check for those switches sits here, in
front of every route. It only takes away: a switch never gives an account more
than its role has. Areas are matched by blueprint, and
tests/test_custom_permissions.py fails for a core blueprint that is in neither
list below.
"""
from flask import request
from flask_jwt_extended import verify_jwt_in_request

from app.exceptions import PermissionDeniedError

FEATURE_BLUEPRINTS = {
    'applications': (
        'app_attachments', 'app_host_access', 'app_slots', 'app_volumes', 'app_volumes_services',
        'apps', 'buildpacks', 'builds', 'container_status', 'deploy', 'deployment_jobs',
        'deployment_jobs_unified', 'deployments', 'env_vars', 'environments', 'frameworks',
        'htaccess_tools', 'manifests', 'php', 'previews', 'private_urls', 'projects', 'python',
        'recipes', 'services', 'shared_resources', 'site_imports', 'templates',
    ),
    'backups': ('backups', 'restore_points', 'snapshots'),
    'cron': ('cron',),
    'databases': ('database_engines', 'databases', 'db_tuner', 'managed_db_users'),
    'docker': ('docker', 'image_updates'),
    'domains': (
        'advanced_ssl', 'advanced_ssl_unified', 'ddns', 'dns_cutover', 'dns_providers',
        'dns_zones', 'domains', 'nginx', 'nginx_advanced', 'registrars', 'ssl',
    ),
    'files': ('files',),
    'git': ('git', 'source_connections'),
    'monitoring': (
        'bandwidth', 'fleet_monitor', 'logs', 'metrics', 'monitoring', 'monitors', 'obs_events',
        'obs_fleet', 'obs_metrics', 'obs_monitoring', 'obs_uptime', 'performance', 'telemetry',
        'uptime',
    ),
    'security': ('firewall', 'security', 'waf'),
    'servers': (
        'agent_plugins', 'fleet', 'fleet_doctor', 'pairing', 'proxy', 'server_templates',
        'servers', 'survey',
    ),
}

# Not one of the areas an admin can switch off. Search leaves out the results
# of an area that is off by itself.
NO_FEATURE = frozenset({
    'admin', 'agent_poll', 'agent_report', 'ai', 'api_analytics', 'api_keys', 'auth', 'connect',
    'connections', 'dashboards', 'docs', 'doctor', 'error_logs', 'event_subscriptions',
    'invitations', 'jobs', 'linked_panel', 'marketplace', 'migrations', 'mobile', 'modules',
    'notifications', 'plugins', 'ports', 'preview_webhooks', 'processes', 'queue_bus',
    'recycle_bin', 'runs', 'search', 'secrets_webhooks', 'setup_health', 'speedtest', 'sso',
    'support_bundle', 'system', 'test_sandbox', 'themes', 'two_factor', 'views', 'walkthroughs',
    'workspaces',
})

_FEATURE_OF = {name: feature for feature, names in FEATURE_BLUEPRINTS.items() for name in names}


def _features():
    """The areas this route belongs to: a remote container is Servers and Docker."""
    feature = _FEATURE_OF.get(request.blueprint)
    if feature is None:
        return set()
    found = {feature}
    if request.blueprint == 'servers':
        from app.models import User
        found.update(set(request.url_rule.rule.split('/')).intersection(User.PERMISSION_FEATURES))
    return found


def has_own_grant(user, app_id, writing=False):
    """An admin who shares one service with someone means that service, whatever
    else is off for them."""
    from app.services.resource_grant_service import ResourceGrantService
    role = ResourceGrantService.grant_role(user.id, 'application', app_id) if app_id else None
    return role == 'editor' or (role is not None and not writing)


def register_custom_permissions(app):
    @app.before_request
    def _refuse_what_is_switched_off():
        features = _features()
        if not features or request.method == 'OPTIONS':
            return None
        from app.middleware.rbac import get_current_user
        try:
            verify_jwt_in_request(optional=True)
            user = get_current_user()
        except Exception:  # noqa: BLE001 - a bad token is the route's to answer
            return None
        if user is None or not user.permissions:
            return None
        writing = request.method not in ('GET', 'HEAD')
        for feature in sorted(features):
            if not (user.is_switched_off(feature)
                    or (writing and user.is_switched_off(feature, 'write'))):
                continue
            app_id = (request.view_args or {}).get('app_id')
            if feature == 'applications' and has_own_grant(user, app_id, writing):
                continue
            raise PermissionDeniedError(f'An admin switched off {feature} for your account')
        return None
