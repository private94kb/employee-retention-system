"""Stage 3: import pipeline — read → validate → preview → duplicates → commit (TZ §4.1, §20.1)."""

from __future__ import annotations

import csv
import io
import json
import os
import time
import zipfile
from datetime import date, datetime, timedelta

import openpyxl
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from people_analytics import data_schema as ds
from people_analytics.db.base import (
    DatasetType,
    DatePrecision,
    EventOutcome,
    EventSource,
    ImportStatus,
    Role,
    TerminationType,
)
from people_analytics.db.models import (
    AttritionEvent,
    AuditLog,
    ConsistencyFlag,
    Employee,
    EmployeeMetric,
    ImportLog,
    MethodologyVersion,
    ModelVersion,
    Prediction,
    Question,
    Submission,
    Survey,
    SurveyResponse,
    Team,
    TextAnalysis,
    User,
)
from people_analytics.db.repositories import TeamRepository
from people_analytics.db.session import session_scope
from people_analytics.demo.synthetic import (
    DemoDataset,
    DemoGenerator,
    build_workbook,
    write_template,
)
from people_analytics.methodology import load_methodology
from people_analytics.security.access_control import PermissionDenied, Principal
from people_analytics.security.pseudonymization import Pseudonymizer, get_pseudonymizer
from people_analytics.services import import_service as imp
from people_analytics.services.import_service import DuplicatePolicy, ImportBlockedError
from people_analytics.services.validation_service import Effect, Severity
from people_analytics.settings import get_settings

TODAY = date(2026, 12, 6)
DATA_TABLES = (Team, Employee, Survey, Submission, SurveyResponse, AttritionEvent,
               ConsistencyFlag, MethodologyVersion, ImportLog, AuditLog)

# --------------------------------------------------------------------------- helpers


@pytest.fixture(scope="module")
def methodology():
    return load_methodology()


@pytest.fixture(scope="module")
def demo_dataset(methodology):
    return DemoGenerator(methodology, seed=42).generate()


@pytest.fixture(scope="module")
def demo_bytes(methodology, demo_dataset):
    return _to_bytes(build_workbook(methodology, demo_dataset))


@pytest.fixture
def hr(db):
    with session_scope(db.session_factory) as s:
        user = User(username="hr", password_hash="x", role=Role.HR)
        s.add(user)
        s.flush()
        return Principal.build(user.id, "hr", Role.HR)


@pytest.fixture
def service(db, settings, methodology):
    return imp.ImportService(db.session_factory, settings, methodology, today=lambda: TODAY)


def _to_bytes(wb) -> bytes:
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def make_row(methodology, employee_id="DEMO-1", **overrides):
    row = {
        "employee_id": employee_id, "team": "Розробка", "position": "Розробник",
        "job_level": "Middle", "tenure_years": 2.5, "survey_date": date(2026, 3, 16),
        "survey_id": "S1", "role_changed_3m": "Ні", "comp_changed_6_12m": "Так",
    }
    for q in methodology.questions.values():
        if q.scale.type == "numeric":
            row[q.id] = 4
        elif q.scale.type in ("single_choice", "multi_choice"):
            row[q.id] = q.scale.options[0].label
        else:
            row[q.id] = "Текст відповіді"
    row.update(overrides)
    return row


def make_book(methodology, rows, retro=(), terminations=(), info=None):
    base = {
        ds.INFO_DATASET_TYPE: "DEMO", "warning": "DEMO",
        ds.INFO_METHODOLOGY_VERSION: methodology.version,
        ds.INFO_ITEM_SET_HASH: methodology.item_set_hash(),
    }
    base.update(info or {})
    return build_workbook(methodology,
                          DemoDataset(list(rows), list(retro), list(terminations), base))


@pytest.fixture
def upload(tmp_path):
    folder = tmp_path / "uploads"
    folder.mkdir()

    def write(content, name="survey.xlsx"):
        path = folder / name
        path.write_bytes(content if isinstance(content, bytes) else _to_bytes(content))
        return path

    return write


def codes(preview):
    return {i.code for i in preview.issues}


def find(preview, code):
    return [i for i in preview.issues if i.code == code]


def counts(db):
    with db.session_factory() as s:
        return {t.__tablename__: s.scalar(select(func.count()).select_from(t))
                for t in DATA_TABLES}


def run(service, hr, path, **kwargs):
    preview = service.preview(hr, path)
    assert preview.can_commit, [i for i in preview.issues if i.severity is Severity.CRITICAL]
    return service.commit(hr, preview, **kwargs)


# --------------------------------------------------------------------------- DEMO end to end


def test_demo_file_imports_completely(service, hr, db, upload, demo_bytes, demo_dataset):
    preview = service.preview(hr, upload(demo_bytes, "DEMO.xlsx"))
    assert preview.can_commit
    assert preview.dataset_type is DatasetType.DEMO
    # Only the planted in-file duplicate is left out, and that needs a confirmation.
    assert preview.needs_partial_confirmation
    assert len([i for i in find(preview, "duplicate_in_file")
                if i.sheet == ds.SHEET_RESPONSES]) == 1

    result = service.commit(hr, preview, confirm_partial=True)

    unique = {(r["employee_id"], r["survey_id"]) for r in demo_dataset.responses}
    everyone = ({r["employee_id"] for r in demo_dataset.responses}
                | {r["employee_id"] for r in demo_dataset.retro}
                | {r["employee_id"] for r in demo_dataset.terminations})
    retro_keys = {(r["employee_id"], r["response_date"], r["event_date"], r["primary_factor"])
                  for r in demo_dataset.retro}
    assert result.status is ImportStatus.PARTIAL
    with db.session_factory() as s:
        assert s.scalar(select(func.count(Submission.id))) == len(unique)
        assert s.scalar(select(func.count(Employee.id))) == len(everyone)
        assert s.scalar(select(func.count(Survey.id))) == 3
        assert all(e.is_demo for e in s.scalars(select(Employee)))
        assert all(v.is_demo for v in s.scalars(select(Survey)))
        by_source = dict(s.execute(select(AttritionEvent.source_type, func.count())
                                   .group_by(AttritionEvent.source_type)).all())
        assert by_source == {EventSource.RETROSPECTIVE: len(retro_keys),
                             EventSource.HRIS: len(demo_dataset.terminations)}
        log = s.scalars(select(ImportLog)).one()
        assert log.status is ImportStatus.PARTIAL
        assert log.total_rows == (len(demo_dataset.responses) + len(demo_dataset.retro)
                                  + len(demo_dataset.terminations))
        assert (log.successful_rows + log.failed_rows + log.details["skipped_rows"]
                == log.total_rows)
        assert log.imported_by == hr.user_id
        assert log.file_name == "DEMO.xlsx"


