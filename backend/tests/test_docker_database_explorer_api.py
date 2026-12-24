"""Discovery permissions and engine dispatch for the Docker database explorer."""
from unittest.mock import Mock

import pytest

from app import db
from app.services.database_service import DatabaseService
from app.services.resource_grant_service import ResourceGrantService
from factories import headers_for, make_application, make_user


DOCKER = '/api/v1/databases/docker'


@pytest.mark.parametrize('engine, prefix, default_user', [
    ('postgresql', 'pg', 'postgres'),
    ('mysql', 'mysql', 'root'),
])
def test_explorer_uses_discovered_engine(client, auth_headers, monkeypatch, engine, prefix, default_user):
    probe = Mock()
    tables = Mock(return_value={'connected': True, 'tables': [], 'error': None})
    query = Mock(return_value={'success': True, 'rows': [['1']]})
    monkeypatch.setattr(DatabaseService, 'docker_is_postgres', probe)
    monkeypatch.setattr(DatabaseService, f'docker_{prefix}_get_tables', tables)
    monkeypatch.setattr(DatabaseService, f'docker_{prefix}_execute_query', query)
    headers = {**auth_headers, 'X-DB-Password': 'db-pass'}

    result = client.get(f'{DOCKER}/db/shop/tables', query_string={'type': engine, 'user': 'shopper'},
                        headers=headers)
    assert result.status_code == 200
    assert result.get_json() == tables.return_value
    tables.assert_called_once_with('db', 'shop', 'shopper', 'db-pass')

    result = client.post(f'{DOCKER}/db/shop/query', headers=headers,
                         json={'type': engine, 'query': 'SELECT 1', 'user': None})
    assert result.status_code == 200
    assert result.get_json() == query.return_value
    query.assert_called_once_with(container_name='db', database='shop', query='SELECT 1',
                                  user=default_user, password='db-pass', readonly=True,
                                  timeout=30, max_rows=1000)
    probe.assert_not_called()


def test_legacy_clients_probe_when_type_is_missing(client, auth_headers, monkeypatch):
    probe = Mock(return_value=True)
    tables = Mock(return_value={'connected': True, 'tables': [], 'error': None})
    monkeypatch.setattr(DatabaseService, 'docker_is_postgres', probe)
    monkeypatch.setattr(DatabaseService, 'docker_pg_get_tables', tables)

    result = client.get(f'{DOCKER}/db/shop/tables', headers=auth_headers)
    assert result.status_code == 200
    probe.assert_called_once_with('db')
    tables.assert_called_once_with('db', 'shop', 'postgres', None)


def test_unknown_engine_is_rejected_without_probing(client, auth_headers, monkeypatch):
    probe = Mock()
    monkeypatch.setattr(DatabaseService, 'docker_is_postgres', probe)
    result = client.post(f'{DOCKER}/db/shop/query', headers=auth_headers,
                         json={'type': 'unknown', 'query': 'SELECT 1'})
    assert result.status_code == 400
    probe.assert_not_called()


def test_only_admins_receive_discovered_passwords(client, auth_headers, monkeypatch):
    owner = make_user(db)
    viewer = make_user(db, role='viewer')
    app = make_application(db, user_id=owner.id)
    ResourceGrantService.grant(viewer.id, 'application', app.id, granted_by=owner.id, role='viewer')
    databases = [
        {'type': 'postgresql', 'database': 'shop', 'password': 'pg-pass'},
        {'type': 'mysql', 'database': 'blog', 'password': 'mysql-pass', 'root_password': 'root-pass'},
    ]
    monkeypatch.setattr(DatabaseService, 'get_app_database_info', Mock(return_value=databases))

    for url in (f'{DOCKER}/app/{app.id}', f'{DOCKER}/databases'):
        for user in (owner, viewer):
            result = client.get(url, headers=headers_for(user))
            assert result.status_code == 200
            entries = result.get_json()['databases']
            assert [entry['database'] for entry in entries] == ['shop', 'blog']
            assert all('password' not in entry and 'root_password' not in entry for entry in entries)

        result = client.get(url, headers=auth_headers)
        assert result.status_code == 200
        pg, mysql = result.get_json()['databases']
        assert pg['password'] == 'pg-pass'
        assert mysql['password'] == 'mysql-pass'
        assert mysql['root_password'] == 'root-pass'
