"""Renewal for certificates validated over DNS-01 (wildcards).

``certbot renew`` — and so certbot's own timer — cannot renew these. certbot
only remembers *where* the credentials were: ServerKit deletes the Cloudflare
token file as soon as a run ends, and Route 53 keys only ever exist in the
environment of that one run. So the panel renews them, handing certbot the
connected DNS provider's current (encrypted at rest) credentials each time.
That keeps tokens off the disk, follows a rotated token, and works for
certificates issued before this existed.
"""
import logging
import re
from datetime import datetime

from app.services.advanced_ssl_service import AdvancedSSLService
from app.services.nginx_service import _validate_domain
from app.utils.system import run_privileged

logger = logging.getLogger(__name__)

RENEWAL_DIR = '/etc/letsencrypt/renewal'
# certbot renews a 90-day certificate from 30 days out. Failures stay quiet for
# the first days (another certbot may hold the lock, an API may be down).
NOTIFY_DAYS = 21

_AUTHENTICATOR = re.compile(r'^authenticator\s*=\s*dns-(cloudflare|route53)\s*$', re.M)
_CF_CREDENTIALS = re.compile(r'^dns_cloudflare_credentials\s*=\s*(\S+)\s*$', re.M)


class DnsCertRenewalService:

    @classmethod
    def provider_for(cls, name):
        """DNS plugin ('cloudflare' / 'route53') this certificate needs the
        panel to renew it with, or None when certbot can do it alone."""
        if not _validate_domain(name):
            return None
        result = run_privileged(['cat', f'{RENEWAL_DIR}/{name}.conf'])
        if result.returncode != 0:
            return None
        match = _AUTHENTICATOR.search(result.stdout or '')
        if not match:
            return None
        if match.group(1) == 'cloudflare':
            # A credentials file that isn't one of ours belongs to the
            # operator and is still there: leave that certificate to certbot.
            path = _CF_CREDENTIALS.search(result.stdout)
            if path and not path.group(1).rsplit('/', 1)[-1].startswith('certbot-cloudflare'):
                return None
        return match.group(1)

    @classmethod
    def names(cls):
        """Certificates on this host that the panel has to renew."""
        result = run_privileged(
            ['find', RENEWAL_DIR, '-maxdepth', '1', '-name', '*.conf'])
        # A host without certbot has no such directory, and nothing to renew.
        names = [line.strip().rsplit('/', 1)[-1][:-len('.conf')]
                 for line in (result.stdout or '').splitlines() if line.strip()]
        return [n for n in sorted(names) if cls.provider_for(n)]

    @classmethod
    def config_for(cls, name):
        """The connected DNS provider that can validate ``name``, or None."""
        from app.models.email import DNSProviderConfig
        from app.services.dns_provider_service import DNSProviderService
        from app.services.site_base_domain_service import SiteBaseDomainService
        from app.services.sites_https_service import SitesHttpsService

        usable = SitesHttpsService.WILDCARD_PROVIDERS
        row = SiteBaseDomainService.get(name)
        if row and row.dns_provider_config_id:
            config = DNSProviderConfig.query.get(row.dns_provider_config_id)
            if config and config.provider in usable:
                return config
        config, _zone = DNSProviderService.find_zone_for_domain(name)
        return config if config and config.provider in usable else None

    @classmethod
    def renew(cls, name):
        """Renew one certificate if certbot considers it due."""
        from app.services.sites_https_service import SitesHttpsService

        config = cls.config_for(name)
        if not config:
            error = (f'{name} is validated over DNS, and no connected Cloudflare or '
                     'Route 53 account manages it. Connect one, then renew again.')
            return {'success': False, 'error': error, 'message': error}

        result = AdvancedSSLService.renew_dns_cert(
            name, config.provider, SitesHttpsService.certbot_credentials(config))
        if result['success'] and result['renewed']:
            cls._reload_nginx(name)
        return result

    @staticmethod
    def _reload_nginx(name):
        # nginx keeps serving the old certificate until it is told to re-read.
        from app.services.nginx_service import NginxService
        reload = NginxService.reload()
        if not reload.get('success'):
            logger.error('%s was renewed but nginx did not reload: %s',
                         name, reload.get('error') or reload.get('message'))

    @staticmethod
    def days_left(name):
        """Days until expiry, or None when the certificate can't be read."""
        from app.services.ssl_service import SSLService
        expiry = SSLService.check_expiry(name).get('expiry_date')
        try:
            return (datetime.strptime(expiry, '%b %d %H:%M:%S %Y %Z')
                    - datetime.utcnow()).days
        except (TypeError, ValueError):
            return None

    @classmethod
    def sweep(cls):
        """Renew every due certificate; tell admins about ones running out."""
        renewed, failed = [], {}
        for name in cls.names():
            days = cls.days_left(name)
            if days is not None and days > 30:
                continue
            try:
                result = cls.renew(name)
            except Exception as e:
                logger.exception('Renewing %s failed', name)
                result = {'success': False, 'error': str(e)}
            if result['success']:
                if result['renewed']:
                    renewed.append(name)
                continue
            failed[name] = result['error']
            logger.error('Could not renew %s: %s', name, result['error'])
            if days is None or days <= NOTIFY_DAYS:
                cls._notify(name, days, result['error'])
        return {'renewed': renewed, 'failed': failed} if renewed or failed else None

    @staticmethod
    def _notify(name, days, error):
        from app.services.notification_service import NotificationService
        if days is None:
            when = 'has an unknown expiry date'
        elif days < 0:
            when = 'has expired'
        else:
            when = f"expires in {days} day{'' if days == 1 else 's'}"
        try:
            NotificationService.send_all([{
                'type': 'ssl_renewal',
                'severity': 'critical' if days is None or days <= 7 else 'warning',
                'message': f'The certificate for {name} {when} and could not be renewed: {error}',
                'value': name,
                'threshold': str(days),
            }])
        except Exception as e:
            logger.warning('SSL renewal notification failed: %s', e)
