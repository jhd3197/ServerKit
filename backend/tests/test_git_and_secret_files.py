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

import popen_guard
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
    check = popen_guard.guard_argv
    monkeypatch.setattr(popen_guard, 'guard_argv', lambda argv, *a, **k: seen.append(argv) or check(argv, *a, **k))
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
    assert seen or os.name == 'nt', 'the guard that sees every command runs on POSIX'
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


# --- committed links that lead out of the checkout ------------------------

@pytest.fixture
def local_remotes(monkeypatch):
    """Let the panel clone from a directory; everything else stays real."""
    monkeypatch.setattr(git_security, 'GIT_PROTOCOL_PIN', [])
    monkeypatch.setattr(git_security, 'ALLOWED_REPO_SCHEMES', ('file',))


def commit_links(repo, links):
    """Commit links without needing the right to create them on this host."""
    for path, target in links.items():
        blob = subprocess.run(['git', 'hash-object', '-w', '--stdin'], cwd=repo, check=True,
                              input=target.encode(), capture_output=True).stdout.decode().strip()
        git('update-index', '--add', '--cacheinfo', f'120000,{blob},{path}', cwd=repo)
    git('-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-q', '-m', 'links', cwd=repo)


@needs_git
@pytest.mark.parametrize('links, refused', [
    ({'data': '/'}, 'data'),
    ({'data': '../other-app'}, 'data'),
    ({'a/b/up': '../../..'}, 'a/b/up'),
    ({'a/top': '..', 'data': 'a/top/../secret'}, 'data'),
    ({'one': 'two', 'two': 'one'}, 'one'),
    ({'data': '.git'}, 'data'),
    ({'data': '../x\0y'}, 'data'),
    ({'a/b/up': '../../app.txt', 'bin': 'a/./b/../b', 'gone': 'missing/file', '..data': 'a'}, None),
    ({}, None),
])
def test_links_are_followed_through_the_commit(checkout, links, refused):
    if links:
        commit_links(checkout, links)
    assert git_security.outside_link(str(checkout), 'HEAD') == refused


@needs_git
def test_unreadable_revision_is_not_taken_for_a_clean_one(checkout):
    with pytest.raises(ValueError):
        git_security.outside_link(str(checkout), 'nothing')
    assert GitService.checked_revision(str(checkout), 'nothing', check_links=True)[1]


@needs_git
def test_clone_and_pull_refuse_a_link_before_it_is_written(tmp_path, store, checkout, local_remotes):
    url, work = checkout.as_uri(), tmp_path / 'web'
    assert GitService.clone_repository(str(work), url, 'main', check_links=True)['success']
    assert (work / 'app.txt').read_text() == 'one'

    (checkout / 'app.txt').write_text('two')
    git('add', '.', cwd=checkout)
    commit_links(checkout, {'data': '/etc'})
    from app.services.git_deploy_service import GitDeployService
    for pull in (GitService.pull_changes, GitDeployService._git_pull):
        result = pull(str(work), 'main')
        assert result['success'] is False and 'folder: data.' in result['error']
        assert (work / 'app.txt').read_text() == 'one'
        assert not os.path.lexists(work / 'data')

    fresh = tmp_path / 'fresh'
    result = GitService.clone_repository(str(fresh), url, 'main')  # nobody signed in
    assert result['success'] is False and 'folder: data.' in result['error']
    assert not os.path.lexists(fresh / 'data')


@needs_git
def test_admin_only_service_may_have_such_a_link(app, tmp_path, store, checkout, local_remotes):
    from factories import make_application, make_user
    from app import db
    from app.services.compose_access_service import ComposeAccessService
    from app.services.deployment_service import DeploymentService
    work = tmp_path / 'web'
    commit_links(checkout, {'data': '/etc'})
    assert GitService.clone_repository(str(work), checkout.as_uri(), 'main', check_links=False)['success']
    head = git('rev-parse', 'HEAD', cwd=work).strip()

    row = make_application(db, user_id=make_user(db, role='admin').id, root_path=str(work))
    assert not ComposeAccessService.others_can_change(row)
    assert GitService.pull_changes(str(work), 'main')['success']
    assert DeploymentService._checkout(row, head)['success']

    row.user_id = make_user(db, role='developer').id
    db.session.commit()
    assert 'folder: data.' in GitService.pull_changes(str(work), 'main')['error']
    assert 'folder: data.' in DeploymentService._checkout(row, head)['error']


