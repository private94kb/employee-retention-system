"""Stage 9: users, security journal and settings for the administrator (TZ §1.3, §16.7, §20.4)."""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import select

from people_analytics.db.base import Role
from people_analytics.db.models import AuditLog, User
from people_analytics.db.repositories import TeamRepository, UserRepository
from people_analytics.db.session import session_scope
from people_analytics.security import audit
from people_analytics.security.access_control import Permission, PermissionDenied
from people_analytics.security.auth import authenticate, load_principal
from people_analytics.services.admin_service import PAGE_SIZE, AdminService, UserData
from people_analytics.services.analytics_service import (
    AnalyticsService,
    InvalidRequestError,
    NotFoundError,
)
from tests.conftest import fast_hash

PASSWORD = "long-enough-1"
PSEUDONYM = "E-" + "0123456789" * 2


@pytest.fixture
def world(db, settings):
    with session_scope(db.session_factory) as session:
        teams = TeamRepository(session)
        ids = [teams.get_or_create(name).id for name in ("Маркетинг", "Продажі")]
        for role in Role:
            UserRepository(session).create(role.value, fast_hash(PASSWORD), role)

    class World:
        team_ids = ids
        service = AdminService(AnalyticsService(db.session_factory, settings), hasher=fast_hash)

        @staticmethod
        def principal(name):
            with db.session_factory() as session:
                return load_principal(session, name)

        @staticmethod
        def login(name, password):
            with session_scope(db.session_factory) as session:
                return authenticate(session, name, password) is not None

        @staticmethod
        def user(name):
            with db.session_factory() as session:
                return session.scalars(select(User).where(User.username == name)).one()

        @staticmethod
        def entries(action):
            with db.session_factory() as session:
                return list(session.scalars(
                    select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))

    World.admin = World.principal("admin")
    return World


def manager(world, name="olena", teams=1):
    return UserData(name, Role.MANAGER, tuple(world.team_ids[:teams]))


def test_new_manager_can_log_in_and_has_only_the_chosen_team(world):
    user_id = world.service.create_user(world.admin, manager(world), PASSWORD)
    assert world.login("olena", PASSWORD)
    principal = world.principal("olena")
    assert principal.user_id == user_id and principal.team_ids == {world.team_ids[0]}
    assert not principal.has(Permission.VIEW_INDIVIDUAL)
    view = next(u for u in world.service.list_users(world.admin) if u.id == user_id)
    assert view.teams == ("Маркетинг",) and view.data.active and view.last_login_at


def test_journal_of_changes_has_no_password(world):
    user_id = world.service.create_user(world.admin, manager(world), PASSWORD)
    world.service.update_user(world.admin, user_id, manager(world, teams=2), "another-pass-2")
    entries = [*world.entries("user_create"), *world.entries("user_update"),
               *world.entries("permission_change")]
    assert [e.username for e in entries] == ["admin"] * 3
    assert entries[1].details["credentials_changed"] is True
    assert entries[2].details["teams"] == ["Маркетинг", "Продажі"]
    assert "another-pass-2" not in str([e.details for e in entries])
    assert PASSWORD not in str([e.details for e in entries])


def test_update_changes_password_role_and_access(world):
    user_id = world.service.create_user(world.admin, manager(world), PASSWORD)
    world.service.update_user(world.admin, user_id, manager(world), "")
    assert world.login("olena", PASSWORD)  # an empty field keeps the password
    world.service.update_user(world.admin, user_id, manager(world), "another-pass-2")
    assert not world.login("olena", PASSWORD) and world.login("olena", "another-pass-2")
    world.service.update_user(world.admin, user_id,
                              replace(manager(world), active=False), None)
    assert not world.login("olena", "another-pass-2") and world.principal("olena") is None


def test_unchanged_user_is_not_journalled(world):
    user_id = world.service.create_user(world.admin, manager(world), PASSWORD)
    world.service.update_user(world.admin, user_id, manager(world), None)
    assert not world.entries("user_update") and not world.entries("permission_change")


def test_new_role_drops_rights_granted_personally(world, db):
    with session_scope(db.session_factory) as session:
        user = session.scalars(select(User).where(User.username == "hr")).one()
        user.extra_permissions = [Permission.VIEW_IDENTITY.value]
        user_id = user.id
    world.service.update_user(world.admin, user_id, UserData("hr", Role.HR), PASSWORD)
    assert world.principal("hr").has(Permission.VIEW_IDENTITY)
    world.service.update_user(world.admin, user_id, manager(world, "hr"), None)
    assert not world.principal("hr").has(Permission.VIEW_IDENTITY)


