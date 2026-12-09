"""Stage 6: PDF reports (TZ §14, §19 scenario 5, §20.6), read back with pypdf."""

from __future__ import annotations

import io
import re
from dataclasses import replace
from datetime import date, datetime
from math import isnan

import pytest
from pypdf import PdfReader
from sqlalchemy import select

from people_analytics.db.base import InitiativeStatus
from people_analytics.db.models import (
    AuditLog,
    Employee,
    HRInitiative,
    Submission,
    SurveyResponse,
)
from people_analytics.presentation import (
    CONCLUSION_NOTE,
    CONTRADICTION,
    DISTRIBUTION_HIDDEN,
    INITIATIVE_NOTE,
)
from people_analytics.reports import charts, content
from people_analytics.reports.document import Document, Status
from people_analytics.security.access_control import Permission, PermissionDenied, Principal
from people_analytics.services.analytics_service import (
    GroupFilters,
    InvalidRequestError,
    NotFoundError,
)
from people_analytics.services.initiative_service import InitiativeData
from people_analytics.services.reporting_service import (
    Audience,
    ReportingService,
    ReportUnavailableError,
    check_anonymous,
)
from tests.test_analytics import ADMIN, HR, World, names

NOW = datetime(2026, 12, 7, 9, 5)


def words(text: str) -> str:
    """Text without line breaks: cells and paragraphs are wrapped."""
    return re.sub(r"\s+", " ", text)


def read(report) -> str:
    return words(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(report.content)).pages))


@pytest.fixture
def world(db, settings):
    """Team A (12 people, two surveys), small team B (3), later survey S3 of team A."""
    w = World(db, settings)
    w.group("S1", "Відділ Її", names(12), 75, task=84)
    w.group("S2", "Відділ Її", names(11), 75, task=63, choices=["compensation"])
    w.answer("S2", "Відділ Її", "a11", 75, task=63, burnout=100, drop=["compensation"])
    w.group("S2", "Мала", names(3, "b"), 50)
    w.group("S3", "Відділ Її", names(12), 25)
    w.save()
    w.reports = ReportingService(w.service, now=lambda: NOW)
    yield w
    w.session.close()


def team(world, principal, name="Відділ Її", survey="S2", **kwargs):
    return world.reports.team_report(principal, world.team(name).id, world.survey(survey).id,
                                     **kwargs)


def journal(world, action):
    world.session.expire_all()
    return world.session.scalars(select(AuditLog).where(AuditLog.action == action)).all()


# --------------------------------------------------------------------------- content


def test_team_report_for_hr(world):
    report = team(world, HR, audience=Audience.HR)
    text = read(report)
    for expected in (
            "Командний звіт: Відділ Її", content.HR_TEAM_LABEL, "01.06.2026 · S2",
            "Респондентів 12", "Охоплення 100,0%", "Порівняння 01.03.2026 · S1",
            "Методика People Analytics, версія 3 (v3)", "07.12.2026 09:05",
            "Задоволеність завданнями 63,0% 84,0% −21,0 в. п. ✖ Погіршення",
            "Високий 1 8,3%", "Компенсація 11 з 12 91,7%", "не можуть бути єдиною підставою"):
        assert expected in text, expected
    assert "DEMO" not in text and "DEMO" not in report.name
    assert "S3" not in text and "01.09.2026" not in text  # nothing later than the period
    assert report.name == "команда_Відділ_Її_для_HR_S2.pdf"


def test_pages_are_numbered_and_labelled_and_fonts_embedded(world):
    reader = PdfReader(io.BytesIO(team(world, HR, audience=Audience.HR).content))
    total = len(reader.pages)
    assert total > 1
    for i, page in enumerate(reader.pages, start=1):
        text = words(page.extract_text())
        assert f"Сторінка {i} з {total}" in text and content.HR_TEAM_LABEL in text
        assert "People Analytics & Risk Prediction System" in text
        used = [f.get_object() for f in page["/Resources"]["/Font"].values()]
        assert any("DejaVuSans" in str(f["/BaseFont"]) and "/FontFile2" in f["/FontDescriptor"]
                   for f in used)
    assert sum(len(p.images) for p in reader.pages) >= 2
    assert reader.metadata.title == "Командний звіт: Відділ Її"