def test_uploaded_archive_never_becomes_a_link(tmp_path):
    import zipfile
    from app.services import upload_service
    link = zipfile.ZipInfo('data')
    link.create_system, link.external_attr = 3, 0o120777 << 16
    nested = zipfile.ZipInfo('top/data')
    nested.create_system, nested.external_attr = 3, 0o120777 << 16
    for number, entry in enumerate((link, nested), 1):
        archive = tmp_path / f'{number}.zip'
        with zipfile.ZipFile(archive, 'w') as handle:
            handle.writestr(entry, '/etc')
            handle.writestr(entry.filename.replace('data', 'app.py'), '')
        version = upload_service.extract_version(str(tmp_path / 'app'), str(archive), number)
        assert not os.path.islink(os.path.join(version, 'data'))
        assert os.path.isfile(os.path.join(version, 'data'))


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


# --- database dumps -------------------------------------------------------

def test_snapshots_with_the_same_name_get_their_own_file(tmp_path, monkeypatch):
    from app.services import db_sync_service as mod
    from app.services.db_sync_service import DatabaseSyncService
    snapshots = tmp_path / 'snapshots'
    snapshots.mkdir(mode=0o755)
    monkeypatch.setattr(DatabaseSyncService, 'SNAPSHOT_DIR', str(snapshots))

    def dump(cmd, dest, **_kwargs):
        with open(dest, 'w') as handle:
            handle.write(cmd[-1])
        return {'success': True, 'error': None}

    monkeypatch.setattr(mod, 'run_to_gzip', dump)
    monkeypatch.setattr(mod, 'run_checked', lambda *a, **k: {'success': False, 'output': '', 'error': 'x'})
    first = DatabaseSyncService.create_snapshot('victim', name='shop_1')['snapshot']
    second = DatabaseSyncService.create_snapshot('attacker', name='shop_1')['snapshot']

    assert first['name'] == second['name'] == 'shop_1'
    assert first['file_path'] != second['file_path']
    with open(first['file_path']) as handle:
        assert handle.read() == 'victim'
    if os.name != 'nt':
        assert mode_of(first['file_path']) == 0o600
        assert mode_of(snapshots) == 0o700


