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


# ------------------------------------------------------------- single sign-on

def _enable(provider, on=True):
    from app.services.settings_service import SettingsService
    SettingsService.set(f'sso_{provider}_enabled', on)


@pytest.fixture
def google(monkeypatch, db_session):
    """Google sign-in with the provider's HTTP side stubbed."""
    from app.services import sso_service
    user = make_user(db_session, role='admin')
    profile = {'sub': 'g-1', 'email': user.email, 'email_verified': True}

    class Reply:
        raise_for_status = staticmethod(lambda: None)
        json = staticmethod(lambda: profile)

    class Session:
        def __init__(self, **_):
            pass

        def fetch_token(self, *_, **__):
            return {'access_token': 'at'}
    monkeypatch.setattr(sso_service, 'OAuth2Session', Session)
    monkeypatch.setattr(sso_service.http_requests, 'get', lambda *_, **__: Reply)
    _enable('google')
    yield user
    _enable('google', False)


def _google_callback(client, state):
    return client.post('/api/v1/sso/callback/google', json={
        'code': 'c', 'state': state, 'redirect_uri': 'http://localhost/cb'})


def test_a_provider_that_is_switched_off_signs_nobody_in(client, google):
    start = '/api/v1/sso/authorize/google?redirect_uri=http://localhost/cb'
    state = client.get(start).get_json()['state']
    assert _google_callback(client, state).get_json()['access_token']

    state = client.get(start).get_json()['state']
    _enable('google', False)
    refused = _google_callback(client, state)
    assert refused.status_code == 403 and 'access_token' not in refused.get_json()
    assert client.get(start).status_code == 403
    link = client.post('/api/v1/sso/link/google', headers=headers_for(google),
                       json={'code': 'c', 'state': state})
    assert link.status_code == 400


def test_anonymous_callbacks_write_no_rows(client, google):
    from app.models import AuditLog
    before = AuditLog.query.count()
    assert _google_callback(client, 'made-up').status_code == 403
    # SAML is off, then on with nothing configured: an answer, not a crash.
    assert client.post('/api/v1/sso/saml/callback').status_code == 403
    _enable('saml')
    try:
        assert client.post('/api/v1/sso/saml/callback').status_code == 403
    finally:
        _enable('saml', False)
    assert AuditLog.query.count() == before
    for _ in range(10):
        last = _google_callback(client, 'made-up')
    assert last.status_code == 429


def test_the_oidc_discovery_document_is_cached(app, monkeypatch):
    from app.services import sso_service
    calls = []

    class Reply:
        raise_for_status = staticmethod(lambda: None)
        json = staticmethod(lambda: {'authorization_endpoint': 'https://idp.test/auth'})
    monkeypatch.setattr(sso_service.http_requests, 'get', lambda url, **_: calls.append(url) or Reply)
    sso_service._oidc_discovery.clear()
    url = 'https://idp.test/.well-known/openid-configuration'
    for _ in range(3):
        sso_service._fetch_oidc_discovery(url)
    assert calls == [url]
    sso_service._fetch_oidc_discovery(url, fresh=True)
    assert len(calls) == 2
    sso_service._oidc_discovery.clear()


# ------------------------------------------------------- sign-in and passwords

def _login(client, name, password='x'):
    return client.post('/api/v1/auth/login', json={'email': name, 'password': password})


def test_an_email_wins_over_a_username_that_copies_it(client, db_session):
    make_user(db_session, username='boss@corp.com')
    boss = make_user(db_session, username='boss', role='admin', email='boss@corp.com', password='right')
    signed_in = _login(client, 'boss@corp.com', 'right')
    assert signed_in.status_code == 200
    assert signed_in.get_json()['user']['id'] == boss.id


def _add_api_key(client, headers, **body):
    return client.post('/api/v1/api-keys/', headers=headers, json={'name': 'k', 'scopes': ['*'], **body})


def _change_email(client, headers, **body):
    return client.put('/api/v1/auth/me', headers=headers, json={'email': 'evil@evil.io', **body})


def _start_2fa(client, headers, **body):
    return client.post('/api/v1/auth/2fa/setup', headers=headers, json=body)


