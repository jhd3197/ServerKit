"""Panel variables reach compose's own ${VAR} resolution, not only containers.

The overlay (docker-compose.serverkit.yml) puts an app's variables into each
container's environment, but `docker compose` resolves `${VAR}` in the compose
file, and reads build `secrets:` with `environment:`, from its own process env
and the project `.env`. A variable set only in the panel therefore failed with:

    error while interpolating services.db.environment.POSTGRES_PASSWORD:
    required variable POSTGRES_PASSWORD is missing a value

These tests check the env every compose command now runs with.
"""
import pytest
import yaml

from test_compose_env_overlay import _make_compose_app, _make_scoped_group, _set_local


def test_app_variables_join_the_process_env(app, tmp_path, monkeypatch):
    from app.services.compose_env_service import ComposeEnvService
    monkeypatch.setenv('SK_TEST_INHERITED', 'kept')
    monkeypatch.setenv('POSTGRES_PASSWORD', 'from-shell')
    monkeypatch.setenv('SECRET_KEY', 'panel-only')
    monkeypatch.setenv('DATABASE_URL', 'panel-db')
    with app.app_context():
        a = _make_compose_app(tmp_path, workspace_id=99)
        _set_local(a.id, 'POSTGRES_PASSWORD', 'from-panel', is_secret=True)
        _set_local(a.id, 'DATABASE_URL', 'app-db')
        _make_scoped_group('workspace', 99, 'DOMAIN', 'example.com')

        env = ComposeEnvService.interpolation_env(str(tmp_path))

    assert env['POSTGRES_PASSWORD'] == 'from-panel'
    assert env['DATABASE_URL'] == 'app-db'
    assert 'SECRET_KEY' not in env
    assert env['DOMAIN'] == 'example.com'
    assert env['SK_TEST_INHERITED'] == 'kept'


def test_service_targets_stay_in_the_overlay(app, tmp_path):
    from app.services.compose_env_service import ComposeEnvService
    with app.app_context():
        a = _make_compose_app(tmp_path, workspace_id=99)
        _make_scoped_group('workspace', 99, 'DOMAIN', 'shared.example.com')
        _make_scoped_group('workspace', 99, 'DB_ONLY', 'db-secret', target_service='db')
        _set_local(a.id, 'DOMAIN', 'web.example.com', target_service='web')
        _set_local(a.id, 'WEB_ONLY', 'web-secret', is_secret=True, target_service='web')
        values = ComposeEnvService.interpolation_values(str(tmp_path))
        overlay = ComposeEnvService.render_override(str(tmp_path))

    assert values == {'DOMAIN': 'shared.example.com'}
    services = yaml.safe_load(overlay['content'])['services']
    assert services['web']['environment'] == {'DOMAIN': 'web.example.com', 'WEB_ONLY': 'web-secret'}
    assert services['db']['environment'] == {'DOMAIN': 'shared.example.com', 'DB_ONLY': 'db-secret'}


def test_docker_client_uses_host_settings(app, tmp_path, monkeypatch):
    from app.services.compose_env_service import ComposeEnvService
    from app.services.env_service import EnvService
    controls = ('PATH', 'HOME', 'COMPOSE_FILE', 'COMPOSE_PROJECT_NAME', 'DOCKER_HOST',
                'DOCKER_CONFIG', 'BUILDKIT_HOST', 'LD_PRELOAD', 'PYTHONPATH',
                'BASH_ENV', 'https_proxy', 'NODE_OPTIONS', 'XDG_CONFIG_HOME')
    values = dict.fromkeys(controls, 'container')
    values.update({'INVALID=KEY': 'bad', 'INVALID_VALUE': 'bad\x00data', 'PORT': '8080'})
    monkeypatch.setenv('DOCKER_HOST', 'host')
    monkeypatch.setattr(EnvService, 'get_effective_env_for_services', lambda *_: {'': values})
    with app.app_context():
        _make_compose_app(tmp_path)
        assert ComposeEnvService.interpolation_values(str(tmp_path)) == {'PORT': '8080'}
        env = ComposeEnvService.interpolation_env(str(tmp_path))

    assert env['DOCKER_HOST'] == 'host'
    assert env['PORT'] == '8080'
    assert all(env.get(key) != 'container' for key in controls)


def test_no_panel_secrets_even_without_interpolation_values(app, tmp_path, monkeypatch):
    from app.services.compose_env_service import ComposeEnvService
    monkeypatch.setenv('SERVERKIT_ENCRYPTION_KEY', 'panel-only')
    with app.app_context():
        for path in (None, str(tmp_path)):
            assert ComposeEnvService.interpolation_values(path) == {}
            assert 'SERVERKIT_ENCRYPTION_KEY' not in ComposeEnvService.interpolation_env(path)
        _make_compose_app(tmp_path)
        assert 'SERVERKIT_ENCRYPTION_KEY' not in ComposeEnvService.interpolation_env(str(tmp_path))


