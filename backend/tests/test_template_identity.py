"""Exercise the panel against old and new registries without touching a service."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from app.api.apps import _remove_data_flag
from app.services import database_engine_service as engines
from app.services.application_restore import on_purge_application
from app.services.docker_service import DockerService
from app.services.service_connection_service import ServiceConnectionService
from app.services.template_service import TemplateService as T

LEGACY = ('influxdb', 'mariadb', 'meilisearch', 'mongodb', 'mysql', 'redis')


@pytest.fixture
def repo(tmp_path, monkeypatch):
    T.invalidate_remote_cache()
    monkeypatch.setattr(T, 'CONFIG_DIR', str(tmp_path))
    monkeypatch.setattr(T, 'TEMPLATE_CONFIG', str(tmp_path / 'config.json'))
    monkeypatch.setattr(T, 'TEMPLATES_DIR', str(tmp_path / 'templates'))
    folder = Path(T.TEMPLATES_DIR)
    folder.mkdir()
    index, files, reads = [], {}, []

    def get(url, **kwargs):
        response = Mock()
        if url.endswith('index.json'):
            response.json.return_value = {'templates': [dict(row) for row in index]}
        else:
            tid = Path(url).stem
            reads.append(tid)
            response.content = files[tid]
        return response

    monkeypatch.setattr('app.services.template_catalog.requests.get', get)
    yield folder, index, files, reads
    T.invalidate_remote_cache()


def publish(repo, tid, body):
    _, index, files, _ = repo
    files[tid] = body
    index.append({'id': tid, 'sha256': hashlib.sha256(body).hexdigest()})


def legacy(tid):
    return yaml.safe_dump(dict(id=tid, name=tid, description='Old', version='1.0',
                               compose={'services': {'db': {'image': tid}}})).encode()


def test_real_catalog_pair(repo):
    root = os.environ.get('SERVERKIT_TEST_REGISTRY')
    if not root:
        pytest.skip('Set SERVERKIT_TEST_REGISTRY to the registry checkout')
    root = Path(root)
    _, index, files, reads = repo
    index.extend(json.loads((root / 'index.json').read_bytes())['templates'])
    for entry in index:
        tid = entry['id']
        files[tid] = (root / 'templates' / (tid + '.yaml')).read_bytes()
    before = {tid: T.install_identity(T.local_template(tid)) for tid in LEGACY}
    for iteration in range(2):
        outcome = T.sync_templates()
        assert outcome['success'], (outcome['errors'], outcome['conflicts'])
        assert len(T.list_engine_templates()) == 13
        assert {tid: T.install_identity(T.local_template(tid)) for tid in LEGACY} == before
        if iteration:
            assert not reads and not outcome['synced']
        reads.clear()


def test_stale_synced_engines_do_not_change_discovery_or_retention(repo, app, monkeypatch):
    folder, _, _, reads = repo
    records = {}
    for i, tid in enumerate(LEGACY):
        template = T.local_template(tid)
        records[str(i)] = dict(template_id=tid, template_version=template['version'])
        (folder / (tid + '.yaml')).write_bytes(legacy(tid))
        publish(repo, tid, legacy(tid))
    T.save_config(dict(T.get_config(), installed=records))
    for _ in range(2):
        assert T.sync_templates()['conflicted'] == len(LEGACY)
        assert len(T.list_engine_templates()) == 13
        for i, tid in enumerate(LEGACY):
            row = SimpleNamespace(id=i, name=tid, root_path=None, app_type='docker')
            assert engines.is_engine_app(row)
            assert ServiceConnectionService.spec(row)['port']
            assert not T.check_updates(i)['update_available']
            assert T.update_conflict({'template_version': '1.0', 'template_id': tid},
                                     T.local_template(tid))
            with app.test_request_context('/?purge=true'):
                assert not _remove_data_flag(row)
            with app.test_request_context('/?remove_data=true'):
                assert _remove_data_flag(row)
            assert (folder / (tid + '.yaml')).read_bytes() == legacy(tid)
    assert not reads


def test_missing_or_corrupt_marker_preserves_volume_and_bind_data(repo, app, tmp_path, monkeypatch):
    from app import paths
    from app.services.cron_service import CronService
    root = tmp_path / 'managed'
    root.mkdir()
    marker = root / '.serverkit-template.json'
    marker.write_text('{')
    monkeypatch.setattr(paths, 'APPS_DIR', str(tmp_path))
    monkeypatch.setattr(CronService, 'clear_application', Mock())
    down = Mock()
    monkeypatch.setattr(DockerService, 'compose_down', down)
    row = SimpleNamespace(id=801, root_path=str(root), name='database', source='github',
                          docker_image='MySQL', app_type='docker')
    on_purge_application(row)
    assert marker.is_file()
    assert down.call_args.kwargs['volumes'] is False
    monkeypatch.setattr(engines, 'is_engine_app', Mock(side_effect=OSError('offline')))
    with app.test_request_context('/'):
        assert not _remove_data_flag(row)


def test_remote_install_contract_survives_missing_registry(repo, monkeypatch):
    original = T.local_template('mysql')
    identity = T.install_identity(original)
    records = {'1': {'template_id': 'mysql', 'template_identity': identity}}
    row = SimpleNamespace(id=1, name='db', root_path=None)
    monkeypatch.setattr(T, 'get_config', lambda: {'installed': records})
    monkeypatch.setattr(T, 'local_template', Mock(side_effect=AssertionError))
    assert engines.is_engine_app(row)
    assert ServiceConnectionService.spec(row)['port'] == '3306'
    assert not engines.default_remove_data(row)
    assert 'variables' not in identity
    assert identity['sha256'] and identity['retain_data']


def test_legacy_instance_listing_never_contacts_registry(repo, monkeypatch):
    from app.models import Application
    query = Mock()
    query.order_by.return_value.all.return_value = [SimpleNamespace(id=i, root_path=None)
                                                     for i in range(100)]
    records = {str(i): {'template_id': 'remote-only'} for i in range(100)}
    monkeypatch.setattr(T, 'get_config', lambda: {'installed': records})
    monkeypatch.setattr(Application, 'query_active', lambda: query)
    monkeypatch.setattr(T, 'fetch_remote_templates', Mock(side_effect=AssertionError))
    assert engines.installed_engines() == []


def test_remote_detail_and_sync_verify_same_content_and_keep_last_good(repo):
    folder, index, files, reads = repo
    tid = 'remote-only'
    body = legacy(tid)
    publish(repo, tid, body)
    files[tid] = b'wrong'
    assert 'Checksum mismatch' in T.get_template(tid)['error']
    files[tid] = body
    assert T.sync_templates()['synced'] == 1
    reads.clear()
    assert T.sync_templates()['unchanged'] == 1
    assert not reads
    index.clear()
    publish(repo, tid, legacy('other'))
    assert T.sync_templates()['failed'] == 1
    path = folder / (tid + '.yaml')
    assert path.read_bytes() == body
    path.write_bytes(body + b'\n# operator edit')
    assert T.sync_templates()['conflicted'] == 1
    assert path.read_bytes().endswith(b'operator edit')


def test_revision_source_and_migration_decisions(repo):
    old = dict(id='demo', name='Demo', version='2', revision=3, _sha256='a')
    record = dict(template_id='demo', template_version='2', template_identity=T.install_identity(old))
    assert T.update_conflict(record, dict(old, version='1'))
    assert T.update_conflict(record, dict(old, _origin='other'))
    assert T.update_conflict(record, dict(old, _sha256='b'))
    assert not T.update_conflict(record, dict(old, _sha256='b', revision=4))
    assert T.update_conflict(record, dict(old, version='3', manual_upgrade_from=['2']))
    assert not T.build_install_plan('minio', 'disabled-storage')['success']


def test_original_published_hash_adopted_without_overwriting_operator_files(repo, monkeypatch):
    from app.services import template_catalog
    folder, _, files, _ = repo
    tid = 'legacy'
    old = legacy(tid)
    monkeypatch.setitem(template_catalog._LEGACY_REGISTRY, tid, hashlib.sha256(old).hexdigest())
    path = folder / 'legacy.yaml'
    path.write_bytes(old)
    publish(repo, tid, old + b'revision: 2\n')
    assert T.sync_templates()['synced'] == 1
    assert path.read_bytes() == files[tid]
    path.write_bytes(old + b'# changed')
    assert T.sync_templates()['conflicted'] == 1
    assert path.read_bytes().endswith(b'# changed')


def test_first_use_guidance_contains_no_install_values_or_script():
    template = {'post_install': 'Visit the settings page\nPassword: do-not-print\necho "hello"',
                'scripts': {'post_install': 'run_private_hook'}}
    assert T.setup_instructions(template) == 'Visit the settings page'


@pytest.mark.parametrize('auth', ['token', 'api-key'])
def test_install_and_update_resolve_admin_actor(app, client, auth_headers, monkeypatch, auth):
    from app import db
    from app.models import Application, User
    from app.services.api_key_service import ApiKeyService
    from app.services.deployment_job_service import DeploymentJobService
    admin = User.query.filter_by(username='testadmin').one()
    row = Application(name='demo', app_type='docker', user_id=admin.id)
    db.session.add(row)
    db.session.commit()
    if auth == 'api-key':
        _, key = ApiKeyService.create_key(admin.id, name='template-admin', scopes=['*'])
        auth_headers = {'X-API-Key': key}
    install = Mock(return_value={'success': True})
    update = Mock(return_value={'success': True})
    monkeypatch.setattr(DeploymentJobService, 'install_template', install)
    monkeypatch.setattr(T, 'update_app', update)
    assert client.post('/api/v1/templates/demo/install', headers=auth_headers,
                       json={'app_name': 'demo-app'}).status_code == 202
    assert client.post(f'/api/v1/templates/apps/{row.id}/update', headers=auth_headers,
                       json={}).status_code == 200
    assert install.call_args.kwargs['user_id'] == update.call_args.kwargs['user_id'] == admin.id
