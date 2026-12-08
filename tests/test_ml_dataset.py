"""Stage 8: results and features of the models, no data leakage (TZ §10.2, §10.5, §20.5)."""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pytest
import yaml
from sqlalchemy import select

from people_analytics.db.base import EventOutcome, EventSource, TerminationType
from people_analytics.db.models import AttritionEvent, Submission
from people_analytics.ml.config import ModelKind, get_ml_config
from people_analytics.ml.dataset import (
    FEATURES,
    DatasetError,
    Label,
    Termination,
    add_months,
    attrition_label,
    build_dataset,
)
from tests.test_analytics import World, names

CONFIG = get_ml_config()
T = date(2026, 3, 10)
END = date(2026, 9, 10)
VOLUNTARY, COMPANY = TerminationType.VOLUNTARY, TerminationType.INVOLUNTARY


def hris(on, kind=VOLUNTARY):
    return Termination(on, kind, True)


def told(on):
    return Termination(on, None, False)


def test_rules_are_the_agreed_ones():
    r = CONFIG.readiness
    assert (r.observations, r.events, r.employees, r.waves, r.per_part) == (100, 30, 50, 2, 10)
    assert (CONFIG.horizon_months, CONFIG.activation.pr_auc_ratio) == (6, 1.5)
    assert CONFIG.activation.mae_reduction == 0.1


@pytest.mark.parametrize("day, months, expected", [
    (date(2026, 8, 31), 6, date(2027, 2, 28)), (date(2026, 12, 15), 1, date(2027, 1, 15)),
    (date(2023, 8, 31), 6, date(2024, 2, 29)), (date(2026, 6, 30), 6, date(2026, 12, 30))])
def test_add_months(day, months, expected):
    assert add_months(day, months) == expected


@pytest.mark.parametrize("events, known_until, expected", [
    ([], END, Label.STAYED),
    ([], date(2026, 9, 9), Label.CENSORED),
    ([], None, Label.NO_COVERAGE),
    ([hris(date(2026, 3, 11))], END, Label.LEFT),
    ([hris(END)], END, Label.LEFT),
    ([hris(date(2026, 9, 11))], date(2026, 12, 1), Label.STAYED),
    ([hris(T)], END, Label.LEFT_BEFORE),
    ([hris(date(2026, 4, 1))], date(2026, 9, 9), Label.CENSORED),  # otherwise only leavers count
    ([hris(date(2026, 4, 1), COMPANY)], END, Label.COMPANY_DECISION),
    ([hris(date(2026, 4, 1), None)], END, Label.UNCLEAR),
    ([hris(date(2026, 4, 1)), hris(date(2026, 4, 1), COMPANY)], END, Label.UNCLEAR),
    ([told(date(2026, 4, 1))], END, Label.UNCLEAR),
    ([told(None)], END, Label.UNCLEAR),
    ([told(date(2026, 12, 1))], END, Label.STAYED),
    ([told(date(2026, 4, 1)), hris(date(2026, 4, 1))], END, Label.LEFT),
    ([told(None), hris(date(2026, 12, 1))], END, Label.STAYED)])
def test_attrition_label(events, known_until, expected):
    assert attrition_label(T, known_until, events, 6) is expected


# --------------------------------------------------------------------------- from the database


@pytest.fixture
def world(db, settings):
    w = World(db, settings)
    for i, code in enumerate(("S1", "S2", "S3")):
        w.group(code, "A", names(4), 50 + 10 * i, burnout=20 * i)
    w.save()
    yield w
    w.session.close()


def build(world, kind=ModelKind.ATTRITION, *codes):
    world.session.commit()
    return build_dataset(world.session, kind,
                         [world.survey(c).id for c in codes or ("S1", "S2", "S3")], CONFIG)


def cover(world, day, *codes):
    for code in codes or ("S1", "S2", "S3"):
        world.survey(code).terminations_known_until = day


def leave(world, name, on, kind=VOLUNTARY, source=EventSource.HRIS):
    world.session.add(AttritionEvent(
        employee_id=world.person(name).id, source_type=source, outcome=EventOutcome.LEFT,
        actual_termination_date=on, termination_type=kind))


def test_attrition_rows(world):
    cover(world, date(2026, 12, 5))
    leave(world, "a0", date(2026, 6, 20))
    leave(world, "a1", date(2026, 6, 20), COMPANY)
    data = build(world)
    assert len(data) == 6  # S1 and S2 of a0, a2, a3; S3 is not over yet
    assert data.y.sum() == 2
    assert data.excluded == {Label.COMPANY_DECISION: 2, Label.LEFT_BEFORE: 2, Label.CENSORED: 2}
    assert set(data.known_on) == {date(2026, 9, 1), date(2026, 12, 1)}