def test_demo_contradictions_become_flags(service, hr, db, upload, methodology, demo_bytes,
                                          demo_dataset):
    run(service, hr, upload(demo_bytes), confirm_partial=True)
    quit_no, decided = (methodology.scales["quit_thoughts"].option(c).label
                        for c in ("no", "decided"))
    searching = {methodology.scales["job_search"].option(c).label
                 for c in ("active", "interviewing", "has_offer")}
    rows = {(r["employee_id"], r["survey_id"]): r for r in reversed(demo_dataset.responses)}
    expected = {
        "quit_no_but_job_search": sum(
            r["B7_Q1"] == quit_no and r["B7_Q3"] in searching for r in rows.values()),
        "decided_but_likely_stay": sum(
            r["B7_Q1"] == decided and r["B7_Q2"] == 5 for r in rows.values()),
        "same_survey_different_team": 1,
        "termination_before_event": 1,
    }
    with db.session_factory() as s:
        stored = dict(s.execute(select(ConsistencyFlag.rule_code, func.count())
                                .group_by(ConsistencyFlag.rule_code)).all())
        event_flag = s.scalars(select(ConsistencyFlag).where(
            ConsistencyFlag.rule_code == "termination_before_event")).one()
        assert event_flag.event_id is not None
        event = s.get(AttritionEvent, event_flag.event_id)
        assert event.actual_termination_date < event.event_date  # data kept as reported
    assert stored == expected
    assert expected["quit_no_but_job_search"] >= 3 and expected["decided_but_likely_stay"] >= 2


# --------------------------------------------------------------------------- stored values


def test_answers_are_stored_coded_and_missing_has_no_row(service, hr, db, upload, methodology):
    row = make_row(methodology, B2_Q1=5, B2_Q2=None, B6_Q1="Часто",
                   B7_Q4="Перегляд компенсації; Інше", OPEN_1="  Забагато роботи ")
    run(service, hr, upload(make_book(methodology, [row])))
    with db.session_factory() as s:
        answers = dict(s.execute(select(Question.code, SurveyResponse).join(
            SurveyResponse, SurveyResponse.question_id == Question.id)).all())
        sub = s.scalars(select(Submission)).one()
        assert (answers["B2_Q1"].numeric_value, answers["B2_Q1"].score) == (5, 100)
        assert "B2_Q2" not in answers
        assert (answers["B6_Q1"].answer_category, answers["B6_Q1"].score) == ("often", 75)
        assert answers["B7_Q4"].choices == ["compensation", "other"]
        assert answers["OPEN_1"].text_value == "Забагато роботи"
        assert sub.job_level_snapshot == "middle"
        assert sub.tenure_years_snapshot == 2.5
        assert sub.context == {"role_changed_3m": "no", "comp_changed_6_12m": "yes"}
        assert sub.submitted_at == date(2026, 3, 16)


def test_retro_and_termination_fields_are_stored(service, hr, db, upload, methodology):
    retro = {
        "employee_id": "DEMO-1", "response_date": date(2026, 3, 16),
        "event_date": date(2025, 10, 1), "event_date_precision": "Квартал",
        "primary_factor": "Компенсація", "additional_factors": "Робоче навантаження; Інші причини",
        "intention_level": 4, "decided_to_leave": "Ні", "outcome": "Залишився(-лася)",
        "final_decision_factor": "Перегляд зарплати", "situation_changed": "Так, стало краще",
    }
    termination = {"employee_id": "DEMO-2", "termination_date": date(2026, 5, 1),
                   "termination_type": "За власним бажанням", "team": "Продажі"}
    run(service, hr, upload(make_book(methodology, [make_row(methodology)], [retro],
                                      [termination])))
    with db.session_factory() as s:
        event = s.scalars(select(AttritionEvent).where(
            AttritionEvent.source_type == EventSource.RETROSPECTIVE)).one()
        assert event.event_date_precision is DatePrecision.QUARTER
        assert event.primary_factor == "compensation"
        assert event.additional_factors == ["workload", "other"]
        assert (event.intention_level, event.decided_to_leave) == (4, "no")
        assert event.outcome is EventOutcome.STAYED
        assert event.final_decision_factor == "Перегляд зарплати"
        assert event.situation_changed == "Так, стало краще"
        left = s.scalars(select(AttritionEvent).where(
            AttritionEvent.source_type == EventSource.HRIS)).one()
        assert left.actual_termination_date == date(2026, 5, 1)
        assert left.termination_type is TerminationType.VOLUNTARY
        assert left.outcome is EventOutcome.LEFT
        leaver = s.get(Employee, left.employee_id)
        assert leaver.active is False and leaver.team.name == "Продажі"


def test_employee_ids_are_stored_only_as_hmac(service, hr, db, settings, upload, methodology):
    run(service, hr, upload(make_book(methodology, [make_row(methodology, 1042)])))
    expected = get_pseudonymizer(settings, demo=True).pseudonymize("1042")
    with db.session_factory() as s:
        assert s.scalars(select(Employee.pseudonymous_id)).all() == [expected]


