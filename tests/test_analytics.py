"""Stage 4: employee, team and organisation analytics, anonymity (TZ §3.2, §16, §20.4)."""

from __future__ import annotations

import dataclasses
import re
from datetime import date

import pytest
import yaml
from sqlalchemy import func, select

from people_analytics.db.base import EventOutcome, EventSource, MetricStatus, Role
from people_analytics.db.models import (
    AttritionEvent,
    AuditLog,
    Employee,
    EmployeeMetric,
    Submission,
    Survey,
    SurveyResponse,
    Team,
    TextAnalysis,
    User,
)
from people_analytics.db.repositories import MethodologyRepository
from people_analytics.demo.synthetic import DemoGenerator, build_workbook
from people_analytics.methodology import load_methodology, parse_methodology
from people_analytics.security.access_control import (
    Permission,
    PermissionDenied,
    Principal,
    SuppressedResult,
)
from people_analytics.services import import_service as imp
from people_analytics.services.analytics_service import (
    AnalyticsService,
    GroupFilters,
    NotFoundError,
)
from people_analytics.services.dynamics_service import Reason
from people_analytics.services.metrics_service import store_metrics
from people_analytics.services.nlp_service import store_text_analyses, unanalyzed
from people_analytics.services.risk_service import FactorSource
from people_analytics.settings import get_settings

M = load_methodology()
YAML_TEXT = get_settings().methodology_path.read_text(encoding="utf-8")
TODAY = date(2026, 12, 6)
DATES = {"S1": date(2026, 3, 1), "S2": date(2026, 6, 1), "S3": date(2026, 9, 1)}
HR = Principal.build(1, "hr", Role.HR)
ADMIN = Principal.build(3, "admin", Role.ADMIN)


class World:
    """Small hand-made data set; every answer has the same score unless overridden."""

    def __init__(self, db, settings):
        self.session = db.session_factory()
        self.service = AnalyticsService(db.session_factory, settings, today=lambda: TODAY)
        self.version = MethodologyRepository(self.session).register(M, YAML_TEXT)
        self.methodology = M
        self.surveys, self.teams, self.people = {}, {}, {}
        for i, role in enumerate((Role.HR, Role.MANAGER, Role.ADMIN), start=1):
            self.session.add(User(id=i, username=role.value, password_hash="x", role=role))

    def survey(self, code, *, is_demo=False, on=None):
        if code not in self.surveys:
            self.surveys[code] = Survey(
                code=code, name=code, survey_date=on or DATES[code], is_demo=is_demo,
                methodology_version=self.version)
        return self.surveys[code]

    def team(self, name):
        if name not in self.teams:
            self.teams[name] = Team(name=name)
            self.session.add(self.teams[name])
            self.session.flush()
        return self.teams[name]

    def person(self, name, *, is_demo=False):
        if name not in self.people:
            self.people[name] = Employee(pseudonymous_id=f"E-{name}", is_demo=is_demo)
            self.session.add(self.people[name])
            self.session.flush()
        return self.people[name]

    def answer(self, survey, team, name, score=75.0, *, choices=(), main=(), level="middle",
               drop=(), **by_index):
        """``by_index``: score of every item of an index, e.g. ``burnout=100``."""
        scores = {q.id: score for q in M.questions.values() if q.is_scored}
        scores |= dict.fromkeys(M.indices["burnout"].question_ids, 0.0)
        for code, value in by_index.items():
            scores |= dict.fromkeys(M.indices[code].question_ids, float(value))
        ids = {q.code: q.id for q in self.version.questions}
        rows = [SurveyResponse(question_id=ids[q], score=s) for q, s in scores.items()
                if not any(q in M.indices[code].question_ids for code in drop)]
        for question, chosen in (("B7_Q4", choices), ("B7_Q5", main)):
            if chosen:
                rows.append(SurveyResponse(question_id=ids[question], choices=list(chosen)))
        s = self.survey(survey)
        self.session.add(Submission(
            survey=s, team=self.team(team), employee=self.person(name, is_demo=s.is_demo),
            submitted_at=s.survey_date, job_level_snapshot=level, tenure_years_snapshot=2.0,
            responses=rows))

    def text(self, survey, name, **texts):
        """Open answers of an already added person, e.g. ``OPEN_8="…"``."""
        self.session.flush()
        submission = self.session.scalars(select(Submission).where(
            Submission.survey_id == self.survey(survey).id,
            Submission.employee_id == self.person(name).id)).one()
        ids = {q.code: q.id for q in submission.survey.methodology_version.questions}
        submission.responses += [SurveyResponse(question_id=ids[code], text_value=text)
                                 for code, text in texts.items()]

    def group(self, survey, team, names, score=75.0, **kwargs):
        for name in names:
            self.answer(survey, team, name, score, **kwargs)

    def left(self, name, on):
        self.session.add(AttritionEvent(
            employee_id=self.person(name).id, source_type=EventSource.HRIS,
            outcome=EventOutcome.LEFT, actual_termination_date=on))

    def save(self):
        self.session.flush()
        store_metrics(self.session, self.session.scalars(select(Submission.id)).all())
        store_text_analyses(self.session, unanalyzed())
        self.session.commit()
        return self.service

    def manager(self, *teams):
        return Principal.build(2, "manager", Role.MANAGER, [self.team(t).id for t in teams])

    def report(self, principal, team, survey, **kwargs):
        return self.service.team_report(principal, self.team(team).id, self.survey(survey).id,
                                        **kwargs)


