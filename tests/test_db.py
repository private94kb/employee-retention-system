"""Stage 2: database schema, migrations, integrity constraints, methodology registry, seed."""

from __future__ import annotations

import json
from datetime import date

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError, StatementError

from people_analytics.db.base import Base, MetricStatus, Role
from people_analytics.db.models import (
    AuditLog,
    ConsistencyFlag,
    Employee,
    EmployeeMetric,
    MethodologyVersion,
    Submission,
    Survey,
    SurveyResponse,
    Team,
    User,
)
from people_analytics.db.repositories import MethodologyRepository, TeamRepository
from people_analytics.db.seed import DEMO_USERS, MANAGER_DEMO_TEAMS, demo_team_names, seed_demo
from people_analytics.db.session import session_scope
from people_analytics.methodology import load_methodology
from people_analytics.security.auth import verify_password
from tests.conftest import fast_hash

# --------------------------------------------------------------------------- helpers


@pytest.fixture
def methodology_version(session, settings):
    methodology = load_methodology(settings.methodology_path)
    return MethodologyRepository(session).register(
        methodology, settings.methodology_path.read_text(encoding="utf-8")
    )


@pytest.fixture
def survey_setup(session, methodology_version):
    team = TeamRepository(session).get_or_create("Розробка")
    employee = Employee(pseudonymous_id="E-test-1", team=team, is_demo=True)
    survey = Survey(code="S1", name="Хвиля 1", survey_date=date(2026, 3, 16),
                    methodology_version=methodology_version, is_demo=True)
    session.add_all([employee, survey])
    session.flush()
    return team, employee, survey


def _submission(team, employee, survey) -> Submission:
    return Submission(employee=employee, survey=survey, team_id_snapshot=team.id,
                      submitted_at=survey.survey_date)


# --------------------------------------------------------------------------- schema


def test_files_created_in_database_dir(db, settings):
    assert settings.database_path.exists()
    assert settings.identity_database_path.exists()
    assert settings.database_path.parent == settings.database_dir


def test_migration_matches_models(db):
    """The Alembic head revision produces exactly the schema declared by the models."""
    with db.engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_identity_map_is_in_separate_database(db):
    assert "identity_map" not in inspect(db.engine).get_table_names()
    assert inspect(db.identity_engine).get_table_names() == ["identity_map"]


def test_stage_7_migration_goes_down_and_up(db, settings):
    from alembic import command

    from people_analytics.db.session import alembic_config, sqlite_url

    with session_scope(db.session_factory) as s:
        s.add(Team(name="А"))
    db.dispose()
    config = alembic_config(sqlite_url(settings.database_path))
    command.downgrade(config, "0002")
    assert "text_analyses" not in inspect(db.engine).get_table_names()
    command.upgrade(config, "head")
    test_migration_matches_models(db)
    with db.session_factory() as s:
        assert s.scalars(select(Team.name)).all() == ["А"]


def test_stage_8_migration_keeps_data(db, settings):
    from alembic import command

    from people_analytics.db.session import alembic_config, sqlite_url

    config = alembic_config(sqlite_url(settings.database_path))
    db.dispose()
    command.downgrade(config, "0003")
    with db.engine.begin() as conn:
        for statement in (
                "INSERT INTO methodology_versions (id, version, title, status, yaml_snapshot, "
                "item_set_hash, index_hashes, loaded_at) VALUES "
                "(1, 'v', 't', 's', '', 'h', '{}', '2026-01-01 00:00:00')",
                "INSERT INTO surveys (id, code, name, survey_date, methodology_version_id, "
                "is_demo, created_at) VALUES (1, 'S1', 'S1', '2026-01-01', 1, 0, "
                "'2026-01-01 00:00:00')",
                "INSERT INTO employees (id, pseudonymous_id, active, is_demo, created_at) VALUES "
                "(1, 'E-1', 1, 0, '2026-01-01 00:00:00')",
                "INSERT INTO teams (id, name, active, created_at) VALUES (1, 'A', 1, "
                "'2026-01-01 00:00:00')",
                "INSERT INTO submissions (employee_id, survey_id, team_id_snapshot, context, "
                "submitted_at, created_at) VALUES (1, 1, 1, '{}', '2026-01-01', "
                "'2026-01-01 00:00:00')"):
            conn.exec_driver_sql(statement)
    command.upgrade(config, "head")
    test_migration_matches_models(db)
    with db.session_factory() as s:
        submission = s.scalars(select(Submission)).one()  # not lost with a rebuilt parent table
        assert submission.survey.code == "S1"
        assert submission.survey.terminations_known_until is None


