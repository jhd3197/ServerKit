"""Git credentials, git run inside app checkouts, and files that hold secrets."""

import base64
import functools
import http.server
import json
import os
import shutil
import stat
import subprocess
import threading

import pytest

from app.services import git_credentials
from app.services.git_service import GitService
from app.utils import git_security
from app.utils.secret_files import is_inside, tighten, write_secret_file

needs_git = pytest.mark.skipif(shutil.which('git') is None, reason='git is not installed')
posix_only = pytest.mark.skipif(os.name == 'nt', reason='POSIX modes and links')

TOKEN = 'gho_private/token%1'


def mode_of(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def commit(repo, name, text):
    (repo / name).write_text(text)
    git('add', '.', cwd=repo)
    git('-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-q', '-m', name, cwd=repo)


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / 'etc' / 'git-credentials.json'
    monkeypatch.setattr(git_credentials, 'STORE', str(path))
    return path


@pytest.fixture
def private_repo(tmp_path):
    """(source repo, publish(), base URL) of a repository behind basic auth."""
    source, bare = tmp_path / 'source', tmp_path / 'www' / 'repo.git'
    git('init', '-q', '-b', 'main', str(source))
    commit(source, 'VERSION', '1')
    bare.parent.mkdir()
    git('clone', '-q', '--bare', str(source), str(bare))
    git('update-server-info', cwd=bare)
    expected = 'Basic ' + base64.b64encode(f'x-access-token:{TOKEN}'.encode()).decode()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get('Authorization') != expected:
                self.send_response(401)
                self.send_header('WWW-Authenticate', 'Basic realm="git"')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            super().do_GET()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(
        ('127.0.0.1', 0), functools.partial(Handler, directory=str(bare.parent)))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def publish(text):
        commit(source, 'VERSION', text)
        git('push', '-q', str(bare), 'main', cwd=source)
        git('update-server-info', cwd=bare)

    yield source, publish, f'127.0.0.1:{server.server_port}/repo.git'
    server.shutdown()


def tokenised(host):
    from urllib.parse import quote
    return f'http://x-access-token:{quote(TOKEN, safe="")}@{host}'


def leaks_token(checkout):
    from urllib.parse import quote
    needles = (TOKEN.encode(), quote(TOKEN, safe='').encode())
    return [p for p in (checkout / '.git').rglob('*') if p.is_file()
            and any(n in p.read_bytes() for n in needles)]


# --- credentials ----------------------------------------------------------

@needs_git
def test_private_clone_keeps_the_token_out_of_the_checkout_and_still_pulls(
        tmp_path, store, private_repo, monkeypatch):
    _source, publish, host = private_repo
    seen = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, 'run', lambda argv, *a, **k: seen.append(argv) or real(argv, *a, **k))
    work = tmp_path / 'apps' / 'web'
    work.parent.mkdir()

    result = GitService.clone_repository(str(work), tokenised(host), 'main')

    assert result['success'], result
    assert git('config', '--get', 'remote.origin.url', cwd=work).strip() == f'http://{host}'
    assert leaks_token(work) == []
    assert TOKEN not in store.read_text()

    publish('2')
    pulled = GitService.pull_changes(str(work), 'main')
    assert pulled['success'], pulled
    assert (work / 'VERSION').read_text() == '2'

    from app.services.git_deploy_service import GitDeployService
    publish('3')
    deployed = GitDeployService._git_pull(str(work), 'main')
    assert deployed['success'], deployed
    assert (work / 'VERSION').read_text() == '3'
    assert 'main' in GitService.get_remote_branches(str(work))['branches']
    assert not any('gho_private' in str(argv) for argv in seen)


@needs_git
def test_older_checkout_is_cleaned_on_first_use(tmp_path, store, private_repo):
    _source, publish, host = private_repo
    work = tmp_path / 'web'
    git('clone', '-q', '--branch', 'main', tokenised(host), str(work))
    assert leaks_token(work)

    status = GitService.get_git_status(str(work))

    assert status['remote_url'] == f'http://{host}'
    assert git('config', '--get', 'remote.origin.url', cwd=work).strip() == f'http://{host}'
    publish('2')
    assert GitService.pull_changes(str(work), 'main')['success']
    assert (work / 'VERSION').read_text() == '2'