@pytest.fixture
def world(db, settings):
    w = World(db, settings)
    yield w
    w.session.close()


def names(count, prefix="a", start=0):
    return [f"{prefix}{i}" for i in range(start, start + count)]


def counts(summary):
    return {lvl.code: lvl.count for lvl in summary.distribution}


# --------------------------------------------------------------------------- numbers


def test_team_means_levels_and_problem_areas(world):
    world.group("S1", "A", names(6), 75, workload=25)
    world.group("S1", "A", names(6, "b"), 75, workload=50, burnout=100)
    world.save()
    report = world.report(HR, "A", "S1")
    assert report.n == 12
    workload, burnout = report.indices["workload"], report.indices["burnout"]
    assert (workload.value, workload.n_valid, workload.is_problem) == (37.5, 12, True)
    assert (burnout.value, burnout.level, burnout.is_problem) == (50, "medium", False)
    assert counts(burnout) == {"low": 6, "medium": 0, "high": 6}
    assert report.problem_areas == ("workload",)
    assert workload.change.label == "Немає попередніх даних"
    assert workload.level is None and workload.distribution is None


def test_team_dynamics(world):
    world.group("S1", "A", names(6), 75, task=84, burnout=40)
    world.group("S2", "A", names(6), 75, task=63, burnout=80)
    world.save()
    report = world.report(HR, "A", "S2")
    assert (report.previous.code, report.previous_n, report.composition_change) == ("S1", 6, 0)
    task, burnout = report.indices["task"], report.indices["burnout"]
    assert (task.change.delta, task.change.color) == (-21, "red")
    assert (burnout.change.delta, burnout.change.color) == (40, "red")
    assert (burnout.high_share_change.delta, burnout.high_share_change.color) == (100, "red")
    assert report.indices["team"].change.color == "yellow"


def test_unreliable_engagement_is_counted_and_reported(world):
    world.group("S1", "A", names(5), 80)
    world.answer("S1", "A", "x", 20, drop=["compensation"])
    world.save()
    engagement = world.report(HR, "A", "S1").indices["engagement"]
    assert engagement.value == pytest.approx(70)
    assert (engagement.n_valid, engagement.n_unreliable) == (6, 1)


def test_index_with_few_valid_answers_is_hidden(world):
    world.group("S1", "A", names(4))
    world.group("S1", "A", names(3, "b"), drop=["compensation", "burnout"])
    world.save()
    report = world.report(HR, "A", "S1")
    for code in ("compensation", "burnout"):
        summary = report.indices[code]
        assert (summary.value, summary.n_valid, summary.change) == (None, None, None)
        assert summary.distribution is None and summary.level is None
    assert report.indices["task"].n_valid == 7