def test_real_data_requires_strong_secret(service, hr, db, upload, methodology):
    path = upload(make_book(methodology, [make_row(methodology)],
                            info={ds.INFO_DATASET_TYPE: "REAL"}))
    preview = service.preview(hr, path)
    assert "insecure_secret" in codes(preview) and not preview.can_commit
    with pytest.raises(ImportBlockedError):
        service.commit(hr, preview)
    assert counts(db)["employees"] == 0


def test_real_data_with_strong_secret(db, hr, settings, upload, methodology):
    strong = settings.model_copy(update={"pseudonym_secret": SecretStr("s" * 40)})
    service = imp.ImportService(db.session_factory, strong, methodology, today=lambda: TODAY)
    run(service, hr, upload(make_book(methodology, [make_row(methodology, "77")],
                                      info={ds.INFO_DATASET_TYPE: "REAL"})))
    with db.session_factory() as s:
        employee = s.scalars(select(Employee)).one()
        assert employee.pseudonymous_id == Pseudonymizer("s" * 40).pseudonymize("77")
        assert employee.is_demo is False


def test_team_names_are_normalized_to_existing_team(service, hr, db, upload, methodology):
    with session_scope(db.session_factory) as s:
        TeamRepository(s).get_or_create("Розробка")
    rows = [make_row(methodology, "1", team="  розробка "),
            make_row(methodology, "2", team="Відділ  Якості"),
            make_row(methodology, "3", team="відділ якості")]
    preview = service.preview(hr, upload(make_book(methodology, rows)))
    assert preview.new_teams == ["Відділ Якості"]
    service.commit(hr, preview)
    with db.session_factory() as s:
        assert sorted(s.scalars(select(Team.name))) == ["Відділ Якості", "Розробка"]


def test_older_survey_does_not_overwrite_current_team(service, hr, db, upload, methodology):
    new = make_row(methodology, survey_id="S2", survey_date=date(2026, 6, 15), team="Продажі")
    old = make_row(methodology, survey_id="S1", survey_date=date(2026, 3, 16), team="Розробка")
    run(service, hr, upload(make_book(methodology, [new]), "new.xlsx"))
    run(service, hr, upload(make_book(methodology, [old]), "old.xlsx"))
    with db.session_factory() as s:
        assert s.scalars(select(Employee)).one().team.name == "Продажі"
        assert {x.survey.code: x.team.name for x in s.scalars(select(Submission))} \
            == {"S1": "Розробка", "S2": "Продажі"}


# --------------------------------------------------------------------------- file checks


def test_preview_writes_nothing(service, hr, db, settings, upload, demo_bytes):
    before = counts(db)
    preview = service.preview(hr, upload(demo_bytes))
    assert counts(db) == before
    assert not settings.imports_dir.exists()
    sample = preview.sample(5)
    assert len(sample) == 5 and sample[0]["employee"].startswith("E-")


