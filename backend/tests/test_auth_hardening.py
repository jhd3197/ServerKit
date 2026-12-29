"""Sign-in, credential and account rules from the auth security review."""
import pytest
from flask_jwt_extended import create_access_token

from app import limiter
from app.services import auth_throttle_service
from factories import headers_for, make_application, make_user


@pytest.fixture(autouse=True)
def _fresh_limits(app):
    limiter.reset()
    auth_throttle_service.reset_all()
    yield
    limiter.reset()
    auth_throttle_service.reset_all()


def _old_session(user):
    """A live session whose sign-in is an hour old."""
    token = create_access_token(identity=user.id, additional_claims={'auth_time': 1})
    return {'Authorization': f'Bearer {token}'}


# ------------------------------------------------------------------ API keys

def _api_key(user, **options):
    from app.services.api_key_service import ApiKeyService
    return ApiKeyService.create_key(user.id, 'ci', scopes=['*'], **options)


def test_a_deactivated_account_takes_its_api_keys_with_it(client, db_session):
    user = make_user(db_session, role='developer')
    _, raw = _api_key(user)
    assert client.get('/api/v1/event-subscriptions/events',
                      headers={'X-API-Key': raw}).status_code == 200
    user.is_active = False
    db_session.session.commit()
    assert client.get('/api/v1/event-subscriptions/events',
                      headers={'X-API-Key': raw}).status_code == 401


def test_only_a_live_key_rotates_and_only_for_developers(client, db_session):
    dev = make_user(db_session, role='developer')
    live, _ = _api_key(dev)
    revoked, _ = _api_key(dev)
    assert client.delete(f'/api/v1/api-keys/{revoked.id}', headers=headers_for(dev)).status_code == 200
    assert client.post(f'/api/v1/api-keys/{revoked.id}/rotate',
                       headers=headers_for(dev)).status_code == 404
    assert client.post(f'/api/v1/api-keys/{live.id}/rotate',
                       headers=headers_for(dev)).status_code == 200

    viewer = make_user(db_session, role='viewer')
    kept, _ = _api_key(viewer)
    assert client.post(f'/api/v1/api-keys/{kept.id}/rotate',
                       headers=headers_for(viewer)).status_code == 403


@pytest.mark.parametrize('scopes', [[], 'read', [None]])
def test_choosing_no_scope_is_not_full_access(client, db_session, scopes):
    dev = make_user(db_session, role='developer')
    key, _ = _api_key(dev)
    created = client.post('/api/v1/api-keys/', headers=headers_for(dev),
                          json={'name': 'none', 'scopes': scopes})
    updated = client.put(f'/api/v1/api-keys/{key.id}', headers=headers_for(dev),
                         json={'scopes': scopes})
    assert (created.status_code, updated.status_code) == (400, 400)
    assert client.post('/api/v1/api-keys/', headers=headers_for(dev),
                       json={'name': 'some', 'scopes': ['read']}).status_code == 201