def test_factor_frequencies_and_dynamics(world):
    world.group("S1", "A", names(10))
    world.group("S2", "A", names(6), choices=["compensation", "team"], main=["compensation"])
    world.group("S2", "A", names(4, start=6), compensation=25)
    world.save()
    stats = {f.code: f for f in world.report(HR, "A", "S2").factors}
    assert list(stats) == ["compensation", "team"]
    compensation = stats["compensation"]
    assert (compensation.count, compensation.base, compensation.share) == (10, 10, 100)
    assert compensation.by_source == {
        FactorSource.INDEX: 4, FactorSource.MENTION: 6, FactorSource.MAIN: 6,
        FactorSource.TEXT: 0}
    assert (compensation.change.delta, compensation.change.color) == (100, "red")
    assert (stats["team"].share, stats["team"].change.delta) == (60, 60)


def test_team_slice_uses_the_team_at_survey_time(world):
    world.group("S1", "A", names(6))
    world.group("S1", "B", names(6, "b"))
    world.group("S2", "A", names(5))
    world.group("S2", "B", [*names(6, "b"), "a5"])  # a5 moved from A to B
    world.save()
    assert world.report(HR, "A", "S1").n == 6
    assert world.report(HR, "A", "S2").n == 5
    assert world.report(HR, "B", "S2").n == 7


# --------------------------------------------------------------------------- comparability


def test_comparison_is_blocked_when_respondents_changed(world):
    world.group("S1", "A", names(10))
    world.group("S2", "A", [*names(4), *names(6, "new")], 25)
    world.group("S1", "B", names(10, "b"))
    world.group("S2", "B", [*names(5, "b"), *names(5, "newb")], 25)  # exactly 50 % is allowed
    world.save()
    report = world.report(HR, "A", "S2")
    assert report.composition_change == 60
    assert report.warnings == (Reason.COMPOSITION_CHANGED,)
    for summary in report.indices.values():
        assert summary.change.delta is None and summary.change.color is None
    assert world.report(HR, "B", "S2").indices["task"].change.delta == -50


def test_small_previous_period_is_not_disclosed(world):
    world.group("S1", "A", names(4), 100)
    world.group("S2", "A", names(6), 75, choices=["team"])
    world.save()
    report = world.report(HR, "A", "S2")
    assert report.warnings == (Reason.SMALL_SAMPLE,)
    assert (report.previous_n, report.previous_coverage, report.composition_change) == (
        None, None, None)
    for item in (*report.indices.values(), *report.factors):
        assert item.change.previous is None and item.change.delta is None
        assert item.change.reasons == (Reason.SMALL_SAMPLE,)


def test_changed_methodology_blocks_only_affected_indices(world):
    world.group("S1", "A", names(6))
    data = yaml.safe_load(YAML_TEXT)
    data["version"] = "v99"
    data["indices"]["task"]["items"] = ["B2_Q1", "B2_Q2", "B2_Q3"]
    text = yaml.safe_dump(data, allow_unicode=True)
    world.session.flush()
    world.version = MethodologyRepository(world.session).register(parse_methodology(data), text)
    world.group("S2", "A", names(6))
    service = world.save()
    report = world.report(HR, "A", "S2")
    for code in ("task", "engagement"):  # engagement includes task
        assert report.indices[code].change.reasons == (Reason.METHODOLOGY_CHANGED,)
        assert report.indices[code].change.color is None
    assert report.indices["workload"].change.color == "yellow"
    period = service.employee_profile(HR, "E-a0").periods[1]
    assert period.indices["task"].change.reasons == (Reason.METHODOLOGY_CHANGED,)
    assert period.indices["workload"].change.delta == 0


def test_chosen_period_and_skipped_survey(world):
    world.group("S1", "A", names(6), 25)
    world.group("S1", "B", names(6, "b"), 25)
    world.group("S2", "A", names(6), 50)
    world.group("S3", "A", names(6), 100)
    world.group("S3", "B", names(6, "b"), 100)
    world.save()
    ids = {code: s.id for code, s in world.surveys.items()}
    assert world.report(HR, "A", "S3").indices["task"].change.delta == 50
    assert world.report(HR, "A", "S3", compare_to=ids["S1"]).indices["task"].change.delta == 75
    assert world.report(HR, "B", "S3").previous.code == "S1"  # B skipped S2
    assert world.report(HR, "B", "S3", compare_to=ids["S2"]).previous is None
    for wrong in ("S3", "S2"):
        with pytest.raises(ValueError, match="ранішим"):
            world.report(HR, "A", "S2", compare_to=ids[wrong])