@pytest.mark.parametrize(("content", "name", "code"), [
    (b"", "a.xlsx", "empty_file"),
    (b"MZ\x90\x00 not excel", "a.xlsx", "format_mismatch"),
    (b"PK\x03\x04 broken", "a.xlsx", "unreadable_file"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1broken", "a.xls", "unreadable_file"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "a.xlsx", "format_mismatch"),
    (b"PK\x03\x04", "a.csv", "format_mismatch"),
    (b"PK\x03\x04", "a.xlsm", "unsupported_extension"),
    (b"x", "a.exe", "unsupported_extension"),
])
def test_bad_files_are_blocked(service, hr, db, upload, content, name, code):
    preview = service.preview(hr, upload(content, name))
    assert code in codes(preview)
    assert not preview.can_commit
    with pytest.raises(ImportBlockedError):
        service.commit(hr, preview, confirm_partial=True, confirm_reimport=True)
    assert counts(db)["import_logs"] == 0


def test_missing_file_is_reported(service, hr, tmp_path):
    assert "unreadable_file" in codes(service.preview(hr, tmp_path / "none.xlsx"))


def test_size_limit(db, hr, settings, upload, methodology):
    small = settings.model_copy(update={"max_upload_mb": 1})
    service = imp.ImportService(db.session_factory, small, methodology)
    preview = service.preview(hr, upload(b"PK\x03\x04" + b"0" * (1024 * 1024)))
    assert codes(preview) == {"file_too_large"}


def _with_member(content: bytes, name: str, data: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as src, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            if item.filename != name:
                dst.writestr(item, src.read(item))
        dst.writestr(name, data)
    return out.getvalue()


@pytest.mark.parametrize(("member", "data"), [
    ("xl/vbaProject.bin", b"macro"),
    ("xl/sharedStrings.xml", b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aa">]><x>&a;</x>'),
    ("xl/big.xml", b"0" * (11 * 1024 * 1024)),
], ids=["macro", "doctype", "zip-bomb"])
def test_unsafe_workbooks_are_blocked(db, hr, settings, upload, methodology, member, data):
    service = imp.ImportService(
        db.session_factory, settings.model_copy(update={"max_upload_mb": 1}), methodology)
    content = _with_member(_to_bytes(make_book(methodology, [make_row(methodology)])),
                           member, data)
    assert codes(service.preview(hr, upload(content))) == {"unsafe_file"}


def test_template_is_not_importable(service, hr, tmp_path, methodology):
    preview = service.preview(hr, write_template(tmp_path / "t", methodology))
    assert {"no_data_rows", "dataset_type"} <= codes(preview)
    assert not preview.can_commit


@pytest.mark.parametrize("column", ["employee_id", "team", "survey_date", "survey_id", "B2_Q1"])
def test_missing_key_column_blocks_file(service, hr, upload, methodology, column):
    wb = make_book(methodology, [make_row(methodology)])
    ws = wb[ds.SHEET_RESPONSES]
    ws.delete_cols([c.value for c in ws[1]].index(column) + 1)
    preview = service.preview(hr, upload(wb))
    assert [i.column for i in find(preview, "missing_column")] == [column]
    assert not preview.can_commit


def test_structure_warnings_do_not_block(service, hr, upload, methodology):
    wb = make_book(methodology, [make_row(methodology, "1"), {}, make_row(methodology, "2")])
    ws = wb[ds.SHEET_RESPONSES]
    ws.delete_cols([c.value for c in ws[1]].index("OPEN_7") + 1)
    ws.cell(1, ws.max_column + 1, "ПІБ")
    preview = service.preview(hr, upload(wb))
    assert {"missing_column", "unknown_column", "blank_rows"} <= codes(preview)
    assert preview.can_commit
    assert preview.rows_total == 2


def test_missing_responses_sheet_blocks(service, hr, upload, methodology):
    wb = make_book(methodology, [make_row(methodology)])
    del wb[ds.SHEET_RESPONSES]
    preview = service.preview(hr, upload(wb))
    assert "missing_sheet" in codes(preview) and not preview.can_commit


def test_duplicate_column_blocks(service, hr, upload, methodology):
    wb = make_book(methodology, [make_row(methodology)])
    ws = wb[ds.SHEET_RESPONSES]
    ws.cell(1, ws.max_column + 1, "B2_Q1")
    preview = service.preview(hr, upload(wb))
    assert "duplicate_column" in codes(preview) and not preview.can_commit


@pytest.mark.parametrize("info", [
    {ds.INFO_METHODOLOGY_VERSION: "v99"}, {ds.INFO_ITEM_SET_HASH: "0" * 64}])
def test_methodology_mismatch_blocks(service, hr, upload, methodology, info):
    preview = service.preview(hr, upload(make_book(methodology, [make_row(methodology)],
                                                   info=info)))
    assert "methodology_mismatch" in codes(preview) and not preview.can_commit


def test_texts_are_analysed_in_the_transaction_of_the_import(
        service, hr, db, upload, methodology, monkeypatch):
    path = upload(make_book(methodology, [make_row(methodology, OPEN_8="Зарплата низька.")]))
    before = counts(db)
    monkeypatch.setattr(imp, "store_text_analyses", lambda *a: 1 / 0)
    with pytest.raises(imp.ImportFailedError):
        run(service, hr, path)
    after = counts(db)
    assert after["submissions"] == before["submissions"] == 0
    monkeypatch.undo()
    run(service, hr, path)
    with db.session_factory() as s:
        texts = sum(q.scale.type == "text" for q in methodology.questions.values())
        assert s.scalar(select(func.count(TextAnalysis.id))) == texts
        assert [f.factor for a in s.scalars(select(TextAnalysis)) for f in a.factors] == [
            "compensation"]
    # Replacing the questionnaire leaves no results of the old text.
    path = upload(make_book(methodology, [make_row(methodology, OPEN_8="Усе добре.")]), "b.xlsx")
    run(service, hr, path, policy="replace", confirm_replace=True)
    with db.session_factory() as s:
        assert s.scalar(select(func.count(TextAnalysis.id))) == texts
        assert not any(a.factors for a in s.scalars(select(TextAnalysis)))


@pytest.fixture(scope="module")
def v1():
    return load_methodology(get_settings().methodology_file("v1"))


def test_old_file_is_imported_by_its_own_methodology(service, hr, db, upload, methodology, v1):
    run(service, hr, upload(make_book(v1, [make_row(v1)]), "a.xlsx"))
    # More answers to the same old survey, after the active version has been registered too.
    run(service, hr, upload(make_book(methodology, [make_row(methodology, "DEMO-2",
                                                             survey_id="S2")]), "b.xlsx"))
    run(service, hr, upload(make_book(v1, [make_row(v1, "DEMO-3")]), "c.xlsx"))
    with db.session_factory() as s:
        versions = {x.code: x.methodology_version.version for x in s.scalars(select(Survey))}
        assert versions == {"S1": "v1", "S2": "v3"}
        assert s.scalar(select(func.count(Submission.id))) == 3
        snapshot = s.scalars(select(MethodologyVersion).where(
            MethodologyVersion.version == "v1")).one().yaml_snapshot
    assert "OPEN_8" not in snapshot


def test_survey_of_another_version_is_not_mixed(service, hr, upload, methodology, v1):
    run(service, hr, upload(make_book(v1, [make_row(v1)]), "a.xlsx"))
    preview = service.preview(hr, upload(make_book(
        methodology, [make_row(methodology, "DEMO-2")]), "b.xlsx"))
    assert "methodology_mismatch" in codes(preview) and not preview.can_commit


@pytest.mark.parametrize("version", ["../v1", "v1/../v1", "v1.yaml", "v"])
def test_version_in_a_file_is_not_a_path(service, hr, upload, methodology, v1, version):
    preview = service.preview(hr, upload(make_book(
        v1, [make_row(v1)], info={ds.INFO_METHODOLOGY_VERSION: version})))
    assert "methodology_mismatch" in codes(preview) and not preview.can_commit


def test_current_state_column_is_optional(service, hr, upload, methodology):
    book = make_book(methodology, [make_row(methodology)])
    sheet = book[ds.SHEET_RESPONSES]
    sheet.delete_cols([c.value for c in sheet[1]].index("OPEN_8") + 1)
    assert service.preview(hr, upload(book)).can_commit


# --------------------------------------------------------------------------- rows and values


@pytest.mark.parametrize(("column", "value", "code"), [
    ("employee_id", None, "missing_required"),
    ("employee_id", "12​34", "invalid_characters"),
    ("survey_id", "  ", "missing_required"),
    ("team", None, "missing_required"),
    ("team", "---", "invalid_value"),
    ("survey_date", None, "missing_required"),
    ("survey_date", "скоро", "invalid_date"),
    ("survey_date", "31.02.2026", "invalid_date"),
    ("survey_date", date(2027, 1, 1), "invalid_date"),
    ("survey_date", date(1905, 1, 1), "invalid_date"),
    ("survey_date", "12", "invalid_date"),
])
def test_critical_row_error_rejects_only_that_row(service, hr, db, upload, methodology, column,
                                                  value, code):
    rows = [make_row(methodology, "1"), {**make_row(methodology, "2"), column: value}]
    preview = service.preview(hr, upload(make_book(methodology, rows)))
    (issue,) = find(preview, code)
    assert (issue.sheet, issue.row, issue.column) == (ds.SHEET_RESPONSES, 3, column)
    assert issue.severity is Severity.CRITICAL and issue.effect is Effect.REJECTS_ROW
    assert issue.message and issue.hint
    assert preview.can_commit

    with pytest.raises(ImportBlockedError):
        service.commit(hr, preview)
    assert counts(db)["submissions"] == 0

    result = service.commit(hr, preview, confirm_partial=True)
    assert (result.status, result.successful_rows, result.failed_rows) \
        == (ImportStatus.PARTIAL, 1, 1)


@pytest.mark.parametrize(("column", "value"), [
    ("B2_Q1", 7), ("B2_Q1", 0), ("B2_Q1", 3.5), ("B2_Q1", "добре"),
    ("B2_Q1", datetime(2026, 1, 1)), ("B6_Q1", "Щодня"), ("B7_Q4", "Невідомий варіант"),
    ("tenure_years", "давно"), ("tenure_years", 99), ("job_level", "Гуру"),
])
def test_invalid_value_is_dropped_not_the_row(service, hr, db, upload, methodology, column, value):
    preview = service.preview(hr, upload(make_book(
        methodology, [make_row(methodology, **{column: value})])))
    (issue,) = find(preview, "invalid_value")
    assert (issue.row, issue.column, issue.effect) == (2, column, Effect.DROPS_VALUE)
    assert issue.severity is Severity.WARNING
    assert preview.needs_partial_confirmation
    with pytest.raises(ImportBlockedError):
        service.commit(hr, preview)
    service.commit(hr, preview, confirm_partial=True)
    with db.session_factory() as s:
        stored = set(s.scalars(select(Question.code).join(
            SurveyResponse, SurveyResponse.question_id == Question.id)))
        sub = s.scalars(select(Submission)).one()
    assert column not in stored
    if column == "tenure_years":
        assert sub.tenure_years_snapshot is None
    if column == "job_level":
        assert sub.job_level_snapshot is None


def test_missing_values_are_warnings_without_confirmation(service, hr, upload, methodology):
    row = make_row(methodology, B2_Q1=None, comp_changed_6_12m=None, position=None, OPEN_1=None)
    preview = service.preview(hr, upload(make_book(methodology, [row])))
    assert {i.column for i in find(preview, "missing_value")} \
        == {"B2_Q1", "comp_changed_6_12m", "position", "OPEN_1"}
    assert not preview.needs_partial_confirmation
    assert service.commit(hr, preview).status is ImportStatus.COMMITTED


@pytest.mark.parametrize("value", ["2026-03-16", "16.03.2026", datetime(2026, 3, 16, 10, 5)])
def test_supported_date_forms(service, hr, db, upload, methodology, value):
    run(service, hr, upload(make_book(methodology, [make_row(methodology, survey_date=value)])))
    with db.session_factory() as s:
        assert s.scalars(select(Submission.submitted_at)).one() == date(2026, 3, 16)


def test_all_rows_rejected_blocks_file(service, hr, upload, methodology):
    preview = service.preview(hr, upload(make_book(methodology, [make_row(methodology, None)])))
    assert "no_valid_rows" in codes(preview) and not preview.can_commit


def test_bad_retro_row_is_rejected(service, hr, db, upload, methodology):
    retro = {"employee_id": "1", "response_date": date(2026, 3, 1), "event_date": "колись",
             "event_date_precision": "Місяць"}
    preview = service.preview(hr, upload(make_book(methodology, [make_row(methodology)], [retro])))
    (issue,) = find(preview, "invalid_date")
    assert issue.sheet == ds.SHEET_RETRO
    service.commit(hr, preview, confirm_partial=True)
    assert counts(db)["attrition_events"] == 0


# --------------------------------------------------------------------------- duplicates


@pytest.fixture
def imported(service, hr, upload, methodology):
    run(service, hr, upload(make_book(methodology, [make_row(methodology, "1", B2_Q1=1)]),
                            "first.xlsx"))


@pytest.fixture
def second_file(upload, methodology):
    return upload(make_book(methodology, [
        make_row(methodology, "1", B2_Q1=5, team="Продажі", OPEN_1="Секретний новий текст"),
        make_row(methodology, "2"),
    ]), "second.xlsx")


def _score(db, settings, employee="1"):
    pseudonym = get_pseudonymizer(settings, demo=True).pseudonymize(employee)
    with db.session_factory() as s:
        return s.scalar(
            select(SurveyResponse.score).join(SurveyResponse.submission)
            .join(Submission.employee).join(SurveyResponse.question)
            .where(Question.code == "B2_Q1", Employee.pseudonymous_id == pseudonym))


def test_preview_shows_conflicts(service, hr, imported, second_file):
    preview = service.preview(hr, second_file)
    (conflict,) = preview.conflicts
    assert (conflict.row, conflict.survey, conflict.existing_team, conflict.new_team) \
        == (2, "S1", "Розробка", "Продажі")
    assert set(conflict.changed) == {"team", "B2_Q1", "OPEN_1"}
    assert find(preview, "duplicate_in_database")[0].row == 2


def test_policy_cancel_imports_nothing(service, hr, db, imported, second_file):
    before = counts(db)
    result = service.commit(hr, service.preview(hr, second_file))
    assert result.status is ImportStatus.CANCELLED
    after = counts(db)
    assert after.pop("import_logs") == before.pop("import_logs") + 1
    assert after.pop("audit_log") == before.pop("audit_log") + 1
    assert after == before


def test_policy_skip_keeps_existing(service, hr, db, settings, imported, second_file):
    result = service.commit(hr, service.preview(hr, second_file), policy=DuplicatePolicy.SKIP)
    assert (result.successful_rows, result.skipped_rows) == (1, 1)
    assert counts(db)["submissions"] == 2
    assert _score(db, settings) == 0


def test_policy_replace_needs_confirmation_and_is_journaled(service, hr, db, settings, imported,
                                                            second_file):
    preview = service.preview(hr, second_file)
    with pytest.raises(ImportBlockedError):
        service.commit(hr, preview, policy=DuplicatePolicy.REPLACE)
    assert _score(db, settings) == 0

    result = service.commit(hr, preview, policy=DuplicatePolicy.REPLACE, confirm_replace=True)
    assert result.replaced_rows == 1
    assert counts(db)["submissions"] == 2
    assert _score(db, settings) == 100
    with db.session_factory() as s:
        log = s.get(ImportLog, result.import_id)
        (entry,) = log.details["replaced"]
        assert entry["survey"] == "S1" and "B2_Q1" in entry["changed"]
        assert entry["previous_import_id"] not in (None, log.id)
        audit = s.scalars(select(AuditLog).where(AuditLog.action == "import")
                          .order_by(AuditLog.id.desc())).first()
        assert audit.details["replaced_rows"] == 1
        journal = json.dumps([log.details, audit.details], ensure_ascii=False)
        assert "Секретний" not in journal


def test_same_survey_with_other_date_is_a_duplicate(service, hr, imported, upload, methodology):
    preview = service.preview(hr, upload(make_book(
        methodology, [make_row(methodology, "1", survey_date=date(2026, 3, 20))]), "b.xlsx"))
    assert len(preview.conflicts) == 1


def test_in_file_duplicate_keeps_first_row(service, hr, db, upload, methodology):
    rows = [make_row(methodology, "1", B2_Q1=1), make_row(methodology, "1", B2_Q1=5)]
    preview = service.preview(hr, upload(make_book(methodology, rows)))
    assert find(preview, "duplicate_in_file")[0].row == 3
    assert "same_survey_different_team" not in codes(preview)
    service.commit(hr, preview, confirm_partial=True)
    with db.session_factory() as s:
        assert s.scalar(select(SurveyResponse.score).join(SurveyResponse.question)
                        .where(Question.code == "B2_Q1")) == 0


def test_reimport_of_same_file_requires_confirmation(service, hr, db, upload, demo_bytes):
    path = upload(demo_bytes)
    run(service, hr, path, confirm_partial=True)
    before = counts(db)

    preview = service.preview(hr, path)
    (issue,) = find(preview, "already_imported")
    assert issue.severity is Severity.CRITICAL
    assert not preview.can_commit and preview.can_commit_with_reimport
    with pytest.raises(ImportBlockedError):
        service.commit(hr, preview, policy=DuplicatePolicy.SKIP, confirm_partial=True)

    result = service.commit(hr, preview, policy=DuplicatePolicy.SKIP, confirm_partial=True,
                            confirm_reimport=True)
    assert result.successful_rows == 0
    after = counts(db)
    for table in ("submissions", "survey_responses", "attrition_events", "consistency_flags"):
        assert after[table] == before[table]


def test_stale_preview_cannot_be_committed_twice(service, hr, upload, methodology):
    preview = service.preview(hr, upload(make_book(methodology, [make_row(methodology)])))
    service.commit(hr, preview)
    with pytest.raises(ImportBlockedError):
        service.commit(hr, preview)


def test_conflicts_that_appeared_after_preview_are_not_replaced(service, hr, db, settings, upload,
                                                                methodology):
    """``replace`` covers only the conflicts the user has seen."""
    stale = service.preview(hr, upload(make_book(
        methodology, [make_row(methodology, "1", B2_Q1=5)]), "a.xlsx"))
    run(service, hr, upload(make_book(methodology, [make_row(methodology, "1", B2_Q1=1)]),
                            "b.xlsx"))
    with pytest.raises(ImportBlockedError):
        service.commit(hr, stale, policy=DuplicatePolicy.REPLACE, confirm_replace=True)
    assert _score(db, settings) == 0


def test_replacing_events_does_not_duplicate_them(service, hr, db, upload, methodology):
    retro = {"employee_id": "1", "response_date": date(2026, 3, 16),
             "event_date": date(2025, 10, 1), "event_date_precision": "Місяць",
             "primary_factor": "Компенсація", "outcome": "Невідомо"}
    rows = [make_row(methodology, "1")]
    run(service, hr, upload(make_book(methodology, rows, [retro]), "a.xlsx"))
    changed = {**retro, "outcome": "Звільнився(-лася)"}
    run(service, hr, upload(make_book(methodology, rows, [changed]), "b.xlsx"),
        policy=DuplicatePolicy.REPLACE, confirm_replace=True)
    with db.session_factory() as s:
        assert s.scalars(select(AttritionEvent)).one().outcome is EventOutcome.LEFT


def test_demo_and_real_data_are_not_mixed(db, hr, settings, imported, upload, methodology):
    strong = settings.model_copy(update={"pseudonym_secret": SecretStr("s" * 40)})
    real = imp.ImportService(db.session_factory, strong, methodology, today=lambda: TODAY)
    preview = real.preview(hr, upload(make_book(methodology, [make_row(methodology, "9")],
                                                info={ds.INFO_DATASET_TYPE: "REAL"}), "real.xlsx"))
    assert "dataset_mix" in codes(preview) and not preview.can_commit


def test_unknown_dataset_type_is_not_reported_as_a_mix(service, hr, imported, upload,
                                                       methodology):
    preview = service.preview(hr, upload(_csv_bytes(methodology, [make_row(methodology)]),
                                         "a.csv"))
    assert "dataset_type" in codes(preview) and "dataset_mix" not in codes(preview)


# --------------------------------------------------------------------------- transaction


def test_failure_in_the_middle_rolls_back(service, hr, db, imported, second_file, monkeypatch):
    before = counts(db)
    preview = service.preview(hr, second_file)

    def boom(*args, **kwargs):
        raise RuntimeError("Секретний текст")

    # The last step of the transaction: submissions and answers are already flushed.
    monkeypatch.setattr(service, "_refresh_employees", boom)
    with pytest.raises(imp.ImportFailedError):
        service.commit(hr, preview, policy=DuplicatePolicy.REPLACE, confirm_replace=True)
    after = counts(db)
    assert after.pop("import_logs") == before.pop("import_logs") + 1
    assert after.pop("audit_log") == before.pop("audit_log") + 1
    assert after == before
    with db.session_factory() as s:
        log = s.scalars(select(ImportLog).order_by(ImportLog.id.desc())).first()
        assert log.status is ImportStatus.FAILED and log.successful_rows == 0
        assert "Секретний" not in json.dumps(log.details, ensure_ascii=False)


# --------------------------------------------------------------------------- permissions


@pytest.mark.parametrize("role", [Role.MANAGER, Role.ADMIN])
def test_only_hr_may_import(service, hr, db, upload, methodology, role):
    other = Principal.build(hr.user_id, "other", role)
    path = upload(make_book(methodology, [make_row(methodology)]))
    preview = service.preview(hr, path)
    for call in (lambda: service.preview(other, path), lambda: service.commit(other, preview),
                 lambda: service.export_issues(other, preview)):
        with pytest.raises(PermissionDenied):
            call()
    assert counts(db)["submissions"] == 0
    with db.session_factory() as s:
        denied = s.scalars(select(AuditLog).where(AuditLog.action == "access_denied")).all()
        assert len(denied) == 3


def test_anonymous_is_denied(service, tmp_path):
    with pytest.raises(PermissionDenied):
        service.preview(None, tmp_path / "x.xlsx")


# --------------------------------------------------------------------------- error report


def test_issue_report_xlsx_and_csv(service, hr, db, settings, upload, methodology):
    preview = service.preview(hr, upload(make_book(
        methodology, [make_row(methodology, B2_Q1="+HYPERLINK(1)")])))
    xlsx = service.export_issues(hr, preview)
    assert xlsx.parent == settings.exports_dir
    rows = list(openpyxl.load_workbook(xlsx).active.iter_rows(values_only=True))
    assert rows[0] == ("Рівень", "Аркуш", "Рядок", "Колонка", "Значення", "Опис", "Як виправити")
    assert any(r[2] == 2 and r[3] == "B2_Q1" for r in rows[1:])

    report = service.export_issues(hr, preview, fmt="csv")
    with report.open(encoding="utf-8-sig", newline="") as fh:
        lines = list(csv.reader(fh, delimiter=";"))
    values = [line[4] for line in lines if line[3] == "B2_Q1"]
    assert values == ["'+HYPERLINK(1)"]  # not executable as a formula
    with db.session_factory() as s:
        assert s.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "export")) == 2


def test_report_never_contains_formula_cells(service, hr, upload, methodology):
    wb = make_book(methodology, [make_row(methodology)])
    ws = wb[ds.SHEET_RESPONSES]
    cell = ws.cell(2, [c.value for c in ws[1]].index("B2_Q1") + 1)
    cell.value = "=1+1"
    cell.data_type = "s"
    report = service.export_issues(hr, service.preview(hr, upload(wb)))
    cells = [c for row in openpyxl.load_workbook(report).active.iter_rows() for c in row]
    assert any(c.value and "=1+1" in str(c.value) for c in cells)
    assert all(c.data_type != "f" for c in cells)


# --------------------------------------------------------------------------- CSV and XLS


def _csv_bytes(methodology, rows, encoding="utf-8-sig"):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, ds.workbook_sheets(methodology)[0].codes, delimiter=";")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode(encoding)


