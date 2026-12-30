"""Webhook receivers answer without a sign-in, so a stranger's request must be cheap.

GHSA-rh47-8rrx-q84h: the git receiver read and parsed up to 100 MB of JSON, and saved a
log row, before it looked at the token. The deploy receiver and the webhook gateway did
the same kind of work for callers nobody had identified.
"""
import hashlib
import hmac
import io
import json
from types import SimpleNamespace

import pytest

from app import db
from app.bootstrap.http import PUBLIC_BODY_LIMITS
from app.models import GitWebhook, WebhookDelivery, WebhookEndpoint, WebhookLog
from app.services import webhook_gateway_service
from app.services.git_service import GitService
from app.services.webhook_gateway_service import WebhookGatewayService
from app.services.webhook_service import WebhookService

GIT = '/api/v1/git/webhooks/receive/{}'
DEPLOY = '/api/v1/deploy/webhook/7/{}'
PREVIEW = '/api/v1/webhooks/pull-request/{}'
GATEWAY = '/api/v1/webhooks/receive/{}'
SECRET = 'shared-secret'


class Body(io.BytesIO):
    """A request body that remembers whether anyone read it."""
    read_calls = 0

    def read(self, *args):
        self.read_calls += 1
        return super().read(*args)

    def readinto(self, buffer):
        self.read_calls += 1
        return super().readinto(buffer)


def _sign(payload, secret=SECRET):
    return 'sha256=' + hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()


def _stream(client, url, body, headers=None):
    """POST without a Content-Length, the way a chunked request arrives."""
    return client.post(url, input_stream=body, content_type='application/json',
                       headers={'X-GitHub-Event': 'push', **(headers or {})},
                       environ_overrides={'wsgi.input_terminated': True, 'CONTENT_LENGTH': ''})


@pytest.fixture
def hooks(app, db_session, monkeypatch, tmp_path):
    db.session.add_all([
        GitWebhook(name='gh', source='github', source_repo_url='https://example.com/r.git',
                   source_branch='main', secret=SECRET, webhook_token='known-token'),
        WebhookEndpoint(name='gw', slug='known-slug', secret=SECRET),
    ])
    db.session.commit()
    monkeypatch.setattr(GitService, 'get_app_config', classmethod(
        lambda cls, app_id: {'webhook_token': 'known-token', 'auto_deploy': False}))
    monkeypatch.setattr(GitService, 'WEBHOOK_LOG', str(tmp_path / 'webhooks.log'))
    return tmp_path


@pytest.mark.parametrize('url,status', [
    (GIT.format('made-up'), 400),
    (DEPLOY.format('made-up'), 403),
    (PREVIEW.format('made-up'), 404),
])
def test_an_unknown_token_is_refused_before_the_body_is_read(client, hooks, url, status):
    body = Body(b'[' + b'{},' * 1000 + b'{}]')
    assert _stream(client, url, body).status_code == status
    assert body.read_calls == 0
    assert WebhookLog.query.count() == 0
    assert not (hooks / 'webhooks.log').exists()


def test_the_limits_name_real_routes(app):
    assert set(PUBLIC_BODY_LIMITS) <= set(app.view_functions)


@pytest.mark.parametrize('url', [
    GIT.format('known-token'), DEPLOY.format('known-token'),
    PREVIEW.format('known-token'), GATEWAY.format('known-slug'),
])
def test_an_oversized_body_is_refused_without_reading_it_all(client, hooks, monkeypatch, url):
    for endpoint in PUBLIC_BODY_LIMITS:
        monkeypatch.setitem(PUBLIC_BODY_LIMITS, endpoint, 1000)
    # Without a Content-Length the body is cut at the limit, so the signature fails.
    body = Body(b'x' * 200_000)
    assert _stream(client, url, body).status_code >= 400
    assert body.tell() <= 1000
    assert client.post(url, data=b'x' * 1001, headers={'X-GitHub-Event': 'push'}).status_code == 413


