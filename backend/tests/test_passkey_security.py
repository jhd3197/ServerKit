"""Real pinned WebAuthn verifier coverage with locally signed synthetic credentials."""
import hashlib
import json

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from flask_jwt_extended import decode_token

from app import db
from app.models import PasskeyCredential
from app.services import passkey_service
from app.services.passkey_service import PasskeyService, _b64decode_url, _b64encode_url
from factories import make_user


@pytest.fixture(autouse=True)
def relying_party(monkeypatch):
    monkeypatch.setenv('SERVERKIT_PASSKEY_RP_ID', 'localhost')
    monkeypatch.setenv('SERVERKIT_PASSKEY_ORIGIN', 'http://localhost')


def _key_material():
    key = ec.generate_private_key(ec.SECP256R1())
    numbers = key.public_key().public_numbers()
    cose = cbor2.dumps({1: 2, 3: -7, -1: 1,
                       -2: numbers.x.to_bytes(32, 'big'), -3: numbers.y.to_bytes(32, 'big')})
    return key, cose


def _client_data(challenge, ceremony):
    return json.dumps({'type': ceremony, 'challenge': challenge, 'origin': 'http://localhost'}).encode()


def _registration(challenge, credential_id, cose, verified):
    client_data = _client_data(challenge, 'webauthn.create')
    flags = 0x41 | (0x04 if verified else 0)
    auth_data = (hashlib.sha256(b'localhost').digest() + bytes([flags]) + bytes(4)
                 + bytes(16) + len(credential_id).to_bytes(2, 'big') + credential_id + cose)
    attestation = cbor2.dumps({'fmt': 'none', 'attStmt': {}, 'authData': auth_data})
    return {'id': _b64encode_url(credential_id), 'rawId': _b64encode_url(credential_id),
            'type': 'public-key', 'response': {'clientDataJSON': _b64encode_url(client_data),
                                            'attestationObject': _b64encode_url(attestation),
                                            'transports': ['internal']}}


def _assertion(challenge, credential_id, private_key, verified, counter=1):
    client_data = _client_data(challenge, 'webauthn.get')
    auth_data = hashlib.sha256(b'localhost').digest() + bytes([0x05 if verified else 0x01]) + counter.to_bytes(4, 'big')
    signed_data = auth_data + hashlib.sha256(client_data).digest()
    signature = private_key.sign(signed_data, ec.ECDSA(hashes.SHA256()))
    return {'id': _b64encode_url(credential_id), 'rawId': _b64encode_url(credential_id),
            'type': 'public-key', 'response': {'clientDataJSON': _b64encode_url(client_data),
                                            'authenticatorData': _b64encode_url(auth_data),
                                            'signature': _b64encode_url(signature)}}


def test_pinned_webauthn_generates_browser_options_and_requires_uv(app):
    with app.app_context():
        user = make_user(db)
        registration = PasskeyService.begin_registration(user)
        assert registration['authenticatorSelection']['userVerification'] == 'required'
        assert registration['attestation'] == 'none'
        assert len(_b64decode_url(registration['challenge'])) == 32
        authentication = PasskeyService.begin_authentication()
        assert authentication['userVerification'] == 'required'
        assert not authentication.get('allowCredentials')


def test_registration_enforces_uv_with_real_attestation_verifier(app):
    with app.app_context():
        user = make_user(db)
        _, cose = _key_material()
        options = PasskeyService.begin_registration(user)
        credential = _registration(options['challenge'], b'registration-test', cose, False)
        denied = PasskeyService.verify_registration(user, credential)
        assert not denied['success'] and 'verified' in denied['error'].lower()
        assert PasskeyCredential.query.count() == 0
        credential = _registration(options['challenge'], b'registration-test', cose, True)
        accepted = PasskeyService.verify_registration(user, credential)
        assert accepted['success']
        assert accepted['passkey']['transports'] == ['internal']
        again = PasskeyService.verify_registration(user, credential)
        assert 'challenge' in again['error'], 'a used challenge must not register twice'


