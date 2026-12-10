"""Stage 4: index formulas, risk levels, factors and storage of metrics (TZ §7, §9.1, §20.2)."""

from __future__ import annotations

from datetime import date

import pytest
import yaml
from sqlalchemy import func, select

from people_analytics.db.base import MetricStatus, Role
from people_analytics.db.models import (
    Employee,
    EmployeeMetric,
    Submission,
    Survey,
    SurveyResponse,
    Team,
)
from people_analytics.db.repositories import MethodologyRepository
from people_analytics.methodology import load_methodology, parse_methodology
from people_analytics.security.access_control import PermissionDenied, Principal
from people_analytics.services.metrics_service import (
    MetricsService,
    compute_indices,
    store_metrics,
)
from people_analytics.services.risk_service import (
    FactorSource,
    is_high_risk,
    is_problem,
    submission_factors,
)
from people_analytics.settings import get_settings

M = load_methodology()
YAML_TEXT = get_settings().methodology_path.read_text(encoding="utf-8")
SCORED = [q.id for q in M.questions.values() if q.is_scored]
DOMAINS = ["task", "workload", "manager", "team", "compensation", "development"]


def uniform(score, **overrides):
    return {**dict.fromkeys(SCORED, float(score)), **overrides}


def without(scores, *question_ids):
    return {k: v for k, v in scores.items() if k not in question_ids}


def variant(**changes):
    """A modified copy of the active methodology."""
    data = yaml.safe_load(YAML_TEXT)
    for path, value in changes.items():
        *parents, last = path.split("__")
        node = data
        for key in parents:
            node = node[key]
        node[last] = value
    return data


# --------------------------------------------------------------------------- formulas


@pytest.mark.parametrize("score", [0, 50, 100])
def test_minimum_middle_and_maximum(score):
    result = compute_indices(M, uniform(score))
    assert set(result) == set(M.indices)
    for code, index in result.items():
        assert index.status is MetricStatus.OK
        if code != "attrition_intent":
            assert index.value == score
    # B7_Q2 («likely to stay») is reversed inside the indicator: 0.4·s + 0.3·(100−s) + 0.3·s.
    assert result["attrition_intent"].value == pytest.approx(0.4 * score + 30)


def test_mean_of_different_answers():
    scores = uniform(50, B2_Q1=0.0, B2_Q2=25.0, B2_Q3=50.0, B2_Q4=75.0, B2_Q5=75.0)
    assert compute_indices(M, scores)["task"].value == 45


@pytest.mark.parametrize(("q1", "q2", "q3", "expected"), [
    (0, 100, 0, 0),  # no thoughts, surely stays, no search
    (100, 0, 100, 100),  # decided, surely leaves, has an offer
    (75, 25, 50, 67.5),  # 0.4·75 + 0.3·75 + 0.3·50
])
def test_intent_indicator(q1, q2, q3, expected):
    scores = {"B7_Q1": q1, "B7_Q2": q2, "B7_Q3": q3}
    assert compute_indices(M, scores)["attrition_intent"].value == pytest.approx(expected)


def test_weights_are_renormalised_for_missing_items():
    index = compute_indices(M, {"B7_Q1": 100.0, "B7_Q2": 100.0})["attrition_intent"]
    assert index.value == pytest.approx(0.4 * 100 / 0.7)
    assert (index.status, index.n_valid, index.n_total) == (MetricStatus.OK, 2, 3)


def test_missing_answer_is_not_zero():
    index = compute_indices(M, without(uniform(80), "B2_Q1"))["task"]
    assert (index.value, index.n_valid, index.n_total) == (80, 4, 5)


@pytest.mark.parametrize(("code", "missing", "enough"), [
    ("task", 1, True), ("task", 2, False),  # 4/5, 3/5
    ("workload", 1, True), ("workload", 2, False),  # 3/4, 2/4
    ("team", 1, True), ("team", 2, False),  # 2/3 passes with 0.66 (A1)
    ("compensation", 1, False), ("recovery", 1, False),  # both answers are needed
])
def test_minimum_number_of_answers(code, missing, enough):
    scores = without(uniform(60), *M.indices[code].question_ids[:missing])
    index = compute_indices(M, scores)[code]
    assert index.n_valid == index.n_total - missing
    if enough:
        assert (index.value, index.status) == (60, MetricStatus.OK)
    else:
        assert (index.value, index.status) == (None, MetricStatus.INSUFFICIENT)