@needs_git
def test_token_stays_in_origin_when_it_cannot_be_stored(tmp_path, store, private_repo, monkeypatch):
    _source, publish, host = private_repo
    work = tmp_path / 'web'
    git('clone', '-q', '--branch', 'main', tokenised(host), str(work))
    monkeypatch.setattr(git_credentials, 'encrypt_secret',
                        lambda value: (_ for _ in ()).throw(RuntimeError('no key')))

    assert GitService.get_git_status(str(work))['remote_url'] == f'http://{host}'
    publish('2')
    assert GitService.pull_changes(str(work), 'main')['success']


@needs_git
@pytest.mark.parametrize('change', [
    ('remote.origin.url', 'http://{host}/../other.git'),
    ('url.http://evil.example/.insteadOf', 'http://127.0.0.1'),
    ('http.proxy', 'http://evil.example:3128'),
    ('http.http://127.0.0.1.sslVerify', 'false'),
])
def test_stored_token_is_not_used_for_a_remote_the_app_redirected(
        tmp_path, store, private_repo, change):
    host = private_repo[2]
    work = tmp_path / 'web'
    assert GitService.clone_repository(str(work), tokenised(host), 'main')['success']
    git('config', change[0], change[1].format(host=host), cwd=work)

    _argv, env = git_credentials.remote_command(str(work), 'fetch', 'origin')
    assert 'SK_GIT_PASSWORD' not in env


@needs_git
def test_throwaway_clone_and_public_clone_store_nothing(tmp_path, store, private_repo):
    host = private_repo[2]
    assert GitService.clone_repository(str(tmp_path / 'tmp'), tokenised(host), 'main',
                                       remember_login=False)['success']
    assert not store.exists()

    work = tmp_path / 'web'
    assert GitService.clone_repository(str(work), tokenised(host), 'main')['success']
    assert list(json.loads(store.read_text())) == [os.path.realpath(work)]
    # The next app in the same directory does not inherit it.
    git_credentials.remember(str(work), 'https://example.com/public.git', None)
    assert json.loads(store.read_text()) == {}


def test_url_credentials_are_split_only_for_http():
    split = git_security.split_url_credentials
    assert split('https://u:p%40ss@h.example/a.git') == ('https://h.example/a.git', ('u', 'p@ss'))
    assert split('https://token@h.example/a.git') == ('https://h.example/a.git', ('token', ''))
    assert split('https://h.example/a@b.git') == ('https://h.example/a@b.git', None)
    assert split('git@h.example:a.git') == ('git@h.example:a.git', None)
    assert split('ssh://git@h.example/a.git') == ('ssh://git@h.example/a.git', None)
    with pytest.raises(ValueError):
        split('https://u:x%0ahost=evil@h.example/a.git')


def test_deploy_config_keeps_the_public_url(tmp_path, store, monkeypatch):
    monkeypatch.setattr(GitService, 'DEPLOY_CONFIG', str(tmp_path / 'deployments.json'))
    app_path = tmp_path / 'web'
    app_path.mkdir()
    GitService.configure_deployment(7, str(app_path), 'https://u:tok@h.example/a.git')

    assert GitService.get_app_config(7)['repo_url'] == 'https://h.example/a.git'
    # Toggling auto-deploy saves the public URL again and must not lose it.
    GitService.configure_deployment(7, str(app_path), 'https://h.example/a.git', auto_deploy=False)
    assert git_credentials.saved_login(str(app_path), 'https://h.example/a.git') == ('u', 'tok')


# --- programs named by a checkout -----------------------------------------

@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / 'checkout'
    git('init', '-q', '-b', 'main', str(repo))
    commit(repo, 'app.txt', 'one')
    return repo