def test_migration_is_idempotent(db, settings):
    from people_analytics.db.session import init_database

    again = init_database(settings)  # second start must not fail or recreate tables
    again.dispose()


def test_foreign_keys_enforced(session):
    session.add(Submission(employee_id=999, survey_id=999, team_id_snapshot=999,
                           submitted_at=date(2026, 1, 1)))
    with pytest.raises(IntegrityError):
        session.flush()


# --------------------------------------------------------------------------- constraints


def test_unique_employee_survey(session, survey_setup):
    team, employee, survey = survey_setup
    session.add(_submission(team, employee, survey))
    session.flush()
    session.add(_submission(team, employee, survey))
    with pytest.raises(IntegrityError, match="UNIQUE"):
        session.flush()


def test_same_employee_can_answer_different_surveys(session, survey_setup, methodology_version):
    team, employee, survey = survey_setup
    survey2 = Survey(code="S2", name="Хвиля 2", survey_date=date(2026, 6, 15),
                     methodology_version=methodology_version)
    session.add_all([_submission(team, employee, survey), _submission(team, employee, survey2)])
    session.flush()
    assert len(employee.submissions) == 2


def test_team_snapshot_is_independent_of_current_team(session, survey_setup):
    team, employee, survey = survey_setup
    sub = _submission(team, employee, survey)
    session.add(sub)
    session.flush()
    employee.team = TeamRepository(session).get_or_create("Продажі")
    session.flush()
    assert sub.team_id_snapshot == team.id
    assert employee.team_id != team.id


def test_response_unique_and_score_range(session, survey_setup, methodology_version):
    team, employee, survey = survey_setup
    sub = _submission(team, employee, survey)
    session.add(sub)
    session.flush()
    question = methodology_version.questions[0]
    session.add(SurveyResponse(submission=sub, question=question, numeric_value=5, score=100))
    session.flush()
    session.add(SurveyResponse(submission=sub, question=question, numeric_value=4, score=75))
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_response_score_out_of_range_rejected(session, survey_setup, methodology_version):
    team, employee, survey = survey_setup
    sub = _submission(team, employee, survey)
    session.add(sub)
    session.flush()
    session.add(SurveyResponse(submission=sub, question=methodology_version.questions[0],
                               numeric_value=6, score=125))
    with pytest.raises(IntegrityError):
        session.flush()


@pytest.mark.parametrize(
    ("status", "value", "ok"),
    [
        (MetricStatus.OK, 70.0, True),
        (MetricStatus.UNRELIABLE, 55.0, True),
        (MetricStatus.INSUFFICIENT, None, True),
        (MetricStatus.INSUFFICIENT, 0.0, False),  # missing data is never coded as 0
        (MetricStatus.OK, None, False),
        (MetricStatus.OK, 120.0, False),
    ],
)
def test_metric_value_status_constraint(session, survey_setup, status, value, ok):
    team, employee, survey = survey_setup
    sub = _submission(team, employee, survey)
    session.add(sub)
    session.flush()
    session.add(EmployeeMetric(submission_id=sub.id, employee_id=employee.id,
                               survey_id=survey.id, metric_name="burnout_risk", value=value,
                               status=status, n_valid=4, n_total=5, calculation_version="v1"))
    if ok:
        session.flush()
    else:
        with pytest.raises(IntegrityError):
            session.flush()


def test_consistency_flag_needs_a_subject(session):
    session.add(ConsistencyFlag(rule_code="x", message="x"))
    with pytest.raises(IntegrityError, match="subject"):
        session.flush()


def test_enum_values_validated(session):
    session.add(User(username="x", password_hash="h", role="superuser"))
    with pytest.raises((StatementError, LookupError)):
        session.flush()


# --------------------------------------------------------------------------- methodology


def test_methodology_registered_with_hashes(methodology_version, settings):
    methodology = load_methodology(settings.methodology_path)
    assert methodology_version.version == "v2"
    assert methodology_version.item_set_hash == methodology.item_set_hash()
    assert set(methodology_version.index_hashes) == set(methodology.indices)
    assert "questions:" in methodology_version.yaml_snapshot
    codes = {q.code for q in methodology_version.questions}
    assert codes == set(methodology.questions)
    b2q1 = next(q for q in methodology_version.questions if q.code == "B2_Q1")
    assert "task" in b2q1.domains


