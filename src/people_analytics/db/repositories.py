"""Data access helpers used by services.

Repositories do not decide *who* may call them — services check the ``Principal`` first. The
one exception is :class:`IdentityRepository`: the identity mapping is so sensitive that every
method checks ``VIEW_IDENTITY`` itself and writes an audit entry.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from people_analytics.db.base import Role
from people_analytics.db.models import IdentityMap, MethodologyVersion, Question, Team, User
from people_analytics.methodology import Methodology
from people_analytics.security import audit
from people_analytics.security.access_control import (
    Permission,
    PermissionDenied,
    Principal,
    require,
    visible_team_ids,
)


class UserRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_by_username(self, username: str) -> User | None:
        stmt = select(User).where(User.username == username).options(selectinload(User.teams))
        return self.session.scalars(stmt).one_or_none()

    def create(
        self,
        username: str,
        password_hash: str,
        role: Role,
        *,
        teams: Iterable[Team] = (),
        extra_permissions: Iterable[Permission] = (),
    ) -> User:
        user = User(
            username=username,
            password_hash=password_hash,
            role=role,
            teams=list(teams),
            extra_permissions=sorted(Permission(p).value for p in extra_permissions),
        )
        self.session.add(user)
        self.session.flush()
        return user

    def list_all(self) -> list[User]:
        return list(self.session.scalars(select(User).order_by(User.username)))


class TeamRepository:
    def __init__(self, session: Session):
        self.session = session

    def get_or_create(self, name: str, department: str | None = None) -> Team:
        team = self.session.scalars(select(Team).where(Team.name == name)).one_or_none()
        if team is None:
            team = Team(name=name, department=department)
            self.session.add(team)
            self.session.flush()
        return team

    def list_visible(self, principal: Principal) -> list[Team]:
        """Teams the principal may see: all for HR, own assigned teams for managers."""
        all_ids = self.session.scalars(select(Team.id)).all()
        ids = visible_team_ids(principal, all_ids)
        if not ids:
            return []
        return list(self.session.scalars(select(Team).where(Team.id.in_(ids)).order_by(Team.name)))


class MethodologyRepository:
    def __init__(self, session: Session):
        self.session = session

    def get(self, version: str) -> MethodologyVersion | None:
        stmt = select(MethodologyVersion).where(MethodologyVersion.version == version)
        return self.session.scalars(stmt).one_or_none()

    def register(self, methodology: Methodology, yaml_text: str) -> MethodologyVersion:
        """Store a methodology version with its questions (idempotent for identical content).

        A version is immutable: registering different content under an existing version
        number is an error, a changed methodology needs a new version (PLAN §2).
        """
        item_set_hash = methodology.item_set_hash()
        existing = self.get(methodology.version)
        if existing is not None:
            if existing.item_set_hash != item_set_hash:
                raise ValueError(
                    f"Методика {methodology.version} уже збережена з іншим набором пунктів. "
                    "Змінена методика має отримати новий номер версії."
                )
            return existing

        domains: dict[str, list[str]] = {}
        for index in methodology.indices.values():
            for qid in index.question_ids:
                domains.setdefault(qid, []).append(index.code)

        version = MethodologyVersion(
            version=methodology.version,
            title=methodology.title,
            status=methodology.status,
            yaml_snapshot=yaml_text,
            item_set_hash=item_set_hash,
            index_hashes={code: methodology.item_set_hash(code)
                          for code in sorted(methodology.indices)},
            questions=[
                Question(
                    code=q.id,
                    block=q.block,
                    text=q.text,
                    scale_id=q.scale.id,
                    scale_type=q.scale.type,
                    reverse=q.reverse,
                    domains=sorted(domains.get(q.id, [])),
                )
                for q in methodology.questions.values()
            ],
        )
        self.session.add(version)
        self.session.flush()
        return version


class IdentityRepository:
    """Access to ``identity.db``. Every call requires ``VIEW_IDENTITY`` and is audited.

    ``audit_session`` is a session of the *analytical* database where the journal lives.
    """

    def __init__(self, identity_session: Session, audit_session: Session):
        self.session = identity_session
        self.audit_session = audit_session

    def _authorize(self, principal: Principal, operation: str, target: str | None) -> None:
        try:
            require(principal, Permission.VIEW_IDENTITY)
        except PermissionDenied:
            audit.record_for(self.audit_session, principal, audit.AuditAction.ACCESS_DENIED,
                             success=False, target_type="identity_map", target_id=target,
                             details={"operation": operation})
            raise
        audit.record_for(self.audit_session, principal, audit.AuditAction.IDENTITY_ACCESS,
                         target_type="identity_map", target_id=target,
                         details={"operation": operation})

    def resolve(self, principal: Principal, pseudonymous_id: str) -> IdentityMap | None:
        self._authorize(principal, "resolve", pseudonymous_id)
        stmt = select(IdentityMap).where(IdentityMap.pseudonymous_id == pseudonymous_id)
        return self.session.scalars(stmt).one_or_none()

    def add(self, principal: Principal, pseudonymous_id: str, full_name: str,
            external_ref: str | None = None) -> IdentityMap:
        self._authorize(principal, "add", pseudonymous_id)
        entry = IdentityMap(pseudonymous_id=pseudonymous_id, full_name=full_name,
                            external_ref=external_ref)
        self.session.add(entry)
        self.session.flush()
        return entry

