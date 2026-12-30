"""Values that reach nginx config, and who may claim a hostname.

The panel writes and reloads nginx as root, so an app's port or PHP version is
config text, and a vhost for a name somebody else owns takes over its visitors.
"""
import pytest

from app import db
from app.exceptions import ValidationError
from app.models.application_preview import ApplicationPreview
from app.models.domain import Domain
from app.services.nginx.rendering import render_site_config
from app.services.nginx_service import NginxService
from app.services.site_domain_service import SiteDomainService
from app.utils.vhost_values import valid_php_version, valid_port

from factories import headers_for, make_application, make_user

BREAKOUT = '80; } } server { listen 80; return 200 "mine"; } #'
BAD_PORTS = [BREAKOUT, '80\n', '0', 0, -1, 65536, True, 8080.5, '8080;', ['80'], '٨٠']


@pytest.mark.parametrize('value', [v for v in BAD_PORTS if v != '80\n'])
def test_ports_are_numbers(app, value):
    assert valid_port(value) is None
    with pytest.raises(ValidationError):
        make_application(db, port=value)


@pytest.mark.parametrize('value,expected', [(8080, 8080), ('8080', 8080), (None, None), ('', None)])
def test_good_ports_are_kept_as_numbers(app, value, expected):
    assert make_application(db, port=value).port == expected


@pytest.mark.parametrize('value', ['8.2-fpm.sock; #', '8', '8.2\n', '../x', BREAKOUT])
def test_php_versions_look_like_versions(app, value):
    assert not valid_php_version(value)
    with pytest.raises(ValidationError):
        make_application(db, app_type='php', php_version=value)


@pytest.mark.parametrize('field,value', [('port', BREAKOUT), ('php_version', BREAKOUT)])
def test_the_api_answers_400(client, field, value):
    owner = make_user(db, role='developer')
    app_id = make_application(db, user_id=owner.id, port=8080).id
    body = {'name': 'x', 'app_type': 'docker', field: value}
    assert client.post('/api/v1/apps', json=body, headers=headers_for(owner)).status_code == 400
    assert client.put(f'/api/v1/apps/{app_id}', json={field: value},
                      headers=headers_for(owner)).status_code == 400


@pytest.mark.parametrize('app_type,extra', [
    ('docker', {'port': BREAKOUT}), ('python', {'port': BREAKOUT, 'root_path': '/srv/x'}),
    ('php', {'php_version': BREAKOUT, 'root_path': '/srv/x'}),
    ('remote', {'upstream': '10.0.0.1:80; } #'}), ('docker', {'port': 80, 'domains': ['a.test\n']}),
])
def test_the_renderer_refuses_text_saved_before_the_check(app_type, extra):
    result = render_site_config(name='x', app_type=app_type,
                                domains=extra.pop('domains', ['a.test']), **extra)
    assert result['success'] is False


def test_private_urls_skip_a_port_saved_before_the_check(app, monkeypatch, tmp_path):
    from sqlalchemy import text
    from app.services import nginx_service
    row = make_application(db, port=8080, private_slug='mine', private_url_enabled=True)
    good = make_application(db, name='good', port=8081, private_slug='good', private_url_enabled=True)
    assert good.id
    db.session.execute(text('UPDATE applications SET port = :p WHERE id = :i'),
                       {'p': BREAKOUT, 'i': row.id})
    db.session.commit()
    written = []
    monkeypatch.setattr(nginx_service, 'write_privileged_file',
                        lambda path, body, **k: written.append(body) or {'success': True})
    monkeypatch.setattr(NginxService, '_ensure_locations_dir', classmethod(lambda cls: None))
    monkeypatch.setattr(NginxService, '_remove_legacy_site', classmethod(lambda cls, name: None))
    monkeypatch.setattr(NginxService, 'reload', classmethod(lambda cls: {'success': True}))
    assert NginxService.regenerate_all_private_urls()['success']
    assert 'return 200' not in written[0]
    assert '127.0.0.1:8081' in written[0]


# --- who may claim a hostname --------------------------------------------

@pytest.fixture
def panel_host(monkeypatch):
    monkeypatch.setattr(SiteDomainService, 'panel_host',
                        classmethod(lambda cls: 'panel.example.com'))


def test_a_hostname_belongs_to_whoever_uses_it(app, panel_host):
    mine, theirs = make_application(db, name='mine'), make_application(db, name='theirs')
    db.session.add(Domain(name='shop.example.com', application_id=theirs.id))
    db.session.add(ApplicationPreview(application_id=theirs.id, branch='b', pr_number=1,
                                      domain='pr-1.example.com', status='running'))
    db.session.commit()
    taken = SiteDomainService.hostname_taken
    for host in ('panel.example.com', 'PANEL.example.com.', 'shop.example.com', 'Shop.Example.com',
                 'pr-1.example.com'):
        assert taken(host, application_id=mine.id), host
    for host in ('shop.example.com', 'pr-1.example.com'):
        assert not taken(host, application_id=theirs.id), host
    assert not taken('free.example.com')


def test_a_service_cannot_take_the_panel_hostname(client, panel_host):
    owner = make_user(db, role='developer')
    app_id = make_application(db, user_id=owner.id, port=8080).id
    response = client.post('/api/v1/domains', headers=headers_for(owner),
                           json={'name': 'panel.example.com', 'application_id': app_id})
    assert response.status_code == 409
    assert Domain.query.count() == 0
