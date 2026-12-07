"""Stage 7: recommendations (TZ §11)."""

from __future__ import annotations

import copy
import dataclasses
import re

import pytest
import yaml
from sqlalchemy import select

from people_analytics.db.models import AuditLog
from people_analytics.methodology import load_methodology
from people_analytics.security.access_control import PermissionDenied, SuppressedResult
from people_analytics.services.aggregation import FactorStat
from people_analytics.services.recommendation_config import get_library, parse_library
from people_analytics.services.recommendation_service import (
    Priority,
    RecommendationService,
    employee_advice,
    group_advice,
)
from people_analytics.settings import get_settings
from tests.test_analytics import HR, World, names

M = load_methodology()
LIBRARY = get_library()


@pytest.fixture
def world(db, settings):
    w = World(db, settings)
    w.advice = RecommendationService(w.service)
    yield w
    w.session.close()


def stat(code, share, *, text_only=0):
    floor = max((b for b in LIBRARY.share_bounds if share >= b), default=0.0)
    return FactorStat(code, M.factors[code].label, round(share * 10), 1000, share, {}, None,
                      floor, text_only)


@pytest.fixture
def report(world):
    """A neutral report whose factors are replaced by the tests."""
    world.group("S1", "A", names(10), 60)
    world.save()
    base = world.report(HR, "A", "S1")
    return lambda *factors: dataclasses.replace(base, factors=factors)


# --------------------------------------------------------------------------- choice


@pytest.mark.parametrize(("share", "level"), [
    (29.9, None), (30, 0), (49.9, 0), (50, 1), (74.9, 1), (75, 2), (100, 2)])
def test_level_of_action_by_share(report, share, level):
    advice = group_advice(report(stat("team", share)))
    if level is None:
        assert advice == ()
        return
    assert [a.action for a in advice] == [LIBRARY.themes["team"].actions[level]]
    assert advice[0].timeframe == LIBRARY.timeframes.levels[level]
    assert advice[0].responsible_role == LIBRARY.roles.levels[level]


def test_related_factors_give_one_advice(report):
    advice = group_advice(report(
        stat("workload", 60), stat("no_career", 55), stat("lack_resources", 40),
        stat("no_development", 35), stat("other", 90)))
    assert {a.theme for a in advice} == {"workload", "development"}
    workload = next(a for a in advice if a.theme == "workload")
    assert workload.action == LIBRARY.themes["workload"].actions[1]
    assert f"також «{M.factors['lack_resources'].label}»" in workload.data_basis
    assert next(a for a in advice if a.theme == "development").factor == "no_career"


def test_at_most_five_for_a_group_and_the_most_important_first(report):
    codes = ("workload", "manager", "team", "compensation", "no_career", "uninteresting_tasks",
             "no_recognition")
    advice = group_advice(report(*(stat(c, 80 - 5 * i) for i, c in enumerate(codes))))
    assert len(advice) == 5
    assert [a.score for a in advice] == sorted((a.score for a in advice), reverse=True)


def test_hiring_is_only_something_to_consider():
    action = LIBRARY.themes["workload"].actions[2]
    assert "розглянути потребу в додаткових людях" in action and action.startswith("Після")
    text = " ".join(a for t in LIBRARY.themes.values() for a in (*t.actions, t.employee)).lower()
    assert not re.search(r"звільнити |покара|догана|штраф", text)


# --------------------------------------------------------------------------- priority


def test_priority_is_severity_times_frequency(report):
    base = report(stat("workload", 50), stat("lack_resources", 40))
    index = dataclasses.replace(base.indices["workload"], value=40.0)
    advice, = group_advice(dataclasses.replace(
        base, indices={**base.indices, "workload": index}))
    assert advice.score == pytest.approx(0.6 * 0.5)
    assert advice.priority is Priority.MEDIUM
    assert advice.data_basis.endswith(f"50,0% респондентів (500 з 1000). {index.title}: 40,0%.")


def test_texts_weigh_less(report):
    sure, text = (group_advice(report(stat("no_recognition", 50, text_only=n)))[0].score
                  for n in (0, 500))
    assert sure == pytest.approx(0.25) and text == pytest.approx(0.25 * 0.6)


# --------------------------------------------------------------------------- the wish to leave


def test_high_intent_needs_a_visible_distribution(world):
    world.group("S1", "A", names(6), attrition_intent=100)
    world.group("S1", "A", names(6, "b"), attrition_intent=0)
    world.group("S1", "B", names(4, "c"), attrition_intent=100)
    world.group("S1", "B", names(6, "d"), attrition_intent=0)
    world.save()

    def leaving(principal, team):
        return [a for a in world.advice.group(principal, world.survey("S1").id,
                                              world.team(team).id) if a.theme == "leaving"]

    for principal in (HR, world.manager("A")):
        advice, = leaving(principal, "A")
        assert advice.data_basis.startswith("Високий рівень мають 50,0% респондентів (6 з 12).")
        assert advice.responsible_role == "HR"
    assert leaving(HR, "B") and not leaving(world.manager("B"), "B")


