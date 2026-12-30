"""Wildcard certificates are renewed by the panel, with the provider's
credentials: certbot's timer has none (the token file is deleted after issuance
and Route 53 keys only lived in that run's environment)."""
import os
from datetime import datetime, timedelta

import pytest

import app.services.advanced_ssl_service as advanced
import app.services.dns_cert_renewal_service as mod
import app.services.ssl_service as ssl_mod
from app.services.dns_cert_renewal_service import DnsCertRenewalService
from app.services.dns_provider_service import DNSProviderService
from app.services.nginx_service import NginxService
from app.services.notification_service import NotificationService
from app.services.ssl_service import SSLService
from subprocess_stub import FakeProc

OURS = ('authenticator = dns-cloudflare\n'
        'dns_cloudflare_credentials = /tmp/certbot-cloudflare-x1.ini\n')


class Host:
    """The host's certbot state behind every run_privileged seam."""

    def __init__(self):
        self.confs = {}
        self.days = {}
        self.renew = FakeProc(stdout='Congratulations, all renewals succeeded')
        self.calls = []
        self.token = None
        self.reloads = 0
        self.alerts = []

    def run(self, cmd, **kw):
        cmd = list(cmd)
        if cmd[0] == 'find':
            return FakeProc(stdout=''.join(f'{mod.RENEWAL_DIR}/{n}.conf\n' for n in self.confs))
        if cmd[0] == 'cat':
            name = cmd[1].rsplit('/', 1)[-1][:-len('.conf')]
            return (FakeProc(stdout=self.confs[name]) if name in self.confs
                    else FakeProc(returncode=1))
        if cmd[0] == 'openssl':
            days = self.days[cmd[cmd.index('-in') + 1].split('/')[-2]]
            if '-checkend' in cmd:
                return FakeProc(returncode=int(days <= 30))
            end = datetime.utcnow() + timedelta(days=days, hours=1)
            return FakeProc(stdout=end.strftime('notAfter=%b %d %H:%M:%S %Y GMT\n'))
        self.calls.append(cmd)
        named = [part.split('=', 1)[1] for part in cmd
                 if part.startswith('AWS_SHARED_CREDENTIALS_FILE=')]
        if '--dns-cloudflare-credentials' in cmd:
            named = [cmd[cmd.index('--dns-cloudflare-credentials') + 1]]
        for self.cred_path in named:
            with open(self.cred_path) as f:
                self.token = f.read()
        return self.renew


@pytest.fixture
def host(app, monkeypatch):
    h = Host()
    for m in (advanced, mod, ssl_mod):
        monkeypatch.setattr(m, 'run_privileged', h.run)
    monkeypatch.setattr(advanced.PackageManager, 'is_available', staticmethod(lambda: False))

    def reload():
        h.reloads += 1
        return {'success': True}
    monkeypatch.setattr(NginxService, 'reload', staticmethod(reload))
    monkeypatch.setattr(NotificationService, 'send_all', staticmethod(h.alerts.extend))
    return h


def _connect(monkeypatch, provider='cloudflare'):
    from app import db
    from app.models.email import DNSProviderConfig
    config = DNSProviderConfig(name='dns', provider=provider, api_key='KEY', api_secret='SECRET')
    db.session.add(config)
    db.session.commit()
    monkeypatch.setattr(DNSProviderService, 'list_zones', classmethod(
        lambda cls, _id: {'success': True, 'zones': [{'name': 'example.com'}]}))
    return config


def test_due_cloudflare_cert_renews_with_the_connected_token(host, monkeypatch):
    _connect(monkeypatch)
    host.confs['net.example.com'] = OURS
    host.days['net.example.com'] = 25

    assert DnsCertRenewalService.sweep() == {'renewed': ['net.example.com'], 'failed': {}}

    cmd, = host.calls
    assert cmd[cmd.index('--cert-name') + 1] == 'net.example.com'
    assert '--no-random-sleep-on-renew' in cmd
    assert host.token == 'dns_cloudflare_api_token = KEY\n'
    assert not os.path.exists(host.cred_path), 'token left on disk'
    assert host.reloads == 1, 'nginx still serves the old certificate'


