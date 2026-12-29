"""Browser-session policy shared by HTTP, sockets, and long-running work."""
import time
from functools import wraps

from flask import g, jsonify
from flask_jwt_extended import get_jwt, verify_jwt_in_request


def issue_session_tokens(user_id):
    """Issue one browser's access/refresh pair with an explicit shared id."""
    import secrets
    from flask_jwt_extended import create_access_token, create_refresh_token
    claims = {'session_id': secrets.token_hex(16)}
    return (create_access_token(identity=user_id, additional_claims=claims),
            create_refresh_token(identity=user_id, additional_claims=claims))


def validate_session_claims(claims, *, allow_pending=False, token_type='access',
                            check_expiry=True):
    """Return the live user only for an unexpired, unrevoked session JWT.

    check_expiry=False is for re-checking an already-authenticated live
    connection: its token was unexpired at connect, and revocation, the
    auth_version bump and deactivation still end it."""
    from app.models import User, RevokedSession

    if not isinstance(claims, dict) or claims.get('type') != token_type:
        return None
    if claims.get('2fa_pending') and not allow_pending:
        return None
    session_id = claims.get('session_id')
    if not isinstance(session_id, str) or len(session_id) != 32:
        return None
    if RevokedSession.query.filter_by(session_id=session_id).first() is not None:
        return None
    expiration = claims.get('exp')
    if not isinstance(expiration, (int, float)) or (check_expiry and expiration <= time.time()):
        return None
    try:
        user_id = int(claims['sub'])
    except (KeyError, TypeError, ValueError):
        return None
    user = User.query.populate_existing().filter_by(id=user_id).first()
    if (not user or not user.is_active or not claims.get('auth_version')
            or claims['auth_version'] != user.auth_version):
        return None
    from app.middleware.demo import is_retired_demo_account
    if is_retired_demo_account(user):
        return None
    return user


# How long after signing in a session may still add another way to sign in.
RECENT_SIGN_IN_SECONDS = 300


def signed_in_recently():
    """True within minutes of a real sign-in; a refresh keeps the old time."""
    auth_time = get_jwt().get('auth_time', 0)
    return isinstance(auth_time, (int, float)) and time.time() - auth_time <= RECENT_SIGN_IN_SECONDS


def require_reauthentication(user, current_password):
    """Refuse a request that would add a way to sign in unless it is the owner.

    A passkey, an API key, an SSO link, a new email or a second factor all
    outlive the session that added them, so a stolen token could turn into
    lasting access. Ask for the current password, or a recent sign-in.
    """
    from app.exceptions import PermissionDeniedError, RateLimitedError
    from app.services import auth_account_service
    from app.utils.client_ip import get_client_ip

    if signed_in_recently():
        return
    if not user.has_password:
        raise PermissionDeniedError('Sign in again before changing how this account signs in',
                                    code='auth.sign_in_again')
    if not isinstance(current_password, str) or not current_password:
        raise PermissionDeniedError('Enter your current password to continue',
                                    code='auth.password_required')
    if user.is_locked:
        raise RateLimitedError('Account is locked. Try again later.')
    if not user.check_password(current_password):
        auth_account_service.record_wrong_guess(user, get_client_ip())
        raise PermissionDeniedError('That password is not right', code='auth.password_wrong')


def session_required(fn):
    """Explicit JWT-only policy for actions on the caller's browser sessions.

    Credential/session administration must never turn a scoped API key into
    unrestricted browser credentials, even when its owner is an admin.
    """
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if getattr(g, 'api_key_user', None):
            return jsonify({'error': 'Browser authentication required'}), 403
        verify_jwt_in_request()
        g.session_user = validate_session_claims(get_jwt())
        if not g.session_user:
            return jsonify({'error': 'Session is no longer valid'}), 401
        return fn(*args, **kwargs)
    wrapper._sk_authz = ('session_required',)
    return wrapper