def test_demo_and_real_surveys_are_never_compared(world):
    world.survey("DEMO", is_demo=True, on=date(2026, 1, 1))
    world.group("DEMO", "A", names(6, "demo"), 0)
    world.group("S1", "A", names(6))
    service = world.save()
    assert world.report(HR, "A", "S1").previous is None
    with pytest.raises(ValueError, match="DEMO"):
        world.report(HR, "A", "S1", compare_to=world.survey("DEMO").id)
    org = service.organization_report(HR, world.survey("S1").id)
    assert (org.total_employees, org.summary.n) == (6, 6)
    assert [p.survey.code for p in service.organization_history(HR, is_demo=False)] == ["S1"]


def test_coverage_uses_known_staff(world):
    world.group("S1", "A", names(10))
    world.group("S1", "B", names(5, "b"))
    world.left("a9", date(2026, 5, 1))  # left before S2 → not expected to answer
    world.left("a8", date(2026, 7, 1))  # left after S2 → was still expected
    world.group("S2", "A", [*names(5), "new"])  # a5…a8 did not answer
    world.group("S2", "B", names(5, "b"))
    world.save()
    assert world.report(HR, "A", "S1").coverage is None  # nothing to compare with
    assert world.report(HR, "A", "S2").coverage == 60  # 6 of 10
    assert world.report(HR, "B", "S2").coverage == 100


# --------------------------------------------------------------------------- access


def test_small_team_is_suppressed_for_everybody(world):
    world.group("S1", "A", names(4))
    world.save()
    for principal in (HR, world.manager("A")):
        assert isinstance(world.report(principal, "A", "S1"), SuppressedResult)
        history = world.service.team_history(principal, world.team("A").id, is_demo=False)
        assert [type(p.report) for p in history] == [SuppressedResult]


def test_manager_sees_only_own_teams_without_individual_data(world, db):
    world.group("S1", "A", names(6))
    world.group("S1", "B", names(6, "b"))
    service = world.save()
    manager, survey_id = world.manager("A"), world.survey("S1").id
    assert world.report(manager, "A", "S1").n == 6
    forbidden = [
        lambda p: world.report(p, "B", "S1"),
        lambda p: service.team_report(p, 999, survey_id),  # existence is not disclosed either
        lambda p: service.team_history(p, world.team("B").id, is_demo=False),
        lambda p: service.organization_report(p, survey_id),
        lambda p: service.organization_history(p, is_demo=False),
        lambda p: service.factor_segments(p, survey_id),
        lambda p: service.list_employees(p, survey_id, team_id=world.team("A").id),
        lambda p: service.employee_profile(p, "E-a0"),
        lambda p: service.compare_employee(p, "E-a0", survey_id, survey_id),
        lambda p: service.consistency_flags(p),
        lambda p: world.report(p, "A", "S1", filters=GroupFilters(job_level="middle")),
    ]
    for call in forbidden:
        with pytest.raises(PermissionDenied):
            call(manager)
    for call in (*forbidden, lambda p: world.report(p, "A", "S1"), service.list_surveys):
        for principal in (ADMIN, None):
            with pytest.raises(PermissionDenied):
                call(principal)
    with db.session_factory() as s:
        denied = s.scalars(select(AuditLog).where(AuditLog.action == "access_denied",
                                                  AuditLog.username == "manager")).all()
    assert len(denied) == len(forbidden)
    assert all(entry.target_type == "analytics" and not entry.success for entry in denied)


@pytest.mark.parametrize(("low", "high", "visible"), [
    (5, 5, True), (6, 4, False), (4, 6, False), (11, 1, False),
    (10, 0, False), (0, 10, False),  # one common level tells everybody's risk
])
def test_manager_sees_distribution_only_without_small_cells(world, low, high, visible):
    world.group("S1", "A", names(low, "l"), burnout=0)
    world.group("S1", "A", names(high, "h"), burnout=100)
    world.save()
    burnout = world.report(world.manager("A"), "A", "S1").indices["burnout"]
    assert burnout.value == pytest.approx(100 * high / (low + high))
    assert burnout.distribution_hidden is not visible
    if visible:
        assert counts(burnout) == {"low": low, "medium": 0, "high": high}
    else:
        assert burnout.distribution is None and burnout.high_share_change is None
    assert counts(world.report(HR, "A", "S1").indices["burnout"])["high"] == high