def _start_passkey(client, headers, **body):
    return client.post('/api/v1/auth/passkeys/options/register', headers=headers, json=body)


def _link_sso(client, headers, **body):
    return client.post('/api/v1/sso/link/google', headers=headers, json={'code': 'c', 'state': 's', **body})


@pytest.mark.parametrize('add', [_add_api_key, _change_email, _start_2fa, _start_passkey, _link_sso])
def test_an_old_session_alone_cannot_add_a_way_to_sign_in(client, db_session, add):
    user = make_user(db_session, role='developer', password='right')
    stolen = _old_session(user)
    refused = add(client, stolen)
    assert (refused.status_code, refused.get_json()['code']) == (403, 'auth.password_required')
    wrong = add(client, stolen, current_password='guess')
    assert (wrong.status_code, wrong.get_json()['code']) == (403, 'auth.password_wrong')
    assert user.failed_login_count == 1
    # Linking still fails, but on the made-up state: the owner got through.
    allowed = add(client, stolen, current_password='right')
    assert allowed.status_code == (400 if add is _link_sso else allowed.status_code)
    assert allowed.status_code < 400 or add is _link_sso


def test_an_account_without_a_password_signs_in_again(client, db_session):
    user = make_user(db_session, role='developer', password_hash=None)
    refused = _add_api_key(client, _old_session(user))
    assert (refused.status_code, refused.get_json()['code']) == (403, 'auth.sign_in_again')
    assert _add_api_key(client, headers_for(user)).status_code == 201


def test_saving_the_profile_without_a_new_email_asks_nothing(client, db_session):
    user = make_user(db_session, username='legacy@name')
    saved = client.put('/api/v1/auth/me', headers=_old_session(user),
                       json={'username': user.username, 'email': user.email.upper()})
    assert saved.status_code == 200
    copied = client.put('/api/v1/auth/me', headers=_old_session(user), json={'username': 'boss@corp.com'})
    assert copied.status_code == 400


# ---------------------------------------------------------- second factor codes

@pytest.fixture
def mfa(db_session):
    import pyotp
    from app.api import two_factor
    two_factor._spent.clear()
    secret = pyotp.random_base32()
    user = make_user(db_session, totp_enabled=True, totp_secret=secret)
    yield user, pyotp.TOTP(secret)
    two_factor._spent.clear()


@pytest.mark.parametrize('route', ['disable', 'backup-codes/regenerate'])
def test_guessing_a_code_to_change_2fa_locks_the_account(client, mfa, route):
    user, totp = mfa
    url = f'/api/v1/auth/2fa/{route}'
    for _ in range(5):
        assert client.post(url, headers=headers_for(user), json={'code': 'nope'}).status_code == 400
    limiter.reset()
    assert user.is_locked
    assert client.post(url, headers=headers_for(user), json={'code': totp.now()}).status_code == 429
    assert user.totp_enabled


def test_a_code_is_spent_in_any_spelling_and_on_every_route(client, mfa):
    user, totp = mfa
    pending = [_login(client, user.email).get_json()['temp_token'] for _ in range(2)]
    code = totp.now()
    verify = '/api/v1/auth/2fa/verify'
    assert client.post(verify, json={'temp_token': pending[0], 'code': code}).status_code == 200
    wide = code.translate({ord('0') + n: chr(0xFF10 + n) for n in range(10)})
    assert client.post(verify, json={'temp_token': pending[1], 'code': wide}).status_code == 401
    assert client.post('/api/v1/auth/2fa/disable', headers=headers_for(user),
                       json={'code': code}).status_code == 400
    assert user.totp_enabled


# ------------------------------------------------------------------- demo mode

def test_demo_mode_never_touches_a_real_account_called_demo(client, db_session, monkeypatch):
    monkeypatch.setenv('SERVERKIT_DEMO_MODE', '1')
    owner = make_user(db_session, username='demo', role='admin', password='mine')
    assert client.get('/api/v1/auth/demo-info').get_json() == {'enabled': True}
    db_session.session.refresh(owner)
    assert owner.check_password('mine')


