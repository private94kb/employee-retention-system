"""Role-based access control enforced in the service layer (TZ §1.3, §16.3–16.4).

Every public service function receives a :class:`Principal`. Functions returning individual
data start with ``require(principal, Permission.VIEW_INDIVIDUAL)``; team-level access goes
through :func:`require_team`; any group aggregate goes through :func:`anonymity_guard`, which
must receive the group size *after* all filters were applied.
"""

from __future__ import annotations

import enum
import functools
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from people_analytics.db.base import Role


class Permission(enum.StrEnum):
    VIEW_ORG_AGGREGATES = "view_org_aggregates"
    VIEW_TEAM_AGGREGATES = "view_team_aggregates"
    # Individual profiles, answer history, individual indices and risk levels.
    VIEW_INDIVIDUAL = "view_individual"
    VIEW_TEXT_RESPONSES = "view_text_responses"  # individual open answers
    VIEW_PREDICTIONS = "view_predictions"  # individual model outputs
    VIEW_RECOMMENDATIONS = "view_recommendations"
    VIEW_INITIATIVES = "view_initiatives"
    MANAGE_INITIATIVES = "manage_initiatives"
    IMPORT_DATA = "import_data"
    GENERATE_REPORTS = "generate_reports"
    MANAGE_MODELS = "manage_models"  # train models, change model status
    MANAGE_USERS = "manage_users"  # users, roles, team assignments
    MANAGE_SETTINGS = "manage_settings"  # reference lists, import parameters, thresholds
    MANAGE_BACKUPS = "manage_backups"
    VIEW_AUDIT_LOG = "view_audit_log"
    # Pseudonym ↔ person mapping. Never implied by any role, granted per user only.
    VIEW_IDENTITY = "view_identity"


P = Permission

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.HR: frozenset({
        P.VIEW_ORG_AGGREGATES, P.VIEW_TEAM_AGGREGATES, P.VIEW_INDIVIDUAL, P.VIEW_TEXT_RESPONSES,
        P.VIEW_PREDICTIONS, P.VIEW_RECOMMENDATIONS, P.VIEW_INITIATIVES, P.MANAGE_INITIATIVES,
        P.IMPORT_DATA, P.GENERATE_REPORTS, P.MANAGE_MODELS,
    }),
    # Aggregated, de-identified data of own teams only.
    Role.MANAGER: frozenset({
        P.VIEW_TEAM_AGGREGATES, P.VIEW_RECOMMENDATIONS, P.VIEW_INITIATIVES, P.GENERATE_REPORTS,
    }),
    # Administration without access to answers (TZ §1.3: no personal data by role alone).
    Role.ADMIN: frozenset({
        P.MANAGE_USERS, P.MANAGE_SETTINGS, P.MANAGE_BACKUPS, P.MANAGE_MODELS, P.VIEW_AUDIT_LOG,
    }),
}

# Roles that see every team; other roles see only their assigned teams.
ALL_TEAMS_ROLES = frozenset({Role.HR})

ANONYMITY_MESSAGE = (
    "Недостатньо відповідей для відображення: результати показуються лише для груп "
    "від {min_size} респондентів, щоб не можна було встановити особу."
)


class PermissionDenied(PermissionError):
    """The principal is not allowed to perform the action."""

    def __init__(self, message: str, *, permission: Permission | None = None):
        self.permission = permission
        super().__init__(message)


@dataclass(frozen=True)
class Principal:
    """Authenticated user as seen by services. Immutable; built from the ``User`` row."""

    user_id: int
    username: str
    role: Role
    team_ids: frozenset[int] = frozenset()
    permissions: frozenset[Permission] = field(default=frozenset())

    @classmethod
    def build(
        cls,
        user_id: int,
        username: str,
        role: Role | str,
        team_ids: Iterable[int] = (),
        extra_permissions: Iterable[Permission | str] = (),
    ) -> Principal:
        role = Role(role)
        extra = frozenset(Permission(p) for p in extra_permissions)
        return cls(
            user_id=user_id,
            username=username,
            role=role,
            team_ids=frozenset(team_ids),
            permissions=ROLE_PERMISSIONS[role] | extra,
        )

    @property
    def sees_all_teams(self) -> bool:
        return self.role in ALL_TEAMS_ROLES

    def has(self, permission: Permission) -> bool:
        return permission in self.permissions

    def can_access_team(self, team_id: int) -> bool:
        return self.sees_all_teams or team_id in self.team_ids