def test_json_is_parsed_only_after_the_signature(client, hooks, monkeypatch):
    monkeypatch.setattr('app.services.webhook_service.json', SimpleNamespace(
        dumps=json.dumps, loads=lambda *a: pytest.fail('parsed an unsigned payload')))
    resp = _stream(client, GIT.format('known-token'), Body(b'{"ref": "refs/heads/main"}'),
                   {'X-Hub-Signature-256': _sign(b'something else')})
    assert (resp.status_code, resp.get_json()['error']) == (400, 'Invalid signature')


def test_a_signed_push_still_gets_through(client, hooks, monkeypatch):
    pushes = []
    monkeypatch.setattr(WebhookService, '_handle_push_event', classmethod(
        lambda cls, webhook, log, payload: pushes.append((log.ref, payload)) or {'success': True}))
    payload = json.dumps({'ref': 'refs/heads/main'}).encode()
    resp = _stream(client, GIT.format('known-token'), Body(payload),
                   {'X-Hub-Signature-256': _sign(payload)})
    assert resp.status_code == 200
    assert pushes == [('refs/heads/main', {'ref': 'refs/heads/main'})]


def test_a_gitlab_push_is_handled_as_a_push(client, hooks, monkeypatch):
    """'Push Hook' was listed as a ping, so GitLab pushes got 'Pong!' and never synced."""
    refs = []
    monkeypatch.setattr(WebhookService, '_handle_push_event', classmethod(
        lambda cls, webhook, log, payload: refs.append(log.ref) or {'success': True}))
    resp = client.post(GIT.format('known-token'), data=b'{"ref": "refs/heads/main"}',
                       headers={'X-Gitlab-Event': 'Push Hook', 'X-Gitlab-Token': SECRET})
    assert resp.status_code == 200
    assert refs == ['refs/heads/main']


def test_the_gitlab_secret_is_not_saved_with_the_headers(client, hooks):
    client.post(GIT.format('known-token'), data=b'{}',
                headers={'X-Gitlab-Event': 'Push Hook', 'X-Gitlab-Token': SECRET})
    saved = WebhookLog.query.one().headers_json
    assert 'X-Gitlab-Token' in saved
    assert SECRET not in saved


def test_unsigned_deliveries_cannot_fill_the_database(client, hooks, monkeypatch):
    monkeypatch.setattr(webhook_gateway_service, 'MAX_UNVERIFIED_DELIVERIES', 3)
    signed = b'{"real": true}'
    assert client.post(GATEWAY.format('known-slug'), data=signed,
                       headers={'X-Hub-Signature-256': _sign(signed)}).status_code == 200
    for _ in range(6):
        resp = client.post(GATEWAY.format('known-slug'), data=b'x' * 50_000,
                           headers={'X-Padding': 'y' * 5000})
        assert resp.status_code == 401

    unverified = WebhookDelivery.query.filter_by(signature_valid=False).all()
    assert len(unverified) == 3
    assert all(len(d.payload) == webhook_gateway_service.UNVERIFIED_PREVIEW_BYTES for d in unverified)
    assert all(len(d.get_headers()['X-Padding']) == 200 for d in unverified)
    assert WebhookDelivery.query.filter_by(signature_valid=True).one().payload == signed.decode()


def test_an_unsigned_delivery_cannot_be_replayed(client, hooks, monkeypatch):
    from app.exceptions import ValidationError
    WebhookEndpoint.query.one().forward_url = 'https://hooks.test/in'
    db.session.commit()
    monkeypatch.setattr(WebhookGatewayService, '_forward', classmethod(
        lambda cls, *a: pytest.fail('forwarded an unsigned payload')))
    client.post(GATEWAY.format('known-slug'), data=b'{"forged": true}')
    with pytest.raises(ValidationError):
        WebhookGatewayService.replay_delivery(WebhookDelivery.query.one().id)


def test_the_address_shown_for_a_webhook_is_the_one_that_answers(client, hooks):
    address = GitWebhook.query.one().to_dict()['webhook_url']
    assert address == GIT.format('known-token')
