"""Stage 2: access control, anonymity guard, pseudonymisation, passwords, audit (TZ §16)."""

from __future__ import annotations

import hashlib
import json

import pytest
from sqlalchemy import select

from people_analytics.db.base import Role
from people_analytics.db.models import AuditLog, User
from people_analytics.db.repositories import IdentityRepository, TeamRepository, UserRepository
from people_analytics.security import audit
from people_analytics.security.access_control import (
    ROLE_PERMISSIONS,
    Permission,
    PermissionDenied,
    Principal,
    SuppressedResult,
    anonymity_guard,
    count_respondents,
    is_suppressed,
    principal_from_user,
    require,
    require_team,
    requires,
    restrict_team_filter,
    visible_team_ids,
)
from people_analytics.security.auth import (
    WeakPasswordError,
    authenticate,
    hash_password,
    load_principal,
    make_gradio_auth,
    verify_password,
)
from people_analytics.security.pseudonymization import (
    InsecureSecretError,
    Pseudonymizer,
    get_pseudonymizer,
)
from tests.conftest import fast_hash

SECRET_A = "a" * 64
SECRET_B = "b" * 64
PASSWORD = "Correct-Horse-9"

# --------------------------------------------------------------------------- fixtures


@pytest.fixture
def teams(session):
    repo = TeamRepository(session)
    return {name: repo.get_or_create(name) for name in ("Розробка", "Маркетинг", "Юридичний")}


@pytest.fixture
def users(session, teams):
    repo = UserRepository(session)
    return {
        "hr": repo.create("hr", fast_hash(PASSWORD), Role.HR),
        "manager": repo.create("manager", fast_hash(PASSWORD), Role.MANAGER,
                               teams=[teams["Маркетинг"], teams["Юридичний"]]),
        "admin": repo.create("admin", fast_hash(PASSWORD), Role.ADMIN),
        "dpo": repo.create("dpo", fast_hash(PASSWORD), Role.ADMIN,
                           extra_permissions=[Permission.VIEW_IDENTITY]),
    }


@pytest.fixture
def principals(users):
    return {name: principal_from_user(user) for name, user in users.items()}


def _audit(session) -> list[AuditLog]:
    return list(session.scalars(select(AuditLog).order_by(AuditLog.id)))


# --------------------------------------------------------------------------- roles


@requires(Permission.VIEW_INDIVIDUAL)
def get_employee_profile(principal: Principal, employee_id: int) -> dict:
    """Stand-in for an individual-data service function (real ones arrive in stage 4)."""
    return {"employee_id": employee_id, "burnout_risk": 72}


def test_manager_cannot_get_individual_data(principals):
    manager = principals["manager"]
    with pytest.raises(PermissionDenied) as exc:
        get_employee_profile(manager, 1)
    assert exc.value.permission is Permission.VIEW_INDIVIDUAL
    for permission in (Permission.VIEW_INDIVIDUAL, Permission.VIEW_TEXT_RESPONSES,
                       Permission.VIEW_PREDICTIONS, Permission.IMPORT_DATA):
        with pytest.raises(PermissionDenied):
            require(manager, permission)


def test_hr_gets_individual_data(principals):
    assert get_employee_profile(principals["hr"], 1)["employee_id"] == 1


def test_admin_has_no_access_to_answers(principals):
    admin = principals["admin"]
    for permission in (Permission.VIEW_INDIVIDUAL, Permission.VIEW_TEXT_RESPONSES,
                       Permission.VIEW_TEAM_AGGREGATES, Permission.VIEW_IDENTITY):
        assert not admin.has(permission)
    assert admin.has(Permission.MANAGE_USERS)


def test_no_role_implies_view_identity():
    for permissions in ROLE_PERMISSIONS.values():
        assert Permission.VIEW_IDENTITY not in permissions


def test_unauthenticated_is_denied():
    with pytest.raises(PermissionDenied):
        require(None, Permission.VIEW_TEAM_AGGREGATES)


def test_principal_is_immutable(principals):
    with pytest.raises(AttributeError):
        principals["manager"].role = Role.HR  # type: ignore[misc]


