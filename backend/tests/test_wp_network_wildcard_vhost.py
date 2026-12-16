"""A subdomain WordPress network answers *.<network domain> (issue #286).

Every network site is <slug>.<host>, so the site's vhost has to carry the
wildcard. The vhost is rebuilt from rows on deploys, slot switches, drift
repair and restores, so the wildcard comes from the WordPressSite row
rather than from a hand edit that the next rebuild would drop.
"""
import pytest

from app import db
from app.models import Domain
from app.models.wordpress_site import WordPressSite
from factories import make_application
from app.services.nginx_service import NginxService
from app.services.site_domain_service import SiteDomainService

HOST = 'news.example.org'
OWN = (f'/etc/letsencrypt/live/{HOST}/fullchain.pem', f'/etc/letsencrypt/live/{HOST}/privkey.pem')
BASE = ('/etc/letsencrypt/live/example.org/fullchain.pem', '/etc/letsencrypt/live/example.org/privkey.pem')


@pytest.fixture
def network(app, monkeypatch):
    monkeypatch.setattr(SiteDomainService, 'covering_base', classmethod(lambda cls, h: None))
    application = make_application(db, name='newsnet', port=8044, app_type='wordpress')
    row = Domain(name=HOST, application_id=application.id, is_primary=True)
    site = WordPressSite(application_id=application.id, multisite=True,
                         multisite_mode='subdomain', network_domain=HOST)
    db.session.add_all([row, site])
    db.session.commit()
    yield application, row, site
    WordPressSite.query.filter_by(application_id=application.id).delete()
    Domain.query.filter_by(application_id=application.id).delete()
    db.session.delete(application)
    db.session.commit()


def _render(application):
    kwargs, reason = SiteDomainService.app_vhost_kwargs(application)
    assert reason is None
    rendered = NginxService.render_site_config(**kwargs)
    assert rendered['success'], rendered
    return kwargs, rendered['config']


def test_subdomain_network_answers_the_wildcard(network):
    kwargs, config = _render(network[0])
    assert kwargs['domains'] == [HOST, f'*.{HOST}']
    assert f'server_name {HOST} *.{HOST};' in config


@pytest.mark.parametrize('change', [
    {'multisite_mode': 'subdirectory'},   # sites are paths, no new hosts
    {'multisite': False},                 # rolled back / restored to one site
    {'network_domain': 'gone.example.org'},  # domain removed from the site
])
def test_no_wildcard_unless_a_live_subdomain_network(network, change):
    application, _row, site = network
    for key, value in change.items():
        setattr(site, key, value)
    db.session.commit()
    kwargs, config = _render(application)
    assert kwargs['domains'] == [HOST]
    assert '*.' not in config


def test_wildcard_shares_the_hosts_own_certificate(network):
    # The multisite setup issues <host> + *.<host> into the host's lineage.
    application, row, _site = network
    row.ssl_enabled, row.ssl_certificate_path, row.ssl_key_path = True, *OWN
    db.session.commit()
    kwargs, config = _render(application)
    assert (kwargs['ssl_cert'], kwargs['ssl_key']) == OWN
    assert 'cert_groups' not in kwargs
    assert f'ssl_certificate {OWN[0]};' in config and f'*.{HOST}' in config


def test_base_wildcard_never_claims_a_second_level(network, monkeypatch):
    # *.example.org covers news.example.org but not x.news.example.org, so
    # the network wildcard must not be served from it.
    application, _row, _site = network
    monkeypatch.setattr(SiteDomainService, 'covering_base', classmethod(lambda cls, h: 'example.org'))
    monkeypatch.setattr(SiteDomainService, 'https_enabled', classmethod(lambda cls, base=None: True))
    monkeypatch.setattr(SiteDomainService, 'wildcard_cert_paths', classmethod(lambda cls, base=None: BASE))
    kwargs, _config = _render(application)
    groups = {tuple(names): (cert, key) for names, cert, key in kwargs['cert_groups']}
    assert groups == {(HOST,): BASE, (f'*.{HOST}',): (None, None)}


def test_network_on_a_base_domain_uses_the_base_wildcard(app, monkeypatch):
    monkeypatch.setattr(SiteDomainService, 'covering_base', classmethod(lambda cls, h: 'example.org'))
    monkeypatch.setattr(SiteDomainService, 'https_enabled', classmethod(lambda cls, base=None: True))
    monkeypatch.setattr(SiteDomainService, 'wildcard_cert_paths', classmethod(lambda cls, base=None: BASE))
    row = Domain(name='example.org', is_primary=True)
    assert SiteDomainService.network_wildcard_cert('example.org', row) == BASE


@pytest.mark.parametrize('name', ['*.*.example.org', '*example.org', 'a.*.example.org', '*.', '*'])
def test_renderer_rejects_malformed_wildcards(name):
    rendered = NginxService.render_site_config('x', 'docker', [name], port=8000)
    assert rendered['success'] is False and 'Invalid domain' in rendered['error']


def test_renderer_accepts_one_leading_wildcard_label():
    rendered = NginxService.render_site_config('x', 'docker', ['*.example.org'], port=8000)
    assert rendered['success'], rendered
