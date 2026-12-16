"""Resolve template endpoint hints and verify Compose startup on the target."""
import http.client
import re
import time

from app.services import health_gate
from app.services.container_status_service import _health_from_status
from app.services.docker_service import DockerService


def _endpoint(template):
    if 'endpoint' in template:
        hint = template['endpoint']
        if not isinstance(hint, dict) or not all(isinstance(hint.get(k), str) and hint[k]
                                                 for k in ('service', 'protocol', 'port_var')):
            raise ValueError('An endpoint requires service, protocol and port_var')
        return hint

    # Existing catalogs name their published ports through the template variables.
    variables = template.get('variables') or {}
    if isinstance(variables, list):
        variables = {v.get('name'): v for v in variables if isinstance(v, dict)}
    if template.get('engine'):
        return {'port_var': template['engine'].get('port_var', 'PORT'), 'protocol': 'tcp'}
    for name, protocol in (('HTTP_PORT', 'http'), ('WEB_PORT', 'http'), ('UI_PORT', 'http'),
                           ('HTTPS_PORT', 'https'), ('PORT', 'tcp')):
        if name in variables:
            if name == 'PORT' and (template.get('auto_domain') or any(
                    p.get('protocol') == 'http' for p in template.get('ports') or []
                    if isinstance(p, dict))):
                protocol = 'http'
            return {'port_var': name, 'protocol': protocol}
    return {}


def web_endpoint(template):
    """The managed Nginx vhost currently proxies HTTP upstreams only."""
    try:
        return _endpoint(template).get('protocol') == 'http'
    except ValueError:
        return False


def fixed_host_listener(template):
    """Return the endpoint variable when host networking cannot remap it.

    Home Assistant and Plex declare a UI port for the panel, but the
    container listens directly on the host. Leave configurable listeners
    alone when the recipe actually passes the setting into the container.
    """
    services = (template.get('compose') or {}).get('services') or {}
    if not any(s.get('network_mode') == 'host' for s in services.values()):
        return None
    endpoint = _endpoint(template)
    target = endpoint.get('service')
    if not target and len(services) == 1:
        target = next(iter(services))
    key = endpoint.get('port_var')
    if not key or services.get(target, {}).get('network_mode') != 'host':
        return None
    token = '${' + key
    if token in str(services[target]) or token in str(template.get('files', [])):
        return None
    return key


def readiness_spec(template, variables):
    """Freeze a non-secret probe in the job so retries use the same target."""
    endpoint = _endpoint(template)
    services = (template.get('compose') or {}).get('services') or {}
    jobs = set(template.get('one_shot_services') or [])
    for name, service in services.items():
        if str(service.get('restart', '')).lower() == 'no':
            jobs.add(name)
        deps = service.get('depends_on')
        if isinstance(deps, dict):
            jobs.update(dep for dep, spec in deps.items() if isinstance(spec, dict)
                        and spec.get('condition') == 'service_completed_successfully')
    if jobs - services.keys():
        raise ValueError('Unknown one-shot service in template')
    required = [name for name, spec in services.items() if not spec.get('profiles')]
    daemons = [name for name in required if name not in jobs]
    key = endpoint.get('port_var')
    protocol = endpoint.get('protocol')
    if endpoint and protocol not in ('http', 'https', 'tcp'):
        raise ValueError('Endpoint protocol must be http, https or tcp')
    port = int(variables.get(key) or 0) if key else None
    if key and not 1 <= port <= 65535:
        raise ValueError(f'Endpoint port variable {key} is missing or invalid')
    primary = endpoint.get('service')
    if not primary:
        primary = next((s for s in daemons if key and '${' + key + '}' in
                        str(services[s].get('ports', []))), next(iter(daemons), None))
    if primary not in daemons:
        raise ValueError('The template requires a primary long-running Compose service')
    timeout = endpoint.get('timeout', 120)
    if type(timeout) is not int or not 1 <= timeout <= 900:
        raise ValueError('Endpoint timeout must be between 1 and 900 seconds')
    path = endpoint.get('path', '/')
    if not isinstance(path, str) or not path.startswith('/') or path.startswith('//') or len(path) > 255:
        raise ValueError('Endpoint path must be a relative HTTP path starting with /')
    return {'service': primary, 'services': required, 'one_shot_services': sorted(jobs),
            'protocol': protocol, 'port': port, 'path': path, 'timeout': timeout}


def _probe(spec):
    port = spec['port']
    if spec['protocol'] == 'tcp':
        return DockerService.check_port_accessible(port).get('accessible'), f'TCP port {port}'
    # Check only the local listener. A 3xx is an answer, never follow it to
    # a different host or through a vhost that has not been published yet.
    connection = (http.client.HTTPSConnection if spec['protocol'] == 'https'
                  else http.client.HTTPConnection)('127.0.0.1', port, timeout=3)
    try:
        connection.request('GET', spec['path'])
        status = connection.getresponse().status
        return health_gate.status_passes(status), f'HTTP {status}'
    except (OSError, http.client.HTTPException) as exc:
        return False, str(exc)
    finally:
        connection.close()


def _containers_ready(spec, rows):
    if rows is None:
        raise RuntimeError('Compose could not report container states')
    missing = set(spec['services'])
    primary_healthy = False
    waiting = []
    for row in rows or []:
        # The Go agent returns lower-case keys and embeds health in Status.
        row = {key.lower(): value for key, value in row.items()}
        name = row.get('service')
        if name not in spec['services']:
            continue
        missing.discard(name)
        state = row.get('state', '').lower()
        status = row.get('status') or ''
        health = row.get('health') or _health_from_status(status)
        if name in spec['one_shot_services']:
            if state == 'exited':
                code = row.get('exitcode')
                if code is None and (match := re.search(r'Exited \((\d+)\)', status, re.I)):
                    code = match.group(1)
                if str(code) != '0':
                    raise RuntimeError(f'One-shot service {name} failed (exit {code})')
                continue
        elif state == 'running' and health not in ('unhealthy', 'starting'):
            if name == spec['service']:
                primary_healthy = health == 'healthy'
            continue
        if state in ('dead', 'exited', 'paused', 'stopped') or health == 'unhealthy':
            raise RuntimeError(f'{name} is {health or state}')
        waiting.append(name)
    pending = sorted(missing.union(waiting))
    return (f"waiting for {', '.join(pending)}" if pending else None), primary_healthy


def wait_for_readiness(spec, containers, *, remote=False):
    """A remote agent can report container health but cannot probe host ports."""
    deadline = time.monotonic() + spec['timeout']
    while True:
        waiting, healthy = _containers_ready(spec, containers())
        if not waiting:
            if spec['port'] and not remote:
                passed, waiting = _probe(spec)
                if passed:
                    return {'readiness': 'ready', 'port_accessible': True}
            elif healthy:
                return {'readiness': 'ready', 'port_accessible': None}
            else:
                return {'readiness': 'degraded', 'port_accessible': None,
                        'warning': 'Containers started. The primary service has no health '
                                   'check and its endpoint could not be verified on this target.'}
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{spec['service']} did not become ready: {waiting}")
        time.sleep(1)
