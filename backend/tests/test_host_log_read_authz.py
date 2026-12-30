"""Host logs are for admins, whichever route asks for them.

app/api/logs.py was always admin-only. Two other routes read the same files:
the file manager (GHSA-f222-58mp-4qjr) and the per-domain nginx log
(GHSA-phj4-9m75-xv5j).
"""
import pytest

from app.services.file_service import FileService
from app.services.nginx_advanced_service import NginxAdvancedService
from factories import headers_for, make_application, make_user

FILES = '/api/v1/files'
NGINX = '/api/v1/nginx/advanced'


@pytest.fixture
def people(db_session, tmp_path):
    """The developer owns a service whose folder holds the logs, so what keeps
    them out below is the rule for logs and not the one for services."""
    users = {role: make_user(db_session, f'hostlog_{role}', role=role)
             for role in ('admin', 'developer', 'viewer')}
    make_application(db_session, root_path=str(tmp_path / 'web'), user_id=users['developer'].id)
    return {role: headers_for(user) for role, user in users.items()}


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """Roots are monkeypatched: realpath('/var/log') is C:\\var\\log on Windows."""
    logs, site = tmp_path / 'web' / 'log', tmp_path / 'web' / 'www'
    logs.mkdir(parents=True)
    site.mkdir()
    (logs / 'auth.log').write_text('session token=abc\n', encoding='utf-8')
    (site / 'index.html').write_text('hello\n', encoding='utf-8')
    monkeypatch.setattr(FileService, 'ALLOWED_ROOTS', [str(tmp_path)])
    monkeypatch.setattr(FileService, 'ADMIN_ONLY_ROOTS', [str(logs)])
    return {'logs': logs, 'auth': logs / 'auth.log', 'site': site, 'index': site / 'index.html'}


def test_var_log_is_an_admin_only_root():
    assert '/var/log' in FileService.ADMIN_ONLY_ROOTS


@pytest.mark.parametrize('role', ['developer', 'viewer'])
def test_file_manager_keeps_host_logs_from_non_admins(client, people, tree, role):
    for route, path in (('browse', tree['logs']), ('info', tree['auth']), ('read', tree['auth']),
                        ('download', tree['auth'])):
        resp = client.get(f'{FILES}/{route}', query_string={'path': str(path)}, headers=people[role])
        assert resp.status_code in (400, 403, 404), (route, resp.status_code)
        assert b'token=abc' not in resp.data and b'auth.log"' not in resp.data, route
    resp = client.get(f'{FILES}/search', headers=people[role],
                      query_string={'directory': str(tree['logs']), 'pattern': 'auth'})
    assert not (resp.status_code == 200 and resp.get_json().get('results')), resp.get_json()


def test_file_manager_does_not_copy_a_host_log_out(client, people, tree):
    """Copying it somewhere readable would be the same leak in two steps."""
    copied = tree['site'] / 'auth.log'
    resp = client.post(f'{FILES}/copy', headers=people['developer'],
                       json={'src': str(tree['auth']), 'dest': str(copied)})
    assert resp.status_code >= 400 and not copied.exists()


def test_search_above_the_logs_does_not_name_what_is_in_them(client, people, tree, tmp_path):
    query = {'directory': str(tmp_path / 'web'), 'pattern': 'auth'}
    found = {role: client.get(f'{FILES}/search', query_string=query, headers=people[role]).get_json()
             for role in ('admin', 'developer', 'viewer')}
    assert [row['name'] for row in found['admin']['results']] == ['auth.log']
    assert found['developer']['results'] == []
    assert 'results' not in found['viewer']


def test_file_manager_still_works_for_everything_else(client, people, tree):
    assert client.get(f'{FILES}/read', query_string={'path': str(tree['index'])},
                      headers=people['developer']).status_code == 200
    resp = client.get(f'{FILES}/read', query_string={'path': str(tree['auth'])},
                      headers=people['admin'])
    assert resp.status_code == 200 and b'token=abc' in resp.data


def test_work_outside_a_request_is_not_a_visitor(tree):
    """Jobs and the CLI have no caller to check; they are the panel itself."""
    assert FileService.is_path_allowed(str(tree['auth']))


@pytest.mark.parametrize('role', ['developer', 'viewer'])
@pytest.mark.parametrize('url', ['/logs/site.test', '/proxy/site.test'])
def test_nginx_vhost_reads_are_admin_only(client, people, role, url):
    assert client.get(NGINX + url, headers=people[role]).status_code == 403


def test_nginx_log_type_and_domain_cannot_leave_the_log_directory(client, people, monkeypatch):
    opened = []
    monkeypatch.setattr('app.services.nginx_advanced_service.os.path.isfile',
                        lambda path: opened.append(path) or False)
    for query in ('/var/log/auth', '../auth', 'auth', ''):
        resp = client.get(f'{NGINX}/logs/site.test', query_string={'type': query},
                          headers=people['admin'])
        assert resp.status_code == 400, query
    assert client.get(f'{NGINX}/logs/..', headers=people['admin']).status_code in (400, 404)
    assert opened == []
    client.get(f'{NGINX}/logs/site.test?type=error', headers=people['admin'])
    assert opened and all(p.replace('\\', '/').startswith('/var/log/nginx/') for p in opened)


def test_nginx_proxy_read_refuses_a_path(monkeypatch):
    monkeypatch.setattr('app.services.nginx_advanced_service.os.path.isfile',
                        lambda path: pytest.fail(f'looked at {path}'))
    assert NginxAdvancedService.get_proxy_rules('../../passwd') == {'error': 'Config not found'}
