"""Admin-only purge previews must follow the same policy as the destructive hook."""
import pytest

from app import db, paths
from app.models import Application
from app.models.app_attachment import AppAttachment
from app.services import application_restore
from app.services.docker_service import DockerService
from app.services.template_service import TemplateService
from factories import make_application, make_server


@pytest.fixture
def provider(app, tmp_path, monkeypatch):
    directory = tmp_path / 'cache'
    directory.mkdir()
    monkeypatch.setattr(paths, 'APPS_DIR', str(tmp_path))
    row = make_application(db, name='cache', source='template', root_path=str(directory))
    consumer = make_application(db, name='shop')
    attachment = AppAttachment(app_id=consumer.id, service_app_id=row.id, kind='cache')
    attachment.details = {'secret': 'attachment-must-stay-private'}
    db.session.add(attachment)
    db.session.commit()
    monkeypatch.setattr(TemplateService, 'get_config', lambda: {'installed': {str(row.id): {
        'template_id': 'cache',
        'template_identity': {'id': 'cache', 'retain_data': True},
    }}})
    monkeypatch.setattr(DockerService, 'get_compose_config', lambda project: {
        'success': True, 'config': {
            'name': 'cache',
            'services': {'cache': {'environment': {'SECRET': 'compose-must-stay-private'}}},
            'volumes': {
                'data': {}, 'logs': {'name': 'shared_logs', 'external': True},
                'custom': {'name': 'explicitly-named'},
            },
        }})
    monkeypatch.setattr(DockerService, 'compose_down', lambda *a, **k: pytest.fail('Unexpected stop'))
    return row, consumer, f'/api/v1/apps/{row.id}/purge-impact'


def test_only_admins_can_preview_attached_services(provider, client, viewer_headers,
                                                  developer_headers, auth_headers):
    _, _, url = provider
    assert client.get(url).status_code == 401
    assert client.get(url, headers=viewer_headers).status_code == 403
    assert client.get(url, headers=developer_headers).status_code == 403
    assert client.get('/api/v1/apps/99999/purge-impact', headers=auth_headers).status_code == 404


def test_preview_is_read_only_and_shows_named_volumes_and_consumers(provider, client, auth_headers):
    row, consumer, url = provider
    response = client.get(url, headers=auth_headers)
    assert response.status_code == 200, response.get_json()
    result = response.get_json()
    assert 'must-stay-private' not in response.get_data(as_text=True)
    assert result['consumers'] == [{'app_id': consumer.id, 'name': 'shop',
                                    'kind': 'cache', 'in_recycle_bin': False}]
    assert not result['remove_data'] and not result['remove_directory']
    assert result['volumes_verified']
    assert not any(v['remove'] for v in result['volumes'])
    explicit = client.get(f'{url}?remove_data=true', headers=auth_headers).get_json()
    assert explicit['remove_data'] and explicit['remove_directory']
    assert {v['name']: v['remove'] for v in explicit['volumes']} == {
        'cache_data': True, 'shared_logs': False, 'explicitly-named': True,
    }
    assert Application.query_active().filter_by(id=row.id).count() == 1
    assert AppAttachment.query.filter_by(service_app_id=row.id).count() == 1


def test_recycle_bin_uses_its_own_policy_even_with_query_flag(provider, client, auth_headers):
    row, consumer, url = provider
    row.soft_delete()
    consumer.soft_delete()
    db.session.commit()
    preview = client.get(f'{url}?remove_data=true', headers=auth_headers).get_json()
    assert preview['in_recycle_bin'] and not preview['remove_data']
    assert preview['consumers'][0]['in_recycle_bin']


def test_unavailable_compose_is_not_a_verified_empty_inventory(
        provider, client, auth_headers, monkeypatch):
    _, _, url = provider
    monkeypatch.setattr(DockerService, 'get_compose_config',
                        lambda path: {'success': False, 'error': 'sensitive data'})
    preview = client.get(url, headers=auth_headers).get_json()
    assert not preview['volumes_verified'] and preview['volumes'] == []
    assert 'sensitive data' not in str(preview)


def test_remote_purge_never_uses_an_identical_local_path(
        provider, client, auth_headers, monkeypatch, tmp_path):
    row, _, url = provider
    row.server_id = make_server(db).id
    db.session.commit()
    monkeypatch.setattr(DockerService, 'get_compose_config',
                        lambda path: pytest.fail('Inspected local Compose for a remote app'))
    preview = client.get(f'{url}?remove_data=true', headers=auth_headers).get_json()
    assert preview['remote'] and not preview['remove_directory'] and not preview['remove_data']
    row._purge_remove_data = True
    application_restore.on_purge_application(row)
    assert (tmp_path / 'cache').is_dir()


def test_remote_suspend_and_restore_do_not_touch_local_routing_or_paths(
        provider, monkeypatch, tmp_path):
    from app.services.remote_docker_service import RemoteDockerService

    row, _, _ = provider
    row.server_id = make_server(db).id
    row.root_path = str(tmp_path / 'only-on-remote')
    db.session.commit()
    make_application(db, name='cache', server_id=None)
    observed = []
    monkeypatch.setattr(RemoteDockerService, 'compose_down', lambda server, file, **kw:
                        observed.append((server, file, kw)) or {'success': True})
    monkeypatch.setattr(application_restore, '_suspend_local_runtime',
                        lambda *a: pytest.fail('Local host was suspended'))
    monkeypatch.setattr(application_restore, '_restore_local_routes',
                        lambda *a: pytest.fail('Local routing was rewritten'))
    monkeypatch.setattr(application_restore.CronService, 'suspend_for_application', lambda key: 0)
    monkeypatch.setattr(application_restore.CronService, 'resume_for_application', lambda key: 0)
    application_restore.suspend_application(row, user_id=row.user_id)
    assert row.is_deleted
    assert observed == [(row.server_id, str(tmp_path / 'only-on-remote' / 'docker-compose.yml'),
                         {'user_id': row.user_id})]
    assert application_restore.pre_restore_application(row) is None
    assert 'remote host' in application_restore.on_restore_application(row)


def test_remote_stop_failure_leaves_the_app_manageable(provider, client, auth_headers, monkeypatch):
    from app.services.remote_docker_service import RemoteDockerService

    row, _, _ = provider
    row.server_id = make_server(db).id
    db.session.commit()
    monkeypatch.setattr(RemoteDockerService, 'compose_down',
                        lambda *a, **kw: {'success': False, 'error': 'Agent offline'})
    response = client.delete(f'/api/v1/apps/{row.id}?purge=true', headers=auth_headers)
    assert response.status_code == 400 and 'Agent offline' in response.get_json()['error']
    assert Application.query_active().filter_by(id=row.id).count() == 1
