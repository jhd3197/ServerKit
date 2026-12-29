"""Sign-in, credential and account rules from the auth security review."""
import pytest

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
    return headers_for(user, additional_claims={'auth_time': 1})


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


# ------------------------------------------- invitations, sign-up, offboarding

def _invite(inviter, **fields):
    from app import db
    from app.models import Invitation
    invitation = Invitation(role=fields.pop('role', 'admin'), invited_by=inviter.id, **fields)
    db.session.add(invitation)
    db.session.commit()
    return invitation.token


def _register(client, name, **extra):
    return client.post('/api/v1/auth/register', json={
        'email': f'{name}@corp.com', 'username': name, 'password': 'correct-horse-9', **extra})


@pytest.mark.parametrize('change', [{'is_active': False}, {'role': 'developer'}])
def test_an_admin_who_left_takes_their_invitations_with_them(client, db_session, change):
    admin = make_user(db_session, role='admin')
    token = _invite(admin)
    assert client.get(f'/api/v1/admin/invitations/validate/{token}').status_code == 200
    for field, value in change.items():
        setattr(admin, field, value)
    db_session.session.commit()
    assert client.get(f'/api/v1/admin/invitations/validate/{token}').status_code == 404
    refused = _register(client, 'late', invite_token=token)
    assert refused.status_code == 400
    assert refused.get_json()['code'] == 'auth.invitation_invalid'


def test_an_invitation_opens_one_account_for_the_invited_address(client, db_session):
    from app.models import Invitation, User
    from app.services.invitation_service import InvitationService
    token = _invite(make_user(db_session, role='admin'), email='Guest@corp.com', role='developer')

    wrong = _register(client, 'someone', invite_token=token)
    assert wrong.status_code == 403
    assert wrong.get_json()['code'] == 'auth.invitation_email_mismatch'

    accepted = _register(client, 'guest', invite_token=token)
    assert accepted.status_code == 201
    guest = User.query.filter_by(username='guest').one()
    invitation = Invitation.query.filter_by(token=token).one()
    assert (invitation.status, invitation.accepted_by) == ('accepted', guest.id)
    # The losing half of two sign-ups at once finds the invitation taken.
    assert InvitationService.accept_invitation(invitation.id, guest.id) is False


def test_the_losing_signup_leaves_no_account_behind(client, db_session, monkeypatch):
    from app.models import User
    from app.services.invitation_service import InvitationService
    token = _invite(make_user(db_session, role='admin'))
    monkeypatch.setattr(InvitationService, 'accept_invitation', staticmethod(lambda *_: False))
    assert _register(client, 'loser', invite_token=token).status_code == 400
    assert User.query.filter_by(username='loser').first() is None


def test_open_registration_makes_a_viewer(client, db_session):
    from app.services.settings_service import SettingsService
    make_user(db_session, role='admin')
    SettingsService.set('registration_enabled', True)
    created = _register(client, 'stranger')
    assert created.status_code == 201
    assert created.get_json()['user']['role'] == 'viewer'


def test_a_demoted_admin_loses_links_and_custom_permissions(client, db_session):
    from app.models.login_link import LoginLink
    from app.services import login_link_service
    boss = make_user(db_session, role='admin')
    leaver = make_user(db_session, role='admin')
    login_link_service.mint(boss.id, created_by=leaver.id)
    url = f'/api/v1/admin/users/{leaver.id}'
    assert client.put(url, headers=headers_for(boss), json={'role': 'developer'}).status_code == 200
    assert LoginLink.query.count() == 0

    leaver.set_permissions({'files': {'read': True, 'write': True}})
    db_session.session.commit()
    assert client.put(url, headers=headers_for(boss), json={'role': 'viewer'}).status_code == 200
    assert leaver.has_permission('files', 'write') is False
    # Permissions sent along with the role are the admin's own choice.
    chosen = {'files': {'read': True, 'write': True}}
    assert client.put(url, headers=headers_for(boss),
                      json={'role': 'developer', 'permissions': chosen}).status_code == 200
    assert leaver.get_permissions() == chosen


def test_nobody_can_switch_off_or_delete_their_own_account(client, db_session):
    admin = make_user(db_session, role='admin')
    make_user(db_session, role='admin')
    url = f'/api/v1/admin/users/{admin.id}'
    assert client.put(url, headers=headers_for(admin), json={'is_active': False}).status_code == 400
    assert client.delete(url, headers=headers_for(admin)).status_code == 400


def test_an_inactive_admin_does_not_count_as_a_spare(client, db_session):
    admin = make_user(db_session, role='admin')
    make_user(db_session, role='admin', is_active=False)
    refused = client.put(f'/api/v1/admin/users/{admin.id}', headers=headers_for(admin),
                         json={'role': 'viewer'})
    assert refused.status_code == 400


def test_an_admin_password_reset_closes_every_other_way_in(client, db_session):
    from app.models import OAuthIdentity, PasskeyCredential
    from app.services.api_key_service import ApiKeyService
    admin, victim = make_user(db_session, role='admin'), make_user(db_session, role='admin')
    _, raw = _api_key(victim)
    db_session.session.add_all([
        PasskeyCredential(user_id=victim.id, credential_id='planted', public_key='x'),
        OAuthIdentity(user_id=victim.id, provider='google', provider_user_id='evil'),
    ])
    db_session.session.commit()
    assert client.put(f'/api/v1/admin/users/{victim.id}', headers=headers_for(admin),
                      json={'password': 'a-new-password'}).status_code == 200
    assert PasskeyCredential.query.filter_by(user_id=victim.id).count() == 0
    assert OAuthIdentity.query.filter_by(user_id=victim.id).count() == 0
    assert ApiKeyService.validate_key(raw) is None


@pytest.mark.parametrize('fields', [{'username': 'boss@corp.com'}, {'email': 'boss'}])
def test_a_username_and_an_email_never_look_alike(client, db_session, fields):
    admin = make_user(db_session, role='admin')
    body = {'username': 'plain', 'email': 'plain@corp.com', 'password': 'correct-horse-9', **fields}
    assert client.post('/api/v1/admin/users', headers=headers_for(admin), json=body).status_code == 400
    assert client.put(f'/api/v1/admin/users/{admin.id}', headers=headers_for(admin),
                      json=fields).status_code == 400
