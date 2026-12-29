"""WebAuthn / Passkey authentication service."""
import base64
import json
import logging
import os
import threading
import time
from datetime import datetime
from typing import Dict, List, Optional

from webauthn import generate_registration_options, verify_registration_response
from webauthn import generate_authentication_options, verify_authentication_response
from webauthn import options_to_json
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorAttachment,
    AuthenticatorSelectionCriteria,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)
from webauthn.helpers.exceptions import InvalidRegistrationResponse, InvalidAuthenticationResponse

from app import db
from app.models import User, PasskeyCredential

logger = logging.getLogger(__name__)


def _get_rp_id() -> str:
    return os.environ.get('SERVERKIT_PASSKEY_RP_ID', os.environ.get('BASE_URL', 'localhost').replace('https://', '').replace('http://', '').split(':')[0])


def _get_rp_name() -> str:
    return os.environ.get('SERVERKIT_PASSKEY_RP_NAME', 'ServerKit')


def _get_origin() -> str:
    origin = os.environ.get('SERVERKIT_PASSKEY_ORIGIN', os.environ.get('BASE_URL', 'http://localhost'))
    return origin.rstrip('/')


def _b64encode_url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _b64decode_url(value: str) -> bytes:
    if not value:
        return b''
    padding = 4 - len(value) % 4
    if padding != 4:
        value += '=' * padding
    return base64.urlsafe_b64decode(value)


# Challenges handed out and not used yet: (challenge, purpose, user id) -> expiry.
# One entry per attempt, so nobody can cancel another person's by starting
# their own. In memory is enough: the panel runs a single worker, and a restart
# only means pressing the button again.
_challenges = {}
_challenges_lock = threading.Lock()
_CHALLENGE_SECONDS = 300


def _remember_challenge(challenge: bytes, purpose: str, user_id: Optional[int] = None) -> None:
    now = time.monotonic()
    with _challenges_lock:
        for key in [k for k, expires in _challenges.items() if expires <= now]:
            del _challenges[key]
        _challenges[(challenge, purpose, user_id)] = now + _CHALLENGE_SECONDS


def _open_challenge(credential: Dict, purpose: str, user_id: Optional[int] = None) -> Optional[bytes]:
    """The challenge this response answers, if it is one of ours and still open."""
    try:
        client_data = json.loads(_b64decode_url(credential['response']['clientDataJSON']))
        challenge = _b64decode_url(client_data['challenge'])
    except (KeyError, TypeError, ValueError):
        return None
    with _challenges_lock:
        expires = _challenges.get((challenge, purpose, user_id), 0)
    return challenge if expires > time.monotonic() else None


def _spend_challenge(challenge: bytes, purpose: str, user_id: Optional[int] = None) -> bool:
    """Close a challenge; False when another request already used it."""
    with _challenges_lock:
        return _challenges.pop((challenge, purpose, user_id), None) is not None


class PasskeyService:
    """Manage WebAuthn registration and authentication."""

    @classmethod
    def get_user_passkeys(cls, user_id: int) -> List[Dict]:
        return [p.to_dict() for p in PasskeyCredential.query.filter_by(user_id=user_id, is_active=True).all()]

    @classmethod
    def begin_registration(cls, user: User) -> Dict:
        """Generate WebAuthn registration options for the user."""
        options = generate_registration_options(
            rp_id=_get_rp_id(),
            rp_name=_get_rp_name(),
            user_id=str(user.id).encode(),
            user_name=user.email,
            user_display_name=user.username or user.email,
            challenge=os.urandom(32),
            timeout=60000,
            attestation=AttestationConveyancePreference.NONE,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED,
                authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            ),
        )
        _remember_challenge(options.challenge, 'register', user.id)
        return json.loads(options_to_json(options))

    @classmethod
    def verify_registration(cls, user: User, credential: Dict, device_name: str = '') -> Dict:
        """Verify and store a new WebAuthn credential."""
        challenge = _open_challenge(credential, 'register', user.id)
        if not challenge:
            return {'success': False, 'error': 'Registration challenge expired or missing'}

        try:
            result = verify_registration_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=_get_rp_id(),
                expected_origin=_get_origin(),
                require_user_verification=True,
            )
        except InvalidRegistrationResponse as e:
            return {'success': False, 'error': str(e)}
        except Exception as e:
            logger.exception('Passkey registration verification failed')
            return {'success': False, 'error': str(e)}

        if not _spend_challenge(challenge, 'register', user.id):
            return {'success': False, 'error': 'Registration challenge expired or missing'}

        passkey = PasskeyCredential(
            user_id=user.id,
            credential_id=_b64encode_url(result.credential_id),
            public_key=_b64encode_url(result.credential_public_key),
            sign_count=result.sign_count,
            device_name=device_name or 'Passkey',
        )
        transports = credential.get('transports') or credential.get('response', {}).get('transports')
        if transports:
            passkey.set_transports(transports)

        db.session.add(passkey)
        db.session.commit()

        return {'success': True, 'passkey': passkey.to_dict()}

    @classmethod
    def begin_authentication(cls) -> Dict:
        """Generate authentication options for somebody who is not signed in.

        They name no account: the browser offers the passkeys it holds. Listing
        an account's credentials here would tell anyone who has one.
        """
        options = generate_authentication_options(
            rp_id=_get_rp_id(),
            challenge=os.urandom(32),
            timeout=60000,
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        _remember_challenge(options.challenge, 'auth')
        return json.loads(options_to_json(options))

    @classmethod
    def verify_authentication(cls, credential: Dict) -> Dict:
        """Verify a WebAuthn assertion and return the authenticated user."""
        challenge = _open_challenge(credential, 'auth')
        if not challenge:
            return {'success': False, 'error': 'Authentication challenge expired or missing'}

        credential_id_b64 = credential.get('id')
        if not credential_id_b64:
            return {'success': False, 'error': 'Missing credential id'}

        passkey = PasskeyCredential.query.filter_by(credential_id=credential_id_b64, is_active=True).first()
        if not passkey:
            return {'success': False, 'error': 'Unknown passkey'}

        try:
            result = verify_authentication_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=_get_rp_id(),
                expected_origin=_get_origin(),
                credential_public_key=_b64decode_url(passkey.public_key),
                credential_current_sign_count=passkey.sign_count,
                require_user_verification=True,
            )
        except InvalidAuthenticationResponse as e:
            return {'success': False, 'error': str(e)}
        except Exception as e:
            logger.exception('Passkey authentication verification failed')
            return {'success': False, 'error': str(e)}

        if not _spend_challenge(challenge, 'auth'):
            return {'success': False, 'error': 'Authentication challenge expired or missing'}

        passkey.sign_count = result.new_sign_count
        passkey.last_used_at = datetime.utcnow()
        db.session.commit()

        return {'success': True, 'user': passkey.user}

    @classmethod
    def remove_passkey(cls, user_id: int, passkey_id: int) -> Dict:
        passkey = PasskeyCredential.query.filter_by(id=passkey_id, user_id=user_id).first()
        if not passkey:
            return {'success': False, 'error': 'Passkey not found'}
        db.session.delete(passkey)
        db.session.commit()
        return {'success': True, 'message': 'Passkey removed'}

    @classmethod
    def is_enabled_for_user(cls, user_id: int) -> bool:
        return PasskeyCredential.query.filter_by(user_id=user_id, is_active=True).count() > 0