def test_panel_dump_is_private_and_hides_the_password(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.services import migration_service as mod
    calls = []
    monkeypatch.setattr(mod, 'DUMP_DIR', str(tmp_path / 'backups' / 'panel-db'))
    monkeypatch.setattr(mod, 'OLD_DUMP_DIR', str(tmp_path / 'old'))
    monkeypatch.setattr(mod, 'run_checked', lambda cmd, **kw: calls.append((cmd, kw['env'])) or {
        'success': True, 'output': '', 'error': None})
    app = SimpleNamespace(config={
        'SQLALCHEMY_DATABASE_URI': 'postgresql+psycopg2://sk:p%40ss@db.example:5433/panel?sslmode=require'})

    result = mod.MigrationService.create_backup(app)

    assert result['success'], result
    (cmd, env), = calls
    assert cmd[1] == 'postgresql://sk@db.example:5433/panel?sslmode=require'
    assert env['PGPASSWORD'] == 'p@ss'
    assert os.path.dirname(result['path']) == mod.DUMP_DIR
    if os.name != 'nt':
        assert mode_of(result['path']) == 0o600
        assert mode_of(mod.DUMP_DIR) == 0o700


def test_older_panel_dumps_are_moved_out_of_reach(tmp_path, monkeypatch):
    from app.services import migration_service as mod
    old = tmp_path / 'old'
    old.mkdir()
    (old / 'serverkit_pre_migration_1.sql').write_text('hashes')
    (old / 'notes.txt').write_text('mine')
    monkeypatch.setattr(mod, 'DUMP_DIR', str(tmp_path / 'panel-db'))
    monkeypatch.setattr(mod, 'OLD_DUMP_DIR', str(old))

    mod.MigrationService._collect_old_dumps()

    assert [p.name for p in old.iterdir()] == ['notes.txt']
    moved = tmp_path / 'panel-db' / 'serverkit_pre_migration_1.sql'
    assert moved.read_text() == 'hashes'
    if os.name != 'nt':
        assert mode_of(moved) == 0o600


# --- copies of app directories --------------------------------------------

@posix_only
def test_copying_a_site_does_not_copy_what_its_links_point_to(tmp_path, monkeypatch):
    from app.services import environment_pipeline_service as mod
    from app.services import upload_service
    secret = tmp_path / 'panel.env'
    secret.write_text('JWT_SECRET_KEY=x')
    site = tmp_path / 'site'
    site.mkdir()
    (site / 'index.php').write_text('<?php')
    (site / 'x').symlink_to(secret)
    monkeypatch.setattr(mod, 'run_privileged', lambda *a, **k: None)

    clone = tmp_path / 'clone'
    assert mod.EnvironmentPipelineService._copy_wordpress_files(str(site), str(clone))['success']
    assert (clone / 'index.php').exists() and (clone / 'x').is_symlink()

    app_dir = tmp_path / 'app'
    version = app_dir / 'versions' / 'v2'
    version.mkdir(parents=True)
    (version / '.env').write_text('A=new')
    site.rename(app_dir / 'current')
    (app_dir / 'current' / '.env').symlink_to(secret)
    assert upload_service.preserve_existing_env(str(app_dir / 'current'), str(version)) is False
    assert (version / '.env').read_text() == 'A=new'
    assert os.path.islink(os.path.join(upload_service.backup_current(str(app_dir)), 'x'))


# --- app variables and docker ---------------------------------------------

def test_app_variables_reach_docker_without_being_on_its_command_line(monkeypatch):
    from app.services.compose_env_service import env_flags
    monkeypatch.setenv('JWT_SECRET_KEY', 'panel')
    args, env = env_flags('-e', {'DB_PASSWORD': 's3cret', 'EMPTY': '', 'LD_PRELOAD': '/app/x.so',
                                 'PATH': '/app/bin', 'odd.key': 'v'})
    assert args == ['-e', 'DB_PASSWORD', '-e', 'EMPTY', '-e', 'LD_PRELOAD=/app/x.so',
                    '-e', 'PATH=/app/bin', '-e', 'odd.key=v']
    assert env['DB_PASSWORD'] == 's3cret' and env['EMPTY'] == ''
    # These would act on the docker command itself, which runs on the host.
    assert 'LD_PRELOAD' not in env and env.get('PATH') == os.environ.get('PATH')
    assert 'JWT_SECRET_KEY' not in env


def test_release_and_build_pass_values_in_the_environment(tmp_path, monkeypatch, fake_subprocess):
    from types import SimpleNamespace
    from app.services import build_service, release_phase_service
    from app.services.docker_service import DockerService
    from app.services.service_connection_service import ServiceConnectionService
    seen = []
    monkeypatch.setattr(ServiceConnectionService, 'needs_shared_network', lambda app: False)
    monkeypatch.setattr(DockerService, 'run', staticmethod(
        lambda args, timeout=60, **kw: seen.append((args, kw.get('env'))) or {'success': True, 'output': ''}))
    assert release_phase_service.run_release(
        SimpleNamespace(id=1), 'img', {'DB_PASSWORD': 's3cret'}, [], 'migrate')['success']

    fake_subprocess.script(['docker'], raises=OSError('stop here'))
    monkeypatch.setattr(build_service.BuildService, '_save_build_log', classmethod(lambda *a: None))
    (tmp_path / 'Dockerfile').write_text('FROM scratch')
    build_service.BuildService.build_with_dockerfile(
        app_id=1, app_path=str(tmp_path), build_args={'NPM_TOKEN': 's3cret'})
    seen += [(args, kwargs.get('env')) for args, kwargs in fake_subprocess.calls]

    carrying = [(args, env) for args, env in seen if env]
    assert len(carrying) == 2
    for args, env in carrying:
        assert not any('s3cret' in part for part in args)
        assert 's3cret' in env.values()


def test_compose_logs_do_not_get_the_panel_environment(monkeypatch, tmp_path):
    from app.services import log_service
    monkeypatch.setenv('JWT_SECRET_KEY', 'panel')
    seen = []
    monkeypatch.setattr(log_service, 'run_checked', lambda cmd, **kw: seen.append(kw.get('env')) or {
        'success': len(seen) > 1, 'output': '', 'error': 'x'})
    log_service.LogService.get_docker_app_logs('web', str(tmp_path))
    assert len(seen) == 2 and all(env is not None and 'JWT_SECRET_KEY' not in env for env in seen)


@posix_only
def test_generated_env_files_are_private(tmp_path, monkeypatch):
    from app.services.build_service import BuildService
    from app.services.compose_env_service import ComposeEnvService
    from app.services.environment_docker_service import EnvironmentDockerService
    override = tmp_path / 'docker-compose.serverkit.yml'
    override.write_text('old')
    override.chmod(0o644)
    monkeypatch.setattr(ComposeEnvService, 'render_override', classmethod(
        lambda cls, *a: {'applies': True, 'path': str(override), 'content': 'A: b'}))
    assert ComposeEnvService.refresh_for_project(str(tmp_path)) == str(override)
    assert mode_of(override) == 0o600

    monkeypatch.setattr(EnvironmentDockerService, 'get_env_directory',
                        classmethod(lambda cls, *a: str(tmp_path / 'env')))
    made = EnvironmentDockerService.generate_compose_file('shop', 'staging', {'wp_port': 8123})
    assert made['success'], made
    assert mode_of(made['env_path']) == 0o600

    monkeypatch.setattr(BuildService, 'CONFIG_DIR', str(tmp_path))
    monkeypatch.setattr(BuildService, 'BUILD_CONFIG', str(tmp_path / 'builds.json'))
    assert BuildService.save_config({'apps': {'1': {'env_vars': {'A': 'b'}}}})['success']
    assert mode_of(tmp_path / 'builds.json') == 0o600
    assert BuildService.get_app_build_config(1) == {'env_vars': {'A': 'b'}}


# --- python services and buildpack detection ------------------------------

def test_package_list_does_not_run_the_apps_pip(tmp_path, monkeypatch):
    from app.services import python_service
    package = tmp_path / 'venv' / 'lib' / 'python3.12' / 'site-packages' / 'Flask-3.0.dist-info'
    package.mkdir(parents=True)
    (package / 'METADATA').write_text('Metadata-Version: 2.1\nName: Flask\nVersion: 3.0\n')
    monkeypatch.setattr(python_service, 'run_checked', lambda *a, **k: pytest.fail('ran a command'))
    service = python_service.PythonService
    assert service.get_installed_packages(str(tmp_path)) == [{'name': 'Flask', 'version': '3.0'}]
    assert service.get_installed_packages(str(tmp_path / 'none')) == []


def test_gunicorn_unit_keeps_the_variables_in_a_file_of_its_own(tmp_path, monkeypatch):
    from app.services import python_service
    service = python_service.PythonService
    unit, variables = tmp_path / 'web.service', tmp_path / 'web.env'
    monkeypatch.setattr(service, '_service_files', staticmethod(lambda name: (str(unit), str(variables))))
    monkeypatch.setattr(python_service.ServiceControl, 'daemon_reload', staticmethod(lambda: None))
    (tmp_path / '.env').write_text('# note\nDB_PASSWORD=s3cret\n')
    assert service.create_gunicorn_service('web', str(tmp_path))['success']
    assert 's3cret' not in unit.read_text()
    assert f'EnvironmentFile=-{variables}\n' in unit.read_text()
    assert variables.read_text() == 'DB_PASSWORD=s3cret\n'
    if os.name != 'nt':
        assert mode_of(variables) == 0o600


@posix_only
def test_python_files_do_not_follow_links_out_of_the_app(tmp_path):
    from app.services.python_service import PythonService
    app_dir, secret = tmp_path / 'web', tmp_path / 'panel.env'
    app_dir.mkdir()
    secret.write_text('JWT_SECRET_KEY=x')
    (app_dir / '.env').symlink_to(secret)
    (app_dir / 'gunicorn.conf.py').symlink_to(secret)

    assert PythonService.get_env_vars(str(app_dir)) == {}
    with pytest.raises(PermissionError):
        PythonService.get_gunicorn_config(str(app_dir))
    assert PythonService.set_env_vars(str(app_dir), {'A': 'b'})['success']
    assert PythonService.save_gunicorn_config(str(app_dir), 'workers = 1')['success']
    assert secret.read_text() == 'JWT_SECRET_KEY=x'
    assert PythonService.get_env_vars(str(app_dir)) == {'A': 'b'}
    assert not mode_of(app_dir / '.env') & 0o007
    assert mode_of(app_dir / 'gunicorn.conf.py') == 0o644


def test_read_only_grant_sees_no_python_values(app, client, tmp_path):
    from factories import headers_for, make_application, make_user
    from app import db
    from app.models.workspace import ResourceGrant
    (tmp_path / '.env').write_text('DATABASE_URL=postgres://u:pw@db/x\nDEBUG=0\n')
    (tmp_path / 'gunicorn.conf.py').write_text("raw_env = ['TOKEN=x']")
    owner, viewer = make_user(db, role='developer'), make_user(db, role='viewer')
    row = make_application(db, app_type='flask', root_path=str(tmp_path), user_id=owner.id)
    db.session.add(ResourceGrant(user_id=viewer.id, resource_type='application',
                                 resource_id=row.id, role='viewer'))
    db.session.commit()
    base = f'/api/v1/python/apps/{row.id}'

    seen = client.get(f'{base}/env', headers=headers_for(viewer))
    assert seen.status_code == 200 and set(seen.json['env_vars'].values()) == {'********'}
    assert client.get(f'{base}/gunicorn', headers=headers_for(viewer)).status_code == 403
    assert client.get(f'{base}/env', headers=headers_for(owner)).json['env_vars']['DEBUG'] == '0'
    assert client.get(f'{base}/gunicorn', headers=headers_for(owner)).status_code == 200


def test_detecting_from_a_server_path_is_admin_only(app, client, tmp_path):
    from factories import headers_for, make_user
    from app import db
    (tmp_path / 'go.mod').write_text('module x\ngo 1.22\n')
    for role, status in (('developer', 403), ('admin', 200)):
        answer = client.post('/api/v1/buildpacks/detect', json={'path': str(tmp_path)},
                             headers=headers_for(make_user(db, role=role)))
        assert answer.status_code == status


@posix_only
def test_detection_ignores_links_out_of_the_repository(tmp_path):
    from app.services.buildpack_service import BuildpackService
    repo, secret = tmp_path / 'repo', tmp_path / 'secret'
    repo.mkdir()
    secret.write_text('web: printed-in-the-plan\ngo 1.22\n')
    for name in ('Procfile', 'go.mod', '.python-version'):
        (repo / name).symlink_to(secret)
    (repo / 'requirements.txt').write_text('flask')
    plan = BuildpackService.detect(str(repo))
    assert plan['language'] == 'python' and 'printed-in-the-plan' not in json.dumps(plan)


def test_wordpress_environments_do_not_get_the_panel_environment(monkeypatch, tmp_path):
    from app.services import environment_docker_service as module
    monkeypatch.setenv('JWT_SECRET_KEY', 'panel')
    compose, seen = tmp_path / 'docker-compose.yml', []
    compose.write_text('services: {}')
    monkeypatch.setattr(module, 'run_checked', lambda cmd, **kw: seen.append(kw.get('env')) or {
        'success': True, 'output': '', 'error': None})
    service = module.EnvironmentDockerService
    service.start_environment(str(compose))
    service.get_environment_status(str(compose))
    service.get_container_logs(str(compose))
    service.exec_in_container(str(compose), 'wordpress', 'id')
    service.stop_environment(str(compose))
    assert len(seen) == 5 and all(env is not None and 'JWT_SECRET_KEY' not in env for env in seen)
