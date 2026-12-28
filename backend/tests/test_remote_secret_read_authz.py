"""GHSA-886x-9wmh-crj3: seeing a server is not permission to read what its apps
keep secret. Container env vars, container and service logs and file contents
need write standing in the server's workspace; command history keeps its
parameters and results for admins.

Each refusal has its control: the same read passes for a member, and a
read-only account still sees the server.
"""
from unittest.mock import patch

import pytest

from factories import headers_for, make_server, make_user

READS = ['/docker/containers/web', '/docker/containers/web/logs',
         '/services/nginx/logs', '/files/read?path=/srv/app/.env']


@pytest.fixture
def box(app, db_session):
    from app.models.server import ServerCommand
    from app.services.workspace_service import WorkspaceService
    admin = make_user(db_session, 's886_admin', 'admin')
    member = make_user(db_session, 's886_member', 'developer')
    capped = make_user(db_session, 's886_capped', 'developer')
    viewer = make_user(db_session, 's886_viewer', 'viewer')
    outsider = make_user(db_session, 's886_outsider', 'developer')
    ws = WorkspaceService.create_workspace({'name': 'S886'}, admin.id)
    WorkspaceService.add_member(ws.id, member.id)
    WorkspaceService.add_member(ws.id, capped.id, role='viewer')
    WorkspaceService.add_member(ws.id, viewer.id)
    server = make_server(db_session, name='s886-box', workspace_id=ws.id)
    db_session.session.add(ServerCommand(
        server_id=server.id, command_type='file:write', status='failed',
        command_data={'content': 'DB_PASSWORD=hunter2'},
        result={'data': 'DB_PASSWORD=hunter2'}, error='near DB_PASSWORD=hunter2'))
    db_session.session.commit()
    return {'url': f'/api/v1/servers/{server.id}',
            **{name: headers_for(user) for name, user in (
                ('admin', admin), ('member', member), ('capped', capped),
                ('viewer', viewer), ('outsider', outsider))}}


@pytest.mark.parametrize('path', READS)
def test_secret_reads_need_write_standing(client, box, path):
    with patch('app.services.agent_registry.agent_registry.send_command',
               return_value={'success': True, 'data': {}}) as agent:
        for who in ('capped', 'viewer', 'outsider'):
            resp = client.get(box['url'] + path, headers=box[who])
            assert resp.status_code in (403, 404), (who, resp.status_code)
        agent.assert_not_called()
        for who in ('member', 'admin'):
            assert client.get(box['url'] + path, headers=box[who]).status_code == 200, who
        assert agent.called


def test_command_history_shows_values_to_admins_only(client, box):
    url = box['url'] + '/commands'
    for who in ('member', 'capped', 'viewer'):
        resp = client.get(url, headers=box[who])
        assert resp.status_code == 200 and b'hunter2' not in resp.data, who
        assert resp.get_json()[0]['command_type'] == 'file:write'
    assert client.get(url, headers=box['admin']).data.count(b'hunter2') == 3


def test_a_read_only_account_still_sees_the_server(client, box):
    for who in ('capped', 'viewer'):
        assert client.get(box['url'], headers=box[who]).status_code == 200
