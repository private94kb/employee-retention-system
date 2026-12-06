"""Password hashing (bcrypt) and login for Gradio ``auth=``.

Passwords are never stored or logged in plain text. bcrypt only uses the first 72 bytes of a
password, and bcrypt ≥ 5 refuses longer input, so longer passwords are rejected explicitly
instead of being silently truncated.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import cache

import bcrypt
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from people_analytics.db.base import utcnow
from people_analytics.db.models import User
from people_analytics.security import audit
from people_analytics.security.access_control import Principal, principal_from_user

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_BYTES = 72
BCRYPT_ROUNDS = 12



@cache
def _dummy_hash() -> str:
    """Hash verified against when the username is unknown, so both paths take the same time."""
    return bcrypt.hashpw(b"timing-equaliser", bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode()


class WeakPasswordError(ValueError):
    """The password does not satisfy the length policy."""


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(f"Пароль має містити щонайменше {MIN_PASSWORD_LENGTH} символів.")
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise WeakPasswordError(
            f"Пароль задовгий: bcrypt враховує лише {MAX_PASSWORD_BYTES} байти."
        )


def hash_password(password: str, *, rounds: int = BCRYPT_ROUNDS) -> str:
    validate_password(password)
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=rounds)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time check; any malformed input simply fails."""
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except (ValueError, TypeError, UnicodeError):
        return False


def _load_user(session: Session, username: str) -> User | None:
    stmt = select(User).where(User.username == username).options(selectinload(User.teams))
    return session.scalars(stmt).one_or_none()


def authenticate(session: Session, username: str, password: str) -> Principal | None:
    """Check credentials, write the audit entry, return the ``Principal`` or ``None``.

    For an unknown username the entered name is *not* logged: users sometimes type the
    password into the username field.
    """
    username = (username or "").strip()
    user = _load_user(session, username) if username else None
    if user is None:
        verify_password(password or "", _dummy_hash())
        audit.record(session, audit.AuditAction.LOGIN_FAILED, success=False,
                     details={"reason": "unknown_user"})
        return None
    if not verify_password(password or "", user.password_hash):
        audit.record(session, audit.AuditAction.LOGIN_FAILED, user_id=user.id,
                     username=user.username, success=False, details={"reason": "bad_password"})
        return None
    if not user.active:
        audit.record(session, audit.AuditAction.LOGIN_FAILED, user_id=user.id,
                     username=user.username, success=False, details={"reason": "inactive"})
        return None
    user.last_login_at = utcnow()
    audit.record(session, audit.AuditAction.LOGIN_SUCCESS, user_id=user.id,
                 username=user.username)
    return principal_from_user(user)


def load_principal(session: Session, username: str) -> Principal | None:
    """Principal of an active user (used per request from ``gr.Request.username``)."""
    user = _load_user(session, username)
    if user is None or not user.active:
        return None
    return principal_from_user(user)


def make_gradio_auth(session_factory: sessionmaker[Session]) -> Callable[[str, str], bool]:
    """Callable for ``gr.Blocks.launch(auth=...)``; each attempt is committed to the audit log."""

    def gradio_auth(username: str, password: str) -> bool:
        with session_factory() as session, session.begin():
            return authenticate(session, username, password) is not None

    return gradio_auth
