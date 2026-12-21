"""HTTPS transport shared by panel enrollment and the embedded agent."""
from ipaddress import ip_network
from urllib.parse import urlsplit

from app.utils import safe_http
from app.utils.env import env_str


_LAN = tuple(map(ip_network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7')))


def panel_origin(value):
    """Only accept a TLS origin. Paths and credentials never come from the caller."""
    if not isinstance(value, str):
        raise ValueError('Expected a panel URL')
    origin = value.strip().rstrip('/')
    parts = urlsplit(origin)
    if (len(origin) > 255 or parts.scheme != 'https' or not parts.hostname
            or parts.username is not None or parts.port == 0 or parts.path
            or any(c in origin for c in ('?', '#', '\\', '%'))
            or not origin.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in origin)):
        raise ValueError('Expected an HTTPS panel origin')
    return origin.lower()


def post(url, **kwargs):
    """Revalidate the configured origin on every request, including reconnects."""
    origin, separator, endpoint = url.rpartition('/api/v1/')
    origin = panel_origin(origin)
    if not separator or endpoint not in {
        'servers/register', 'agent/connect', 'agent/poll', 'agent/result', 'agent/disconnect',
    }:
        raise ValueError('Invalid panel operation')
    internal = origin in {
        item.strip().rstrip('/').lower()
        for item in env_str('SERVERKIT_PRIVATE_PANEL_URLS', '').split(',')
    }

    def permitted(addr):
        addr = getattr(addr, 'ipv4_mapped', None) or addr
        return (safe_http._is_public(addr)
                or (internal and any(addr in subnet for subnet in _LAN)))

    return safe_http.post(
        f'{origin}/api/v1/{endpoint}', address_allowed=permitted,
        max_bytes=8 * 1024 * 1024 if endpoint == 'agent/poll' else safe_http.MAX_RESPONSE_BYTES,
        **kwargs,
    )