def test_unknown_extra_permission_rejected():
    with pytest.raises(ValueError):
        Principal.build(1, "x", Role.MANAGER, extra_permissions=["root"])


# --------------------------------------------------------------------------- team scope


def test_manager_sees_only_own_teams(session, principals, teams):
    manager = principals["manager"]
    visible = TeamRepository(session).list_visible(manager)
    assert [t.name for t in visible] == ["Маркетинг", "Юридичний"]
    require_team(manager, teams["Маркетинг"].id)
    with pytest.raises(PermissionDenied):
        require_team(manager, teams["Розробка"].id)


def test_hr_sees_all_teams(session, principals, teams):
    visible = TeamRepository(session).list_visible(principals["hr"])
    assert {t.name for t in visible} == set(teams)


def test_admin_sees_no_team_analytics(session, principals):
    with pytest.raises(PermissionDenied):
        TeamRepository(session).list_visible(principals["admin"])


def test_team_filter_cannot_widen_scope(principals, teams):
    manager = principals["manager"]
    all_ids = [t.id for t in teams.values()]
    own = sorted([teams["Маркетинг"].id, teams["Юридичний"].id])
    assert restrict_team_filter(manager, None, all_ids) == own
    assert restrict_team_filter(manager, [teams["Маркетинг"].id], all_ids) == [
        teams["Маркетинг"].id
    ]
    with pytest.raises(PermissionDenied):  # a crafted URL/filter value with a foreign team
        restrict_team_filter(manager, [teams["Маркетинг"].id, teams["Розробка"].id], all_ids)
    assert visible_team_ids(principals["hr"], all_ids) == sorted(all_ids)


# --------------------------------------------------------------------------- anonymity


@pytest.mark.parametrize(("n", "suppressed"), [(0, True), (1, True), (4, True), (5, False),
                                               (40, False)])
def test_guard_threshold(n, suppressed):
    result = anonymity_guard(n, {"mean": 61.0}, min_size=5)
    assert isinstance(result, SuppressedResult) is suppressed


def test_guard_default_threshold_from_settings(monkeypatch):
    from people_analytics import settings as settings_module

    monkeypatch.setenv("PA_MIN_GROUP_SIZE", "7")
    settings_module.get_settings.cache_clear()
    try:
        assert isinstance(anonymity_guard(6, 1.0), SuppressedResult)
        assert anonymity_guard(7, 1.0) == 1.0
    finally:
        settings_module.get_settings.cache_clear()


def test_guard_applies_after_filtering():
    """A team of 12 is fine, but a filter «Senior only» leaving 3 people must be suppressed."""
    team = [{"employee_id": i, "level": "Senior" if i < 3 else "Middle"} for i in range(12)]
    assert not isinstance(anonymity_guard(count_respondents(r["employee_id"] for r in team),
                                          "ok", min_size=5), SuppressedResult)
    filtered = [r for r in team if r["level"] == "Senior"]
    result = anonymity_guard(count_respondents(r["employee_id"] for r in filtered), "leak",
                             min_size=5, total=len(team))
    assert isinstance(result, SuppressedResult)


def test_guard_blocks_differencing_by_complement():
    # Subgroup of 9 out of 12: the complement of 3 could be derived by subtraction.
    assert is_suppressed(9, 5, total=12)
    assert not is_suppressed(7, 5, total=12)  # complement of 5 is fine
    assert not is_suppressed(12, 5, total=12)  # no complement at all


def test_guard_counts_distinct_respondents():
    rows = ["e1", "e1", "e2", "e2", "e3", "e4"]  # 6 rows, 4 people
    assert count_respondents(rows) == 4
    assert isinstance(anonymity_guard(count_respondents(rows), 1, min_size=5), SuppressedResult)


def test_guard_does_not_compute_suppressed_aggregate():
    def compute():
        raise AssertionError("aggregate of a small group must not be computed")

    result = anonymity_guard(3, compute, min_size=5)
    assert isinstance(result, SuppressedResult)
    assert anonymity_guard(5, lambda: 42, min_size=5) == 42


def test_suppressed_result_does_not_reveal_group_size():
    result = anonymity_guard(3, 1.0, min_size=5)
    assert not result
    assert "3" not in result.message and "5" in result.message
    assert not hasattr(result, "n")


