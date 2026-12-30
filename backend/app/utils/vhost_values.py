"""Checks for values that end up in nginx config, shared by the models and the
renderers. No imports from the app, so a model can use it."""
import re


def valid_port(port):
    """*port* as an int in 1-65535, or None. It is pasted into the config as is,
    and SQLite keeps whatever text was stored in an integer column."""
    text = '' if isinstance(port, bool) else str(port).strip()
    if not re.fullmatch(r'[0-9]{1,5}', text) or not 1 <= int(text) <= 65535:
        return None
    return int(text)


def valid_php_version(version) -> bool:
    """Whether *version* looks like 8.2, the only form that names a real pool."""
    return bool(re.fullmatch(r'[0-9]{1,2}\.[0-9]{1,2}', str(version or '')))