def _capture_run_checked(monkeypatch, module):
    calls = []

    def fake(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return {'success': True, 'output': '', 'error': None, 'returncode': 0}

    monkeypatch.setattr(module, 'run_checked', fake)
    return calls


def test_run_compose_passes_the_app_env(app, tmp_path, monkeypatch):
    from app.services import docker_service
    from app.services.docker_service import DockerService
    calls = _capture_run_checked(monkeypatch, docker_service)
    with app.app_context():
        a = _make_compose_app(tmp_path, workspace_id=99)
        _set_local(a.id, 'POSTGRES_PASSWORD', 'from-panel')
        _set_local(a.id, 'GH_TOKEN', 'build-secret', is_secret=True)
        DockerService.run_compose(['docker', 'compose', 'config'], cwd=str(tmp_path))

    assert calls[-1][1]['env']['POSTGRES_PASSWORD'] == 'from-panel'
    assert calls[-1][1]['env']['GH_TOKEN'] == 'build-secret'


def test_compose_logs_resolves_panel_variables(app, tmp_path, monkeypatch):
    from app.services import docker_service
    from app.services.docker_service import DockerService
    calls = _capture_run_checked(monkeypatch, docker_service)
    monkeypatch.setattr(DockerService, '_compose_cmd', ['docker', 'compose'])
    with app.app_context():
        a = _make_compose_app(tmp_path)
        _set_local(a.id, 'TAG', 'latest')
        DockerService.compose_logs(str(tmp_path), service='web')
    cmd, kwargs = calls[-1]
    assert 'logs' in cmd and kwargs['merge_stderr']
    assert kwargs['env']['TAG'] == 'latest'


def test_streaming_deploy_passes_the_app_env(app, tmp_path, monkeypatch, fake_subprocess):
    """compose_up_streaming is the deploy path and runs its own Popen."""
    from app.services.docker_service import DockerService
    fake_subprocess.script(['docker', 'compose'], stdout='')
    monkeypatch.setattr(DockerService, '_is_compose_v2', classmethod(lambda cls: True))
    monkeypatch.setattr(DockerService, '_get_compose_cmd', classmethod(lambda cls: ['docker', 'compose']))

    with app.app_context():
        a = _make_compose_app(tmp_path, workspace_id=99)
        _set_local(a.id, 'POSTGRES_PASSWORD', 'from-panel')
        result = DockerService.compose_up_streaming(str(tmp_path), on_line=lambda line: None)

    assert result['success'] is True
    assert fake_subprocess.kwargs_for(['docker', 'compose'])['env']['POSTGRES_PASSWORD'] == 'from-panel'


def test_bootstrap_run_uses_the_overlay_and_the_app_env(app, tmp_path, monkeypatch):
    from app.services import bootstrap_service, docker_service
    from app.services.docker_service import DockerService
    calls = _capture_run_checked(monkeypatch, docker_service)
    monkeypatch.setattr(DockerService, '_get_compose_cmd', classmethod(lambda cls: ['docker', 'compose']))
    with app.app_context():
        a = _make_compose_app(tmp_path, workspace_id=99)
        _set_local(a.id, 'POSTGRES_PASSWORD', 'from-panel')
        bootstrap_service.BootstrapService._docker_run(a, 'web', 'node migrate.js', 60)

    cmd, kwargs = calls[-1]
    assert cmd[cmd.index('run') - 1].endswith('docker-compose.serverkit.yml')
    assert cmd[-4:] == ['--rm', 'web', 'node', 'migrate.js']
    assert kwargs['env']['POSTGRES_PASSWORD'] == 'from-panel'


def test_real_compose_resolves_a_required_panel_variable(app, tmp_path, monkeypatch):
    """End to end with the real compose parser: `${VAR:?}` resolves from the panel."""
    from app.services.docker_service import DockerService
    from app.utils.system import run_checked
    monkeypatch.setattr(DockerService, '_compose_cmd', None)
    cmd = DockerService._get_compose_cmd()
    if not run_checked(cmd + ['version'], timeout=30)['success']:
        pytest.skip('docker compose is not usable here')
    with app.app_context():
        a = _make_compose_app(tmp_path, workspace_id=99)
        (tmp_path / 'docker-compose.yml').write_text(
            'services:\n  db:\n    image: postgres:16\n    environment:\n'
            '      POSTGRES_PASSWORD: ${PANEL_ONLY_PW:?set PANEL_ONLY_PW}\n'
            '      POSTGRES_USER: ${DB_USER}\n', encoding='utf-8')
        (tmp_path / '.env').write_text('DB_USER=from-dotenv\n', encoding='utf-8')
        _set_local(a.id, 'PANEL_ONLY_PW', 'from-panel')
        _set_local(a.id, 'DB_USER', 'app-user')
        result = DockerService.run_compose(cmd + ['config'], cwd=str(tmp_path), timeout=60)

    assert result['success'], result['error']
    env = yaml.safe_load(result['output'])['services']['db']['environment']
    assert env['POSTGRES_PASSWORD'] == 'from-panel'
    assert env['POSTGRES_USER'] == 'app-user'