def test_last_termination_is_not_coverage(world):
    leave(world, "a0", date(2026, 12, 1))
    data = build(world)
    assert len(data) == 0 and data.excluded[Label.NO_COVERAGE] == 12


def test_features(world):
    cover(world, date(2027, 6, 1))
    submission = world.session.scalars(select(Submission).where(
        Submission.survey_id == world.survey("S1").id)).first()
    submission.context = {"role_changed_3m": "yes", "comp_changed_6_12m": "decline"}
    data = build(world)
    assert list(data.X.columns) == list(FEATURES)
    assert not {"engagement", "team_id", "position", "active"} & set(data.X.columns)
    first = data.X.iloc[int(np.flatnonzero(data.employees == submission.employee_id)[0])]
    assert (first.role_changed, first.has_previous, first.tenure) == (1, 0, 2)
    assert math.isnan(first.comp_changed) and math.isnan(first.change_task)
    later = data.X[data.waves == world.survey("S2").id].iloc[0]
    assert (later.task, later.change_task, later.change_burnout, later.has_previous) \
        == (60, 10, 20, 1)
    assert math.isnan(later.role_changed)  # no answer is not «no»


def test_future_never_changes_features(world):
    """Answers, terminations and coverage after ``t`` affect results, not features."""
    cover(world, date(2026, 12, 5))
    before = build(world, ModelKind.ATTRITION, "S1", "S2")
    leave(world, "a2", date(2026, 10, 1))
    for m in world.session.scalars(select(Submission).where(
            Submission.survey_id == world.survey("S3").id)):
        world.session.delete(m)
    after = build(world, ModelKind.ATTRITION, "S1", "S2")
    assert before.X.equals(after.X)
    assert before.y.sum() == 0 and after.y.sum() == 1
    assert before.hash() != after.hash()


def test_hash_is_stable(world):
    cover(world, date(2026, 12, 5))
    assert build(world).hash() == build(world).hash()


def test_burnout_pairs(world):
    data = build(world, ModelKind.BURNOUT)
    assert len(data) == 8 and data.excluded == {Label.NO_NEXT: 4}
    assert sorted(set(zip(data.X.burnout, data.y, strict=True))) == [(0, 20), (20, 40)]
    assert set(data.known_on) == {date(2026, 6, 1), date(2026, 9, 1)}


@pytest.mark.parametrize("day, used", [
    (date(2026, 4, 30), 0), (date(2026, 5, 1), 4), (date(2026, 10, 1), 4), (date(2026, 10, 2), 0)])
def test_burnout_gap(world, day, used):
    for s in world.session.scalars(select(Submission).where(
            Submission.survey_id == world.survey("S2").id)):
        s.submitted_at = day
    data = build(world, ModelKind.BURNOUT, "S1", "S2")
    assert len(data) == used and data.excluded[Label.GAP] == 4 - used


def test_demo_and_real_are_not_mixed(world):
    world.survey("D1", is_demo=True, on=date(2026, 1, 1))
    world.group("D1", "A", names(2, "d"))
    world.save()
    with pytest.raises(DatasetError, match="DEMO"):
        build(world, ModelKind.ATTRITION, "S1", "D1")
    with pytest.raises(DatasetError):
        build_dataset(world.session, ModelKind.ATTRITION, [], CONFIG)


def test_different_questions_are_not_mixed(world):
    from people_analytics.db.repositories import MethodologyRepository
    from people_analytics.methodology import parse_methodology
    from tests.test_analytics import YAML_TEXT

    raw = yaml.safe_load(YAML_TEXT)
    raw["version"] = "v9"
    next(q for q in raw["questions"] if q["id"] == "B6_Q1")["text"] = "Інше питання"
    world.version = MethodologyRepository(world.session).register(
        parse_methodology(raw), yaml.safe_dump(raw, allow_unicode=True))
    world.survey("S4", on=date(2026, 12, 1))
    world.group("S4", "A", names(4))
    world.save()
    data = build(world, ModelKind.BURNOUT, "S3", "S4")
    assert data.excluded[Label.OTHER_QUESTIONS] == 4
    cover(world, date(2027, 12, 1), "S3", "S4")
    with pytest.raises(DatasetError, match="різними питаннями"):
        build(world, ModelKind.ATTRITION, "S3", "S4")