@pytest.mark.parametrize("encoding", ["utf-8-sig", "cp1251"])
def test_csv_import(service, hr, db, upload, methodology, encoding):
    path = upload(_csv_bytes(methodology, [make_row(methodology, "007")], encoding), "a.csv")
    assert "dataset_type" in codes(service.preview(hr, path))  # nothing says DEMO or REAL
    preview = service.preview(hr, path, dataset_type=DatasetType.DEMO)
    service.commit(hr, preview)
    with db.session_factory() as s:
        assert s.scalars(select(Team.name)).one() == "Розробка"


def test_xls_cells_are_converted(service, hr, upload, methodology, monkeypatch):
    """xlrd is faked: no .xls writer is available. Checks dates, blanks and errors only."""
    import xlrd

    row = make_row(methodology, survey_date=46097.0, B2_Q1=4.0)  # 2026-03-16
    header = ds.workbook_sheets(methodology)[0].codes

    class Cell:
        def __init__(self, ctype, value):
            self.ctype, self.value = ctype, value

    def cell(code):
        if code == "survey_date":
            return Cell(xlrd.XL_CELL_DATE, row[code])
        if code == "B2_Q2":
            return Cell(xlrd.XL_CELL_ERROR, 42)  # #N/A
        if code == "B2_Q3":
            return Cell(xlrd.XL_CELL_EMPTY, "")
        kind = xlrd.XL_CELL_TEXT if isinstance(row[code], str) else xlrd.XL_CELL_NUMBER
        return Cell(kind, row[code])

    class Sheet:
        name = ds.SHEET_RESPONSES
        nrows = 2

        def row(self, i):
            return [Cell(xlrd.XL_CELL_TEXT, c) for c in header] if i == 0 else map(cell, header)

    class Book:
        datemode = 0

        def sheets(self):
            return [Sheet()]

        def release_resources(self):
            pass

    monkeypatch.setattr(xlrd, "open_workbook", lambda **kw: Book())
    preview = service.preview(hr, upload(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "a.xls"),
                              dataset_type=DatasetType.DEMO)
    assert preview.can_commit
    assert preview.sample()[0]["date"] == date(2026, 3, 16)
    assert [(i.column, i.value) for i in find(preview, "invalid_value")] == [("B2_Q2", "#N/A")]
    assert "B2_Q3" in {i.column for i in find(preview, "missing_value")}