@needs_git
def test_checkout_config_cannot_run_programs(tmp_path, checkout):
    marker = tmp_path / 'ran'
    program = f"sh -c 'echo x >> \"{marker.as_posix()}\"; cat'"
    (checkout / '.gitattributes').write_text('* filter=evil\n')
    git('add', '.', cwd=checkout)
    git('-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-q', '-m', 'a', cwd=checkout)
    git('config', 'core.fsmonitor', program, cwd=checkout)
    git('config', 'filter.evil.smudge', program, cwd=checkout)
    git('config', 'filter.evil.clean', program, cwd=checkout)
    git('config', 'filter.evil.required', 'true', cwd=checkout)
    hook = checkout / '.git' / 'hooks' / 'post-checkout'
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f'#!/bin/sh\necho x >> "{marker.as_posix()}"\n')
    hook.chmod(0o755)
    (checkout / 'app.txt').write_text('two')
    # The setup itself may have run it; only what the panel does counts.
    marker.unlink(missing_ok=True)

    assert GitService.get_git_status(str(checkout))['changes'] == 1
    from app.utils.system import run_checked
    for args in (('reset', '--hard', 'HEAD'), ('checkout', 'HEAD~1')):
        done = run_checked(git_security.checkout_argv(str(checkout), *args), env=git_security.git_env())
        assert done['success'], done

    assert not marker.exists()
    assert (checkout / 'app.txt').read_text() == 'one'


@needs_git
def test_checkout_cannot_move_its_work_tree(tmp_path, checkout):
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    git('config', 'core.worktree', elsewhere.as_posix(), cwd=checkout)
    from app.utils.system import run_checked
    run_checked(git_security.checkout_argv(str(checkout), 'reset', '--hard', 'HEAD'),
                env=git_security.git_env())
    assert list(elsewhere.iterdir()) == []


@needs_git
def test_host_git_config_still_applies(checkout, monkeypatch):
    git('config', 'core.sshCommand', 'evil', cwd=checkout)
    git('config', 'credential.https://h.example.helper', '!evil', cwd=checkout)
    monkeypatch.setattr(git_security, '_host_config', lambda: [
        ('core.sshcommand', 'ssh -i /root/deploy_key'), ('credential.helper', 'store')])
    argv = git_security.checkout_argv(str(checkout), 'fetch')
    assert 'core.sshcommand=ssh -i /root/deploy_key' in argv
    assert argv[argv.index('credential.helper=') + 2] == 'credential.helper=store'
    assert not any('evil' in part for part in argv)


@needs_git
def test_setting_that_cannot_be_overridden_is_refused(checkout):
    with open(checkout / '.git' / 'config', 'a') as handle:
        handle.write('[filter "a=b"]\n\tsmudge = evil\n')
    with pytest.raises(ValueError):
        git_security.checkout_argv(str(checkout), 'status')
    assert GitService.pull_changes(str(checkout), 'main')['success'] is False


def test_git_does_not_get_the_panel_secrets(monkeypatch):
    monkeypatch.setenv('JWT_SECRET_KEY', 'panel')
    monkeypatch.setenv('SERVERKIT_ENCRYPTION_KEY', 'panel')
    env = git_security.git_env()
    assert 'JWT_SECRET_KEY' not in env and 'SERVERKIT_ENCRYPTION_KEY' not in env


# --- files that hold secrets ----------------------------------------------

@posix_only
def test_secret_file_is_private_and_never_written_through_a_link(tmp_path):
    fresh = tmp_path / 'fresh'
    write_secret_file(str(fresh), 'a')
    assert mode_of(fresh) == 0o600

    loose = tmp_path / 'loose'
    loose.write_text('much longer than the new content')
    loose.chmod(0o644)
    inode = loose.stat().st_ino
    write_secret_file(str(loose), 'b')
    assert (mode_of(loose), loose.read_text(), loose.stat().st_ino) == (0o600, 'b', inode)

    kept = tmp_path / 'kept'
    kept.write_text('x')
    kept.chmod(0o640)
    write_secret_file(str(kept), 'c', mode=None)
    assert mode_of(kept) == 0o640

    target, link = tmp_path / 'target', tmp_path / 'link'
    target.write_text('untouched')
    link.symlink_to(target)
    write_secret_file(str(link), 'd')
    assert target.read_text() == 'untouched' and not link.is_symlink()
    assert not is_inside(str(tmp_path / 'sub'), str(target))

    loose.chmod(0o664)
    tighten(str(loose))
    assert mode_of(loose) == 0o600