@pytest.mark.parametrize(("data", "password", "message"), [
    (UserData("", Role.HR), PASSWORD, "Логін"),
    (UserData("ab", Role.HR), PASSWORD, "Логін"),
    (UserData("<b>x</b>", Role.HR), PASSWORD, "Логін"),
    (UserData("x" * 65, Role.HR), PASSWORD, "Логін"),
    (UserData("ADMIN", Role.HR), PASSWORD, "вже є"),
    (UserData("olena", Role.HR), "short", "щонайменше"),
    (UserData("olena", Role.HR), "", "щонайменше"),
    (UserData("olena", Role.HR), "ї" * 40, "задовгий"),
    (UserData("olena", Role.HR, (1,)), PASSWORD, "лише менеджеру"),
    (UserData("olena", Role.MANAGER, (999,)), PASSWORD, "Команду не знайдено"),
])
def test_wrong_data_is_refused(world, data, password, message):
    with pytest.raises(InvalidRequestError, match=message):
        world.service.create_user(world.admin, data, password)
    assert len(world.service.list_users(world.admin)) == 3


def test_login_is_never_renamed(world):
    """An open session is known by its login: a freed name could be taken by someone else."""
    with pytest.raises(InvalidRequestError, match="Логін не змінюється"):
        world.service.update_user(world.admin, world.user("hr").id, UserData("hr2", Role.HR), None)


def test_administrator_cannot_lock_everybody_out(world):
    own = world.admin.user_id
    for data in (UserData("admin", Role.HR), UserData("admin", Role.ADMIN, active=False)):
        with pytest.raises(InvalidRequestError, match="власн"):
            world.service.update_user(world.admin, own, data, None)
    world.service.update_user(world.admin, own, UserData("admin", Role.ADMIN), "another-pass-2")
    assert world.login("admin", "another-pass-2")


def test_unknown_user(world):
    with pytest.raises(NotFoundError):
        world.service.update_user(world.admin, 999, UserData("nobody", Role.HR), None)


@pytest.mark.parametrize("role", ["hr", "manager"])
def test_only_administrator(world, role):
    principal = world.principal(role)
    service, data = world.service, UserData("evil", Role.ADMIN)
    calls = [
        lambda: service.list_users(principal), lambda: service.teams(principal),
        lambda: service.create_user(principal, data, PASSWORD),
        lambda: service.update_user(principal, principal.user_id, UserData(role, Role.ADMIN), None),
        lambda: service.journal(principal), lambda: service.parameters(principal)]
    for n, call in enumerate(calls, 1):
        with pytest.raises(PermissionDenied):
            call()
        assert len(world.entries("access_denied")) == n
    assert world.principal(role).role is Role(role)


def test_journal_filters_and_pages(world, db):
    with session_scope(db.session_factory) as session:
        for n in range(PAGE_SIZE + 5):
            audit.record(session, "report", username="hr", target_id=n)
        audit.record(session, "login_failed", username="manager", success=False)
    first = world.service.journal(world.admin)
    assert len(first.entries) == PAGE_SIZE and first.total == PAGE_SIZE + 6 and first.pages == 2
    assert first.entries[0].action == "login_failed"  # newest first
    assert len(world.service.journal(world.admin, page=2).entries) == 6
    assert world.service.journal(world.admin, page=99).page == 2
    assert world.service.journal(world.admin, action="report").total == PAGE_SIZE + 5
    assert world.service.journal(world.admin, username="manager").total == 1
    assert world.service.journal(world.admin, failed_only=True).total == 1
    empty = world.service.journal(world.admin, username="nobody")
    assert (empty.entries, empty.page, empty.pages) == ((), 1, 1)


def test_journal_hides_employee_codes(world, db):
    """Which employees HR looks at is not the administrator's business."""
    with session_scope(db.session_factory) as session:
        audit.record(session, "report", target_type="employee", target_id=PSEUDONYM,
                     details={"nested": [f"about {PSEUDONYM}"]})
    entry = world.service.journal(world.admin).entries[0]
    assert PSEUDONYM not in repr(entry) and "код приховано" in entry.target


def test_parameters_show_no_secrets(world, settings):
    from pydantic import SecretStr

    settings.pseudonym_secret = SecretStr("s" * 40)
    text = repr(world.service.parameters(world.admin))
    assert "s" * 40 not in text and "v3" in text and "0–33" in text
