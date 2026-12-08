"""Administration (TZ §1.3, §16.7): users and their teams, the security journal, parameters.

Nothing here reads answers or indices. Users are never deleted or renamed: the journal and the
initiatives refer to them, and an open web session is known only by its login.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from people_analytics.db.base import Role
from people_analytics.db.models import AuditLog, Team, User
from people_analytics.db.repositories import UserRepository
from people_analytics.db.session import session_scope
from people_analytics.methodology import RiskLevel, load_methodology
from people_analytics.ml.config import get_ml_config
from people_analytics.security import audit
from people_analytics.security.access_control import Permission, Principal, require
from people_analytics.security.auth import WeakPasswordError, hash_password
from people_analytics.security.pseudonymization import hide_pseudonyms, is_insecure_secret
from people_analytics.services.analytics_service import (
    AnalyticsService,
    InvalidRequestError,
    NotFoundError,
)

PAGE_SIZE = 50
_USERNAME = re.compile(r"[\w.@-]{3,64}")
WRONG_USERNAME = ("Логін має містити від 3 до 64 символів: літери, цифри, крапку, дефіс, "
                  "підкреслення або @.")


@dataclass(frozen=True)
class UserData:
    username: str
    role: Role
    team_ids: tuple[int, ...] = ()
    active: bool = True


@dataclass(frozen=True)
class UserView:
    id: int
    data: UserData
    teams: tuple[str, ...]
    last_login_at: datetime | None


@dataclass(frozen=True)
class TeamChoice:
    id: int
    name: str


@dataclass(frozen=True)
class JournalEntry:
    occurred_at: datetime
    username: str | None
    action: str
    success: bool
    target: str
    details: str


@dataclass(frozen=True)
class Journal:
    entries: tuple[JournalEntry, ...]
    total: int
    page: int
    pages: int


@dataclass(frozen=True)
class Parameter:
    title: str
    value: str
    source: str  # where it is changed


class AdminService:
    def __init__(self, analytics: AnalyticsService, *,
                 hasher: Callable[[str], str] = hash_password):
        self.analytics = analytics
        self.hasher = hasher

    # -- users -----------------------------------------------------------------------

    def list_users(self, principal: Principal) -> list[UserView]:
        with self.analytics.access(principal, "users") as session:
            require(principal, Permission.MANAGE_USERS)
            return [_user_view(u) for u in session.scalars(
                select(User).options(selectinload(User.teams)).order_by(User.username))]

    def teams(self, principal: Principal) -> list[TeamChoice]:
        """Names only, for assigning managers."""
        with self.analytics.access(principal, "user_teams") as session:
            require(principal, Permission.MANAGE_USERS)
            return [TeamChoice(t.id, t.name)
                    for t in session.scalars(select(Team).order_by(Team.name))]

    def create_user(self, principal: Principal, data: UserData, password: str) -> int:
        self._authorize(principal, "user_create")
        if not _USERNAME.fullmatch(data.username):
            raise InvalidRequestError(WRONG_USERNAME)
        password_hash = self._hash(password)
        with session_scope(self.analytics.session_factory) as session:
            # «Olena» next to «olena» would only confuse.
            taken = {name.casefold() for name in session.scalars(select(User.username))}
            if data.username.casefold() in taken:
                raise InvalidRequestError("Користувач із таким логіном вже є.")
            user = UserRepository(session).create(
                data.username, password_hash, data.role, teams=_teams(session, data))
            user.active = data.active
            audit.record_for(session, principal, audit.AuditAction.USER_CREATE,
                             target_type="user", target_id=user.id, details=_rights(user))
            return user.id

    def update_user(self, principal: Principal, user_id: int, data: UserData,
                    password: str | None) -> None:
        """An empty ``password`` keeps the old one."""
        self._authorize(principal, "user_update", user_id)
        password_hash = self._hash(password) if password else None
        with session_scope(self.analytics.session_factory) as session:
            user = session.get(User, user_id)
            if user is None:
                raise NotFoundError("Користувача не знайдено. Оновіть сторінку.")
            if data.username != user.username:
                raise InvalidRequestError("Логін не змінюється. Створіть нового користувача, "
                                          "а старого вимкніть.")
            # So there is always an administrator left: the one who makes the changes.
            if user.id == principal.user_id and (data.role, data.active) != (user.role, True):
                raise InvalidRequestError("Не можна змінити власну роль або вимкнути власний "
                                          "обліковий запис.")
            before = _rights(user)
            if data.role is not user.role:
                user.extra_permissions = []  # were granted for the previous role
            user.role, user.teams = data.role, _teams(session, data)
            after = _rights(user)
            if after != before:
                audit.record_for(session, principal, audit.AuditAction.PERMISSION_CHANGE,
                                 target_type="user", target_id=user.id,
                                 details={**after, "before": before})
            if password_hash or data.active != user.active:
                user.active = data.active
                user.password_hash = password_hash or user.password_hash
                audit.record_for(session, principal, audit.AuditAction.USER_UPDATE,
                                 target_type="user", target_id=user.id, details={
                                     "username": user.username, "active": user.active,
                                     "credentials_changed": password_hash is not None})

    def _hash(self, password: str) -> str:
        try:
            return self.hasher(password)
        except WeakPasswordError as exc:
            raise InvalidRequestError(str(exc)) from None

    def _authorize(self, principal: Principal, operation: str, target_id: object = None) -> None:
        with self.analytics.access(principal, operation, target_id):
            require(principal, Permission.MANAGE_USERS)

    # -- journal ---------------------------------------------------------------------

    def journal(self, principal: Principal, *, action: str | None = None,
                username: str | None = None, failed_only: bool = False, page: int = 1) -> Journal:
        """Newest first. Employee codes are hidden: whom HR looks at is not for this role."""
        with self.analytics.access(principal, "journal") as session:
            require(principal, Permission.VIEW_AUDIT_LOG)
            query = select(AuditLog)
            if action:
                query = query.where(AuditLog.action == action)
            if username:
                query = query.where(AuditLog.username == username)
            if failed_only:
                query = query.where(AuditLog.success.is_(False))
            total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
            pages = max(1, -(-total // PAGE_SIZE))
            page = min(max(1, page), pages)
            rows = session.scalars(query.order_by(AuditLog.id.desc())
                                   .limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))
            return Journal(tuple(map(_journal_entry, rows)), total, page, pages)

    # -- parameters ------------------------------------------------------------------

    def parameters(self, principal: Principal) -> list[Parameter]:
        """What is in force now. Values are changed in files, see ``source``."""
        with self.analytics.access(principal, "parameters"):
            require(principal, Permission.MANAGE_SETTINGS)
        settings, ml = self.analytics.settings, get_ml_config()
        m = load_methodology(settings.methodology_path)
        methodology = f"config/methodology/{m.version}.yaml, лише новою версією"
        weak = is_insecure_secret(settings.pseudonym_secret.get_secret_value())
        days = settings.import_retention_days
        return [
            Parameter("Активна версія методики", m.version, ".env, PA_METHODOLOGY_VERSION"),
            Parameter("Рівні ризику", "; ".join(map(_level, m.enabled_risk_levels)), methodology),
            Parameter("Проблемна сфера", f"індекс нижче {m.problem_threshold:g}", methodology),
            Parameter("Помітна зміна показника", f"понад {m.dynamics.threshold_pp:g} в. п.",
                      methodology),
            Parameter("Найменша група для показу результатів",
                      str(max(settings.min_group_size, m.dynamics.min_group_size)),
                      ".env, PA_MIN_GROUP_SIZE (не менше, ніж у методиці)"),
            Parameter("Найбільший файл імпорту", f"{settings.max_upload_mb} МБ",
                      ".env, PA_MAX_UPLOAD_MB"),
            Parameter("Зберігання копій імпортованих файлів",
                      f"{days} дн." if days else "копії не зберігаються",
                      ".env, PA_IMPORT_RETENTION_DAYS"),
            Parameter("Горизонт прогнозу відтоку", f"{ml.horizon_months} міс.",
                      f"config/ml.yaml, версія {ml.version}"),
            Parameter("Секрет псевдонімізації",
                      "ненадійний: реальні дані не імпортуються" if weak else "задано",
                      ".env, PA_PSEUDONYM_SECRET"),
        ]


def _level(level: RiskLevel) -> str:
    top = level.max if level.max >= 100 else level.max - 1  # the upper limit is not included
    return f"{level.label.lower()} {level.min:g}–{top:g}"


def _teams(session: Session, data: UserData) -> list[Team]:
    if data.team_ids and data.role is not Role.MANAGER:
        raise InvalidRequestError("Команди призначають лише менеджеру.")
    ids = set(data.team_ids)
    teams = list(session.scalars(select(Team).where(Team.id.in_(ids)).order_by(Team.name)))
    if len(teams) != len(ids):
        raise InvalidRequestError("Команду не знайдено. Оновіть сторінку.")
    return teams


def _rights(user: User) -> dict[str, Any]:
    return {"username": user.username, "role": user.role.value,
            "teams": [t.name for t in user.teams], "extra": list(user.extra_permissions or ())}


def _user_view(user: User) -> UserView:
    return UserView(
        user.id, UserData(user.username, user.role, tuple(t.id for t in user.teams), user.active),
        tuple(t.name for t in user.teams), user.last_login_at)


def _journal_entry(row: AuditLog) -> JournalEntry:
    target = " ".join(filter(None, (row.target_type, row.target_id)))
    details = "; ".join(f"{k}: {_plain(v)}" for k, v in (row.details or {}).items())
    return JournalEntry(row.occurred_at, row.username, row.action, row.success,
                        hide_pseudonyms(target), hide_pseudonyms(details))


def _plain(value: Any) -> str:
    if isinstance(value, dict):
        return "(" + "; ".join(f"{k}: {_plain(v)}" for k, v in value.items()) + ")"
    if isinstance(value, list):
        return ", ".join(map(_plain, value)) or "—"
    if isinstance(value, bool):
        return "так" if value else "ні"
    return "—" if value is None else str(value)