def test_first_survey_has_no_comparison(world):
    text = read(team(world, HR, survey="S1"))
    assert "Порівняння Немає попередніх даних" in text and "Охоплення не визначено" in text


def test_chosen_comparison_period(world):
    text = read(team(world, HR, survey="S3", compare_to=world.survey("S1").id))
    assert "Порівняння 01.03.2026 · S1" in text
    assert "Задоволеність завданнями 25,0% 84,0% −59,0 в. п." in text


def test_organization_report(world):
    text = read(world.reports.organization_report(HR, world.survey("S2").id))
    assert "Організаційний звіт" in text and content.HR_LABEL in text
    assert "Мала — — — — — Замало відповідей" in text
    assert "Команди без результатів 1 з 2" in text
    assert "Задоволеність компенсацією 14 з 15 93,3% 0" in text
    assert "Індекс залученості 15 з 15 100,0% 1" in text
    assert "Суперечності у відповідях 0" in text


def test_employee_report(world):
    text = read(world.reports.employee_report(HR, "E-a11", world.survey("S2").id))
    for expected in ("Індивідуальний звіт: E-a11", content.PERSON_LABEL, "Команда Відділ Її",
                     "Дата відповіді 01.06.2026", "Порівняння 01.03.2026 · S1",
                     "Ризик вигорання 100,0% 0,0% +100,0 в. п. ✖ Погіршення ■ Високий рівень",
                     "Емоційне виснаження", "а не прогноз фактичного звільнення",
                     "Задоволеність компенсацією (недостатньо даних) —",
                     "Неповні або відсутні дані: Задоволеність компенсацією; Індекс залученості"):
        assert expected in text, expected
    assert "S3" not in text


def test_employee_absent_from_the_comparison_or_the_survey(world):
    text = read(world.reports.employee_report(HR, "E-b0", world.survey("S2").id,
                                              compare_to=world.survey("S1").id))
    assert "Порівняння Немає попередніх даних" in text
    with pytest.raises(NotFoundError, match="не проходив"):
        world.reports.employee_report(HR, "E-b0", world.survey("S1").id)


# --------------------------------------------------------------------------- anonymity, access


def test_manager_report_hides_small_cells(world):
    text = read(team(world, world.manager("Відділ Її")))
    assert content.MANAGER_LABEL in text and DISTRIBUTION_HIDDEN in text
    assert "Високий 1" not in text and "Емоційне виснаження" not in text
    assert "Згадали в анкеті" not in text and "E-a" not in text
    assert "Компенсація більшість більшість" in text and "91,7%" not in text


def test_hr_prepares_exactly_the_version_of_the_manager(world):
    assert read(team(world, HR)) == read(team(world, world.manager("Відділ Її")))
    args = (world.team("Відділ Її").id, world.survey("S2").id)
    assert world.service.team_report(HR, *args, anonymous=True) == world.service.team_report(
        world.manager("Відділ Її"), *args)
    assert world.service.team_report(HR, *args) != world.service.team_report(
        HR, *args, anonymous=True)


def test_anonymous_version_refuses_filters(world):
    middle = GroupFilters(job_level="middle")
    with pytest.raises(InvalidRequestError, match="без фільтрів"):
        team(world, HR, filters=middle)
    assert "Фільтри респондентів рівень — middle" in read(
        team(world, HR, filters=middle, audience=Audience.HR))
    with pytest.raises(PermissionDenied):
        team(world, world.manager("Відділ Її"), filters=middle)


@pytest.mark.parametrize("audience", list(Audience))
def test_small_team_gives_no_file(world, audience):
    with pytest.raises(ReportUnavailableError, match="Недостатньо відповідей"):
        team(world, HR, "Мала", audience=audience)
    assert not journal(world, "report")