def principal_from_user(user: Any) -> Principal:
    """Principal for a ``db.models.User`` (duck-typed to keep this module DB-free)."""
    return Principal.build(
        user_id=user.id,
        username=user.username,
        role=user.role,
        team_ids=(t.id for t in user.teams),
        extra_permissions=user.extra_permissions or (),
    )


def require(principal: Principal | None, *permissions: Permission) -> Principal:
    """Raise :class:`PermissionDenied` unless the principal holds every permission."""
    if principal is None:
        raise PermissionDenied("Потрібна автентифікація.")
    for permission in permissions:
        if not principal.has(permission):
            raise PermissionDenied(
                f"Недостатньо прав: потрібне право «{permission.value}».", permission=permission
            )
    return principal


def require_team(principal: Principal, team_id: int) -> Principal:
    """Team-level aggregates of ``team_id``: requires the permission and team scope."""
    require(principal, Permission.VIEW_TEAM_AGGREGATES)
    if not principal.can_access_team(team_id):
        raise PermissionDenied("Немає доступу до цієї команди.")
    return principal


def visible_team_ids(principal: Principal, all_team_ids: Iterable[int]) -> list[int]:
    """Subset of ``all_team_ids`` the principal may see (sorted)."""
    require(principal, Permission.VIEW_TEAM_AGGREGATES)
    return sorted(t for t in set(all_team_ids) if principal.can_access_team(t))


def restrict_team_filter(principal: Principal, requested: Iterable[int] | None,
                         all_team_ids: Iterable[int]) -> list[int]:
    """Validate a team filter coming from the UI/URL.

    ``None`` means «all visible teams». Requesting a team outside the scope is an error rather
    than a silent drop, so that probing for other teams is visible in the audit log.
    """
    visible = visible_team_ids(principal, all_team_ids)
    if requested is None:
        return visible
    requested = sorted(set(requested))
    forbidden = [t for t in requested if t not in visible]
    if forbidden:
        raise PermissionDenied("Немає доступу до вибраних команд.")
    return requested


def requires[F: Callable[..., Any]](*permissions: Permission) -> Callable[[F], F]:
    """Decorator for service functions whose first argument is the ``Principal``."""

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(principal: Principal, *args: Any, **kwargs: Any) -> Any:
            require(principal, *permissions)
            return func(principal, *args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator


# --------------------------------------------------------------------------- anonymity


@dataclass(frozen=True)
class SuppressedResult:
    """Placeholder returned instead of an aggregate of a too-small group.

    The exact group size is deliberately not included: «3 respondents» is itself identifying.
    """

    min_size: int
    reason: str = "small_group"

    @property
    def message(self) -> str:
        return ANONYMITY_MESSAGE.format(min_size=self.min_size)

    def __bool__(self) -> bool:  # lets callers write ``if not result: …``
        return False


def is_suppressed(n: int, min_size: int, *, total: int | None = None) -> bool:
    """True if a group of ``n`` respondents must be hidden.

    ``total`` is the size of the enclosing group (e.g. the whole team when ``n`` is a filtered
    subgroup). If the complement ``total − n`` is non-empty but small, publishing both the
    total and the subgroup would reveal the complement by subtraction, so it is suppressed too.
    """
    if min_size < 1:
        raise ValueError("min_size має бути додатним.")
    if n < min_size:
        return True
    if total is not None:
        if total < n:
            raise ValueError("Розмір підгрупи не може перевищувати розмір групи.")
        complement = total - n
        if 0 < complement < min_size:
            return True
    return False


def anonymity_guard[T](
    n: int,
    value: T | Callable[[], T],
    *,
    min_size: int | None = None,
    total: int | None = None,
) -> T | SuppressedResult:
    """Return ``value`` only if the group (counted *after* filtering) is large enough.

    ``value`` may be a zero-argument callable so the aggregate is not even computed for a
    suppressed group. ``min_size`` defaults to ``PA_MIN_GROUP_SIZE``. The guard applies to
    every role: aggregates are published the same way to everybody.
    """
    if min_size is None:
        from people_analytics.settings import get_settings

        min_size = get_settings().min_group_size
    if is_suppressed(n, min_size, total=total):
        return SuppressedResult(min_size=min_size)
    return value() if callable(value) else value


def count_respondents(employee_ids: Iterable[Any]) -> int:
    """Group size = distinct respondents (one person with two rows is still one person)."""
    return len(set(employee_ids))
