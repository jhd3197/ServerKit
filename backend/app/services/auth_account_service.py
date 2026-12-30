"""Account rules shared by sign-in, the profile page and user administration."""
import secrets
from datetime import datetime
from functools import lru_cache

from sqlalchemy import func
from werkzeug.security import check_password_hash, generate_password_hash

from app import db
from app.models import OAuthIdentity, PasskeyCredential, User
from app.models.api_key import ApiKey
from app.models.login_link import LoginLink
from app.services import auth_throttle_service
from app.services.invitation_service import InvitationService


def find_for_sign_in(login_id):
    """The account a typed sign-in name means: an email first, then a username."""
    return (User.query.filter(func.lower(User.email) == func.lower(login_id)).first()
            or User.query.filter_by(username=login_id).first())


@lru_cache(maxsize=1)
def _unusable_hash():
    return generate_password_hash(secrets.token_hex(16))


def password_matches(user, password):
    """Check a password in the same time whether or not there is one to check."""
    if user is not None and user.has_password:
        return user.check_password(password)
    check_password_hash(_unusable_hash(), password)
    return False


def record_wrong_guess(user, client_ip):
    """Count a wrong password or code against the address and the account."""
    auth_throttle_service.register_failure(client_ip)
    user.record_failed_login()
    db.session.commit()


def identity_error(username=None, email=None):
    """Why a new username or email is refused, or None.

    Sign-in takes either one, so they must never look alike: a username that is
    somebody's email (or the reverse) would keep that person from signing in.
    """
    if username is not None and (not isinstance(username, str) or '@' in username):
        return 'A username cannot contain @'
    if email is not None and (not isinstance(email, str) or '@' not in email):
        return 'Enter a valid email address'
    return None


def create_account(user, invitation=None):
    """Save a new account together with the invitation that allows it.

    False, with nothing saved, when another sign-up took the invitation first.
    """
    db.session.add(user)
    if invitation is not None:
        db.session.flush()
        if not InvitationService.accept_invitation(invitation.id, user.id):
            db.session.rollback()
            return False
    db.session.commit()
    return True


def is_last_active_admin(user):
    """True when nobody else could administer the panel without this account."""
    return user.is_admin and User.query.filter(
        User.id != user.id, User.role == User.ROLE_ADMIN, User.is_active.is_(True),
    ).first() is None


def revoke_login_links_made_by(user):
    """Drop the unused sign-in links an account created for others. No commit."""
    LoginLink.query.filter_by(created_by_id=user.id).delete(synchronize_session=False)


def revoke_standing_credentials(user):
    """Close every way in that outlives a password. No commit.

    Passkeys, single sign-on links and API keys all keep working after a new
    password, so a reset that is meant to lock an intruder out has to take them
    along. A single sign-on link comes back at the next verified sign-in.
    """
    revoked = {
        'passkeys': PasskeyCredential.query.filter_by(user_id=user.id)
        .delete(synchronize_session=False),
        'sso_links': OAuthIdentity.query.filter_by(user_id=user.id)
        .delete(synchronize_session=False),
        'api_keys': ApiKey.query.filter_by(user_id=user.id, revoked_at=None).update(
            {'is_active': False, 'revoked_at': datetime.utcnow()}, synchronize_session=False),
    }
    return {kind: count for kind, count in revoked.items() if count}
