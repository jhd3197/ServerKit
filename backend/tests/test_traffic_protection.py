"""Real render pipeline. Host files, local HEADs and reloads are doubles."""
from unittest.mock import Mock

import pytest

from app import db
from factories import make_application
from app.services import deploy_settings, traffic_protection_service as protection
from app.services.nginx.traffic import validate
from app.services.nginx_service import NginxService as N
from app.services.site_domain_service import SiteDomainService as Sites

OBSERVE = {'mode': 'observe', 'prefix': '/store', 'probe_path': '/checkout'}


def test_cert_groups_share_one_pair_of_zones_and_keep_special_locations():
    kwargs = dict(name='shop', app_type='docker', domains=['a.example.test'], port=8008,
                  wordpress_protection=True, micro_cache=True, immutable_assets=True,
                  cert_groups=[(['a.example.test'], '/etc/a.crt', '/etc/a.key'),
                               (['b.example.test'], None, None)])
    plain = N.render_site_config(**kwargs)['config']
    assert N.render_site_config(**kwargs, traffic_protection={'mode': 'off'})['config'] == plain
    text = N.render_site_config(**kwargs, traffic_protection=OBSERVE)['config']
    assert text.count('limit_req_zone ') == text.count('limit_conn_zone ') == 1
    assert text.count('limit_req_dry_run on;') == text.count('limit_conn_dry_run on;') == 2
    assert text.count('limit_req zone=serverkit_wp_login') == 2
    assert text.count('proxy_cache_bypass $sk_skip_cache') == 2
    assert text.count('limit_conn_status 503;') == 2
    assert 'lr=$limit_req_status lc=$limit_conn_status tg=' in text
    assert text.count('log_format ') == 1
    assert 'limit_conn ' not in text.split('location = /wp-login.php')[1].split('location / {')[0]
    assert not N.render_site_config(**dict(kwargs, app_type='static', wordpress_protection=False,
                                          root_path='/srv/site'), traffic_protection=OBSERVE)['success']


@pytest.mark.parametrize('changes', [
    {'prefix': '/foo;'}, {'prefix': '//'}, {'rate': True}, {'rate': '1'},
    {'probe_path': 'https://example.test'}, {'concurrency': 0}, {'burst': 2001},
    {'mode': 'automatic'}, {'raw': 'invalid'},
])
def test_only_bounded_literal_inputs(changes):
    with pytest.raises(ValueError):
        validate(dict(OBSERVE, **changes))


@pytest.fixture
def site(app, auth_headers, tmp_path, monkeypatch):
    service = make_application(db, name='shop', app_type='docker', user_id=1, port=8101,
                               deploy_settings='{"keep_images": 5}')
    monkeypatch.setattr(N, 'SITES_AVAILABLE', str(tmp_path))
    monkeypatch.setattr(N, 'SITES_ENABLED', str(tmp_path))
    monkeypatch.setattr(Sites, 'app_vhost_kwargs', lambda row: Sites._vhost_create_kwargs(
        row, ['shop.example.test'], None, None))
    path = tmp_path / service.name
    path.write_text(N.render_site_config(**Sites.app_vhost_kwargs(service)[0])['config'])
    monkeypatch.setattr(N, 'read_vhost', lambda name: path.read_text())
    monkeypatch.setattr(protection, '_probe', Mock(return_value=200))
    monkeypatch.setattr(protection, '_wait_for_reload', Mock())

    def write(name, text, expected_current):
        assert expected_current == path.read_text()
        path.write_text(text)
        return {'success': True}

    monkeypatch.setattr(N, 'write_vhost', write)
    return service, path, f'/api/v1/apps/{service.id}/traffic-protection'


def test_observe_enforce_and_detach_restore_exact_config(site, client, auth_headers):
    row, path, url = site
    original = path.read_text()
    assert client.get(url, headers=auth_headers).json['available']
    enforce = dict(OBSERVE, mode='enforce')
    with pytest.raises(ValueError, match='Observe'):
        protection.preview(row, enforce)
    for policy in (OBSERVE, enforce, {'mode': 'off'}):
        response = client.post(url + '/preview', json={'policy': policy}, headers=auth_headers)
        assert response.status_code == 200, response.json
        plan = response.json
        assert plan['changed'] and plan['diff']
        assert client.put(url, json={'policy': policy, 'digest': 'stale'},
                          headers=auth_headers).status_code == 409
        result = client.put(url, json=plan, headers=auth_headers)
        assert result.status_code == 200, result.json
        assert protection.describe(row)['policy']['mode'] == policy['mode']
        assert deploy_settings.get(row, 'keep_images') == 5
        events = deploy_settings.get(row, 'traffic_activations')
        assert events[-1]['mode'] == policy['mode']
        assert events[-1]['revision'] == protection.signal(row.name, plan['policy'])[1]
        assert len(events) == (1 if policy['mode'] == 'observe' else 2)
        if len(events) == 2:
            assert events[0]['until'] <= events[1]['since']
        if policy['mode'] == 'enforce':
            assert 'limit_req_dry_run off;' in path.read_text()
    assert original == path.read_text()


def test_site_edits_or_unmanaged_sites_cannot_be_overwritten(site):
    row, path, _ = site
    plan = protection.preview(row, OBSERVE)
    path.write_text('handwritten')
    assert protection.apply(row, OBSERVE, plan['digest'])[1] == 409
    assert path.read_text() == 'handwritten'
    row.server_id = 8
    assert not protection.describe(row)['available']


def test_failure_after_reload_rolls_back_file_and_settings(site, monkeypatch):
    row, path, _ = site
    original = path.read_text()
    plan = protection.preview(row, OBSERVE)
    monkeypatch.setattr(protection, '_probe', Mock(side_effect=[200, ValueError('HTTP 503')]))
    result, status = protection.apply(row, OBSERVE, plan['digest'])
    assert status == 502 and result['restored']
    assert original == path.read_text()
    assert deploy_settings.get(row, 'traffic_protection') is None
    assert deploy_settings.get(row, 'traffic_activations') is None


def test_failed_reload_does_not_persist_policy(site, monkeypatch):
    row, path, _ = site
    plan = protection.preview(row, OBSERVE)
    monkeypatch.setattr(N, 'write_vhost', Mock(return_value={'success': False, 'error': 'bad config'}))
    result, status = protection.apply(row, OBSERVE, plan['digest'])
    assert status == 409 and result['error'] == 'bad config'
    assert deploy_settings.get(row, 'traffic_protection') is None


def test_reload_waits_until_the_new_worker_answers(monkeypatch):
    policy = validate(OBSERVE)
    _, signature = protection.signal('shop', policy)
    head = Mock(side_effect=[(204, 'old'), (204, signature), (204, signature), (404, None)])
    monkeypatch.setattr(protection, '_head', head)
    monkeypatch.setattr(protection.time, 'sleep', lambda _: None)
    protection._wait_for_reload({'name': 'shop'}, policy)
    assert head.call_count == 2
    protection._wait_for_reload({'name': 'shop'}, validate({'mode': 'off'}))
    assert head.call_count == 4
