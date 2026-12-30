"""No live listener, Docker daemon, or agent is needed to test template startup."""
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from app import db
from app.models import Application
from app.models.deployment_job import DeploymentJob
from app.services import template_readiness as readiness
from app.services.compose_access_service import ComposeAccessService
from app.services.deployment_job_service import DeploymentJobService
from app.services.deployment_runner import DeploymentPlanRunner
from app.services.docker_service import DockerService
from app.services.template_service import TemplateService
from factories import make_user


@pytest.mark.parametrize(('name', 'path', 'timeout'), [
    ('chroma', '/api/v2/heartbeat', 120),
    ('documenso', '/api/health', 240),
])
def test_bundled_application_probes_use_their_health_routes(name, path, timeout):
    definition = Path(TemplateService.LOCAL_TEMPLATES_DIR) / f'{name}.yaml'
    template = yaml.safe_load(definition.read_bytes())
    spec = readiness.readiness_spec(template, {'HTTP_PORT': '18080'})
    assert (spec['service'], spec['port'], spec['path'], spec['timeout']) == (name, 18080, path, timeout)


def test_authelia_render_preserves_named_volume_and_guards_old_installs(tmp_path):
    definition = Path(TemplateService.LOCAL_TEMPLATES_DIR) / 'authelia.yaml'
    template = yaml.safe_load(definition.read_bytes())
    rendered = TemplateService._render_compose_and_files(template, {'DOMAIN': 'ci.example.test'}, str(tmp_path))
    assert rendered['success']
    assert 'https://auth.ci.example.test' in rendered['files'][0]['content']
    compose = yaml.safe_load(rendered['compose_content'])
    assert 'authelia_config' in compose['volumes']
    assert compose['services']['authelia']['volumes'] == [
        'authelia_config:/config', './configuration.yml:/config/configuration.yml:ro',
    ]
    conflict = TemplateService.update_conflict(
        {'template_id': 'authelia', 'template_version': '4.39'}, template)
    assert 'manual data migration' in conflict


@pytest.fixture
def catalog(app, monkeypatch, tmp_path):
    template = {
        'name': 'Example', 'id': 'example', 'version': '1.0',
        'endpoint': {'service': 'web', 'protocol': 'http', 'port_var': 'UI_PORT',
                     'path': '/ready', 'timeout': 2},
        'variables': {'PORT': {'type': 'string', 'default': '8000'},
                      'UI_PORT': {'type': 'string', 'default': '8100'}},
        'compose': {'services': {
            'setup': {'image': 'test-setup', 'restart': 'no'},
            'web': {'image': 'test', 'ports': ['${UI_PORT}:80']},
        }},
    }

    def no_docker(*args, **kwargs):
        pytest.fail('Unexpected live Docker invocation')

    monkeypatch.setattr(DockerService, 'run', no_docker)
    monkeypatch.setattr(DockerService, 'run_compose', no_docker)
    monkeypatch.setattr(DockerService, 'compose_up_streaming', lambda *a, **k: {'success': True})
    monkeypatch.setattr(TemplateService, 'INSTALLED_DIR', str(tmp_path))
    monkeypatch.setattr(TemplateService, 'get_template', lambda tid: {
        'success': True, 'template': template})
    monkeypatch.setattr(TemplateService, 'get_config', lambda: {})
    monkeypatch.setattr(TemplateService, 'save_config', lambda config: {'success': True})
    clock = iter(range(100))
    monkeypatch.setattr(readiness, 'time', SimpleNamespace(
        monotonic=lambda: next(clock), sleep=lambda seconds: None))
    return template


def _rows():
    return [{'Service': 'web', 'State': 'running'},
            {'Service': 'setup', 'State': 'exited', 'ExitCode': 0}]


def _plan():
    result = TemplateService.build_install_plan('example', 'demo', auto_domain=True)
    assert result['success'], result
    return result['plan']


