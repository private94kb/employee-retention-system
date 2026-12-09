"""Stage 5: handlers of the web interface, access rights, import in the UI (TZ §13, §19, §20.4)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import gradio as gr
import plotly.graph_objects as go
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from pypdf import PdfReader
from sqlalchemy import func, select
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from people_analytics.app_lock import data_lock
from people_analytics.db.base import Role
from people_analytics.db.models import (
    AuditLog,
    Employee,
    HRInitiative,
    Recommendation,
    Submission,
    SurveyResponse,
    Team,
    TextAnalysis,
    User,
)
from people_analytics.db.seed import seed_demo
from people_analytics.db.session import session_scope
from people_analytics.demo.synthetic import DemoGenerator, build_workbook
from people_analytics.presentation import AUDIT_ACTION_LABELS, CONCLUSION_NOTE, INITIATIVE_NOTE
from people_analytics.security.access_control import PermissionDenied, Principal, SuppressedResult
from people_analytics.security.audit import AuditAction
from people_analytics.security.auth import make_gradio_auth
from people_analytics.services.aggregation import LevelShare, SurveyInfo
from people_analytics.services.analytics_service import InvalidRequestError, PeriodResult
from people_analytics.services.dynamics_service import Change, Reason, Trend
from people_analytics.services.reporting_service import ReportUnavailableError
from people_analytics.settings import Settings
from people_analytics.ui import charts, context, import_tab, server
from people_analytics.ui import components as c
from people_analytics.ui.context import ANY, ORGANIZATION
from people_analytics.ui.initiatives_tab import NO_INITIATIVES
from people_analytics.ui.layout import AppLayout
from tests.conftest import fast_hash

PSEUDONYM = re.compile(r"E-[0-9a-f]{20}")
PASSWORD = "test-password-1"


def request(username):
    return SimpleNamespace(username=username)


def dump(result) -> str:
    """Everything a handler sends to the browser, as text."""

    def plain(value):
        if isinstance(value, go.Figure):
            return value.to_json()
        if hasattr(value, "to_csv"):
            return value.to_csv()
        return str(value)

    return json.dumps(result, default=plain, ensure_ascii=False)


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    """The app with the DEMO file imported through the import page."""
    root = tmp_path_factory.mktemp("ui")
    patch = pytest.MonkeyPatch()
    patch.setenv("GRADIO_TEMP_DIR", "")
    patch.setenv("GRADIO_ANALYTICS_ENABLED", "False")
    settings = Settings(_env_file=None, data_dir=root / "data", demo_hr_password=PASSWORD,
                        demo_manager_password=PASSWORD, demo_admin_password=PASSWORD)
    server.prepare_cache(settings)
    db = server.init_database(settings)
    with session_scope(db.session_factory) as session:
        seed_demo(session, settings, hasher=fast_hash)
    layout = AppLayout(context.AppContext(db, settings))
    demo = layout.build()
    source = root / "demo.xlsx"
    methodology = layout.ctx.imports.methodology
    build_workbook(methodology, DemoGenerator(methodology, seed=42).generate()).save(source)
    hr = layout.ctx.principal(request("hr_demo"))
    empty = layout.refresh(hr), layout.render(
        layout.dashboard, hr, "dashboard", None, 0, ANY, ANY, ANY)
    preview = layout.imports.preview(hr, upload(settings, source), "")
    result = layout.imports.commit(hr, preview[1], "cancel", False, True, False)
    yield SimpleNamespace(layout=layout, ctx=layout.ctx, db=db, settings=settings, demo=demo,
                          source=source, hr=hr, empty=empty, preview=preview, result=result,
                          manager=layout.ctx.principal(request("manager_demo")),
                          admin=layout.ctx.principal(request("admin_demo")))
    db.dispose()
    patch.undo()


def upload(settings, source) -> str:
    folder = settings.upload_cache_dir / "upload"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / source.name
    target.write_bytes(source.read_bytes())
    return str(target)


def page(app, key):
    return next(p for p in app.layout.pages if p.key == key)


def surveys(app):
    return app.ctx.analytics.list_surveys(app.hr)


def team_id(app, name):
    with app.db.session_factory() as session:
        return session.scalar(select(Team.id).where(Team.name == name))


def render(app, principal, key, *inputs, survey=None, compare=0, position=ANY, level=ANY,
           tenure=ANY):
    survey = survey or surveys(app)[-1].id
    return app.layout.render(page(app, key), principal, key, survey, compare, position, level,
                             tenure, *inputs)


# --------------------------------------------------------------------------- roles


def visible_tabs(app, principal):
    updates = app.layout.refresh(principal)
    tabs = updates[8:8 + len(app.layout.pages)]
    return [p.key for p, u in zip(app.layout.pages, tabs, strict=True) if u["visible"]]


def test_tabs_by_role(app):
    assert visible_tabs(app, app.hr) == [
        "dashboard", "import", "company", "team", "employee", "attrition", "burnout", "factors",
        "dynamics", "recommendations", "initiatives", "models", "reports"]
    assert visible_tabs(app, app.manager) == [
        "dashboard", "team", "attrition", "burnout", "factors", "dynamics", "recommendations",
        "initiatives", "reports"]
    assert visible_tabs(app, app.admin) == ["dashboard", "models", "settings"]


def test_every_page_fills_all_outputs_for_hr(app):
    marketing = team_id(app, "Маркетинг")
    inputs = {"team": [marketing], "employee": [0, ANY, ANY, ""], "attrition": [ORGANIZATION],
              "burnout": [marketing], "factors": [ORGANIZATION],
              "dynamics": [ORGANIZATION, ["engagement", "burnout"]],
              "recommendations": [ORGANIZATION], "initiatives": [0, 0],
              "models": ["attrition", "demo", [], None],
              "reports": ["team", marketing, "manager", None]}
    for p in app.layout.pages:
        if p.key == "settings":  # not for HR
            continue
        result = render(app, app.hr, p.key, *inputs.get(p.key, []))
        assert len(result) == len(p.outputs), p.key
        if p.key != "import":
            assert "DEMO" in dump(result[0]), p.key


def test_refresh_matches_the_number_of_outputs(app):
    load = next(f for f in app.demo.fns.values() if ("load" in [t[1] for t in f.targets]))
    for principal in (app.hr, app.manager, app.admin):
        assert len(app.layout.refresh(principal)) == len(load.outputs)


def test_handlers_are_not_published_as_api(app):
    assert all(f.api_name is False for f in app.demo.fns.values())


def test_manager_never_receives_pseudonyms_or_distributions_of_small_levels(app):
    own = team_id(app, "Маркетинг")
    for key, inputs in (("dashboard", []), ("team", [own]), ("attrition", [own]),
                        ("burnout", [own]), ("factors", [own]),
                        ("dynamics", [own, ["burnout"]]), ("recommendations", [own])):
        text = dump(render(app, app.manager, key, *inputs))
        assert "Маркетинг" in text
        assert not PSEUDONYM.search(text), key
        assert "Продажі" not in text, key
    assert c.DISTRIBUTION_HIDDEN in dump(render(app, app.manager, "burnout", own))


@pytest.mark.parametrize(("key", "inputs"), [
    ("company", []), ("employee", [0, ANY, ANY, ""]), ("attrition", [ORGANIZATION]),
    ("burnout", [ORGANIZATION]), ("factors", [ORGANIZATION]), ("dynamics", [ORGANIZATION, []]),
    ("recommendations", [ORGANIZATION])])
def test_manager_cannot_bypass_hidden_tabs(app, key, inputs):
    with pytest.raises(PermissionDenied):
        render(app, app.manager, key, *inputs)


@pytest.mark.parametrize("key", ["team", "attrition", "burnout", "factors", "recommendations"])
def test_manager_cannot_open_another_team(app, key):
    with pytest.raises(PermissionDenied):
        render(app, app.manager, key, team_id(app, "Продажі"))


@pytest.mark.parametrize("extra", [{"position": "Дизайнер"}, {"level": "middle"},
                                   {"tenure": "lt1"}])
def test_manager_cannot_slice_the_team(app, extra):
    with pytest.raises(PermissionDenied):
        render(app, app.manager, "team", team_id(app, "Маркетинг"), **extra)


def test_manager_gets_no_slices_to_choose_from(app):
    options = app.ctx.analytics.survey_options(app.manager, surveys(app)[-1].id)
    assert [t.name for t in options.teams] == ["Маркетинг", "Юридичний відділ"]
    assert options.positions == () and options.job_levels == ()


def test_manager_cannot_open_profile_by_a_forged_click(app):
    employee = app.ctx.analytics.list_employees(app.hr, surveys(app)[-1].id)[0].pseudonymous_id
    event = SimpleNamespace(row_value=[employee])
    selection = [surveys(app)[-1].id, 0, ANY, ANY, ANY]
    for handler in (app.layout.open_profile, app.layout.show_profile):
        with pytest.raises(PermissionDenied):
            handler(app.manager, event, *selection)


def test_manager_cannot_import(app):
    path = upload(app.settings, app.source)
    with pytest.raises(PermissionDenied):
        app.layout.imports.preview(app.manager, path, "")
    assert not Path(path).exists()  # a refused file is deleted, too
    with pytest.raises(PermissionDenied):
        app.layout.imports.commit(app.manager, app.preview[1], "skip", False, True, True)
    with pytest.raises(PermissionDenied):
        app.layout.imports.export(app.manager, app.preview[1], "xlsx")


def test_small_team_is_suppressed_for_both_roles(app):
    legal = team_id(app, "Юридичний відділ")
    for principal in (app.manager, app.hr):
        for key in ("team", "burnout", "attrition"):
            result = render(app, principal, key, legal)
            assert "Недостатньо відповідей" in result[0]
            assert all(not u["visible"] and u["value"] is None for u in result[1:])


def test_admin_sees_no_analytics(app):
    result = render(app, app.admin, "dashboard")
    assert "не дає доступу" in result[0]
    with pytest.raises(PermissionDenied):
        app.ctx.query(app.admin, 1)


def test_manager_without_teams(app):
    nobody = Principal.build(app.manager.user_id, "manager_demo", Role.MANAGER)
    assert "не призначено" in render(app, nobody, "dashboard")[0]
    assert "не призначено" in render(app, nobody, "team", None)[0]
    assert "не призначено" in render(app, nobody, "recommendations", None)[0]
    assert NO_INITIATIVES in render(app, nobody, "initiatives", 0, None)[0]
    assert "не призначено" in render(app, nobody, "reports", "team", None, "manager", None)[0]


# --------------------------------------------------------------------------- handler wrapper


def test_handler_reloads_the_user_on_each_call(app):
    handler = app.ctx.handler(lambda principal: principal.username)
    with session_scope(app.db.session_factory) as session:
        session.add(User(username="temp", password_hash="x", role=Role.HR))
    assert handler(request("temp")) == "temp"
    with session_scope(app.db.session_factory) as session:
        session.scalars(select(User).where(User.username == "temp")).one().active = False
    for username in ("temp", "unknown", None):
        with pytest.raises(gr.Error, match="Увійдіть знову"):
            handler(request(username))


def test_denied_request_is_shown_and_audited(app):
    def count():
        with app.db.session_factory() as session:
            return session.scalar(select(func.count()).select_from(AuditLog).where(
                AuditLog.action == "access_denied", AuditLog.username == "manager_demo"))

    before = count()
    handler = app.ctx.handler(lambda p: render(app, p, "team", team_id(app, "Продажі")))
    with pytest.raises(gr.Error, match="Немає доступу до цієї команди"):
        handler(request("manager_demo"))
    assert count() == before + 1


def test_unexpected_error_does_not_leak_data(app, caplog):
    def fail(principal):
        raise ValueError("secret answer")

    with pytest.raises(gr.Error) as error:
        app.ctx.handler(fail)(request("hr_demo"))
    assert str(error.value.message) == context.UNEXPECTED_ERROR
    assert "ValueError" in caplog.text and "secret answer" not in caplog.text


def test_closed_page_is_not_calculated(app):
    result = app.layout.render(page(app, "company"), app.manager, "dashboard", 1, 0, "", "", "")
    assert len(result) == 3 and all(u == gr.skip() for u in result)


# --------------------------------------------------------------------------- selection


def test_compare_offers_only_earlier_surveys(app):
    first, second, third = surveys(app)
    compare = app.layout.survey_changed(app.hr, third.id, ANY, ANY)[0]
    assert [v for _, v in compare["choices"]] == [0, second.id, first.id]
    assert [v for _, v in app.layout.survey_changed(app.hr, first.id, ANY, ANY)[0]["choices"]
            ] == [0]


def test_survey_change_keeps_a_filter_that_still_exists(app):
    survey = surveys(app)[0].id
    _, position, level = app.layout.survey_changed(app.hr, survey, "Дизайнер", "unknown")
    assert position["value"] == "Дизайнер"
    assert level["value"] == ANY


def test_chosen_comparison_period_and_filters_are_shown(app):
    first, _, third = surveys(app)
    html = render(app, app.hr, "company", survey=third.id, compare=first.id, tenure="1to3")[0]
    assert f"Порівняння: {c.survey_label(first)}" in html
    assert "стаж — від 1 до 3 років" in html


def test_wrong_selection_is_refused(app):
    with pytest.raises(LookupError):
        app.ctx.query(app.hr, 999)
    with pytest.raises(context.InvalidRequestError):
        app.ctx.query(app.hr, surveys(app)[0].id, 0, ANY, ANY, "forever")


def test_empty_database(app):
    refresh, dashboard = app.empty
    assert refresh[1]["visible"] is False
    assert c.NO_DATA.split(".")[0] in dashboard[0]


# --------------------------------------------------------------------------- profile


def test_profile_from_a_risk_page(app):
    survey = surveys(app)[-1].id
    row = render(app, app.hr, "burnout", ORGANIZATION)[4]["value"].iloc[0]
    event = SimpleNamespace(row_value=list(row))
    result = app.layout.open_profile(app.hr, event, survey, 0, ANY, ANY, ANY)
    assert result[0]["selected"] == result[1] == "employee"
    text = dump(result)
    assert row["Працівник"] in text and row["Рівень вигорання"] == "високий"
    assert "Автоматичні оцінки системи" in text and "Відповіді показано так" in text


def test_profile_of_someone_absent_from_the_selected_survey(app):
    first, _, third = surveys(app)
    ids = [{r.pseudonymous_id for r in app.ctx.analytics.list_employees(app.hr, s.id)}
           for s in (first, third)]
    gone = min(ids[0] - ids[1])
    result = render(app, app.hr, "employee", 0, ANY, ANY, gone, compare=first.id)
    assert "У вибраному опитуванні анкети немає" in result[2]["value"]


def test_profile_list_filters(app):
    result = render(app, app.hr, "employee", team_id(app, "Маркетинг"), "burnout:high", "yes", "")
    frame = result[1]["value"]
    assert len(frame) > 0
    assert set(frame["Команда"]) == {"Маркетинг"}
    assert set(frame["Рівень вигорання"]) == {"високий"}
    assert set(frame["Були раніше"]) == {"так"}


def test_answers_are_original_and_open_texts_need_a_right(app):
    service = app.ctx.analytics
    with app.db.session_factory() as session:
        submission, text = session.execute(
            select(Submission, SurveyResponse.text_value).join(SurveyResponse).where(
                SurveyResponse.text_value.is_not(None)).limit(1)).one()
        employee = submission.employee.pseudonymous_id
    full = service.employee_answers(app.hr, employee, include_text=True)
    answers = [a for p in full.periods for a in p.answers]
    assert text in [a.answer for a in answers if a.is_text]
    assert re.match(r"[1-5] — ", next(a for a in answers if a.question_code == "B2_Q1").answer)
    assert not [a for p in service.employee_answers(app.hr, employee).periods
                for a in p.answers if a.is_text]
    limited = Principal(app.hr.user_id, "hr_demo", Role.HR, frozenset(),
                        app.hr.permissions - {"view_text_responses"})
    with pytest.raises(PermissionDenied):
        service.employee_answers(limited, employee, include_text=True)
    with pytest.raises(PermissionDenied):
        service.employee_answers(app.manager, employee)
    survey = full.periods[-1].survey.id
    assert text not in dump(render(app, limited, "employee", 0, ANY, ANY, employee,
                                   survey=survey))


# --------------------------------------------------------------------------- import


def test_preview_deletes_the_upload_and_commit_stores_the_data(app):
    assert not list(app.settings.upload_cache_dir.rglob("*.xlsx"))
    assert len(app.preview) == len(app.layout.imports.preview_outputs)
    assert "Імпорт завершено" in app.result[0] and app.result[1] is None
    assert len(surveys(app)) == 3


def test_import_needs_confirmations(app):
    tab = app.layout.imports
    result = tab.preview(app.hr, upload(app.settings, app.source), "")
    preview = result[1]
    policy, _, partial, reimport = result[9:]
    assert policy["visible"] and partial["visible"] and reimport["visible"]
    html, state, _ = tab.commit(app.hr, preview, "skip", False, True, False)
    assert "уже імпортовано" in html and state is preview
    html, state, review = tab.commit(app.hr, preview, "cancel", False, True, True)
    assert "Імпорт скасовано" in html and state is preview and review["visible"]
    html, *_ = tab.commit(app.hr, preview, "replace", False, True, True)
    assert "підтвердити окремо" in html


def test_expired_preview(app):
    assert import_tab.PREVIEW_EXPIRED in app.layout.imports.commit(
        app.hr, None, "cancel", False, False, False)[0]


def test_broken_file_is_reported_not_raised(app, tmp_path):
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"not a workbook")
    result = app.layout.imports.preview(app.hr, upload(app.settings, bad), "")
    assert "Імпорт неможливий" in result[4] and not result[8]["visible"]


def test_issue_report_is_served_from_the_cache(app):
    update = app.layout.imports.export(app.hr, app.preview[1], "csv")
    path = Path(update["value"])
    assert path.is_file() and path.is_relative_to(app.settings.upload_cache_dir)


def test_discard_upload_touches_only_the_cache(app, tmp_path):
    other = tmp_path / "other.xlsx"
    other.write_bytes(b"x")
    import_tab.discard_upload(str(other))
    assert other.exists()


# --------------------------------------------------------------------------- stage 7


def selection(app):
    return surveys(app)[-1].id, 0, ANY, ANY, ANY


def values(app, result):
    """Form fields by the order of ``InitiativesPage.fields``."""
    return [u["value"] for u in result[-len(app.layout.initiatives.fields):]]


def test_initiative_from_advice_and_its_form(app):
    marketing, tab = team_id(app, "Маркетинг"), app.layout.initiatives
    cards, form, themes = render(app, app.hr, "recommendations", marketing)
    assert "пріоритет:" in cards and form["visible"]
    theme = themes["value"]
    for forged in ((app.manager, marketing, theme), (app.manager, ORGANIZATION, theme)):
        with pytest.raises(PermissionDenied):
            app.layout.create_initiative(*forged, *selection(app))
    with pytest.raises(context.InvalidRequestError):
        app.layout.create_initiative(app.hr, marketing, "unknown", *selection(app))

    result = app.layout.create_initiative(app.hr, marketing, theme, *selection(app))
    assert result[0]["selected"] == result[1] == "initiatives"
    assert len(result) == 3 + len(tab.outputs)
    created, fields = result[4]["value"], values(app, result)
    assert fields[2] == marketing and fields[4] == "planned" and fields[8]
    assert not re.search(r"\d", fields[1])  # no numbers of the survey in the description
    with app.db.session_factory() as session:
        row = session.get(HRInitiative, created)
        assert row.is_demo and session.get(Recommendation, row.recommendation_id).data_basis

    fields[0] = "<b>Назва</b><img src=x>"
    fields[4], fields[7] = "completed", fields[5]
    other = team_id(app, "Продажі")
    team, choice = app.layout.save_initiative(app.hr, *selection(app), other, created, *fields)
    assert (team, choice["value"]) == (0, created)  # the list of another team is left
    saved = render(app, app.hr, "initiatives", team, created)
    assert len(saved) == len(tab.outputs) and values(app, saved)[0] == fields[0]
    html = saved[0] + saved[2]
    assert "&lt;b&gt;Назва" in html and "<img" not in html

    seen = render(app, app.manager, "initiatives", 0, created)
    assert "&lt;b&gt;Назва" in seen[2] and INITIATIVE_NOTE in seen[2]
    assert seen[3]["visible"] is False and all(u == gr.skip() for u in seen[4:])
    assert "hr_demo" not in dump(seen[3:]) and not PSEUDONYM.search(dump(seen))
    for target in (0, created):
        with pytest.raises(PermissionDenied):
            app.layout.save_initiative(app.manager, *selection(app), 0, target, *fields)
    with pytest.raises(PermissionDenied):
        render(app, app.manager, "initiatives", team_id(app, "Продажі"), None)


def test_wrong_form_values(app):
    fields = values(app, render(app, app.hr, "initiatives", 0, 0))
    fields[0], fields[8] = "Назва", ["workload"]
    for position, wrong, message in ((5, "2026-12-07", "ДД.ММ.РРРР"), (5, "31.02.2026", "Початок"),
                                     (2, None, "команду"), (4, "done", "статус")):
        bad = [*fields[:position], wrong, *fields[position + 1:]]
        with pytest.raises(context.InvalidRequestError, match=message):
            app.layout.save_initiative(app.hr, *selection(app), 0, 0, *bad)


def test_initiative_of_the_organisation_is_hidden_from_managers(app):
    fields = values(app, render(app, app.hr, "initiatives", 0, 0))
    fields[0], fields[8] = "Загальна ініціатива", ["workload"]
    created = app.layout.save_initiative(app.hr, *selection(app), 0, 0, *fields)[1]["value"]
    text = dump(render(app, app.manager, "initiatives", 0, created))
    assert "Загальна ініціатива" not in text


def test_profile_has_conclusion_advice_and_analysis(app):
    with app.db.session_factory() as session:
        employee, phrase = session.execute(
            select(Employee.pseudonymous_id, TextAnalysis.key_phrases)
            .join(Submission, Submission.employee_id == Employee.id)
            .join(SurveyResponse, SurveyResponse.submission_id == Submission.id)
            .join(TextAnalysis, TextAnalysis.response_id == SurveyResponse.id)
            .where(Submission.survey_id == surveys(app)[-1].id, TextAnalysis.needs_review.is_(True),
                   func.json_array_length(TextAnalysis.key_phrases) > 0).limit(1)).one()
    result = render(app, app.hr, "employee", 0, ANY, ANY, employee)
    profile, answers = result[2]["value"], result[4]["value"]
    assert "Висновок системи" in profile and CONCLUSION_NOTE in profile
    assert "Рекомендації для розмови" in profile
    assert "Автоматичний аналіз" in answers and "Потребує перевірки" in answers
    assert f"«{c.esc(phrase[0])}»" in answers and f"«{c.esc(phrase[0])}»" not in profile
    limited = Principal(app.hr.user_id, "hr_demo", Role.HR, frozenset(),
                        app.hr.permissions - {"view_text_responses"})
    assert "Автоматичний аналіз" not in dump(render(app, limited, "employee", 0, ANY, ANY,
                                                    employee))


# --------------------------------------------------------------------------- PDF reports


def test_demo_reports_through_the_page(app):
    page, survey = app.layout.reports, surveys(app)[-1]
    selection = (survey.id, 0, ANY, ANY, ANY)
    marketing = team_id(app, "Маркетинг")

    def text(update):
        path = Path(update["value"])
        assert update["visible"] and path.is_relative_to(app.settings.upload_cache_dir)
        assert path.name.startswith("DEMO_")
        return " ".join(" ".join(p.extract_text() for p in PdfReader(path).pages).split())

    # A forged «full version» is refused, an ordinary request has no ids.
    with pytest.raises(PermissionDenied):
        page.generate(app.manager, "team", marketing, "hr", None, *selection)
    manager = text(page.generate(app.manager, "team", marketing, "manager", None, *selection))
    assert "Маркетинг" in manager and "DEMO: синтетичні дані" in manager
    assert not PSEUDONYM.search(manager) and "Продажі" not in manager
    with pytest.raises(ReportUnavailableError):
        page.generate(app.manager, "team", team_id(app, "Юридичний відділ"), "manager", None,
                      *selection)
    with pytest.raises(PermissionDenied):
        page.generate(app.manager, "team", team_id(app, "Продажі"), "manager", None, *selection)

    organization = text(page.generate(app.hr, "organization", None, None, None, *selection))
    burnout = app.ctx.analytics.organization_report(
        app.hr, survey.id).summary.indices["burnout"]
    assert (f"Ризик вигорання {c.pct(burnout.value)} {c.pct(burnout.change.previous)}"
            in organization)
    employee = app.ctx.analytics.list_employees(app.hr, survey.id)[0].pseudonymous_id
    assert employee in text(page.generate(app.hr, "employee", None, None, employee, *selection))
    for wrong in (("team", None), ("employee", None), (None, None)):
        with pytest.raises(context.InvalidRequestError):
            page.generate(app.hr, *wrong, None, None, *selection)
    with pytest.raises(context.InvalidRequestError):
        page.generate(app.hr, "team", marketing, "hr", None, None, 0, ANY, ANY, ANY)
    assert not app.settings.exports_dir.exists() or not list(
        app.settings.exports_dir.rglob("*.pdf"))


def test_reports_page_controls(app):
    marketing = team_id(app, "Маркетинг")
    options = app.ctx.analytics.survey_options(app.hr, app.ctx.analytics.list_surveys(
        app.hr)[-1].id)
    page = app.layout.reports
    assert [v for _, v in page.options(app.hr, options)[0]["choices"]] == [
        "team", "organization", "employee"]
    assert [v for _, v in page.options(app.manager, options)[0]["choices"]] == ["team"]

    def visible(principal, *inputs, **kwargs):
        result = render(app, principal, "reports", *inputs, **kwargs)
        return result[0], [bool(u["visible"]) for u in result[1:]]

    assert visible(app.manager, "team", marketing, "manager", None)[1] == [
        True, True, False, False, False]
    html, shown = visible(app.hr, "team", marketing, "hr", None)
    assert shown == [True, True, True, False, False] and "Не передавайте" in html
    assert "без фільтрів" in visible(app.hr, "team", marketing, "manager", None,
                                     level="middle")[0]
    assert visible(app.hr, "organization", None, "manager", None)[1] == [
        True, False, False, False, False]
    people = render(app, app.hr, "reports", "employee", None, "manager", None)[4]
    assert people["visible"] and people["value"] == people["choices"][0][1]
    with pytest.raises(PermissionDenied):
        render(app, app.manager, "reports", "employee", None, "manager", None)


# --------------------------------------------------------------------------- components, charts


def test_data_is_escaped():
    attack = "<img src=x onerror=alert(1)>"
    level = LevelShare("high", "Високий", "red", 5, 100.0)
    assert "<img" not in c.banner(attack) + c.card(attack, attack) + c.esc(attack) + c.status(
        "red", "!", attack)
    assert "<img" not in charts.risk_distribution([(attack, [level])], "t").data[0].y[0]


def test_number_format():
    assert (c.pct(63.44), c.pct(None), c.points(-21), c.points(50)) == (
        "63,4%", "—", "−21,0 в. п.", "+50,0 в. п.")
    assert c.points(-0.01) == c.points(0.01) == "0,0 в. п."


def test_status_has_text_next_to_colour():
    good = Change(40.0, 80.0, "Покращення", -40.0, Trend.IMPROVED, "green")
    assert "green" in c.change_status(good) and "Покращення" in c.change_status(good)
    blocked = Change(40.0, 80.0, "Порівняння неможливе", reasons=(Reason.SMALL_SAMPLE,))
    assert "pa-status" not in c.change_status(blocked)
    assert "Порівняння неможливе" in c.change_status(blocked)


def test_line_breaks_between_incomparable_periods():
    series = [("burnout", "Вигорання", [("a", 10.0, False, ""), ("b", 20.0, True, ""),
                                        ("c", 30.0, False, "")])]
    assert charts._lines(series, ["a", "b", "c"], "t").data[0].y == (10.0, 20.0, None, 30.0)


def test_suppressed_periods_have_no_points():
    from datetime import date
    info = SurveyInfo(1, "S1", "S1", date(2026, 1, 1), False, "v1")
    figure = charts.group_history([PeriodResult(info, SuppressedResult(5))], ["burnout"], "t")
    assert not figure.data


# --------------------------------------------------------------------------- server


def test_server_settings(app):
    options = server.launch_options(app.settings, app.db)
    assert options["server_name"] == "127.0.0.1" and options["share"] is False
    assert str(app.settings.database_dir) in options["blocked_paths"]


def test_web_server_requires_login_and_keeps_the_browser_local(app):
    app.demo.auth = make_gradio_auth(app.db.session_factory)
    app.demo.auth_message = None
    app.demo.blocked_paths = server.launch_options(app.settings, app.db)["blocked_paths"]
    web = gr.routes.App.create_app(
        app.demo, app_kwargs={"middleware": [Middleware(server.PageMiddleware)]})
    with TestClient(web) as client:
        assert client.get("/config").status_code == 401
        page_html = client.get("/")
        assert "default-src 'self'" in page_html.headers["content-security-policy"]
        assert server.PAGE_SETUP.decode() in page_html.text
        wrong = client.post("/login", data={"username": "hr_demo", "password": "wrong"})
        assert wrong.status_code == 400
        assert client.post("/login", data={"username": "hr_demo", "password": PASSWORD}
                           ).status_code == 200
        assert client.get("/config").status_code == 200
        for path in (app.settings.database_path, app.settings.identity_database_path):
            assert client.get(f"/gradio_api/file={path}").status_code == 403


def test_cache_is_emptied_at_start(tmp_path, monkeypatch):
    monkeypatch.setenv("GRADIO_TEMP_DIR", "")
    monkeypatch.setenv("GRADIO_ANALYTICS_ENABLED", "")
    settings = Settings(_env_file=None, data_dir=tmp_path)
    settings.upload_cache_dir.mkdir()
    (settings.upload_cache_dir / "left.xlsx").write_bytes(b"x")
    server.prepare_cache(settings)
    assert list(settings.upload_cache_dir.iterdir()) == []


# --------------------------------------------------------------------------- stage 8: models


def demo_ids(app):
    return [s.id for s in app.ctx.models.surveys(app.hr, is_demo=True)]


def models_page(app, principal, kind, source="demo", chosen=None, model=None):
    result = render(app, principal, "models", kind, source,
                    demo_ids(app) if chosen is None else chosen, model)
    names = ("header", "surveys", "known_row", "known", "readiness", "train", "model", "details",
             "chart", "activate", "predict")
    return SimpleNamespace(**dict(zip(names, result, strict=True)))


def test_models_page_explains_what_is_missing(app):
    for principal in (app.hr, app.admin):
        shown = models_page(app, principal, "attrition")
        assert "Даних для навчання недостатньо" in shown.readiness
        assert "Що зібрати" in shown.readiness and "Ще одна хвиля" in shown.readiness
        assert shown.train["interactive"] is False
        assert "DEMO" in shown.header and "30.11.2026" in shown.known["value"]
        assert not PSEUDONYM.search(dump(list(vars(shown).values())))


def test_models_page_choice_of_surveys(app):
    ids = demo_ids(app)
    assert models_page(app, app.hr, "burnout", chosen=ids[:1]).surveys["value"] == ids[:1]
    assert "Оберіть хоча б одне" in models_page(app, app.hr, "burnout", chosen=[]).readiness
    assert models_page(app, app.hr, "burnout", chosen=[999]).surveys["value"] == ids
    real = models_page(app, app.hr, "burnout", source="real", chosen=ids)
    assert "ще немає" in real.readiness and real.train["interactive"] is False


def test_only_hr_works_with_forecasts(app):
    layout = app.layout
    assert models_page(app, app.hr, "attrition").known_row["visible"]
    assert not models_page(app, app.admin, "attrition").known_row["visible"]
    with pytest.raises(PermissionDenied):
        layout.models.save_known(app.admin, demo_ids(app), "")
    with pytest.raises(PermissionDenied):
        render(app, app.manager, "models", "attrition", "demo", demo_ids(app), None)


def test_saving_the_date(app):
    page_ = app.layout.models
    page_.save_known(app.hr, demo_ids(app), "")
    assert "дату звільнень не вказано" in dump(models_page(app, app.hr, "attrition").surveys)
    page_.save_known(app.hr, demo_ids(app), "30.11.2026")
    assert models_page(app, app.hr, "attrition").known["value"] == "30.11.2026"


def test_empty_date_does_not_erase_different_dates(app):
    ids, page_ = demo_ids(app), app.layout.models
    page_.save_known(app.hr, ids[:1], "01.11.2026")
    assert models_page(app, app.hr, "attrition").known["value"] == ""
    with pytest.raises(context.InvalidRequestError, match="різні дати"):
        page_.save_known(app.hr, ids, "")
    page_.save_known(app.hr, ids, "30.11.2026")


def test_training_and_forecast_in_the_profile(app):
    with app.db.session_factory() as s:
        person = s.scalar(select(Employee.pseudonymous_id).join(Submission).where(
            Employee.active.is_(True), Submission.survey_id == surveys(app)[-1].id).limit(1))
    assert "Прогнозу немає" in render(app, app.hr, "employee", 0, ANY, ANY, person)[2]["value"]
    update = app.layout.models.train(app.admin, "burnout", demo_ids(app))  # without forecasts
    for principal, can_predict in ((app.admin, False), (app.hr, True)):
        shown = models_page(app, principal, "burnout", model=update["value"])
        assert "Демонстраційна модель на синтетичних даних" in shown.details
        assert "«Як зараз»" in shown.details and "MAE" in shown.details
        assert shown.predict["visible"] is can_predict and not shown.activate["visible"]
    app.layout.models.predict(app.hr, update["value"])
    profile = render(app, app.hr, "employee", 0, ANY, ANY, person)[2]["value"]
    for text in ("Демонстраційна модель на синтетичних даних", "Внесок у прогноз, а не причина",
                 "індекс вигорання в наступному опитуванні", "burnout-"):
        assert text in profile


# --------------------------------------------------------------------------- stage 9: settings


def settings_page(app, principal, user=0):
    result = render(app, principal, "settings", user)
    names = ("users", "selected", "username", "role", "password", "teams", "active", "backups",
             "backup_button", "action", "journal_user", "failed", "number", "journal", "parameters")
    return SimpleNamespace(**dict(zip(names, result, strict=True)))


def test_settings_page(app):
    shown = settings_page(app, app.admin)
    assert len(app.layout.settings.outputs) == 15
    assert "manager_demo" in shown.users and "Юридичний відділ" in shown.users
    assert shown.username["interactive"] and shown.password["value"] == ""
    assert "Імпорт" in shown.journal and "0–33" in shown.parameters
    assert "PA_BACKUP_KEY" in shown.backups and not shown.backup_button["interactive"]
    assert not PSEUDONYM.search(dump(list(vars(shown).values())))
    for principal in (app.hr, app.manager):
        with pytest.raises(PermissionDenied):
            settings_page(app, principal)


def test_user_is_created_and_changed_through_the_form(app):
    form, sales = app.layout.settings, team_id(app, "Продажі")
    created = form.save(app.admin, 0, " new.manager ", "manager", PASSWORD, [sales], True)["value"]
    login = make_gradio_auth(app.db.session_factory)
    assert login("new.manager", PASSWORD)
    principal = app.ctx.principal(request("new.manager"))
    assert "Продажі" in dump(render(app, principal, "team", sales))
    with pytest.raises(PermissionDenied):
        render(app, principal, "team", team_id(app, "Маркетинг"))

    shown = settings_page(app, app.admin, created)
    assert not shown.username["interactive"] and shown.teams["value"] == [sales]
    assert PASSWORD not in dump(list(vars(shown).values()))
    # The hidden field with teams keeps its value when the role changes.
    form.save(app.admin, created, "new.manager", "admin", "", [sales], True)
    assert app.ctx.principal(request("new.manager")).team_ids == frozenset()
    form.save(app.admin, created, "new.manager", "admin", "", None, False)
    assert not login("new.manager", PASSWORD)
    with pytest.raises(PermissionDenied):
        app.ctx.principal(request("new.manager"))
    with pytest.raises(InvalidRequestError, match="роль"):
        form.save(app.admin, 0, "someone", None, PASSWORD, [], True)


def test_backup_button_and_journal_filter(app, monkeypatch):
    monkeypatch.setattr(app.settings, "backup_key", SecretStr(Fernet.generate_key().decode()))
    html, button = app.layout.settings.create_backup(app.admin)
    assert ".pabackup" in html and button["interactive"]
    journal = app.layout.settings.show_journal(app.admin, "backup", ANY, False, None)
    assert ".pabackup" in journal and "Записів: 1." in journal
    assert "Таких записів немає" in app.layout.settings.show_journal(
        app.admin, "backup", "hr_demo", True, 1)


def test_every_journal_action_has_a_label():
    assert set(AUDIT_ACTION_LABELS) == set(AuditAction)


def test_second_app_with_the_same_data_does_not_start(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, data_dir=tmp_path)
    monkeypatch.setattr(server, "get_settings", lambda: settings)
    monkeypatch.setattr(server, "configure_log", lambda _: None)
    settings.upload_cache_dir.mkdir()
    (settings.upload_cache_dir / "in_use.xlsx").write_bytes(b"x")
    with data_lock(settings), pytest.raises(SystemExit, match="уже запущено"):
        server.main([])
    assert (settings.upload_cache_dir / "in_use.xlsx").exists()


def test_invisible_copy_of_the_tabs_takes_no_focus(app):
    assert ".tab-container.visually-hidden{visibility:hidden}" in app.demo.css