def test_manager_cannot_read_a_hidden_distribution_from_factors(world):
    world.group("S1", "A", names(2, "l"), burnout=0)
    world.group("S1", "A", names(8, "h"), burnout=100)
    world.save()
    assert {f.code for f in world.report(HR, "A", "S1").factors} == {"emotional_exhaustion"}
    assert world.report(world.manager("A"), "A", "S1").factors == ()


# --------------------------------------------------------------------------- texts and majority

LOW_PAY = "Зарплата низька."


def factor(report, code):
    return next((f for f in report.factors if f.code == code), None)


def test_texts_about_the_present_join_the_factors_of_hr(world):
    world.group("S1", "A", names(10))
    world.answer("S1", "A", "x", choices=["compensation"], main=["compensation"])
    world.text("S1", "x", OPEN_8=LOW_PAY, B7_Q5_COMMENT=LOW_PAY)  # one person, three sources
    world.text("S1", "a0", OPEN_8=LOW_PAY)
    world.text("S1", "a1", OPEN_8="Була розмова про зарплату.")  # unsure
    world.text("S1", "a2", OPEN_1=LOW_PAY, OPEN_2=LOW_PAY, OPEN_4=LOW_PAY, OPEN_5=LOW_PAY)
    world.save()
    stat = factor(world.report(HR, "A", "S1"), "compensation")
    assert (stat.count, stat.text_only, stat.by_source[FactorSource.TEXT]) == (2, 1, 2)


def test_texts_do_not_influence_managers(world):
    for survey in ("S1", "S2"):
        world.group(survey, "A", names(6), choices=["team"])
        world.group(survey, "A", names(6, "b"))
    world.save()
    manager = world.manager("A")
    before = world.report(manager, "A", "S2")
    for name in [*names(6), *names(6, "b")]:
        world.text("S2", name, OPEN_8=LOW_PAY + " Колеги не допомагають.")
    world.save()
    assert world.report(manager, "A", "S2") == before
    assert world.report(HR, "A", "S2", anonymous=True) == before
    assert factor(world.report(HR, "A", "S2"), "compensation").share == 100


@pytest.mark.parametrize(("having", "others", "exact"), [
    (5, 5, True), (8, 2, False), (6, 4, False), (10, 0, False), (15, 5, True)])
def test_factor_of_almost_everybody_has_no_exact_share_for_a_manager(world, having, others,
                                                                     exact):
    world.group("S1", "A", names(having), choices=["team"])
    world.group("S1", "A", names(others, "b"))
    world.save()
    stat = factor(world.report(world.manager("A"), "A", "S1"), "team")
    share = having / (having + others) * 100
    assert stat.majority is not exact
    assert (stat.count, stat.share) == ((having, share) if exact else (None, None))
    assert stat.floor == max(b for b in (30, 50, 75) if share >= b)
    assert factor(world.report(HR, "A", "S1"), "team").count == having


def test_smallest_team_shows_no_factors_to_a_manager(world):
    world.group("S1", "A", names(5), choices=["team"])
    world.save()
    report = world.report(world.manager("A"), "A", "S1")
    assert report.factors == () and report.factors_hidden
    assert not world.report(HR, "A", "S1").factors_hidden


def test_hidden_share_does_not_come_back_through_the_change(world):
    world.group("S1", "A", names(12), choices=["team"])
    world.group("S2", "A", names(6), choices=["team"])
    world.group("S2", "A", names(6, start=6))
    world.group("S3", "A", names(12), choices=["team"])
    world.save()
    manager = world.manager("A")
    now = factor(world.report(manager, "A", "S2"), "team")
    assert (now.count, now.change) == (6, None)
    assert factor(world.report(manager, "A", "S3"), "team").change is None
    assert factor(world.report(HR, "A", "S2"), "team").change.delta == -50


