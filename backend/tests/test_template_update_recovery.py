"""Template update fault injection. All Compose and image operations are fakes."""
import json
import os
from pathlib import Path

import pytest
import yaml

from app.services import deploy_settings, health_gate
from app.services.docker_service import DockerService
from app.services.template_service import TemplateService
from app.services.template_update import COMPOSE, ENV, MARKER, OVERLAY
from test_deploy_preflight import _install_template_app, _stub_compose


def _contents(path):
    return {p.name: p.read_bytes() for p in path.iterdir() if p.is_file()}


@pytest.fixture
def release(app, tmp_path, monkeypatch):
    def no_docker(*args, **kwargs):
        pytest.fail('Unexpected real Docker invocation')

    monkeypatch.setattr(DockerService, 'run', no_docker)
    monkeypatch.setattr(DockerService, 'run_compose', no_docker)
    render = TemplateService.generate_compose
    calls = _stub_compose(monkeypatch, config={'services': {'web': {'build': '.'}}})
    root = tmp_path / 'example'
    root.mkdir()
    row, _ = _install_template_app(monkeypatch, root)
    (root / 'Dockerfile').write_bytes(b'FROM previous\n')
    (root / 'site.ini').write_bytes(b'old config')
    (root / ENV).write_bytes(b'# operator\nCUSTOM=keep\nAPP_NAME=example')
    (root / OVERLAY).write_bytes(b'# managed environment\n')
    (root / 'untouched.txt').write_bytes(b'operator data')
    template = {
        'id': 'ghost', 'name': 'ghost', 'version': '2.0',
        'variables': [{'name': 'EXTRA', 'type': 'string', 'default': 'abc'}],
        'compose': {'services': {'web': {'build': '.', 'volumes': ['state:/etc/site']}},
                    'volumes': {'state': {}}},
        'files': [
            {'path': 'Dockerfile', 'content': 'FROM candidate'},
            {'path': '/etc/site/site.ini', 'content': 'extra=${EXTRA}'},
            {'path': '/etc/site/new.conf', 'content': 'new'},
        ],
    }
    monkeypatch.setattr(TemplateService, 'get_template', classmethod(
        lambda cls, tid: {'success': True, 'template': template}))
    monkeypatch.setattr(TemplateService, 'generate_compose', render)
    saved = []
    monkeypatch.setattr(TemplateService, 'save_config', classmethod(
        lambda cls, config: saved.append(config) or {'success': True}))
    return row, root, template, calls, saved


def test_preflight_build_sees_the_release_that_goes_live(release, monkeypatch):
    row, root, _, calls, saved = release
    before = _contents(root)
    staged = {}

    def build(path, **kwargs):
        stage = Path(path)
        assert stage != root and stage.name == root.name
        assert _contents(root) == before
        staged.update(_contents(stage))
        calls.append('build')
        return {'success': True}

    monkeypatch.setattr(DockerService, 'compose_build', build)
    result = TemplateService.update_app(row.id)
    assert result['success'], result
    assert calls.index('build') < calls.index('DOWN') < calls.index('UP')
    assert staged['Dockerfile'] == b'FROM candidate'
    assert staged['site.ini'] == b'extra=abc'
    assert staged['new.conf'] == b'new'
    assert staged[ENV] == before[ENV] + b'\nEXTRA=abc\n'
    assert './site.ini:/etc/site/site.ini' in yaml.safe_load(staged[COMPOSE])['services']['web']['volumes']
    marker = json.loads(staged[MARKER])
    assert marker['template_version'] == '2.0'
    assert saved[0]['installed'][str(row.id)]['template_identity'] == marker['template_identity']
    assert _contents(root) == {**before, **staged}
    assert list(root.parent.iterdir()) == [root]


def test_second_file_failure_keeps_the_live_release_intact(release, monkeypatch):
    row, root, _, calls, saved = release
    before = _contents(root)

    def fail(cls, files, path, compose, variables):
        (Path(path) / 'Dockerfile').write_text('partial')
        return {'success': False, 'error': 'second file failed'}

    monkeypatch.setattr(TemplateService, '_process_template_files', classmethod(fail))
    result = TemplateService.update_app(row.id)
    assert not result['success'] and 'second file failed' in result['error']
    assert 'DOWN' not in calls and 'UP' not in calls
    assert _contents(root) == before and not saved
    assert list(root.parent.iterdir()) == [root]


