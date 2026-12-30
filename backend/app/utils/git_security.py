"""Shared validation and hardening helpers for git subprocess invocations.

All git calls that interpolate user-influenced values (repository URLs, branch
names, destination paths) must go through these helpers. They defend against
argument/option injection (CWE-88), which list-form ``subprocess.run`` does
NOT prevent: git interprets its own arguments, so an attacker-controlled value
such as ``ext::sh -c <cmd>``, ``file:///etc/repo`` or ``--upload-pack=<cmd>``
is otherwise executed by git itself.

Defences applied here (GHSA-8vx6-432p-h62q):

1. Scheme allowlist for repository URLs (https/http/git/ssh + scp-like SSH).
   Rejects the ``ext::`` transport, ``file://`` and bare local paths.
2. Rejection of values beginning with ``-`` (option injection).
3. ``-c protocol.ext.allow=never -c protocol.file.allow=never`` pinned on
   every network-touching git invocation, plus a restrictive
   ``GIT_ALLOW_PROTOCOL`` in the subprocess environment. This closes the
   transport-selection tiers regardless of the host's git version (the
   ``protocol.ext.allow=user`` default only changed in git 2.52).
4. ``--`` positional terminator before URL/path/refspec arguments. This is
   co-load-bearing with protocol pinning: pinning restricts transports only
   and does NOT stop option injection such as ``--upload-pack=<cmd>``; only
   the terminator does.
5. Branch/ref name validation (leading ``-``, whitespace, ref-format
   metacharacters) for values used as fetch refspecs or ``--branch``.
6. ``checkout_argv`` for every command that runs inside an app's checkout. The
   app can often write to its own ``.git/config``, and git runs programs named
   there (a file monitor, hooks, an ssh command, a smudge filter) as the panel.
7. Credentials reach git through a credential helper that reads them from the
   environment. They are never on the command line and never in ``origin``.
8. ``outside_link`` finds a committed link that leads out of the checkout,
   before the revision is written to disk. Docker and every reader in the panel
   would follow it as root.
"""

import os
import re
from typing import List, NamedTuple, Optional, Tuple
from urllib.parse import quote, unquote, urlsplit

from app.utils.system import app_process_env, run_checked

# Schemes allowed for user-supplied repository URLs. Local paths, file:// and
# ext:: are deliberately excluded: the panel has no legitimate need to clone
# from the local filesystem, and ext:: executes arbitrary commands.
ALLOWED_REPO_SCHEMES = ('https', 'http', 'git', 'ssh')

# Config pinned on every git invocation that talks to a remote. Belt-and-
# braces alongside URL validation; also protects repositories whose stored
# origin URL was configured before validation existed.
GIT_PROTOCOL_PIN = [
    '-c', 'protocol.ext.allow=never',
    '-c', 'protocol.file.allow=never',
]

# Settings that make git start another program or leave the checkout, turned
# off for every call. Overrides come last on the command line, so they win
# over whatever the checkout's own config says.
GIT_SAFE_CONFIG = [
    '-c', 'core.fsmonitor=false',
    '-c', f'core.hooksPath={os.devnull}',
    '-c', 'log.showSignature=false',      # would run gpg.program
    '-c', 'submodule.recurse=false',      # a submodule has a config of its own
    '-c', 'diff.ignoreSubmodules=all',
]

# Settings that name a program but can be legitimate in the host's own git
# config (a deploy key, git-lfs, a credential store). Only the checkout's
# version of these is ignored; see _checkout_overrides.
_PROGRAM_KEY_RE = re.compile(
    r'^(?:core\.(?:sshcommand|askpass|alternaterefscommand)'
    r'|filter\..*\.(?:clean|smudge|process|required)'
    r'|lfs\.(?:customtransfer|extension)\..*)$', re.IGNORECASE)
_HELPER_KEY_RE = re.compile(r'^credential\.(?:.*\.)?helper$', re.IGNORECASE)
_NEUTRAL_VALUES = {'core.sshcommand': 'ssh'}

# What `git lfs install --local` writes. Same programs as a host-wide install.
_LFS_FILTER = {
    'filter.lfs.clean': 'git-lfs clean -- %f',
    'filter.lfs.smudge': 'git-lfs smudge -- %f',
    'filter.lfs.process': 'git-lfs filter-process',
    'filter.lfs.required': 'true',
}

