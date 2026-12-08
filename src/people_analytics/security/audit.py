"""Security journal (TZ §16.7).

Logged: logins and failed logins, imports, exports, reports, HR initiatives, settings and
permission changes, model training and status changes, identity lookups, denied access. Never
logged: passwords, secrets, answer texts. ``details`` is sanitised recursively before it is stored.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from people_analytics.db.models import AuditLog

MAX_DETAIL_STRING = 200
MAX_DETAIL_DEPTH = 4
REDACTED = "[приховано]"
# Keys whose values are dropped regardless of content (substring match, case-insensitive).
SENSITIVE_KEY_PARTS = (
    "password", "passwd", "pwd", "пароль", "secret", "token", "key", "hash",
    "text", "answer", "comment", "response", "full_name", "name_",
)


class AuditAction(enum.StrEnum):
    LOGIN_SUCCESS = "login_success"
    LOGIN_FAILED = "login_failed"
    LOGOUT = "logout"
    ACCESS_DENIED = "access_denied"
    IMPORT = "import"
    EXPORT = "export"
    REPORT = "report"
    INITIATIVE = "initiative"
    SETTINGS_CHANGE = "settings_change"
    USER_CREATE = "user_create"
    USER_UPDATE = "user_update"
    PERMISSION_CHANGE = "permission_change"
    MODEL_TRAIN = "model_train"
    MODEL_STATUS_CHANGE = "model_status_change"
    MODEL_PREDICT = "model_predict"
    IDENTITY_ACCESS = "identity_access"
    BACKUP = "backup"


def _is_sensitive_key(key: str) -> bool:
    lowered = key.casefold()
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def sanitize_details(value: Any, depth: int = 0) -> Any:
    """JSON-safe copy of ``value`` without sensitive keys and with long strings truncated."""
    if depth > MAX_DETAIL_DEPTH:
        return REDACTED
    if isinstance(value, Mapping):
        return {
            str(k): REDACTED if _is_sensitive_key(str(k)) else sanitize_details(v, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [sanitize_details(v, depth + 1) for v in value]
    if isinstance(value, enum.Enum):
        return value.value
    if value is None or isinstance(value, bool | int | float):
        return value
    text = str(value)
    if len(text) > MAX_DETAIL_STRING:
        text = text[:MAX_DETAIL_STRING] + "…"
    return text


def _short(value: Any, limit: int = 64) -> str | None:
    if value is None:
        return None
    return str(value)[:limit]


def record(
    session: Session,
    action: AuditAction | str,
    *,
    user_id: int | None = None,
    username: str | None = None,
    success: bool = True,
    target_type: str | None = None,
    target_id: Any = None,
    details: Mapping[str, Any] | None = None,
) -> AuditLog:
    """Add an audit entry to ``session`` (committed together with the caller's transaction)."""
    entry = AuditLog(
        user_id=user_id,
        username=_short(username),
        action=AuditAction(action).value,
        success=success,
        target_type=_short(target_type),
        target_id=_short(target_id),
        details=sanitize_details(dict(details or {})),
    )
    session.add(entry)
    session.flush()
    return entry


def record_for(session: Session, principal: Any, action: AuditAction | str, **kwargs: Any
               ) -> AuditLog:
    """``record`` on behalf of a ``Principal``."""
    return record(session, action, user_id=principal.user_id, username=principal.username,
                  **kwargs)
