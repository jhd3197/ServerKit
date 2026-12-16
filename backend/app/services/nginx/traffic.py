"""Self-contained HTTP-level policy alongside the site's server blocks.

Each enabled site owns its two small zones and versioned timed log format.
No shared nginx files need to change to attach or remove a policy.
"""
import hashlib
import json
import re

from .templates import TIMED_LOG_FORMAT_SNIPPET

PROXIED = ('docker', 'flask', 'django', 'python')
DEFAULTS = {'mode': 'off', 'prefix': '/', 'probe_path': '/', 'rate': 10, 'burst': 20, 'concurrency': 50}
BOUNDS = {'rate': (1, 1000), 'burst': (1, 2000), 'concurrency': (1, 10000)}
EXCLUSIONS = ('admin|api|auth|login|logout|register|oauth|account|my-account|'
              'cart|basket|checkout|orders?|payments?|webhooks?|hooks?|uploads?|'
              'downloads?|streams?|events?|sse|socket[.]io|ws|healthz?|readyz?|'
              'wp-admin|wp-json|wp-login[.]php|xmlrpc[.]php|wc-api')


def validate(policy):
    if not isinstance(policy, dict) or set(policy) - DEFAULTS.keys():
        raise ValueError('Expected a traffic policy with known fields.')
    clean = {**DEFAULTS, **policy}
    if clean['mode'] not in ('off', 'observe', 'enforce'):
        raise ValueError('Choose off, observe or enforce.')
    if clean['mode'] == 'off':
        return dict(DEFAULTS)
    for key, (low, high) in BOUNDS.items():
        number = clean[key]
        if type(number) is not int or not low <= number <= high:
            raise ValueError(f'{key} must be an integer from {low} to {high}.')
    prefix = clean['prefix']
    if (not isinstance(prefix, str) or len(prefix) > 100 or not re.fullmatch(
            r'(?:/[A-Za-z0-9_-]+)*/?', prefix) or not prefix):
        raise ValueError('Use a literal path such as / or /catalog with letters, digits, - and _.')
    probe = clean['probe_path']
    if not isinstance(probe, str) or not re.fullmatch(r'/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]*', probe) or len(probe) > 100:
        raise ValueError('Use a local verification path such as /health with no query string.')
    clean['prefix'] = prefix.rstrip('/') or '/'
    return clean


def signal(name, policy):
    # Keep the path constant across generations. On removal an old worker
    # will still advertise its signature until the new configuration is live.
    site = hashlib.sha256(name.encode()).hexdigest()[:16]
    signature = hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()[:20]
    return f'/.well-known/serverkit-traffic-{site}', signature


def protect(config, name, app_type, policy):
    """Apply once, after all certificate groups, to the primary location only."""
    try:
        policy = validate(policy)
    except ValueError as exc:
        return {'success': False, 'error': str(exc)}
    if policy['mode'] == 'off':
        return {'success': True, 'config': config}
    anchor = '    location / {\n'
    if app_type not in PROXIED or anchor not in config or ' serverkit_timed;' not in config:
        return {'success': False, 'error': 'Traffic limits require a managed local proxy.'}
    # Stable across certificate groups, distinct across sites and rate changes.
    tag = 'sk_tp1_' + hashlib.sha256(f"{name}:{policy['rate']}".encode()).hexdigest()[:16]
    variable = '$' + tag
    prefix = policy['prefix']
    pattern = '/' if prefix == '/' else prefix + '(?:/|$)'
    # Empty keys bypass both modules. Authenticated, streaming and write
    # requests must never spend an anonymous request's allowance.
    headers = ['$args', '$http_authorization', '$http_cookie', '$http_upgrade',
               '$http_range', '$http_content_length', '$http_transfer_encoding', '$http_x_api_key']
    conditions = ':'.join(['$request_method', *headers, f'{variable}_stream', '$uri'])
    eligible = '^(?:GET|HEAD)' + ':' * (len(headers) + 1) + '0:'
    preamble = f"""# ServerKit traffic protection v1
map $http_accept {variable}_stream {{
    default 0;
    ~*text/event-stream 1;
}}
map "{conditions}" {variable}_group {{
    default excluded;
    ~*[.](?:css|js|mjs|woff2?|map|png|jpe?g|gif|svg|webp|avif|ico|ttf|otf)$ excluded;
    ~*{eligible}/(?:.*/)?(?:{EXCLUSIONS})(?:/|$) excluded;
    ~{eligible}{pattern} public;
}}
map {variable}_group {variable}_client {{
    default "";
    public $binary_remote_addr;
}}
map {variable}_group {variable}_site {{
    default "";
    public {tag};
}}
limit_req_zone {variable}_client zone={tag}_r:1m rate={policy['rate']}r/s;
limit_conn_zone {variable}_site zone={tag}_c:128k;
"""
    timed = TIMED_LOG_FORMAT_SNIPPET.replace('serverkit_timed', tag)
    timed = timed.replace(' h=$host', ' h=$host lr=$limit_req_status lc=$limit_conn_status'
                          f' tg={variable}_group')
    dry = 'on' if policy['mode'] == 'observe' else 'off'
    block = f"""        limit_req zone={tag}_r burst={policy['burst']} nodelay;
        limit_req_dry_run {dry};
        limit_req_status 429;
        limit_conn {tag}_c {policy['concurrency']};
        limit_conn_dry_run {dry};
        limit_conn_status 503;
"""
    path, signature = signal(name, policy)
    check = f"""    location = {path} {{
        access_log off;
        if ($remote_addr != 127.0.0.1) {{ return 404; }}
        add_header X-ServerKit-Traffic {signature} always;
        return 204;
    }}

"""
    config = config.replace(' serverkit_timed;', f' {tag};').replace(anchor, check + anchor + block)
    return {'success': True, 'config': preamble + timed + config}