# Settings that change where a fetch goes or who can read it on the way. With
# one of these in the checkout, a saved credential is not used there.
_ROUTING_KEY_RE = re.compile(
    r'^(?:url\..*|remote\..*\.(?:proxy|proxyauthmethod|vcs)'
    r'|http\.(?:.*\.)?(?:proxy.*|ssl.*|curloptresolve|extraheader|cookiefile|followredirects))$',
    re.IGNORECASE)

# Folders of a checkout that belong to the panel, not to the repository.
_PANEL_FOLDERS = ('.git', '.serverkit-slots')
# The kernel gives up after this many links in one path.
_MAX_LINKS = 40

# Read by git as a credential helper. The values are in the environment only.
_LOGIN_HELPER = ('!f() { test "$1" = get || exit 0; '
                 'printf %s "username=$SK_GIT_USERNAME"; echo; '
                 'printf %s "password=$SK_GIT_PASSWORD"; echo; }; f')

# scp-like SSH syntax: [user@]host:path (single colon, no "://" prefix).
_SCP_LIKE_RE = re.compile(r'^[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+:[^-\s].*$')

# Characters never legal in a git ref/branch component (see git-check-ref-format).
_REF_ILLEGAL_CHARS = (' ', '\t', '\n', '\r', '~', '^', ':', '?', '*', '[', '\\', '..', '@{')

_SCHEME_RE = re.compile(r'^([A-Za-z][A-Za-z0-9+.-]*)://')

_URL_CREDENTIALS_RE = re.compile(r'^(https?://)[^/]*@', re.IGNORECASE)


def validate_repo_url(repo_url: str) -> Optional[str]:
    """Validate a user-supplied git repository URL.

    Returns None when valid, otherwise a human-readable error string.
    Accepts only http(s)://, git://, ssh:// URLs and scp-like SSH syntax
    (user@host:path). Rejects local paths, file://, ext:: and anything that
    could be parsed as a git option or transport specifier.
    """
    if not repo_url or not isinstance(repo_url, str):
        return 'Repository URL is required'

    url = repo_url.strip()
    if not url or len(url) > 2048:
        return 'Invalid repository URL'

    # Option injection guard: a leading '-' makes git parse the value as a flag.
    if url.startswith('-'):
        return 'Invalid repository URL'

    # Transport injection guard: 'ext::cmd' / '<proto>::<cmd>' syntax.
    if '::' in url:
        return 'Invalid repository URL'

    # No whitespace or control characters in any accepted form.
    if any(c.isspace() or ord(c) < 0x20 for c in url):
        return 'Invalid repository URL'

    scheme_match = _SCHEME_RE.match(url)
    if scheme_match:
        if scheme_match.group(1).lower() not in ALLOWED_REPO_SCHEMES:
            return (f'Repository URL scheme "{scheme_match.group(1)}" is not allowed '
                    f'(allowed: {", ".join(ALLOWED_REPO_SCHEMES)})')
        return None

    # No scheme: only scp-like SSH syntax (user@host:path) is acceptable.
    if _SCP_LIKE_RE.match(url):
        return None

    return ('Invalid repository URL: use an http(s)://, git:// or ssh:// URL, '
            'or SSH syntax (user@host:path)')


def without_url_credentials(repo_url: str) -> str:
    """The URL without a ``user:token@`` part, for showing it to someone."""
    return _URL_CREDENTIALS_RE.sub(r'\1', repo_url or '')


def validate_ref_name(ref: str, what: str = 'branch') -> Optional[str]:
    """Validate a branch/tag/ref name used in a git invocation.

    Returns None when valid, otherwise an error string. Guards both option
    injection (leading '-') and ref-format metacharacters.
    """
    if not ref or not isinstance(ref, str):
        return None  # Absent ref is fine; callers default it.

    name = ref.strip()
    if not name or len(name) > 255:
        return f'Invalid {what} name'

    if name.startswith('-'):
        return f'Invalid {what} name'

    if any(c in name for c in _REF_ILLEGAL_CHARS):
        return f'Invalid {what} name'

    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in name):
        return f'Invalid {what} name'

    if name.startswith('/') or name.endswith('/') or '//' in name:
        return f'Invalid {what} name'

    if name.endswith('.') or name.endswith('.lock') or '.lock/' in name:
        return f'Invalid {what} name'

    return None