def test_engagement_is_the_mean_of_six_domains():
    scores = {}
    for position, code in enumerate(DOMAINS):
        scores |= dict.fromkeys(M.indices[code].question_ids, position * 20.0)
    index = compute_indices(M, scores)["engagement"]
    assert index.value == pytest.approx(50, abs=0.02)  # weights are 0.1667 / 0.1666
    assert (index.status, index.n_valid, index.n_total) == (MetricStatus.OK, 6, 6)


@pytest.mark.parametrize(("missing", "status"), [
    (1, MetricStatus.UNRELIABLE), (2, MetricStatus.UNRELIABLE), (3, MetricStatus.INSUFFICIENT)])
def test_engagement_with_missing_domains(missing, status):
    gone = [q for code in DOMAINS[:missing] for q in M.indices[code].question_ids]
    index = compute_indices(M, without(uniform(70), *gone))["engagement"]
    assert (index.status, index.n_valid) == (status, 6 - missing)
    assert index.value == (None if status is MetricStatus.INSUFFICIENT else 70)


def test_empty_questionnaire():
    for index in compute_indices(M, {}).values():
        assert (index.value, index.status, index.n_valid) == (None, MetricStatus.INSUFFICIENT, 0)


def test_questionnaire_level_reverse_coding():
    """A negatively worded question: 5 («fully agree») must lower the index."""
    data = variant()
    next(q for q in data["questions"] if q["id"] == "B2_Q1")["reverse"] = True
    m = parse_methodology(data)
    scores = {q: m.encode(q, 5).score for q in m.indices["task"].question_ids}
    assert compute_indices(m, scores)["task"].value == 80  # (0 + 4·100) / 5


# --------------------------------------------------------------------------- risk and factors


@pytest.mark.parametrize(("value", "high"), [(None, False), (66.9, False), (67, True),
                                             (100, True)])
def test_high_risk(value, high):
    assert is_high_risk(M, value) is high


def test_critical_level_is_also_high_risk():
    data = variant()
    levels = {lvl["code"]: lvl for lvl in data["risk_levels"]["levels"]}
    levels["high"]["max"] = 85
    levels["critical"]["enabled"] = True
    m = parse_methodology(data)
    assert m.risk_level(90).code == "critical"
    assert is_high_risk(m, 90) and is_high_risk(m, 70) and not is_high_risk(m, 60)


def test_problem_threshold():
    assert is_problem(M, "task", 49.9) and not is_problem(M, "task", 50)
    assert is_problem(M, "burnout", 67) and not is_problem(M, "burnout", 66)
    assert not is_problem(M, "task", None)


def test_factors_combine_indices_and_choices():
    scores = uniform(75, **dict.fromkeys(M.indices["workload"].question_ids, 25.0),
                     **dict.fromkeys(M.indices["burnout"].question_ids, 100.0))
    factors = submission_factors(M, compute_indices(M, scores), {
        "B7_Q4": ("workload", "compensation"), "B7_Q5": ("workload",)})
    assert factors == {
        "workload": {FactorSource.INDEX, FactorSource.MENTION, FactorSource.MAIN},
        "compensation": {FactorSource.MENTION},
        "lack_resources": {FactorSource.INDEX},
        "emotional_exhaustion": {FactorSource.INDEX},
    }
    assert "emotional_exhaustion" not in submission_factors(
        M, compute_indices(M, scores), {}, exclude_indices=["burnout"])


def test_no_factors_without_problems():
    scores = uniform(75, **dict.fromkeys(M.indices["burnout"].question_ids, 0.0))
    assert submission_factors(M, compute_indices(M, scores), {}) == {}


# --------------------------------------------------------------------------- storage