def test_file_dataset_type_wins_over_argument(service, hr, upload, methodology):
    preview = service.preview(hr, upload(make_book(methodology, [make_row(methodology)])),
                              dataset_type=DatasetType.REAL)
    assert preview.dataset_type is DatasetType.DEMO


# --------------------------------------------------------------------------- retention


def test_no_copy_is_kept_by_default(service, hr, db, settings, upload, methodology):
    result = run(service, hr, upload(make_book(methodology, [make_row(methodology)])))
    assert not settings.imports_dir.exists()
    with db.session_factory() as s:
        assert s.get(ImportLog, result.import_id).stored_path is None


def test_copy_is_kept_for_configured_days_then_purged(db, hr, settings, upload, methodology):
    keep = settings.model_copy(update={"import_retention_days": 7})
    service = imp.ImportService(db.session_factory, keep, methodology, today=lambda: TODAY)
    path = upload(make_book(methodology, [make_row(methodology)]), "оригінал.xlsx")
    result = run(service, hr, path)
    (copy,) = keep.imports_dir.iterdir()
    assert copy.name.startswith("import_") and "оригінал" not in copy.name
    assert copy.read_bytes() == path.read_bytes()
    own_file = keep.imports_dir / "template_survey_v1.xlsx"
    own_file.write_bytes(b"x")
    old = time.time() - timedelta(days=8).total_seconds()
    os.utime(copy, (old, old))
    os.utime(own_file, (old, old))

    assert service.purge_expired_files() == 1
    assert list(keep.imports_dir.iterdir()) == [own_file]
    with db.session_factory() as s:
        assert s.get(ImportLog, result.import_id).stored_path is None