def test_new_open_question_does_not_break_the_dynamics_of_factors(world):
    old = get_settings().methodology_file("v1")
    world.version = MethodologyRepository(world.session).register(
        load_methodology(old), old.read_text(encoding="utf-8"))
    world.group("S1", "A", names(10), choices=["team"])
    v2 = get_settings().methodology_file("v2")
    world.version = MethodologyRepository(world.session).register(
        load_methodology(v2), v2.read_text(encoding="utf-8"))
    world.group("S2", "A", names(4), choices=["team"])
    world.group("S2", "A", names(6, start=4))
    world.text("S2", "a5", OPEN_8="Колеги не допомагають. Немає визнання.")
    world.save()
    report = world.report(HR, "A", "S2")
    stat = factor(report, "team")
    assert report.factors_compared_without_texts
    assert (stat.share, stat.change.previous, stat.change.delta) == (50, 100, -60)
    assert factor(report, "no_recognition").change is None  # could not be named before
    assert report.indices["task"].change.delta == 0
    assert not world.report(world.manager("A"), "A", "S2").factors_compared_without_texts


def test_results_of_different_dictionaries_are_not_compared(world):
    for survey in ("S1", "S2"):
        world.group(survey, "A", names(10))
        world.text(survey, "a1", OPEN_8="Немає визнання.")
    world.save()
    stat = factor(world.report(HR, "A", "S2"), "no_recognition")
    assert (stat.share, stat.change.delta) == (10, 0)
    old = world.session.scalars(select(TextAnalysis).order_by(TextAnalysis.id)).first()
    old.algorithm_version = "dict-uk-0"
    world.session.commit()
    report = world.report(HR, "A", "S2")
    stat = factor(report, "no_recognition")
    assert report.factors_compared_without_texts
    assert (stat.share, stat.change) == (10, None)


def test_manager_does_not_see_rare_factors(world):
    world.group("S1", "A", names(5), choices=["team"])
    world.group("S1", "A", names(4, "b"), choices=["compensation"])
    world.group("S1", "A", names(3, "c"))
    world.group("S2", "A", [*names(5), *names(2, "b")], choices=["team"])
    world.group("S2", "A", [*names(2, "b", start=2), *names(3, "c")])
    world.save()
    manager = world.manager("A")
    report = world.report(manager, "A", "S1")
    assert [(f.code, f.count, f.by_source) for f in report.factors] == [("team", 5, None)]
    assert report.small_factors_hidden
    assert {f.code for f in world.report(HR, "A", "S1").factors} == {"team", "compensation"}
    assert world.report(manager, "A", "S2").factors[0].change.delta == pytest.approx(200 / 12)
    # A factor that was rare before must not get its hidden past value through the change.
    world.group("S3", "A", names(5), choices=["compensation"])
    world.group("S3", "A", [*names(4, "b"), *names(3, "c")])
    world.save()
    factor = world.report(manager, "A", "S3", compare_to=world.survey("S1").id).factors[0]
    assert (factor.code, factor.change.previous, factor.change.delta) == (
        "compensation", None, None)
    assert factor.change.reasons == (Reason.SMALL_SAMPLE,)


def test_manager_report_contains_no_identifiers(world):
    world.group("S1", "A", names(12), choices=["team"])
    world.group("S2", "A", names(12), choices=["team"])
    world.save()
    report = world.report(world.manager("A"), "A", "S2")
    assert not re.search(r"E-|employee_id|pseudonym|submission_id",
                         repr(dataclasses.asdict(report)))


def test_hr_filters_go_through_the_guard(world):
    world.group("S1", "A", names(10), 50, level="middle")
    world.group("S1", "A", names(6, "s"), 100, level="senior")
    world.group("S1", "B", names(10, "b"), level="middle")
    world.group("S1", "B", names(3, "t"), level="senior")
    world.save()
    senior, middle = GroupFilters(job_level="senior"), GroupFilters(job_level="middle")
    report = world.report(HR, "A", "S1", filters=senior)
    assert (report.n, report.indices["task"].value, report.coverage) == (6, 100, None)
    assert isinstance(world.report(HR, "B", "S1", filters=senior), SuppressedResult)
    # 13 − 10 = 3: the small group could be restored by subtraction.
    assert isinstance(world.report(HR, "B", "S1", filters=middle), SuppressedResult)
    assert world.report(HR, "A", "S1", filters=GroupFilters(tenure_min=2, tenure_max=3)).n == 16
    assert not world.report(HR, "A", "S1", filters=GroupFilters(tenure_max=2))


# --------------------------------------------------------------------------- organisation


