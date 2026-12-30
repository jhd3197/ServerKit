"""Small host-side actions that were open to more people than they should be:
workspace quotas, remote install checks and the database connection test."""
import socket
import sys
from types import SimpleNamespace

import pytest

from app import db
from app.models import Workspace
from app.models.workspace import WorkspaceMember
from app.services.template_service import TemplateService

from factories import headers_for, make_server, make_user, make_workspace


def test_only_an_admin_changes_workspace_quotas(client, auth_headers):
    owner = make_user(db, role='developer')
    workspace = make_workspace(db, 'team', created_by=owner.id, max_servers=2, max_users=3)
    db.session.add(WorkspaceMember(workspace_id=workspace.id, user_id=owner.id, role='owner'))
    db.session.commit()
    url = f'/api/v1/workspaces/{workspace.id}'
    body = {'name': 'renamed', 'max_servers': 0, 'max_users': 0, 'billing_notes': 'free'}

    assert client.put(url, json=body, headers=headers_for(owner)).status_code == 200
    row = Workspace.query.get(workspace.id)
    assert (row.name, row.max_servers, row.max_users, row.billing_notes) == ('renamed', 2, 3, None)

    assert client.put(url, json=body, headers=auth_headers).status_code == 200
    assert (row.max_servers, row.max_users) == (0, 0)


@pytest.mark.parametrize('path', ['capacity', 'validate-install'])
def test_install_checks_on_a_foreign_server_read_as_missing(client, monkeypatch, path):
    server = make_server(db, workspace_id=make_workspace(db, 'theirs').id)
    headers = headers_for(make_user(db, role='developer'))
    if path == 'capacity':
        response = client.get(f'/api/v1/templates/capacity?server_id={server.id}', headers=headers)
    else:
        response = client.post('/api/v1/templates/validate-install', headers=headers,
                               json={'app_name': 'x', 'template_id': 'x', 'server_id': server.id})
    assert response.status_code == 404


@pytest.mark.parametrize('host', ['127.0.0.1', 'localhost', '0.0.0.0', '169.254.169.254'])
def test_the_database_test_does_not_probe_the_panel_host(monkeypatch, host):
    dialled = []
    monkeypatch.setattr(socket.socket, 'connect_ex', lambda self, address: dialled.append(address) or 1)
    result = TemplateService.validate_mysql_connection(host, 22, 'u', 'p', 'd')
    assert result['success'] is False
    assert dialled == []


def test_the_database_test_does_not_tell_what_answered(monkeypatch):
    """A closed port and one that speaks another protocol read the same."""
    class OperationalError(Exception):
        pass

    pymysql = SimpleNamespace(err=SimpleNamespace(OperationalError=OperationalError))
    monkeypatch.setitem(sys.modules, 'pymysql', pymysql)
    monkeypatch.setattr(socket, 'getaddrinfo',
                        lambda *a, **k: [(None, None, None, None, ('10.0.0.9', a[1]))])
    monkeypatch.setattr(socket.socket, 'connect_ex', lambda self, address: 1)
    closed = TemplateService.validate_mysql_connection('db.internal', 22, 'u', 'p', 'd')

    monkeypatch.setattr(socket.socket, 'connect_ex', lambda self, address: 0)
    dialled = []

    def connect(**kwargs):
        dialled.append(kwargs['host'])
        raise OperationalError(2013, 'Lost connection')
    pymysql.connect = connect
    for greeting in (b'SSH-2', b'', b'\x4a\x00\x00\x00\x0a'):
        monkeypatch.setattr(socket.socket, 'recv', lambda self, size, g=greeting: g)
        assert TemplateService.validate_mysql_connection('db.internal', 22, 'u', 'p', 'd') == closed
    assert dialled == ['10.0.0.9']

    monkeypatch.setitem(sys.modules, 'pymysql', None)
    assert TemplateService.validate_mysql_connection('db.internal', 22, 'u', 'p', 'd')['success']