def test_uvless_passkey_cannot_skip_mfa_but_verified_passkey_mints_revocable_pair(app, client):
    with app.app_context():
        user = make_user(db, role='admin', totp_enabled=True, password_hash=None)
        key, cose = _key_material()
        cid = b'authentication-test'
        saved = PasskeyCredential(user_id=user.id, credential_id=_b64encode_url(cid), public_key=_b64encode_url(cose))
        db.session.add(saved)
        db.session.commit()
        options_response = client.post('/api/v1/auth/passkeys/options/authenticate')
        assert options_response.status_code == 200
        challenge = options_response.json['challenge']
        response = client.post('/api/v1/auth/passkeys/authenticate', json={
            'credential': _assertion(challenge, cid, key, False),
        })
        assert response.status_code == 401
        assert 'access_token' not in response.json
        response = client.post('/api/v1/auth/passkeys/authenticate', json={
            'credential': _assertion(challenge, cid, key, True),
        })
        assert response.status_code == 200, response.json
        access, refresh = response.json['access_token'], response.json['refresh_token']
        assert decode_token(access)['session_id'] == decode_token(refresh)['session_id']
        assert decode_token(access)['auth_version'] == user.auth_version
        replay = client.post('/api/v1/auth/passkeys/authenticate', json={
            'credential': _assertion(challenge, cid, key, True, counter=2)})
        assert replay.status_code == 401
        assert client.post('/api/v1/auth/logout', headers={'Authorization': f'Bearer {access}'}).status_code == 200
        assert client.post('/api/v1/auth/refresh', headers={'Authorization': f'Bearer {refresh}'}).status_code == 401


@pytest.fixture
def passkey_user(app, db_session):
    """An account with one passkey, and a way to answer a challenge with it."""
    from app import limiter
    limiter.reset()
    user = make_user(db_session)
    key, cose = _key_material()
    cid = b'attempts-test'
    db.session.add(PasskeyCredential(user_id=user.id, credential_id=_b64encode_url(cid),
                                     public_key=_b64encode_url(cose)))
    db.session.commit()
    yield user, lambda challenge: {'credential': _assertion(challenge, cid, key, True)}
    limiter.reset()


OPTIONS = '/api/v1/auth/passkeys/options/authenticate'
SIGN_IN = '/api/v1/auth/passkeys/authenticate'


def test_an_outsider_learns_nothing_and_cancels_nobody(client, passkey_user):
    user, answer = passkey_user
    mine = client.post(OPTIONS).get_json()['challenge']
    theirs = client.post(OPTIONS, json={'user_id': user.id}).get_json()
    assert not theirs.get('allowCredentials')
    assert client.post(SIGN_IN, json=answer(mine)).status_code == 200
    # Asking for challenges is public, so it is limited.
    assert [client.post(OPTIONS).status_code for _ in range(9)][-1] == 429


def test_a_challenge_expires(client, passkey_user, monkeypatch):
    _, answer = passkey_user
    challenge = client.post(OPTIONS).get_json()['challenge']
    later = passkey_service.time.monotonic() + 301
    monkeypatch.setattr(passkey_service.time, 'monotonic', lambda: later)
    assert client.post(SIGN_IN, json=answer(challenge)).status_code == 401


def test_a_registration_challenge_is_no_use_to_another_account(app, passkey_user, db_session):
    user, _ = passkey_user
    options = PasskeyService.begin_registration(user)
    _, cose = _key_material()
    credential = _registration(options['challenge'], b'other', cose, True)
    refused = PasskeyService.verify_registration(make_user(db_session), credential)
    assert not refused['success'] and 'challenge' in refused['error']


def test_sso_only_mode_covers_passkeys(client, passkey_user):
    from app.services.settings_service import SettingsService
    _, answer = passkey_user
    challenge = client.post(OPTIONS).get_json()['challenge']
    SettingsService.set('sso_force_sso', True)
    try:
        assert client.post(SIGN_IN, json=answer(challenge)).status_code == 403
    finally:
        SettingsService.set('sso_force_sso', False)