def test_organization_report_and_history(world):
    world.group("S1", "A", names(6), 50)
    world.group("S1", "B", names(6, "b"), 100)
    world.group("S1", "C", names(3, "c"), 100)
    world.group("S2", "A", names(6), 100)
    world.group("S2", "B", names(6, "b"), 100)
    service = world.save()
    org = service.organization_report(HR, world.survey("S1").id)
    assert (org.total_employees, org.summary.n) == (15, 15)
    assert org.summary.indices["task"].value == 80
    assert [(t.name, bool(t.report)) for t in org.teams] == [("A", True), ("B", True),
                                                             ("C", False)]
    history = service.organization_history(HR, is_demo=False)
    assert [(p.survey.code, p.report.indices["task"].value) for p in history] == [
        ("S1", 80), ("S2", 100)]
    assert history[1].report.indices["task"].change.color == "green"
    assert [s.code for s in service.list_surveys(HR)] == ["S1", "S2"]


def test_organization_permission_does_not_open_foreign_teams(world):
    world.group("S1", "A", names(6))
    world.group("S1", "B", names(6, "b"))
    service = world.save()
    manager = Principal.build(2, "manager", Role.MANAGER, [world.team("A").id],
                              [Permission.VIEW_ORG_AGGREGATES])
    org = service.organization_report(manager, world.survey("S1").id)
    assert [t.name for t in org.teams] == ["A"]
    assert org.summary.small_factors_hidden


def test_factor_segments(world):
    world.group("S1", "A", names(6, "h"), burnout=100, choices=["workload"])
    world.group("S1", "A", names(6, "l"), choices=["team"])
    for name in names(5, "h"):
        world.left(name, date(2026, 4, 1))
    world.left("l0", date(2026, 2, 1))  # before the survey: a rehire, not an outcome
    world.left("l1", date(2027, 1, 1))  # planned, has not happened yet
    for name, outcome in [*((n, EventOutcome.STAYED) for n in names(5, "l")),
                          ("h0", EventOutcome.LEFT)]:
        for _ in range(2):  # two events of one person count once
            world.session.add(AttritionEvent(
                employee_id=world.person(name).id, source_type=EventSource.RETROSPECTIVE,
                outcome=outcome, primary_factor="no_recognition", additional_factors=["team"]))
    service = world.save()
    segments = {s.code: s for s in service.factor_segments(HR, world.survey("S1").id)}
    assert set(segments) == {"burnout", "attrition_intent", "termination", "retrospective"}

    high, other = segments["burnout"].segments
    assert (high.base, other.base) == (6, 6)
    # «Emotional exhaustion» is defined by high burnout, so it says nothing about the segment.
    assert [f.code for f in high.factors] == ["workload"]
    assert [f.code for f in other.factors] == ["team"]

    left, stayed = segments["termination"].segments
    assert (left.base, stayed.base) == (5, 7)
    assert {f.code for f in left.factors} == {"workload", "emotional_exhaustion"}
    left, stayed = segments["retrospective"].segments
    assert isinstance(left.factors, SuppressedResult) and left.base is None
    assert {f.code: (f.count, f.by_source[FactorSource.MAIN]) for f in stayed.factors} == {
        "no_recognition": (5, 5), "team": (5, 0)}
    assert all(s.notes for s in segments.values())


# --------------------------------------------------------------------------- employee


def test_employee_profile(world):
    world.answer("S1", "A", "x", 84, burnout=80)
    world.answer("S3", "B", "x", 63, burnout=40, drop=["compensation"], main=["manager"])
    world.left("x", date(2026, 10, 1))
    service = world.save()
    profile = service.employee_profile(HR, "E-x")
    first, last = profile.periods
    assert [(p.survey.code, p.team) for p in profile.periods] == [("S1", "A"), ("S3", "B")]
    assert first.indices["task"].change.reasons == (Reason.NO_PREVIOUS,)
    assert first.indices["burnout"].level == "high"
    assert (last.indices["task"].change.delta, last.indices["task"].change.color) == (-21, "red")
    assert (last.indices["burnout"].level, last.indices["burnout"].change.color) == (
        "medium", "green")
    missing, engagement = last.indices["compensation"], last.indices["engagement"]
    assert (missing.value, missing.status) == (None, MetricStatus.INSUFFICIENT)
    assert missing.change.reasons == (Reason.NO_CURRENT,)
    assert engagement.change.reasons == (Reason.UNRELIABLE,) and engagement.change.color == "red"
    assert last.factors == {"manager": {FactorSource.MAIN}}
    assert profile.events[0].termination_date == date(2026, 10, 1)

    changes = service.compare_employee(HR, "E-x", world.survey("S3").id, world.survey("S1").id)
    assert changes["task"].delta == -21
    with pytest.raises(NotFoundError):
        service.employee_profile(HR, "E-unknown")