def add_submission(session, version, code, scores, *, employee="E-1"):
    team = session.scalars(select(Team)).first() or Team(name="Розробка")
    person = session.scalars(select(Employee).where(
        Employee.pseudonymous_id == employee)).first() or Employee(pseudonymous_id=employee)
    ids = {q.code: q.id for q in version.questions}
    submission = Submission(
        employee=person, team=team, submitted_at=date(2026, 3, 16),
        survey=Survey(code=code, name=code, survey_date=date(2026, 3, 16),
                      methodology_version=version),
        responses=[SurveyResponse(question_id=ids[q], score=s) for q, s in scores.items()])
    session.add(submission)
    session.flush()
    return submission


def metrics(session, submission):
    return {m.metric_name: m for m in session.scalars(
        select(EmployeeMetric).where(EmployeeMetric.submission_id == submission.id))}


def test_metrics_are_stored_with_version_and_hash(session):
    version = MethodologyRepository(session).register(M, YAML_TEXT)
    submission = add_submission(session, version, "S1", without(uniform(60), "B5_Q1"))
    assert store_metrics(session, [submission.id]) == 1
    stored = metrics(session, submission)
    assert set(stored) == set(M.indices)
    assert stored["task"].value == 60
    assert stored["task"].calculation_version == "v3"
    assert stored["task"].item_set_hash == M.item_set_hash("task")
    assert stored["compensation"].value is None
    assert stored["compensation"].status is MetricStatus.INSUFFICIENT
    assert stored["compensation"].data_completeness == 0.5
    assert stored["engagement"].status is MetricStatus.UNRELIABLE


def test_recalculation_updates_instead_of_duplicating(session):
    version = MethodologyRepository(session).register(M, YAML_TEXT)
    submission = add_submission(session, version, "S1", uniform(60))
    store_metrics(session, [submission.id])
    for response in submission.responses:
        response.score = 40.0
    store_metrics(session, [submission.id, submission.id])
    stored = session.scalars(select(EmployeeMetric)).all()
    assert len(stored) == len(M.indices)
    assert metrics(session, submission)["task"].value == 40


def test_each_survey_uses_its_own_methodology(session):
    """New weights apply to new surveys only; old results keep the old version (TZ §7.3)."""
    items = [{"question": "B7_Q1", "weight": 1 / 3}, {"question": "B7_Q3", "weight": 2 / 3}]
    data = variant(version="v99", indices__attrition_intent__items=items)
    m2 = parse_methodology(data)
    repo = MethodologyRepository(session)
    old_version = repo.register(M, YAML_TEXT)
    new_version = repo.register(m2, yaml.safe_dump(data, allow_unicode=True))
    scores = uniform(0, B7_Q1=30.0, B7_Q2=0.0, B7_Q3=90.0)
    old = add_submission(session, old_version, "S1", scores)
    new = add_submission(session, new_version, "S2", scores)
    store_metrics(session, [old.id, new.id])
    before, after = (metrics(session, s)["attrition_intent"] for s in (old, new))
    assert (before.value, before.calculation_version) == (pytest.approx(69), "v3")
    assert (after.value, after.calculation_version) == (pytest.approx(70), "v99")
    assert before.item_set_hash != after.item_set_hash
    assert metrics(session, old)["task"].item_set_hash == metrics(session, new)[
        "task"].item_set_hash


def test_calculate_missing(db):
    with db.session_factory() as session:
        version = MethodologyRepository(session).register(M, YAML_TEXT)
        add_submission(session, version, "S1", uniform(60))
        add_submission(session, version, "S2", {})  # an empty questionnaire is processed too
        session.commit()
    service = MetricsService(db.session_factory)
    with pytest.raises(PermissionDenied):
        service.calculate_missing(Principal.build(2, "manager", Role.MANAGER, [1]))
    hr = Principal.build(1, "hr", Role.HR)
    assert service.calculate_missing(hr) == 2
    assert service.calculate_missing(hr) == 0
    with db.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(EmployeeMetric)) == 2 * len(
            M.indices)