def test_install_freezes_explicit_primary_protocol_port_and_path(catalog):
    plan = _plan()
    assert plan['port'] == 8100
    assert plan['auto_domain'] and plan['web_endpoint']
    step = plan['steps'][-1]
    assert step['type'] == 'docker.compose.ready'
    assert not any(s['type'] == 'sleep' for s in plan['steps'])
    assert step['readiness'] == {
        'service': 'web', 'services': ['setup', 'web'], 'one_shot_services': ['setup'],
        'protocol': 'http', 'port': 8100, 'path': '/ready', 'timeout': 2,
    }


@pytest.mark.parametrize('port', [8123, 32400])
def test_host_network_uses_the_real_listener_on_the_target(catalog, monkeypatch, port):
    catalog.pop('endpoint')
    catalog['variables'] = [{'name': 'HTTP_PORT', 'type': 'port', 'default': str(port)}]
    catalog['compose']['services'] = {'web': {'image': 'test', 'network_mode': 'host'}}
    monkeypatch.setattr(TemplateService, '_claim_port', lambda *a: pytest.fail('Allocated a mapped port'))
    checks = []
    monkeypatch.setattr(TemplateService, '_port_is_free', lambda p: checks.append(p) or True)
    plan = _plan()
    assert plan['port'] == plan['steps'][-1]['readiness']['port'] == port
    assert plan['variables']['HTTP_PORT'] == str(port)
    assert checks == [port]

    monkeypatch.setattr(TemplateService, '_port_is_free', lambda p: False)
    for install in (TemplateService.build_install_plan, TemplateService.install_template):
        assert 'unavailable' in install('example', 'demo')['error']
        assert 'fixed' in install('example', 'demo', {'HTTP_PORT': '8888'})['error']
    monkeypatch.setattr(TemplateService, '_port_is_free', lambda p: pytest.fail('Checked panel port'))
    remote = TemplateService.build_install_plan('example', 'demo', server_id='agent')
    assert remote['plan']['port'] == port and not remote['plan']['auto_domain']


def test_configurable_host_listener_keeps_its_port_variable(catalog, monkeypatch):
    catalog['variables']['UI_PORT']['type'] = 'port'
    catalog['compose']['services']['web'] = {
        'image': 'test', 'network_mode': 'host', 'environment': ['LISTEN=${UI_PORT}']}
    monkeypatch.setattr(TemplateService, '_claim_port', lambda start: 8200)
    assert _plan()['port'] == 8200


@pytest.mark.parametrize('protocol', ['tcp', 'https'])
def test_incompatible_upstreams_cannot_be_published_as_http(catalog, protocol):
    catalog['endpoint']['protocol'] = protocol
    plan = _plan()
    assert not plan['auto_domain'] and not plan['web_endpoint']


@pytest.mark.parametrize(('key', 'bad'), [('service', 'missing'), ('service', 'setup'),
                                         ('port_var', 'UNDECLARED'), ('protocol', 'smtp'),
                                         ('path', '//other'), ('timeout', -1)])
def test_bad_endpoint_blocks_before_install(catalog, key, bad):
    catalog['endpoint'][key] = bad
    result = TemplateService.build_install_plan('example', 'demo')
    assert not result['success']


@pytest.mark.parametrize('failure', ['exited', 'unhealthy', 'missing', 'one_shot', 'http500', 'tcp'])
def test_failed_start_does_not_register_a_running_service(catalog, monkeypatch, failure):
    rows = _rows()
    if failure == 'tcp':
        catalog['endpoint']['protocol'] = 'tcp'
    elif failure == 'exited':
        rows[0]['State'] = 'exited'
    elif failure == 'unhealthy':
        rows[0]['Health'] = 'unhealthy'
    elif failure == 'missing':
        rows.pop(0)
    elif failure == 'one_shot':
        rows[1]['ExitCode'] = 1
    monkeypatch.setattr(DockerService, 'compose_ps', lambda *a, **k: rows)
    monkeypatch.setattr(DockerService, 'check_port_accessible', lambda port: {'accessible': False})
    monkeypatch.setattr(readiness.http.client, 'HTTPConnection', lambda *a, **k: SimpleNamespace(
        request=lambda *a: None, getresponse=lambda: SimpleNamespace(status=500), close=lambda: None))
    result = DeploymentJobService.install_template(
        'example', 'demo', user_id=make_user(db, role='admin').id, wait=True)
    assert not result['success'], result
    assert result['job']['status'] == 'failed'
    assert result['job']['result']['readiness'] == 'failed'
    if failure == 'http500':
        assert '500' in result['error']
    assert Application.query.filter_by(name='demo').first() is None


