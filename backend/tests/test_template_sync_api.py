"""Background catalog sync, using only an isolated mock repository worker."""
from threading import Event

import pytest

from app.services.template_service import TemplateService
from app.services.template_sync import TemplateSync

URL = '/api/v1/templates/sync'
REPORT = dict(success=False, partial=True, synced=2, unchanged=5, conflicted=1,
              unverified=1, failed=1, conflicts=['local edit'], errors=['unavailable'])


@pytest.fixture
def coordinator(monkeypatch):
    sync = TemplateSync()
    monkeypatch.setattr('app.api.templates.template_sync', sync)
    yield sync
    sync._pool.shutdown(wait=True)


def test_background_request_returns_while_registry_is_blocked(
        client, auth_headers, monkeypatch, coordinator):
    entered, release = Event(), Event()
    calls = []

    def refresh():
        calls.append(1)
        entered.set()
        assert release.wait(10)
        return REPORT

    monkeypatch.setattr(TemplateService, 'sync_templates', refresh)
    try:
        first = client.post(URL, json={'background': True}, headers=auth_headers)
        assert first.status_code == 202 and entered.wait(3)
        started = first.get_json()
        assert started['status'] == 'running'
        duplicate = client.post(URL, json={'background': True}, headers=auth_headers)
        assert duplicate.get_json() == started
        assert client.get(URL + '/status', headers=auth_headers).get_json() == started
    finally:
        release.set()
    coordinator._current[1].result(timeout=3)
    done = client.get(URL + '/status?id=' + started['id'], headers=auth_headers)
    assert done.get_json() == {**started, 'status': 'completed', 'result': REPORT}
    assert calls == [1]
    assert client.post(URL, headers=auth_headers).get_json() == REPORT
    assert calls == [1, 1]


def test_admin_only_and_invalid_input(client, viewer_headers, auth_headers, coordinator):
    assert client.get(URL + '/status', headers=viewer_headers).status_code == 403
    assert client.post(URL, json={'background': True}, headers=viewer_headers).status_code == 403
    assert client.post(URL, json={'background': 'false'}, headers=auth_headers).status_code == 400
    assert client.get(URL + '/status', headers=auth_headers).get_json() == {'status': 'idle'}
    assert client.get(URL + '/status?id=before-restart', headers=auth_headers).get_json() == {
        'status': 'expired', 'id': 'before-restart'}


def test_failure_is_reported_and_retry_replaces_the_last_result(coordinator, monkeypatch):
    def fail():
        raise RuntimeError('private failure details')

    monkeypatch.setattr(TemplateService, 'sync_templates', fail)
    first = coordinator.start(background=True)
    coordinator._current[1].exception(timeout=3)
    assert coordinator.status(first['id']) == {**first, 'status': 'failed'}
    monkeypatch.setattr(TemplateService, 'sync_templates', lambda: REPORT)
    assert coordinator.start(background=False) == REPORT
    assert coordinator.status(first['id'])['status'] == 'expired'
    assert coordinator.status()['result'] == REPORT