def test_guard_rejects_invalid_arguments():
    with pytest.raises(ValueError):
        is_suppressed(5, 0)
    with pytest.raises(ValueError):
        is_suppressed(6, 5, total=5)


# --------------------------------------------------------------------------- identity


def test_admin_without_view_identity_cannot_read_identity_map(session, identity_session,
                                                              principals):
    repo = IdentityRepository(identity_session, session)
    repo.add(principals["dpo"], "E-123", "Тестова Особа")
    with pytest.raises(PermissionDenied):
        repo.resolve(principals["admin"], "E-123")
    with pytest.raises(PermissionDenied):
        repo.resolve(principals["hr"], "E-123")  # HR does not get it by role either
    with pytest.raises(PermissionDenied):
        repo.add(principals["manager"], "E-999", "Інша Особа")
    denied = [e for e in _audit(session) if e.action == audit.AuditAction.ACCESS_DENIED]
    assert [e.username for e in denied] == ["admin", "hr", "manager"]
    assert all(not e.success for e in denied)


def test_explicit_view_identity_grants_access_and_is_audited(session, identity_session,
                                                             principals):
    repo = IdentityRepository(identity_session, session)
    repo.add(principals["dpo"], "E-123", "Тестова Особа")
    entry = repo.resolve(principals["dpo"], "E-123")
    assert entry is not None and entry.full_name == "Тестова Особа"
    accesses = [e for e in _audit(session) if e.action == audit.AuditAction.IDENTITY_ACCESS]
    assert len(accesses) == 2
    assert "Тестова" not in json.dumps([e.details for e in accesses], ensure_ascii=False)


# --------------------------------------------------------------------------- pseudonymisation


def test_hmac_stable_for_same_secret():
    a1, a2 = Pseudonymizer(SECRET_A), Pseudonymizer(SECRET_A)
    assert a1.pseudonymize("EMP-0042") == a2.pseudonymize("EMP-0042")
    assert a1.pseudonymize("EMP-0042") != a1.pseudonymize("EMP-0043")


def test_hmac_differs_for_different_secrets():
    assert Pseudonymizer(SECRET_A).pseudonymize("EMP-0042") != Pseudonymizer(
        SECRET_B).pseudonymize("EMP-0042")


def test_hmac_is_not_plain_hash():
    pseudonym = Pseudonymizer(SECRET_A).pseudonymize("Іваненко Іван")
    plain = hashlib.sha256("Іваненко Іван".encode()).hexdigest()
    assert pseudonym.removeprefix("E-") not in plain
    assert pseudonym.startswith("E-") and len(pseudonym) == 22


def test_identifier_normalisation():
    p = Pseudonymizer(SECRET_A)
    assert p.pseudonymize(" 1042 ") == p.pseudonymize("1042") == p.pseudonymize(1042.0)
    with pytest.raises(ValueError):
        p.pseudonymize("   ")


@pytest.mark.parametrize("secret", ["change-me", "", "short-secret"])
def test_insecure_secret_refused_for_real_data(secret):
    with pytest.raises(InsecureSecretError):
        Pseudonymizer(secret)
    Pseudonymizer(secret or "x", allow_insecure=True)  # allowed for DEMO / tests


def test_get_pseudonymizer_from_settings(settings):
    with pytest.raises(InsecureSecretError):  # default secret «change-me»
        get_pseudonymizer(settings)
    assert get_pseudonymizer(settings, demo=True).pseudonymize("1")
    assert "change-me" not in repr(get_pseudonymizer(settings, demo=True))


# --------------------------------------------------------------------------- passwords


def test_bcrypt_hash_is_not_password_and_verifies():
    hashed = hash_password(PASSWORD, rounds=4)
    assert hashed != PASSWORD and PASSWORD not in hashed
    assert hashed.startswith("$2")
    assert verify_password(PASSWORD, hashed)
    assert not verify_password("wrong-password", hashed)
    assert hash_password(PASSWORD, rounds=4) != hashed  # random salt


