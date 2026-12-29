"""Settings that act on the whole server belong to admins.

The reverse proxy, a copy of a host folder into a volume and the page behind a
private link each reached further than the service they were opened from.
"""
import re

import pytest

from app import db
from app.models.plugin import InstalledPlugin
from app.models.proxy_stack import ProxyStack
from app.services import plugin_service
from app.services.docker_service import DockerService
from app.services.nginx_service import NginxService

from factories import headers_for, make_application, make_server, make_user


@pytest.fixture
def server(app):
    row = make_server(db)
    db.session.add(ProxyStack(server_id=row.id, proxy_type='caddy', custom_snippet='basic_auth SECRET',
                              compose_path='/var/serverkit/apps/proxy/x/docker-compose.yml'))
    db.session.commit()
    return row


@pytest.mark.parametrize('action,body', [
    ('configure', {'custom_snippet': 'file_server { root / }', 'deploy': True}),
    ('regenerate', {}), ('switch', {'proxy_type': 'traefik'})])
def test_only_an_admin_changes_the_proxy(client, server, action, body):
    answer = client.post(f'/api/v1/servers/{server.id}/proxy/{action}', json=body,
                         headers=headers_for(make_user(db, role='developer')))
    assert answer.status_code == 403
    assert db.session.get(ProxyStack, ProxyStack.query.one().id).custom_snippet == 'basic_auth SECRET'


def test_the_proxy_page_shows_others_only_their_own(client, auth_headers, server):
    dev = make_user(db, role='developer')
    make_application(db, name='mine', server_id=server.id, user_id=dev.id)
    make_application(db, name='theirs', server_id=server.id, user_id=make_user(db).id)
    base, headers = f'/api/v1/servers/{server.id}/proxy', headers_for(dev)
    for url in (base, f'{base}/ingress-audit', '/api/v1/servers/proxy/overview'):
        answer = client.get(url, headers=headers)
        assert answer.status_code == 200
        text = answer.get_data(as_text=True)
        assert 'SECRET' not in text and 'theirs' not in text and '/var/serverkit' not in text
    assert client.get(f'{base}/compose-preview', headers=headers).status_code == 403
    audit = client.get(f'{base}/ingress-audit', headers=headers).get_json()
    assert [row['name'] for row in audit['apps']] == ['mine'] and audit['app_count'] == 1
    assert client.get(base, headers=auth_headers).get_json()['custom_snippet'] == 'basic_auth SECRET'
    assert client.get(f'{base}/ingress-audit', headers=auth_headers).get_json()['app_count'] == 2


def test_only_an_admin_copies_a_host_folder(client, auth_headers, app, monkeypatch):
    from app.services.volume_service import VolumeError, VolumeService
    asked = []

    def convert(row, host_path, mount_path, name=None):
        asked.append(host_path)
        raise VolumeError('stop here')
    monkeypatch.setattr(VolumeService, 'convert_bind_mount', convert)
    dev = make_user(db, role='developer')
    row = make_application(db, user_id=dev.id)
    body = {'host_path': '/etc', 'mount_path': '/data'}
    url = f'/api/v1/apps/{row.id}/volumes/convert'
    assert client.post(url, json=body, headers=headers_for(dev)).status_code == 403
    assert asked == []
    assert client.post(url, json=body, headers=auth_headers).status_code == 400
    assert asked == ['/etc']


def test_a_private_link_is_not_part_of_the_panel():
    block = NginxService.PRIVATE_URL_LOCATION_TEMPLATE.format(slug='x', port=8001)
    policy = re.search(r'Content-Security-Policy "(sandbox[^"]*)" always;', block).group(1)
    assert 'allow-same-origin' not in policy and 'escape-sandbox' not in policy


@pytest.mark.parametrize('content,rewritten', [
    ('location /p/a/ { proxy_pass http://127.0.0.1:1/; }', True),
    ('location /p/a/ { proxy_pass http://127.0.0.1:1/; add_header x "sandbox"; }', False),
    ('location /p/ { return 404; }', False), (None, False)])
def test_private_links_from_an_older_version_are_rewritten(monkeypatch, content, rewritten):
    done = []
    monkeypatch.setattr(NginxService, 'get_private_url_config', classmethod(
        lambda cls: {'exists': content is not None, 'content': content}))
    monkeypatch.setattr(NginxService, 'regenerate_all_private_urls', classmethod(
        lambda cls: done.append(1) or {'success': True}))
    NginxService.refresh_private_urls()
    assert bool(done) is rewritten


def test_repair_takes_only_the_zip_that_was_installed(app, monkeypatch, tmp_path):
    monkeypatch.setattr(plugin_service, 'BACKEND_PLUGINS_DIR', str(tmp_path / 'b'))
    monkeypatch.setattr(plugin_service, 'FRONTEND_PLUGINS_DIR', str(tmp_path / 'f'))
    monkeypatch.setattr(plugin_service, 'list_builtin_extensions', lambda: [])
    row = InstalledPlugin(name='x', display_name='X', slug='x', version='1', has_backend=True,
                          status='active', source_type='url', source_url='https://example.com/x.zip')
    row.config = {'_source_sha256': 'a' * 64}
    db.session.add(row)
    db.session.commit()
    import io
    monkeypatch.setattr(plugin_service, '_download_zip', lambda url: io.BytesIO(b'something else'))
    monkeypatch.setattr(plugin_service, '_install_from_buffer',
                        lambda *a, **k: pytest.fail('installed a different zip'))
    plugin_service.repair_missing_plugins()
    db.session.refresh(row)
    assert row.status == 'error' and 'Checksum mismatch' in row.error_message


@pytest.mark.parametrize('start', [DockerService.create_container, DockerService.run_container])
def test_container_values_stay_off_the_command_line(monkeypatch, start):
    seen = {}
    monkeypatch.setattr(DockerService, 'run', staticmethod(
        lambda args, **kw: seen.update(args=args, env=kw.get('env')) or {'success': True, 'output': 'id'}))
    start('nginx', env={'DB_PASSWORD': 'hunter2'})
    assert 'hunter2' not in ' '.join(seen['args']) and 'DB_PASSWORD' in seen['args']
    assert seen['env']['DB_PASSWORD'] == 'hunter2'


def test_a_token_in_the_address_is_not_logged(client, caplog):
    import logging
    with caplog.at_level(logging.DEBUG):
        client.get('/api/v1/invitations/validate/tok-1234567890')
        client.post('/api/v1/deploy/webhook/1/tok-1234567890', data='x')
    assert 'tok-1234567890' not in '\n'.join(
        r.getMessage() for r in caplog.records if r.name.startswith('app'))


@pytest.mark.skipif(__import__('os').name == 'nt', reason='POSIX modes')
def test_settings_files_are_for_the_panel_only(tmp_path):
    from app.utils.config_store import load_json_config, save_json_config
    path = tmp_path / 'storage.json'
    save_json_config(str(path), {'secret_key': 'x'})
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    assert load_json_config(str(path), {}) == {'secret_key': 'x'}
    assert path.stat().st_mode & 0o777 == 0o600