def test_the_demo_account_ends_with_demo_mode(client, db_session, monkeypatch):
    make_user(db_session, role='admin')
    monkeypatch.setenv('SERVERKIT_DEMO_MODE', '1')
    demo = client.get('/api/v1/auth/demo-info').get_json()
    session = _login(client, demo['username'], demo['password']).get_json()
    me = {'Authorization': f"Bearer {session['access_token']}"}
    assert client.get('/api/v1/auth/me', headers=me).status_code == 200
    monkeypatch.setenv('SERVERKIT_DEMO_MODE', '0')
    assert client.get('/api/v1/auth/me', headers=me).status_code == 401
    assert _login(client, demo['username'], demo['password']).status_code == 401


# -------------------------------------------- who hears about what happens here

def _subscriber(user):
    from app import db
    from app.models.event_subscription import EventSubscription
    sub = EventSubscription(user_id=user.id, name='all', url='https://hooks.example.test/')
    sub.set_events(['*'])
    db.session.add(sub)
    db.session.commit()
    return sub


def _heard(sub):
    from app.models.event_subscription import EventDelivery
    return [d.event_type for d in EventDelivery.query.filter_by(subscription_id=sub.id)
            .order_by(EventDelivery.id)]


def test_a_webhook_hears_only_what_its_owner_may_see(app, db_session, monkeypatch):
    from app.services import event_service
    from app.services.event_service import EventService
    monkeypatch.setattr(event_service, 'enqueue_webhook_delivery', lambda _id: None)
    dev, admin = make_user(db_session, role='developer'), make_user(db_session, role='admin')
    left = make_user(db_session, role='developer')
    subs = [_subscriber(user) for user in (dev, admin, left)]
    left.is_active = False
    db_session.session.commit()
    mine = make_application(db_session, user_id=dev.id)
    theirs = make_application(db_session, user_id=admin.id, name='other')

    EventService.emit_for_audit('user.create', 'user', admin.id, {'role': 'admin'}, admin.id)
    EventService.emit_for_audit('api_key.create', 'api_key', 1, {}, admin.id)
    EventService.emit_for_audit('app.stop', 'app', theirs.id, {}, admin.id)
    EventService.emit_for_audit('app.start', 'app', mine.id, {}, admin.id)
    EventService.emit('app.deployed', {'app_id': theirs.id})
    EventService.emit('health.check_failed', {'site_id': 999})
    EventService.emit('monitor.high_cpu', {'percent': 99})

    assert _heard(subs[0]) == ['app.started', 'monitor.high_cpu']
    assert len(_heard(subs[1])) == 7
    assert _heard(subs[2]) == []


def test_notifications_skip_switched_off_accounts(app, db_session):
    from app.notifications.service import NotificationBusService
    here = make_user(db_session, role='admin')
    make_user(db_session, role='admin', is_active=False)
    for audience in ('admins', 'all'):
        assert [r['user'].id for r in NotificationBusService._resolve_recipients(audience)] == [here.id]


# -------------------------------------------------------- production settings

@pytest.mark.parametrize('value', [
    '', 'your-secret-key-here', 'your-jwt-secret-key-here', 'your-' + 'x' * 40,
    'change-this-to-a-secure-random-string', 'a' * 31])
def test_placeholder_and_short_keys_are_insecure(value):
    from config import is_insecure_secret
    assert is_insecure_secret(value)
    assert not is_insecure_secret('9f' * 32)


def test_the_shipped_examples_carry_no_usable_key():
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1]
    for example in (backend.parent / '.env.example', backend / '.env.example'):
        lines = example.read_text(encoding='utf-8').splitlines()
        assert 'SECRET_KEY=' in lines and 'JWT_SECRET_KEY=' in lines, example


def test_unsafe_production_settings_are_named(monkeypatch):
    from config import ProductionConfig
    monkeypatch.delenv('CORS_ORIGINS', raising=False)
    found = ProductionConfig.problems({'SECRET_KEY': 'your-secret-key-here', 'JWT_SECRET_KEY': '9f' * 32})
    assert [line.split()[0] for line in found] == ['SECRET_KEY', 'CORS_ORIGINS']
    monkeypatch.setenv('CORS_ORIGINS', 'https://panel.example.com')
    assert ProductionConfig.problems({'SECRET_KEY': '1a' * 32, 'JWT_SECRET_KEY': '9f' * 32}) == []
