"""Panel variables reach compose's own ${VAR} resolution, not only containers.

The overlay (docker-compose.serverkit.yml) puts an app's variables into each
container's environment, but `docker compose` resolves `${VAR}` in the compose
file, and reads build `secrets:` with `environment:`, from its own process env
and the project `.env`. A variable set only in the panel therefore failed with:

    error while interpolating services.db.environment.POSTGRES_PASSWORD:
    required variable POSTGRES_PASSWORD is missing a value

These tests check the env every compose command now runs with.
"""
import os
import shutil
import subprocess

import pytest

from test_compose_env_overlay import _make_compose_app, _make_scoped_group, _set_local


def test_app_variables_join_the_process_env(app, tmp_path, monkeypatch):
    from app.services.compose_env_service import ComposeEnvService
    monkeypatch.setenv('SK_TEST_INHERITED', 'kept')
    monkeypatch.setenv('POSTGRES_PASSWORD', 'from-shell')
    with app.app_context():
        a = _make_compose_app(tmp_path, workspace_id=99)
        _set_local(a.id, 'POSTGRES_PASSWORD', 'from-panel', is_secret=True)
        _set_local(a.id, 'GH_TOKEN', 'ghp_x', target_service='web')
        _make_scoped_group('workspace', 99, 'DOMAIN', 'example.com')

        env = ComposeEnvService.interpolation_env(str(tmp_path))

    assert env['POSTGRES_PASSWORD'] == 'from-panel'
    # Compose resolves ${VAR} file-wide, so a service-targeted variable counts too.
    assert env['GH_TOKEN'] == 'ghp_x'
    assert env['DOMAIN'] == 'example.com'
    assert env['SK_TEST_INHERITED'] == 'kept'


def test_no_variables_means_inherit_the_env(app, tmp_path):
    from app.services.compose_env_service import ComposeEnvService
    with app.app_context():
        _make_compose_app(tmp_path, workspace_id=99)
        assert ComposeEnvService.interpolation_env(str(tmp_path)) is None


def test_unmanaged_dir_means_inherit_the_env(app, tmp_path):
    from app.services.compose_env_service import ComposeEnvService
    with app.app_context():
        assert ComposeEnvService.interpolation_env(str(tmp_path)) is None
        assert ComposeEnvService.interpolation_env(None) is None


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
        DockerService.run_compose(['docker', 'compose', 'config'], cwd=str(tmp_path))

    assert calls[-1][1]['env']['POSTGRES_PASSWORD'] == 'from-panel'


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
    from app.services import bootstrap_service
    from app.services.docker_service import DockerService
    from app.utils import system
    calls = _capture_run_checked(monkeypatch, system)
    monkeypatch.setattr(DockerService, '_get_compose_cmd', classmethod(lambda cls: ['docker', 'compose']))
    with app.app_context():
        a = _make_compose_app(tmp_path, workspace_id=99)
        _set_local(a.id, 'POSTGRES_PASSWORD', 'from-panel')
        bootstrap_service.BootstrapService._docker_run(a, 'web', 'node migrate.js', 60)

    cmd, kwargs = calls[-1]
    assert cmd[cmd.index('run') - 1].endswith('docker-compose.serverkit.yml')
    assert cmd[-4:] == ['--rm', 'web', 'node', 'migrate.js']
    assert kwargs['env']['POSTGRES_PASSWORD'] == 'from-panel'


@pytest.mark.skipif(not shutil.which('docker'), reason='needs the docker CLI')
def test_real_compose_resolves_a_required_panel_variable(app, tmp_path):
    """End to end with the real compose parser: `${VAR:?}` resolves from the panel."""
    from app.services.docker_service import DockerService
    with app.app_context():
        a = _make_compose_app(tmp_path, workspace_id=99)
        with open(os.path.join(str(tmp_path), 'docker-compose.yml'), 'w', encoding='utf-8') as f:
            f.write('services:\n  db:\n    image: postgres:16\n    environment:\n'
                    '      POSTGRES_PASSWORD: ${PANEL_ONLY_PW:?set PANEL_ONLY_PW}\n')
        _set_local(a.id, 'PANEL_ONLY_PW', 'from-panel')
        cmd = DockerService._get_compose_cmd() + ['config']
        if subprocess.run(cmd[:-1] + ['version'], capture_output=True).returncode != 0:
            pytest.skip('docker compose is not usable here')
        result = DockerService.run_compose(cmd, cwd=str(tmp_path), timeout=60)

    assert result['success'], result['error']
    assert 'from-panel' in result['output']