def test_due_route53_cert_renews_with_keys_off_the_command_line(host, monkeypatch):
    _connect(monkeypatch, 'route53')
    host.confs['example.com'] = 'authenticator = dns-route53\n'
    host.days['example.com'] = 25

    assert DnsCertRenewalService.sweep()['renewed'] == ['example.com']
    assert host.token == ('[default]\naws_access_key_id = KEY\n'
                          'aws_secret_access_key = SECRET\n')
    assert host.calls[0][0] == 'env' and 'SECRET' not in ' '.join(host.calls[0]).replace(
        'AWS_SECRET_ACCESS_KEY', '')
    assert not os.path.exists(host.cred_path), 'keys left on disk'


def test_base_domain_uses_the_provider_it_was_set_up_with(host, monkeypatch):
    from app import db
    from app.models.site_base_domain import SiteBaseDomain
    config = _connect(monkeypatch)
    db.session.add(SiteBaseDomain(domain='example.com', dns_provider_config_id=config.id))
    db.session.commit()
    monkeypatch.setattr(DNSProviderService, 'find_zone_for_domain', classmethod(
        lambda cls, d: pytest.fail('no zone lookup needed')))
    assert DnsCertRenewalService.config_for('example.com').id == config.id


def test_certs_that_are_not_ours_or_not_due_are_left_alone(host, monkeypatch):
    _connect(monkeypatch)
    host.confs = {
        'http.example.com': 'authenticator = nginx\n',
        'own.example.com': ('authenticator = dns-cloudflare\n'
                            'dns_cloudflare_credentials = /root/cf.ini\n'),
        'fresh.example.com': OURS,
    }
    host.days = {'http.example.com': 5, 'own.example.com': 5, 'fresh.example.com': 60}

    assert DnsCertRenewalService.sweep() is None
    assert host.calls == []


def test_a_renewal_certbot_skips_does_not_reload_nginx(host, monkeypatch):
    _connect(monkeypatch)
    host.confs['example.com'] = OURS
    host.days['example.com'] = 29
    host.renew = FakeProc(stdout='Certificate not yet due for renewal\n'
                                 'No renewals were attempted.\n')
    assert DnsCertRenewalService.sweep() is None
    assert host.reloads == 0


@pytest.mark.parametrize('days,alerts', [(25, 0), (20, 1), (-2, 1)])
def test_a_failed_renewal_alerts_once_expiry_is_near(host, monkeypatch, days, alerts):
    _connect(monkeypatch)
    host.confs['example.com'] = OURS
    host.days['example.com'] = days
    host.renew = FakeProc(returncode=1, stderr='Invalid API token')

    assert DnsCertRenewalService.sweep()['failed'] == {'example.com': 'Invalid API token'}
    assert len(host.alerts) == alerts
    assert not os.path.exists(host.cred_path)


def test_no_connected_provider_says_what_to_do(host):
    host.confs['example.com'] = OURS
    host.days['example.com'] = 10

    DnsCertRenewalService.sweep()
    assert host.calls == []
    assert 'Connect one' in host.alerts[0]['message']


def test_renew_now_takes_the_dns_route(host, monkeypatch):
    _connect(monkeypatch)
    host.confs['example.com'] = OURS
    assert SSLService.renew_certificate('example.com')['success'] is True
    assert '--dns-cloudflare' in host.calls[0]


def test_renew_all_reports_a_dns_failure(host):
    host.confs['example.com'] = OURS
    host.days['example.com'] = 25
    result = SSLService.renew_certificate()
    assert result['success'] is False
    assert 'example.com' in result['error']
    assert len(host.calls) == 1, 'the other certificates must still be renewed'


def test_typed_credentials_warn_that_nothing_will_renew_it(host, client, auth_headers, monkeypatch):
    body = {'domain': 'example.com', 'dns_provider': 'cloudflare',
            'credentials': {'api_token': 'typed'}}
    res = client.post('/api/v1/ssl/wildcard', json=body, headers=auth_headers)
    assert res.status_code == 200
    assert 'will not renew automatically' in res.get_json()['warning']
    assert 'typed' in host.token

    _connect(monkeypatch)
    res = client.post('/api/v1/ssl/wildcard', json=body, headers=auth_headers)
    assert 'warning' not in res.get_json()