def validate_clone_path(path: str) -> Optional[str]:
    """Validate a clone destination path used as a git positional argument.

    Returns None when valid, otherwise an error string. The path must be
    absolute, must not begin with '-', and must not be a URL/transport
    specifier. Callers that manage a dedicated apps root should additionally
    confine the path to that root (see the /deploy/clone route).
    """
    if not path or not isinstance(path, str):
        return 'Destination path is required'

    candidate = path.strip()
    if not candidate or candidate.startswith('-'):
        return 'Invalid destination path'

    if not os.path.isabs(candidate):
        return 'Destination path must be absolute'

    if '::' in candidate or any(ord(c) < 0x20 for c in candidate):
        return 'Invalid destination path'

    return None


class GitLogin(NamedTuple):
    """A username and token for one https remote."""
    username: str
    password: str


def split_url_credentials(repo_url: str) -> Tuple[str, Optional[GitLogin]]:
    """``(url without credentials, login or None)`` for an http(s) URL.

    Other URLs come back unchanged: ``git@`` in an ssh URL is an account name.
    """
    url = (repo_url or '').strip()
    public_url = without_url_credentials(url)
    if public_url == url:
        return url, None
    userinfo = url.split('://', 1)[1].split('/', 1)[0].rpartition('@')[0]
    username, _, password = userinfo.partition(':')
    login = GitLogin(unquote(username), unquote(password))
    if any(ord(c) < 0x20 for c in login.username + login.password):
        raise ValueError('Invalid repository URL')
    return public_url, login if login.username or login.password else None


def with_login(url: str, login: Optional[GitLogin]) -> str:
    """The reverse of :func:`split_url_credentials`, for calling a clone."""
    if not login:
        return url
    scheme, rest = url.split('://', 1)
    return f'{scheme}://{quote(login.username, safe="")}:{quote(login.password, safe="")}@{rest}'


def login_args(url: str, login: Optional[GitLogin]) -> List[str]:
    """Options that make git answer *url*'s host with *login*.

    The first one drops every other helper, so a host-wide credential store is
    not asked to remember the token either. Pass ``login_env(login)`` too."""
    if not login:
        return []
    parts = urlsplit(url)
    return ['-c', 'credential.helper=',
            '-c', f'credential.{parts.scheme}://{parts.netloc}.helper={_LOGIN_HELPER}']


def login_env(login: Optional[GitLogin]) -> dict:
    """``git_env()`` with the values ``login_args`` refers to."""
    env = git_env()
    if login:
        env['SK_GIT_USERNAME'], env['SK_GIT_PASSWORD'] = login
    return env


def git_argv(*args: str) -> List[str]:
    """Build a git argv with the pinned settings pre-applied.

    Example: ``git_argv('ls-remote', '--heads', '--', url)``. For a command
    that runs inside an app's checkout use :func:`checkout_argv`.
    """
    return ['git', *GIT_PROTOCOL_PIN, *GIT_SAFE_CONFIG, *args]


def _read_config(repo_path: str) -> List[Tuple[str, str]]:
    result = run_checked(git_argv('-C', repo_path, 'config', '--list', '-z'),
                         timeout=10, env=git_env())
    pairs = []
    for entry in (result['output'] or '').split('\0') if result['success'] else []:
        key, _, value = entry.partition('\n')
        if key:
            pairs.append((key, value))
    return pairs


def _host_config() -> List[Tuple[str, str]]:
    """The host's own git config, read outside of any checkout."""
    return _read_config(os.path.abspath(os.sep))


def _checkout_overrides(repo_path: str) -> List[str]:
    """Options that undo program settings only the checkout's config has."""
    found = [(k, v) for k, v in _read_config(repo_path)
             if _PROGRAM_KEY_RE.match(k) or _HELPER_KEY_RE.match(k)]
    if not found:
        return []
    host = _host_config()
    last = dict(host)
    args = []
    for key, value in dict(found).items():
        if _HELPER_KEY_RE.match(key) or value == last.get(key, _LFS_FILTER.get(key)):
            continue
        if '=' in key:
            # `-c a=b.c=d` sets `a`, so this one cannot be turned off.
            raise ValueError("The repository's git config names a program ServerKit will not run")
        args += ['-c', f'{key}={last.get(key, _NEUTRAL_VALUES.get(key.lower(), ""))}']
    helpers = [(k, v) for k, v in host if _HELPER_KEY_RE.match(k)]
    if [(k, v) for k, v in found if _HELPER_KEY_RE.match(k)] != helpers:
        args += ['-c', 'credential.helper=']
        for key, value in helpers:
            args += ['-c', f'{key}={value}']
    return args