# --------------------------------------------------------------------------- managers


def test_majority_is_not_spelled_out(world):
    world.group("S1", "A", names(9), choices=["team"])
    world.group("S1", "A", names(1, "b"))
    world.save()
    args = (world.survey("S1").id, world.team("A").id)
    advice, = world.advice.group(world.manager("A"), *args)
    label = M.factors["team"].label
    assert advice.data_basis.startswith(f"Фактор «{label}» стосується більшості респондентів.")
    assert "90" not in advice.data_basis and "9 з" not in advice.data_basis
    assert advice.action == LIBRARY.themes["team"].actions[2]
    assert "90,0% респондентів (9 з 10)" in world.advice.group(HR, *args)[0].data_basis
    assert world.advice.group(HR, *args, anonymous=True) == (advice,)


def test_smallest_and_too_small_teams(world):
    world.group("S1", "A", names(5), choices=["team"])
    world.group("S1", "B", names(4, "b"), choices=["team"])
    world.save()
    survey = world.survey("S1").id
    assert world.advice.group(world.manager("A"), survey, world.team("A").id) == ()
    assert isinstance(world.advice.group(HR, survey, world.team("B").id), SuppressedResult)


def test_rights(world):
    world.group("S1", "A", names(6))
    world.group("S1", "B", names(6, "b"))
    world.save()
    survey, manager = world.survey("S1").id, world.manager("B")
    nobody = dataclasses.replace(HR, permissions=frozenset())
    calls = (lambda: world.advice.group(manager, survey, world.team("A").id),
             lambda: world.advice.group(manager, survey),
             lambda: world.advice.employee(manager, "E-a0", survey),
             lambda: world.advice.group(nobody, survey, world.team("A").id))
    for call in calls:
        with pytest.raises(PermissionDenied):
            call()
    world.session.expire_all()
    assert len(world.session.scalars(
        select(AuditLog).where(AuditLog.action == "access_denied")).all()) == len(calls)


# --------------------------------------------------------------------------- employee


def test_employee_advice(world):
    world.answer("S1", "A", "x", workload=0, burnout=100, manager=0, main=["workload"])
    world.answer("S1", "A", "y")
    world.text("S1", "y", OPEN_8="Немає визнання.", OPEN_2="Зарплата низька.")
    world.save()
    survey = world.survey("S1").id
    advice = world.advice.employee(HR, "E-x", survey)
    assert len(advice) == 3
    workload = next(a for a in advice if a.theme == "workload")
    assert (workload.priority, workload.score) == (Priority.HIGH, 1)
    assert workload.action == LIBRARY.themes["workload"].employee
    assert "названо головним в анкеті. " in workload.data_basis
    assert workload.data_basis.endswith(": 0,0%.")
    only, = world.advice.employee(HR, "E-y", survey)  # the past cause gives no advice
    assert (only.theme, only.score) == ("recognition", pytest.approx(0.5 * 0.7 * 0.6))


# --------------------------------------------------------------------------- library


def test_every_factor_has_a_theme_and_every_advice_all_fields(world, report):
    covered = {f for t in LIBRARY.themes.values() for f in t.factors}
    assert covered == set(M.factors) - {"other"}
    world.answer("S1", "B", "x", 0, burnout=100)
    world.save()
    period = world.service.employee_profile(HR, "E-x").periods[0]
    everything = [a for code in sorted(covered) for a in group_advice(report(stat(code, 60)))]
    assert len(everything) == len(covered)
    for advice in (*everything, *employee_advice(period)):
        for name in ("problem", "data_basis", "action", "expected_result", "responsible_role",
                     "timeframe", "verification"):
            assert getattr(advice, name).strip(), (advice.theme, name)
        assert not re.search(r"\d", advice.problem)


def test_broken_library_is_refused():
    path = get_settings().config_dir / "recommendations.yaml"
    good = yaml.safe_load(path.read_text(encoding="utf-8"))
    for change, message in (
            (lambda d: d["themes"]["team"].update(factors=["salary"]), "salary"),
            (lambda d: d["themes"]["team"].update(index="salary"), "salary"),
            (lambda d: d["themes"]["team"].update(factors=["workload"]), "уже має іншу тему"),
            (lambda d: d["themes"]["team"]["actions"].pop(), "actions"),
            (lambda d: d.update(share_bounds=[50, 30, 75]), "share_bounds")):
        data = copy.deepcopy(good)
        change(data)
        with pytest.raises(ValueError, match=message):
            parse_library(data, M)