def test_denied_reports_are_journalled(world):
    manager, survey = world.manager("Відділ Її"), world.survey("S2").id
    limited = Principal(1, "hr", HR.role, frozenset(),
                        HR.permissions - {Permission.GENERATE_REPORTS})
    attempts = [
        lambda: team(world, manager, "Мала"),
        lambda: team(world, manager, audience=Audience.HR),
        lambda: world.reports.organization_report(manager, survey),
        lambda: world.reports.employee_report(manager, "E-a0", survey),
        lambda: team(world, ADMIN), lambda: team(world, limited),
        lambda: world.reports.organization_report(limited, survey),
        lambda: world.reports.employee_report(limited, "E-a0", survey)]
    for n, attempt in enumerate(attempts, start=1):
        with pytest.raises(PermissionDenied):
            attempt()
        assert len(journal(world, "access_denied")) == n
    assert not journal(world, "report")


def test_journal_has_parameters_but_no_content(world):
    team(world, world.manager("Відділ Її"))
    world.reports.employee_report(HR, "E-a0", world.survey("S2").id)
    first, second = journal(world, "report")
    assert (first.username, first.target_type, first.target_id) == (
        "manager", "team", str(world.team("Відділ Її").id))
    assert first.details == {"survey": "S2", "audience": "manager", "compare_to": None,
                             "filtered": False}
    assert (second.target_type, second.target_id) == ("employee", "E-a0")
    assert second.details == {"survey": "S2", "compare_to": None}


def test_last_check_stops_an_employee_id():
    doc = Document("t", created=NOW, label="l", is_demo=False)
    check_anonymous(doc)
    doc.table(("a",), [[Status("ok", lead="E-" + "0a" * 10)]], (1,))
    with pytest.raises(RuntimeError):
        check_anonymous(doc)


def test_open_answers_never_get_into_a_report(world):
    secret = "Таємна відповідь працівника"
    question = next(q for q in world.version.questions if q.scale_type == "text")
    submission = world.session.scalars(select(Submission).join(Employee).where(
        Employee.pseudonymous_id == "E-a0", Submission.survey_id == world.survey("S2").id)).one()
    world.session.add(SurveyResponse(submission_id=submission.id, question_id=question.id,
                                     text_value=secret))
    world.session.commit()
    survey = world.survey("S2").id
    for report in (team(world, HR, audience=Audience.HR),
                   world.reports.organization_report(HR, survey),
                   world.reports.employee_report(HR, "E-a0", survey)):
        assert secret not in read(report)


# --------------------------------------------------------------------------- stage 7


def initiative(world, **changes):
    data = InitiativeData(
        title="Прозорі <b>правила</b>", description="Опис", team_id=world.team("Відділ Її").id,
        start_date=date(2026, 3, 10), end_date=date(2026, 4, 1), metrics=("task",),
        status=InitiativeStatus.COMPLETED)
    return world.reports.initiatives.create(HR, replace(data, **changes), is_demo=False)


def test_advice_is_in_all_reports(world):
    survey = world.survey("S2").id
    world.answer("S1", "Відділ Її", "z", 50, main=["team"])
    world.save()
    for report in (team(world, HR, audience=Audience.HR), team(world, world.manager("Відділ Її")),
                   world.reports.organization_report(HR, survey)):
        text = read(report)
        assert "Тема Компенсація. Пріоритет: " in text
        organization = "Організаційний звіт" in text  # 11 of 15 there, 11 of 12 in the team
        assert ("Пояснити принципи й графік" if organization
                else "Розглянути порівняння з ринком") in text and "rec-uk-1" in text
    assert "більшості респондентів" in read(team(world, HR))
    person = read(world.reports.employee_report(HR, "E-z", world.survey("S1").id))
    assert "Розпитати, у яких ситуаціях" in person and "rec-uk-1" in person


