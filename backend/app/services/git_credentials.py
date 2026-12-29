"""Credentials for private checkouts, kept out of the checkout.

A clone URL with a token in it used to become the checkout's ``origin``: the
app could read it from ``.git/config`` and the panel returned it as the remote
URL. ``origin`` is now always the public URL. The token is stored here, tied to
that one checkout and URL, and handed to git for a single command at a time.
"""

import json
import logging
import os
import threading
from typing import List, Optional, Tuple

from app import paths
from app.utils.crypto import decrypt_secret, encrypt_secret
from app.utils.git_security import (
    GitLogin, checkout_argv, git_env, login_args, login_env, reroutes_fetches,
    split_url_credentials,
)
from app.utils.secret_files import write_secret_file
from app.utils.system import run_checked

logger = logging.getLogger(__name__)

STORE = os.path.join(paths.SERVERKIT_CONFIG_DIR, 'git-credentials.json')

_lock = threading.Lock()


def _load() -> dict:
    try:
        with open(STORE, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(entries: dict) -> None:
    os.makedirs(os.path.dirname(STORE), exist_ok=True)
    tmp = f'{STORE}.tmp'
    write_secret_file(tmp, json.dumps(entries, indent=2))
    os.replace(tmp, STORE)


def remember(app_path: str, public_url: str, login: Optional[GitLogin]) -> bool:
    """Store *login* for this checkout, or drop what was stored when None."""
    key = os.path.realpath(app_path)
    try:
        with _lock:
            entries = _load()
            if login is None and key not in entries:
                return True
            # Checkouts deleted since the last write take their entry with them.
            entries = {path: entry for path, entry in entries.items()
                       if path != key and os.path.isdir(path)}
            if login is not None:
                entries[key] = {'url': public_url,
                                'login': encrypt_secret(json.dumps(list(login)))}
            _save(entries)
        return True
    except Exception as exc:  # noqa: BLE001 - reported by the return value
        logger.warning('Could not store the repository credentials for %s: %s', app_path, exc)
        return False


def saved_login(app_path: str, public_url: str) -> Optional[GitLogin]:
    """The login stored for this checkout, only for the URL it was stored with."""
    entry = _load().get(os.path.realpath(app_path)) if app_path else None
    if not isinstance(entry, dict) or not public_url or entry.get('url') != public_url:
        return None
    try:
        return GitLogin(*json.loads(decrypt_secret(entry['login'])))
    except Exception:  # noqa: BLE001 - a changed key must not break a public pull
        logger.warning('The stored repository credentials for %s cannot be read', app_path)
        return None


def clean_origin(app_path: str) -> Tuple[Optional[str], Optional[GitLogin]]:
    """``(public origin URL, login)`` of a checkout, moving a token out of it.

    Checkouts made before credentials were kept here still have the token in
    ``origin``. It is stored first and removed from the checkout only then."""
    result = run_checked(checkout_argv(app_path, 'config', '--get', 'remote.origin.url'),
                         timeout=10, env=git_env())
    origin = result['output'].strip() if result['success'] else ''
    if not origin:
        return None, None
    try:
        public_url, login = split_url_credentials(origin)
    except ValueError:
        return None, None
    if login is None:
        return public_url, saved_login(app_path, public_url)
    if remember(app_path, public_url, login):
        run_checked(checkout_argv(app_path, 'remote', 'set-url', 'origin', public_url),
                    timeout=10, env=git_env())
    return public_url, login


def remote_command(app_path: str, *args: str) -> Tuple[List[str], dict]:
    """argv and environment for a command that talks to this checkout's origin."""
    url, login = clean_origin(app_path)
    if login and reroutes_fetches(app_path):
        logger.warning('Not using the stored credentials for %s: its git config '
                       'changes how the remote is reached', app_path)
        login = None
    return (checkout_argv(app_path, *login_args(url, login), *args), login_env(login))