def test_verify_handles_malformed_hash():
    assert not verify_password(PASSWORD, "not-a-bcrypt-hash")
    assert not verify_password(PASSWORD, "")


@pytest.mark.parametrize("password", ["short", "п" * 40])  # < 8 chars; 80 bytes > 72
def test_password_policy(password):
    with pytest.raises(WeakPasswordError):
        hash_password(password, rounds=4)


# --------------------------------------------------------------------------- login + audit


def test_authenticate_success(session, users):
    principal = authenticate(session, "manager", PASSWORD)
    assert principal is not None
    assert principal.role is Role.MANAGER
    assert principal.team_ids == {t.id for t in users["manager"].teams}
    assert users["manager"].last_login_at is not None
    last = _audit(session)[-1]
    assert (last.action, last.username, last.success) == ("login_success", "manager", True)


def test_authenticate_wrong_password(session, users):
    assert authenticate(session, "manager", "wrong-password") is None
    last = _audit(session)[-1]
    assert (last.action, last.success, last.details["reason"]) == (
        "login_failed", False, "bad_password")


def test_authenticate_unknown_user_does_not_log_entered_name(session, users):
    assert authenticate(session, PASSWORD, PASSWORD) is None  # password typed as username
    last = _audit(session)[-1]
    assert last.action == "login_failed" and last.username is None
    assert PASSWORD not in json.dumps(last.details)


def test_inactive_user_cannot_login(session, users):
    users["hr"].active = False
    assert authenticate(session, "hr", PASSWORD) is None
    assert load_principal(session, "hr") is None
    assert _audit(session)[-1].details["reason"] == "inactive"


def test_load_principal(session, users):
    principal = load_principal(session, "hr")
    assert principal is not None and principal.has(Permission.VIEW_INDIVIDUAL)
    assert load_principal(session, "nobody") is None


def test_gradio_auth_callable_commits_audit(db, session, users):
    session.commit()  # make fixture users visible to the callable's own session
    gradio_auth = make_gradio_auth(db.session_factory)
    assert gradio_auth("hr", PASSWORD) is True
    assert gradio_auth("hr", "wrong-password") is False
    with db.session_factory() as s:
        actions = [e.action for e in s.scalars(select(AuditLog).order_by(AuditLog.id))]
    assert actions[-2:] == ["login_success", "login_failed"]


def test_audit_log_has_no_passwords(session, users):
    authenticate(session, "hr", PASSWORD)
    authenticate(session, "hr", "Typo-" + PASSWORD)
    authenticate(session, "ghost", PASSWORD)
    audit.record(session, audit.AuditAction.USER_CREATE, target_type="user",
                 details={"username": "new", "password": PASSWORD, "new_password": PASSWORD,
                          "nested": {"Пароль": PASSWORD, "items": [{"api_token": "t0k3n"}]},
                          "answer_text": "Мій менеджер мене не чує"})
    dump = json.dumps([[e.username, e.target_id, e.details] for e in _audit(session)],
                      ensure_ascii=False)
    assert PASSWORD not in dump
    assert "t0k3n" not in dump
    assert "менеджер мене не чує" not in dump
    for user in session.scalars(select(User)):
        assert user.password_hash not in dump


def test_audit_details_sanitised():
    clean = audit.sanitize_details({
        "rows": 120, "file": "survey.xlsx", "role": Role.HR, "long": "x" * 500,
        "password": "p", "tags": ("a", "b"),
    })
    assert clean["rows"] == 120 and clean["file"] == "survey.xlsx"
    assert clean["role"] == "hr" and clean["tags"] == ["a", "b"]
    assert clean["password"] == audit.REDACTED
    assert len(clean["long"]) <= audit.MAX_DETAIL_STRING + 1


def test_audit_record_for_principal(session, principals):
    entry = audit.record_for(session, principals["hr"], audit.AuditAction.REPORT,
                             target_type="team_report", target_id=7)
    assert (entry.user_id, entry.username, entry.target_id) == (
        principals["hr"].user_id, "hr", "7")
    with pytest.raises(ValueError):
        audit.record(session, "drop_tables")


def test_user_repr_hides_hash(users):
    assert "$2" not in repr(users["hr"])