def checkout_argv(repo_path: str, *args: str) -> List[str]:
    """``git -C <repo_path> <args>`` that ignores programs the checkout names.

    The work tree is given explicitly: ``core.worktree`` in the checkout would
    otherwise aim a ``reset --hard`` at any directory on the host.
    """
    return git_argv('-C', repo_path, '--work-tree=.',
                    *_checkout_overrides(repo_path), *args)


def reroutes_fetches(repo_path: str) -> bool:
    """Whether the checkout's own config changes how its remote is reached."""
    routing = {(k, v) for k, v in _read_config(repo_path) if _ROUTING_KEY_RE.match(k)}
    return bool(routing and routing - set(_host_config()))


def _leads_out(folder: List[str], target: str, links: dict) -> bool:
    """Whether *target*, read from *folder*, ends up outside the checkout.

    Follows the other links of the same revision on the way: ``a/../x`` stays
    inside as text, and leaves when ``a`` is itself a link to the top folder.
    """
    at, pending, budget = list(folder), target.split('/')[::-1], _MAX_LINKS
    if target.startswith('/'):
        return True
    while pending:
        part = pending.pop()
        if part in ('', '.'):
            continue
        if part == '..':
            if not at:
                return True
            at.pop()
            continue
        at.append(part)
        if at[0].lower() in _PANEL_FOLDERS:
            return True
        following = links.get('/'.join(at))
        if following is not None:
            budget -= 1
            if budget < 0 or following.startswith('/'):
                return True
            at.pop()
            pending.extend(following.split('/')[::-1])
    return False


def outside_link(repo_path: str, revision: str) -> Optional[str]:
    """The first link in *revision* that leads out of the checkout, or None.

    Reads the commit, not the work tree. Raises ValueError when the revision
    cannot be read, so a caller never mistakes that for "no links"."""
    def git(*args, **kwargs):
        result = run_checked(checkout_argv(repo_path, *args), timeout=60, env=git_env(),
                             text=False, **kwargs)
        if not result['success']:
            error = result['error']
            raise ValueError(error.decode('utf-8', 'replace') if isinstance(error, bytes) else error)
        return result['output'] or b''

    found = []
    for entry in git('ls-tree', '-r', '-z', '--full-tree', revision).split(b'\0'):
        details, _, path = entry.partition(b'\t')
        if details.startswith(b'120000 '):
            found.append((os.fsdecode(path), details.split()[2]))
    if not found:
        return None

    output = git('cat-file', '--batch', input=b''.join(sha + b'\n' for _, sha in found))
    targets, position = [], 0
    for _ in found:
        end = output.index(b'\n', position)
        size = int(output[position:end].split()[2])
        # The kernel reads a target up to its first NUL.
        targets.append(os.fsdecode(output[end + 1:end + 1 + size].split(b'\0')[0]))
        position = end + 1 + size + 1
    links = {path: target for (path, _), target in zip(found, targets)}
    for (path, _), target in zip(found, targets):
        if _leads_out(path.split('/')[:-1], target, links):
            return path
    return None


def git_env() -> dict:
    """Subprocess environment with a restrictive GIT_ALLOW_PROTOCOL.

    Complements the per-invocation config pinning: any transport helper git
    might spawn is additionally limited to the allowlisted protocols. The
    panel's own secrets are left out, and git fails instead of asking for a
    password nobody can type.
    """
    env = app_process_env({'GIT_ALLOW_PROTOCOL': ':'.join(ALLOWED_REPO_SCHEMES)})
    env.setdefault('GIT_TERMINAL_PROMPT', '0')
    # Set but empty: git then never reads core.gitProxy, whose first value wins
    # and so could not be overridden on the command line.
    env.setdefault('GIT_PROXY_COMMAND', '')
    return env