def test_employee_list_filters(world):
    world.group("S1", "A", ["x", "y"])
    world.answer("S2", "A", "x", burnout=100)
    world.answer("S2", "B", "z", burnout=0)
    service = world.save()
    survey_id = world.survey("S2").id

    def found(**kwargs):
        return [r.pseudonymous_id for r in service.list_employees(HR, survey_id, **kwargs)]

    assert found() == ["E-x", "E-z"]
    assert found(team_id=world.team("B").id) == ["E-z"]
    assert found(risk_index="burnout", risk_level="high") == ["E-x"]
    assert found(has_previous=True) == ["E-x"]
    assert found(has_previous=False) == ["E-z"]
    with pytest.raises(ValueError):
        found(risk_index="burnout")
    with pytest.raises(ValueError):
        found(risk_index="task", risk_level="high")


# --------------------------------------------------------------------------- DEMO end to end


def test_demo_import_to_analytics(db, settings, tmp_path):
    """Import calculates everything; results equal an independent calculation from the file."""
    dataset = DemoGenerator(M, seed=42).generate()
    path = tmp_path / "demo.xlsx"
    build_workbook(M, dataset).save(path)
    with db.session_factory() as s:
        s.add(User(id=1, username="hr", password_hash="x", role=Role.HR))
        s.commit()
    importer = imp.ImportService(db.session_factory, settings, M, today=lambda: TODAY)
    importer.commit(HR, importer.preview(HR, path), confirm_partial=True)

    with db.session_factory() as s:
        submissions = s.scalar(select(func.count()).select_from(Submission))
        assert s.scalar(select(func.count()).select_from(EmployeeMetric)) == submissions * len(
            M.indices)
        teams = dict(s.execute(select(Team.name, Team.id)).all())

    service = AnalyticsService(db.session_factory, settings, today=lambda: TODAY)
    surveys = service.list_surveys(HR)
    assert len(surveys) == 3 and all(s.is_demo for s in surveys)
    last = surveys[-1]
    org = service.organization_report(HR, last.id)
    assert org.summary.previous.code == surveys[1].code
    assert 0 < org.summary.coverage <= 100

    # Independent burnout mean straight from the generated rows (first row of a duplicate wins).
    rows = {}
    for row in dataset.responses:
        if row["survey_id"] == last.code:
            rows.setdefault(row["employee_id"], row)
    values = []
    for row in rows.values():
        answers = [M.encode(q, row.get(q)).score for q in M.indices["burnout"].question_ids]
        answers = [a for a in answers if a is not None]
        if len(answers) >= 4:
            values.append(sum(answers) / len(answers))
    assert org.summary.n == len(rows)
    assert org.summary.indices["burnout"].n_valid == len(values)
    assert org.summary.indices["burnout"].value == pytest.approx(sum(values) / len(values))

    small = {t.name for t in org.teams if isinstance(t.report, SuppressedResult)}
    assert small == {"Юридичний відділ"}
    manager = Principal.build(2, "manager", Role.MANAGER,
                              [teams["Маркетинг"], teams["Юридичний відділ"]])
    assert service.team_report(manager, teams["Маркетинг"], last.id).n >= 5
    assert not service.team_report(manager, teams["Юридичний відділ"], last.id)

    flags = service.consistency_flags(HR)
    assert {"quit_no_but_job_search", "termination_before_event"} <= {f.rule_code for f in flags}
    one = next(f for f in flags if f.survey_code)
    assert one in service.employee_profile(HR, one.pseudonymous_id).flags
    survey_id = next(s.id for s in surveys if s.code == one.survey_code)
    assert {f.survey_code for f in service.consistency_flags(HR, survey_id=survey_id)} == {
        one.survey_code}
    assert len(service.factor_segments(HR, last.id)) == 4