def test_methodology_register_idempotent(session, settings, methodology_version):
    methodology = load_methodology(settings.methodology_path)
    again = MethodologyRepository(session).register(methodology, "ignored")
    assert again.id == methodology_version.id
    assert session.scalars(select(MethodologyVersion)).all() == [methodology_version]


def test_methodology_version_is_immutable(session, settings, methodology_version):
    methodology_version.item_set_hash = "0" * 64  # simulate different stored content
    methodology = load_methodology(settings.methodology_path)
    with pytest.raises(ValueError, match="новий номер версії"):
        MethodologyRepository(session).register(methodology, "x")


# --------------------------------------------------------------------------- seed


def test_seed_creates_demo_users_and_teams(session, settings):
    result = seed_demo(session, settings, hasher=fast_hash)
    assert set(result.created) == {u.username for u in DEMO_USERS}
    assert set(result.generated_passwords) == set(result.created)
    users = {u.username: u for u in session.scalars(select(User))}
    assert users["hr_demo"].role is Role.HR
    assert users["admin_demo"].extra_permissions == []
    assert [t.name for t in users["manager_demo"].teams] == sorted(MANAGER_DEMO_TEAMS)
    assert {t.name for t in session.scalars(select(Team))} == set(demo_team_names())
    for name, password in result.generated_passwords.items():
        assert verify_password(password, users[name].password_hash)
        assert users[name].password_hash != password


def test_seed_is_idempotent_and_keeps_passwords(session, settings):
    first = seed_demo(session, settings, hasher=fast_hash)
    hashes = {u.username: u.password_hash for u in session.scalars(select(User))}
    second = seed_demo(session, settings, hasher=fast_hash)
    assert second.created == ()
    assert set(second.skipped) == set(first.created)
    assert second.generated_passwords == {}
    assert {u.username: u.password_hash for u in session.scalars(select(User))} == hashes


def test_seed_uses_configured_password(tmp_path):
    from people_analytics.db.session import init_database
    from people_analytics.settings import Settings

    settings = Settings(_env_file=None, data_dir=tmp_path / "d",
                        demo_hr_password="hr-secret-pass", demo_manager_password="")
    database = init_database(settings)
    with session_scope(database.session_factory) as s:
        result = seed_demo(s, settings, hasher=fast_hash)
        hr = s.scalars(select(User).where(User.username == "hr_demo")).one()
        assert verify_password("hr-secret-pass", hr.password_hash)
        assert "hr_demo" not in result.generated_passwords
        assert "manager_demo" in result.generated_passwords  # empty value → generated
    database.dispose()


def test_seed_reset_passwords(session, settings):
    first = seed_demo(session, settings, hasher=fast_hash)
    second = seed_demo(session, settings, reset_passwords=True, hasher=fast_hash)
    assert set(second.reset) == set(first.created)
    hr = session.scalars(select(User).where(User.username == "hr_demo")).one()
    assert verify_password(second.generated_passwords["hr_demo"], hr.password_hash)
    assert not verify_password(first.generated_passwords["hr_demo"], hr.password_hash)


def test_seed_audit_has_no_passwords(session, settings):
    result = seed_demo(session, settings, hasher=fast_hash)
    dump = json.dumps([[e.action, e.username, e.details] for e in session.scalars(
        select(AuditLog))], ensure_ascii=False)
    for password in result.generated_passwords.values():
        assert password not in dump
    for user in session.scalars(select(User)):
        assert user.password_hash not in dump


def test_seed_cli(tmp_path, monkeypatch, capsys):
    from people_analytics import settings as settings_module
    from people_analytics.db import seed

    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path / "cli"))
    monkeypatch.setenv("PA_DEMO_ADMIN_PASSWORD", "admin-pass-123")
    monkeypatch.setattr(seed, "hash_password", fast_hash)
    settings_module.get_settings.cache_clear()
    try:
        seed.main([])
        out = capsys.readouterr().out
        assert "Створено користувача: hr_demo" in out
        assert "admin-pass-123" not in out  # configured passwords are never echoed
        assert "manager_demo: " in out  # generated ones are shown once
        seed.main([])
        assert "Уже існує" in capsys.readouterr().out
    finally:
        settings_module.get_settings.cache_clear()