@pytest.mark.parametrize('fault', ['stop', 'replace', 'up', 'raise', 'health', 'metadata', 'post'])
def test_every_failure_after_stop_restores_files_and_verifies_old_image(
        release, monkeypatch, fault):
    row, root, template, calls, saved = release
    before = _contents(root)
    tags = {}
    monkeypatch.setattr(DockerService, 'tag_image', lambda src, dst:
                        tags.update({dst: src}) or {'success': True})

    def up(path, compose_file=None, **kwargs):
        if compose_file == COMPOSE:
            calls.append('candidate')
            (root / OVERLAY).write_bytes(b'candidate env')
            if fault == 'raise':
                raise OSError('failed during start')
            return {'success': fault != 'up', 'error': 'candidate failed'}
        calls.append('recovery')
        service = yaml.safe_load((root / compose_file).read_text())['services']['web']
        assert tags[service['image']] == 'sha256:old-web'
        assert service['pull_policy'] == 'never'
        for name, original in before.items():
            assert (root / name).read_bytes() == original
        assert not (root / 'new.conf').exists()
        return {'success': True}

    def gate(*args, **kwargs):
        calls.append('gate')
        if fault == 'health' and 'recovery' not in calls:
            raise health_gate.HealthGateError('candidate health check failed')

    row.port = 8000
    row.healthcheck_path = '/ready'
    monkeypatch.setattr(health_gate, 'gate_for_app', gate)
    monkeypatch.setattr(DockerService, 'check_port_accessible', lambda port: {'accessible': True})
    monkeypatch.setattr(DockerService, 'compose_up', up)
    if fault == 'stop':
        monkeypatch.setattr(DockerService, 'compose_down', lambda path: {'success': False})
    if fault == 'replace':
        replace = os.replace

        def fail_once(src, dst):
            if Path(dst) == root / 'site.ini' and Path(src).name == 'site.ini':
                raise OSError('disk full')
            replace(src, dst)

        monkeypatch.setattr(os, 'replace', fail_once)
    if fault == 'metadata':
        monkeypatch.setattr(TemplateService, 'save_config', classmethod(
            lambda cls, config: {'success': False, 'error': 'cannot save'}))
    if fault == 'post':
        template['scripts'] = {'post_update': 'post'}
        monkeypatch.setattr(TemplateService, '_run_script', classmethod(
            lambda *args: {'success': False, 'error': 'post failed'}))
    result = TemplateService.update_app(row.id)
    assert result['success'] is False and result['restored'] is True, result
    assert calls[-2:] == ['recovery', 'gate']
    assert _contents(root) == before and not saved
    assert list(root.parent.iterdir()) == [root]


@pytest.mark.parametrize('failure', ['wrong image', 'no listener'])
def test_recovery_is_incomplete_until_the_previous_service_answers(release, monkeypatch, failure):
    row, root, _, calls, saved = release
    before = _contents(root)
    row.port = 8000
    monkeypatch.setattr(deploy_settings, 'get', lambda *args: 0)
    monkeypatch.setattr(DockerService, 'check_port_accessible', lambda port: {'accessible': False})
    monkeypatch.setattr(DockerService, 'get_container', lambda cid: {
        'Image': 'sha256:wrong' if 'DOWN' in calls and failure == 'wrong image' else 'sha256:old'})
    monkeypatch.setattr(DockerService, 'compose_up', lambda path, compose_file=None, **kw: {
        'success': compose_file != COMPOSE, 'error': 'candidate failed'})
    result = TemplateService.update_app(row.id)
    assert not result['success'] and result['restored'] is False, result
    assert 'candidate failed' in result['error'] and result['recovery_error']
    assert (Path(result['recovery_path']) / 'recovery.yml').is_file()
    assert _contents(root) == before and not saved


@pytest.mark.parametrize('name', ['.env', '.serverkit-template.json', 'Dockerfile', 'docker-compose.yml'])
def test_companion_collisions_are_blocked(release, name):
    row, root, template, calls, saved = release
    before = _contents(root)
    template['files'].append({'path': f'/other/{name}', 'content': 'bad'})
    result = TemplateService.update_app(row.id)
    assert not result['success'] and 'duplicate' in result['error']
    assert _contents(root) == before and 'DOWN' not in calls and not saved


def test_an_edit_during_preflight_is_not_overwritten(release, monkeypatch):
    row, root, _, calls, saved = release
    original = _contents(root)

    def edit(*args, **kwargs):
        (root / ENV).write_bytes(b'operator change')
        return {'success': True}

    monkeypatch.setattr(DockerService, 'compose_build', edit)
    result = TemplateService.update_app(row.id)
    assert not result['success'] and 'changed during preflight' in result['error']
    assert _contents(root) == {**original, ENV: b'operator change'}
    assert 'DOWN' not in calls and not saved


def test_database_image_upgrades_require_a_separate_migration(release):
    row, root, template, calls, saved = release
    (root / COMPOSE).write_text('services: {db: {image: "postgres:14"}}')
    template['compose']['services']['db'] = {'image': 'postgres:18'}
    result = TemplateService.update_app(row.id)
    assert not result['success'] and 'data migration' in result['error']
    assert 'DOWN' not in calls and not saved


@pytest.mark.parametrize('name', ['wordpress', 'wordpress-external-db'])
@pytest.mark.parametrize(('previous', 'expected'), [
    ('7.1.4-php8.3-apache', '7.1.5-php8.3-apache'),
    ('7.1.4-php8.2-apache', '7.1.4-php8.2-apache'),
])
def test_wordpress_advances_only_its_generated_image_tag(
        release, monkeypatch, name, previous, expected):
    row, root, template, _, _ = release
    installed = {'template_id': name, 'template_version': '7.1.4'}
    monkeypatch.setattr(TemplateService, 'get_config', lambda: {'installed': {str(row.id): installed}})
    (root / MARKER).write_text(json.dumps({**installed, 'variables': {'VERSION': previous}}))
    (root / ENV).write_bytes(f'CUSTOM=keep\r\nVERSION={previous}\r\n'.encode())
    template.update(id=name, version='7.1.5', variables=[
        {'name': 'VERSION', 'default': '7.1.5-php8.3-apache'}],
        files=[{'path': 'Dockerfile', 'content': 'FROM wordpress:${VERSION}'}])
    result = TemplateService.update_app(row.id)
    assert result['success'], result
    assert (root / 'Dockerfile').read_text() == f'FROM wordpress:{expected}'
    assert json.loads((root / MARKER).read_bytes())['variables']['VERSION'] == expected
    assert (root / ENV).read_bytes().startswith(f'CUSTOM=keep\r\nVERSION={expected}\r\n'.encode())