# --------------------------------------------------------------------------- metrics (stage 4)


def test_replaced_answers_are_recalculated(service, hr, db, upload, methodology):
    def task_values():
        with db.session_factory() as s:
            return s.scalars(select(EmployeeMetric.value).where(
                EmployeeMetric.metric_name == "task")).all()

    run(service, hr, upload(make_book(methodology, [make_row(methodology)]), "one.xlsx"))
    assert task_values() == [75]
    changed = make_row(methodology, **dict.fromkeys(["B2_Q1", "B2_Q2", "B2_Q3", "B2_Q4", "B2_Q5"],
                                                    1))
    run(service, hr, upload(make_book(methodology, [changed]), "two.xlsx"),
        policy=DuplicatePolicy.REPLACE, confirm_replace=True)
    assert task_values() == [0]


def test_failed_calculation_rolls_the_import_back(service, hr, db, upload, methodology,
                                                  monkeypatch):
    def fail(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(imp, "store_metrics", fail)
    preview = service.preview(hr, upload(make_book(methodology, [make_row(methodology)])))
    with pytest.raises(imp.ImportFailedError):
        service.commit(hr, preview)
    after = counts(db)
    assert after["submissions"] == after["employees"] == after["survey_responses"] == 0


# --------------------------------------------------------------------------- stage 8: terminations


def known_until(db):
    with db.session_factory() as s:
        return s.scalars(select(Survey.terminations_known_until)).one()


def dated_book(methodology, value, terminations=(), employee="DEMO-1"):
    return make_book(methodology, [make_row(methodology, employee)], terminations=terminations,
                     info={ds.INFO_KNOWN_UNTIL: value})


@pytest.mark.parametrize("value", ["2026-11-30", "30.11.2026", datetime(2026, 11, 30)])
def test_known_until_is_stored_with_the_survey(service, hr, db, upload, methodology, value):
    run(service, hr, upload(dated_book(methodology, value)))
    assert known_until(db) == date(2026, 11, 30)


def test_no_known_until_by_default(service, hr, db, upload, methodology):
    left = {"employee_id": "DEMO-1", "termination_date": date(2026, 5, 1)}
    run(service, hr, upload(make_book(methodology, [make_row(methodology)],
                                      terminations=[left])))
    assert known_until(db) is None  # the last termination does not replace the date


@pytest.mark.parametrize("value", ["2026-12-07", "колись"])
def test_wrong_known_until_is_dropped(service, hr, db, upload, methodology, value):
    preview = service.preview(hr, upload(dated_book(methodology, value)))
    issue, = find(preview, "known_until")
    assert issue.effect is Effect.DROPS_VALUE and issue.sheet == ds.SHEET_INFO
    service.commit(hr, preview, confirm_partial=True)
    assert known_until(db) is None


def test_rejected_termination_makes_the_date_untrue(service, hr, db, upload, methodology):
    broken = {"employee_id": "DEMO-2", "termination_date": "не дата"}
    preview = service.preview(hr, upload(dated_book(methodology, "2026-11-30", [broken])))
    assert find(preview, "known_until")
    service.commit(hr, preview, confirm_partial=True)
    assert known_until(db) is None


def test_newer_file_moves_the_date_forward_only(service, hr, db, upload, methodology):
    for n, (value, expected) in enumerate((("2026-09-30", date(2026, 9, 30)),
                                           ("2026-11-30", date(2026, 11, 30)),
                                           ("2026-10-31", date(2026, 11, 30)))):
        run(service, hr, upload(dated_book(methodology, value), f"{n}.xlsx"),
            policy=DuplicatePolicy.SKIP)
        assert known_until(db) == expected


def test_replaced_answers_delete_predictions(service, hr, db, upload, methodology):
    run(service, hr, upload(make_book(methodology, [
        make_row(methodology, "DEMO-1"), make_row(methodology, "DEMO-2")]), "one.xlsx"))
    with session_scope(db.session_factory) as s:
        model = ModelVersion(name="m", model_type="attrition", algorithm="logistic")
        s.add(model)
        s.flush()
        s.add_all(Prediction(employee_id=i, prediction_type="attrition", probability=0.5,
                             model_version_id=model.id) for i in s.scalars(select(Employee.id)))
    run(service, hr, upload(make_book(methodology, [make_row(methodology, "DEMO-1", B2_Q1=1)]),
                            "two.xlsx"), policy=DuplicatePolicy.REPLACE, confirm_replace=True)
    with db.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Prediction)) == 1