def test_verified_start_registers_application_with_correct_port(catalog, monkeypatch):
    rows = _rows()
    starting = [dict(rows[0], Health='starting'), rows[1]]
    samples = iter([starting, rows])
    monkeypatch.setattr(DockerService, 'compose_ps', lambda *a, **k: next(samples))
    monkeypatch.setattr(DockerService, 'check_port_accessible', lambda port: {'accessible': True})
    requested = []
    monkeypatch.setattr(readiness.http.client, 'HTTPConnection', lambda host, port, **k:
                        SimpleNamespace(request=lambda method, path: requested.append((host, port, path)),
                                        getresponse=lambda: SimpleNamespace(status=302),
                                        close=lambda: None))
    remembered = []
    monkeypatch.setattr(ComposeAccessService, 'remember_install',
                        lambda app, user_id: remembered.append((app.name, user_id)))
    admin = make_user(db, role='admin').id
    result = DeploymentJobService.install_template('example', 'demo', user_id=admin, wait=True)
    assert result['success'], result
    assert remembered == [('demo', admin)]
    assert result['job']['result']['readiness'] == 'ready'
    row = Application.query.filter_by(name='demo').one()
    assert row.status == 'running' and row.port == 8100 and row.healthcheck_path == '/ready'
    assert requested == [('127.0.0.1', 8100, '/ready')]


def test_listener_disappears_before_finalization(catalog, monkeypatch):
    monkeypatch.setattr(DockerService, 'compose_ps', lambda *a, **k: _rows())
    monkeypatch.setattr(readiness, '_probe', lambda spec: (True, 'HTTP 200'))
    monkeypatch.setattr(DockerService, 'check_port_accessible', lambda port: {'accessible': False})
    result = DeploymentJobService.install_template(
        'example', 'demo', user_id=make_user(db, role='admin').id, wait=True)
    assert not result['success'] and 'not listening' in result['error']
    assert result['job']['result']['readiness'] == 'failed'
    assert Application.query.filter_by(name='demo').first() is None


def test_remote_reports_degraded_instead_of_probing_the_panel(catalog, monkeypatch):
    job = DeploymentJob(kind='template_install', id='remote-ready', target_server_id='remote')
    runner = DeploymentPlanRunner(job)
    rows = [{'service': 'web', 'state': 'running'},
            {'service': 'setup', 'state': 'exited', 'status': 'Exited (0) 1 minute ago'}]
    monkeypatch.setattr(runner, '_send_agent_command', lambda *a, **k: rows)
    monkeypatch.setattr(runner, 'log', lambda *a, **k: None)
    monkeypatch.setattr(readiness, '_probe', lambda spec: pytest.fail('Probed local port'))
    step = _plan()['steps'][-1]
    assert runner._execute_step(step)['readiness'] == 'degraded'
    rows[0]['status'] = 'Up 1 minute (healthy)'
    assert runner._execute_step(step)['readiness'] == 'ready'
    rows[1]['status'] = 'Exited (1) 1 minute ago'
    with pytest.raises(RuntimeError, match='One-shot'):
        runner._execute_step(step)


def test_legacy_installer_refuses_unready_and_preserves_volumes(catalog, monkeypatch):
    stopped = []
    monkeypatch.setattr(DockerService, 'compose_up', lambda *a, **k: {'success': True})
    monkeypatch.setattr(DockerService, 'compose_ps', lambda *a, **k: _rows())
    monkeypatch.setattr(readiness, '_probe', lambda spec: (False, 'HTTP 500'))
    monkeypatch.setattr(DockerService, 'compose_down', lambda path, volumes: stopped.append(volumes))
    result = TemplateService.install_template('example', 'demo')
    assert not result['success'] and '500' in result['error']
    assert stopped == [False]
    assert Application.query.filter_by(name='demo').first() is None
