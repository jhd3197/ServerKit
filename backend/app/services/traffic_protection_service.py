"""Preview, apply and undo a local site's anonymous traffic limits."""
import difflib
import hashlib
import http.client
import json
import os
import socket
import time
from datetime import datetime

from app import db
from app.services import deploy_settings
from app.services.deploy_lock import deploy_lock, DeployLockTimeout
from app.services.nginx.traffic import BOUNDS, DEFAULTS, PROXIED, signal, validate
from app.services.nginx_service import NginxService
from app.services.site_domain_service import SiteDomainService


def _site(app):
    if app.server_id or app.app_type not in (*PROXIED, 'wordpress'):
        raise ValueError('Traffic protection requires a local HTTP proxy.')
    if NginxService._invalid_site_name(app.name):
        raise ValueError('Invalid site name.')
    kwargs, reason = SiteDomainService.app_vhost_kwargs(app)
    if not kwargs:
        raise ValueError(reason or 'Publish a domain on this server before attaching protection.')
    available = os.path.join(NginxService.SITES_AVAILABLE, app.name)
    enabled = os.path.join(NginxService.SITES_ENABLED, app.name)
    try:
        active = os.path.samefile(available, enabled) and not os.path.islink(available)
    except OSError:
        active = False
    if not active:
        raise ValueError('This site needs an enabled, panel-managed nginx configuration.')
    rendered = NginxService.render_site_config(**kwargs)
    actual = NginxService.read_vhost(app.name)
    if not actual or actual != rendered.get('config'):
        raise ValueError('The live nginx file differs from the managed configuration. Review drift first.')
    return kwargs, actual


def _current(app):
    return deploy_settings.get(app, 'traffic_protection') or dict(DEFAULTS)


def _record_activation(app, previous, policy, started):
    """Retain two verified activations. The reload interval belongs to neither."""
    history = deploy_settings.get(app, 'traffic_activations') or []
    prior = history[-1] if isinstance(history, list) and history else None
    events = []
    if isinstance(prior, dict) and prior.get('revision') == signal(app.name, previous)[1]:
        events.append({**prior, 'until': started.isoformat()})
    events.append({'revision': signal(app.name, policy)[1], 'mode': policy['mode'],
                   'since': datetime.utcnow().isoformat()})
    deploy_settings.set_internal(app, 'traffic_activations', events)


def describe(app):
    try:
        _site(app)
        reason = None
    except ValueError as exc:
        reason = str(exc)
    return {'available': reason is None, 'reason': reason, 'policy': _current(app),
            'bounds': BOUNDS, 'version': 1}


def _plan(app, policy):
    policy = validate(policy)
    kwargs, before = _site(app)
    previous = _current(app)
    if policy['mode'] == 'enforce' and previous not in (policy, dict(policy, mode='observe')):
        raise ValueError('Observe these exact limits on this site before enforcing them.')
    kwargs['traffic_protection'] = policy
    result = NginxService.render_site_config(**kwargs)
    if not result.get('success'):
        raise ValueError(result['error'])
    after = result['config']
    content = json.dumps([app.id, previous, before, policy, after], sort_keys=True).encode()
    return policy, kwargs, before, after, hashlib.sha256(content).hexdigest()


def preview(app, policy):
    clean, _, before, after, digest = _plan(app, policy)
    # Only show changed lines of the generated file. Never disclose user
    # edits, certificates or arbitrary third-party configuration in a diff.
    diff = ''.join(difflib.unified_diff(
        before.splitlines(True), after.splitlines(True), 'active', 'proposed', n=0))
    return {'policy': clean, 'digest': digest, 'diff': diff, 'changed': before != after}


def _head(kwargs, path):
    """Check a safe HEAD on the first vhost locally, preserving Host and TLS SNI."""
    host = kwargs['domains'][0]
    groups = kwargs.get('cert_groups') or []
    tls = bool(groups[0][1] if groups else kwargs.get('ssl_cert'))
    connection = (http.client.HTTPSConnection if tls else http.client.HTTPConnection)(
        host, 443 if tls else 80, timeout=4)
    # Never resolve a domain or follow redirects outside the local proxy.
    connection._create_connection = lambda address, *args, **kw: socket.create_connection(
        ('127.0.0.1', address[1]), timeout=4)
    try:
        connection.request('HEAD', path, headers={'Connection': 'close'})
        response = connection.getresponse()
        return response.status, response.getheader('X-ServerKit-Traffic')
    finally:
        connection.close()


def _probe(kwargs, path):
    status, _ = _head(kwargs, path)
    if not 200 <= status < 400:
        raise ValueError(f'The local check returned HTTP {status}.')
    return status


def _wait_for_reload(kwargs, policy):
    path, token = signal(kwargs['name'], policy)
    deadline = time.monotonic() + 6
    while True:
        try:
            status, active = _head(kwargs, path)
            if policy['mode'] == 'off':
                if active is None:
                    return
            elif status == 204 and active == token:
                return
        except (OSError, http.client.HTTPException):
            pass
        if time.monotonic() >= deadline:
            raise ValueError('Nginx did not confirm the expected policy after reload.')
        time.sleep(0.15)


def apply(app, policy, digest):
    """Serialize with deploys and save the policy only after nginx accepts it."""
    try:
        with deploy_lock(app.id, 'traffic protection', timeout=5):
            db.session.refresh(app)
            clean, kwargs, before, after, expected = _plan(app, policy)
            if not digest or digest != expected:
                return {'error': 'Preview this policy again. The site or limits changed.'}, 409
            if before == after:
                return {'success': True, 'policy': clean}, 200
            previous = _current(app)
            enabling = clean['mode'] != 'off'
            if enabling:
                _probe(kwargs, clean['probe_path'])
            started = datetime.utcnow()
            written = NginxService.write_vhost(app.name, after, expected_current=before)
            if not written.get('success'):
                return {'error': written.get('error') or 'Nginx rejected this configuration.'}, 409
            try:
                _wait_for_reload(kwargs, clean)
                status = _probe(kwargs, clean['probe_path']) if enabling else None
                _record_activation(app, previous, clean, started)
                deploy_settings.set_internal(app, 'traffic_protection', clean if enabling else None)
                db.session.commit()
            except Exception as exc:
                db.session.rollback()
                try:
                    rollback = NginxService.write_vhost(app.name, before, expected_current=after)
                    if rollback.get('success'):
                        _wait_for_reload(kwargs, previous)
                except Exception:
                    rollback = {'success': False}
                restored = bool(rollback.get('success'))
                message = (str(exc) if isinstance(exc, ValueError)
                           else 'The verification or settings save failed.')
                return {'error': message + (' Previous configuration restored.' if restored
                                            else ' Rollback failed. Check the active site immediately.'),
                        'restored': restored}, 502
            return {'success': True, 'policy': clean, 'probe_status': status}, 200
    except (ValueError, DeployLockTimeout) as exc:
        return {'error': str(exc)}, 409
    except (OSError, http.client.HTTPException):
        return {'error': 'The local site check failed before applying protection.'}, 502
