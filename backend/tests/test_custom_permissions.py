"""What an admin switches off for one person is off, on every route.

Settings > Users has a read and a write switch for each area of the panel.
Only the File Manager and a few other routes looked at them: a developer whose
databases were switched off could still create and drop them.
"""
import copy

import pytest

from factories import headers_for, make_application, make_server, make_user, make_workspace


def _switch_off(db, user, feature, level='read'):
    from app.models import User
    perms = copy.deepcopy(User.ROLE_PERMISSION_TEMPLATES[user.role])
    perms[feature]['write'] = False
    if level == 'read':
        perms[feature]['read'] = False
    user.set_permissions(perms)
    db.session.commit()


def _refused(response):
    """By the switch, not by a role check or a missing row."""
    return response.status_code == 403 and 'switched off' in response.get_data(as_text=True)


@pytest.fixture
def db(db_session):
    return db_session


@pytest.fixture
def dev(db):
    return make_user(db, 'dev')


ROUTES = {
    'applications': ('/api/v1/apps', '/api/v1/apps'),
    'backups': ('/api/v1/backups/target-types', None),
    'cron': ('/api/v1/cron/presets', '/api/v1/cron/jobs'),
    'databases': ('/api/v1/databases/managed', '/api/v1/databases/mysql'),
    'docker': ('/api/v1/docker/containers', '/api/v1/docker/containers'),
    'domains': ('/api/v1/domains', '/api/v1/domains'),
    'files': ('/api/v1/files/browse', '/api/v1/files/write'),
    'git': ('/api/v1/source-connections/github/status', '/api/v1/git/webhooks'),
    'monitoring': ('/api/v1/monitors', None),
    'security': ('/api/v1/firewall/rules', None),
    'servers': ('/api/v1/servers', None),
}


@pytest.mark.parametrize('feature', sorted(ROUTES))
def test_a_switched_off_area_is_refused(client, db, dev, feature, fake_subprocess):
    fake_subprocess.script([])
    read, write = ROUTES[feature]
    headers = headers_for(dev)
    assert not _refused(client.get(read, headers=headers))
    _switch_off(db, dev, feature)
    assert _refused(client.get(read, headers=headers))
    if write:
        assert _refused(client.post(write, headers=headers, json={}))


@pytest.mark.parametrize('feature', sorted(f for f, (_, write) in ROUTES.items() if write))
def test_switching_off_write_keeps_reading(client, db, dev, feature, fake_subprocess):
    fake_subprocess.script([])
    read, write = ROUTES[feature]
    headers = headers_for(dev)
    assert not _refused(client.post(write, headers=headers, json={}))
    _switch_off(db, dev, feature, 'write')
    assert not _refused(client.get(read, headers=headers))
    assert _refused(client.post(write, headers=headers, json={}))


def test_a_remote_container_is_docker_too(client, db, dev):
    server = make_server(db, workspace_id=make_workspace(db, name='w', created_by=dev.id).id)
    url = f'/api/v1/servers/{server.id}/docker/containers'
    assert not _refused(client.get(url, headers=headers_for(dev)))
    _switch_off(db, dev, 'docker')
    assert _refused(client.get(url, headers=headers_for(dev)))


def test_an_api_key_has_no_more_than_its_owner(client, db, dev, fake_subprocess):
    from app.services.api_key_service import ApiKeyService
    fake_subprocess.script([])
    headers = {'X-API-Key': ApiKeyService.create_key(dev.id, 'ci')[1]}
    assert not _refused(client.get('/api/v1/firewall/rules', headers=headers))
    _switch_off(db, dev, 'security')
    assert _refused(client.get('/api/v1/firewall/rules', headers=headers))


def test_a_shared_service_stays_shared(client, db):
    """Applications are off, and an admin shares one service with the person."""
    from app.services.resource_grant_service import ResourceGrantService
    app_row = make_application(db, user_id=make_user(db).id)
    other = make_application(db, user_id=make_user(db).id)
    guest = make_user(db, 'guest', role='viewer')
    ResourceGrantService.grant(guest.id, 'application', app_row.id, role='viewer')
    _switch_off(db, guest, 'applications')
    headers = headers_for(guest)
    assert client.get(f'/api/v1/apps/{app_row.id}', headers=headers).status_code == 200
    assert client.put(f'/api/v1/apps/{app_row.id}', headers=headers, json={}).status_code == 403
    assert client.get(f'/api/v1/apps/{other.id}', headers=headers).status_code == 403


def test_search_leaves_out_a_switched_off_area(client, db, dev):
    from app.models.workspace import WorkspaceMember
    ws = make_workspace(db, name='w', created_by=dev.id)
    db.session.add(WorkspaceMember(workspace_id=ws.id, user_id=dev.id, role='member'))
    make_server(db, name='findme-box', workspace_id=ws.id)
    url = '/api/v1/search?q=findme'
    assert 'findme-box' in client.get(url, headers=headers_for(dev)).get_data(as_text=True)
    _switch_off(db, dev, 'servers')
    assert 'findme-box' not in client.get(url, headers=headers_for(dev)).get_data(as_text=True)


def test_a_role_nobody_customized_is_unchanged(dev):
    assert not any(dev.is_switched_off(feature, level)
                   for feature in dev.PERMISSION_FEATURES for level in ('read', 'write'))


def test_every_core_blueprint_has_an_area_or_is_listed_as_having_none(app):
    from app.core_blueprints import CORE_BLUEPRINTS
    from app.middleware.custom_permissions import FEATURE_BLUEPRINTS, NO_FEATURE
    from app.models import User
    listed = [name for names in FEATURE_BLUEPRINTS.values() for name in names] + list(NO_FEATURE)
    core = set()
    for spec in CORE_BLUEPRINTS:
        module = __import__(spec.module, fromlist=[spec.attribute])
        core.add(spec.name or getattr(module, spec.attribute).name)
    assert set(FEATURE_BLUEPRINTS) <= set(User.PERMISSION_FEATURES)
    assert len(listed) == len(set(listed))
    assert core == set(listed), (
        'Put the new blueprint in FEATURE_BLUEPRINTS or NO_FEATURE '
        '(app/middleware/custom_permissions.py).')