def test_initiatives_in_the_team_report(world):
    initiative(world)
    initiative(world, title="Пізніша", start_date=date(2026, 8, 1), end_date=date(2026, 8, 2))
    initiative(world, title="Для всіх", team_id=None)
    text = read(team(world, world.manager("Відділ Її")))
    assert "Прозорі <b>правила</b>" in text and INITIATIVE_NOTE in text
    assert "Задоволеність завданнями 84,0% 63,0% −21,0 в. п. ✖ Погіршення" in text
    assert "Пізніша" not in text and "Для всіх" not in text
    assert text == read(team(world, HR))
    early = read(team(world, HR, survey="S1"))
    assert "Ініціатив, початих до цього опитування, немає" in early
    assert "Пізніша" in read(team(world, HR, survey="S3"))


def test_employee_code_in_an_initiative_stops_an_anonymous_report(world):
    row = world.session.get(HRInitiative, initiative(world))
    row.description = "E-" + "0a" * 10  # past the check of the form
    world.session.commit()
    with pytest.raises(RuntimeError):
        team(world, world.manager("Відділ Її"))


def test_conclusion_without_quotes(world):
    world.answer("S1", "Відділ Її", "z", 50, burnout=100, main=["compensation"])
    world.text("S1", "z", OPEN_8="Почуваюся добре.", OPEN_2="Зарплата низька.",
               OPEN_4="Часті переробки.")
    world.save()
    text = read(world.reports.employee_report(HR, "E-z", world.survey("S1").id))
    for expected in ("Стан поганий", CONTRADICTION, CONCLUSION_NOTE, "(минула ситуація)"):
        assert expected in text, expected
    assert "переробки" not in text and "Зарплата" not in text


# --------------------------------------------------------------------------- layout


def test_markup_in_data_is_printed_not_interpreted(db, settings):
    w = World(db, settings)
    name = '<img src="C:/x.png"/> & <b>$a$\x07'
    w.group("S1", name, names(6))
    w.group("S1", "$x_{", names(6, "c"))
    w.save()
    reports = ReportingService(w.service, now=lambda: NOW)
    report = reports.team_report(HR, w.team(name).id, w.survey("S1").id)
    assert '<img src="C:/x.png"/> & <b>$a$' in read(report)
    assert not set('<>:"/\\|?*\x07 ') & set(report.name)
    assert "$x_{" in read(reports.organization_report(HR, w.survey("S1").id))
    w.session.close()


def test_long_table_repeats_its_header_and_long_words_fit():
    doc = Document("Довга таблиця", created=NOW, label="l", is_demo=True)
    doc.table(("Назва колонки", "n"), [[f"рядок{i} " + "ж" * 200, "—"] for i in range(80)],
              (3, 1), numeric=(1,))
    pages = [words(p.extract_text()) for p in PdfReader(io.BytesIO(doc.build())).pages]
    assert len(pages) > 2
    assert all("Назва колонки" in p and "DEMO · синтетичні дані" in p for p in pages)
    assert all(f"рядок{i} " in " ".join(pages) for i in range(80))


def test_many_teams_and_periods(world):
    for i in range(45):
        world.group("S2", f"Команда з довгою назвою {i}", names(5, f"t{i}_"))
    for i in range(10):
        world.survey(f"X{i}", on=date(2027, 1 + i, 1))
        world.group(f"X{i}", "Відділ Її", names(12))
    world.save()
    assert "Команда з довгою назвою 44" in read(
        world.reports.organization_report(HR, world.survey("S2").id))
    text = read(team(world, HR, survey="X9"))
    assert "На графіку останні 8 опитувань" in text and "01.03.2026 · S1" in text


def test_line_breaks_between_incomparable_periods():
    xs, ys = charts.line_points([(10.0, False), (20.0, True), (30.0, False), (None, False)])
    assert xs == [0, 1, 2, 2, 3, 3]
    assert ys[:2] == [10, 20] and isnan(ys[2]) and ys[3] == 30 and isnan(ys[5])
