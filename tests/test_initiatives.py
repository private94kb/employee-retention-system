"""Stage 7: HR initiatives (TZ §12)."""

from __future__ import annotations

from dataclasses import fields, replace
from datetime import date

import pytest
import yaml
from sqlalchemy import select

from people_analytics.db.base import InitiativeStatus
from people_analytics.db.models import AuditLog, HRInitiative, Recommendation
from people_analytics.db.repositories import MethodologyRepository
from people_analytics.methodology import parse_methodology
from people_analytics.security.access_control import PermissionDenied
from people_analytics.services.analytics_service import InvalidRequestError, NotFoundError
from people_analytics.services.dynamics_service import Reason, Trend
from people_analytics.services.initiative_service import (
    NO_BASELINE,
    NO_FOLLOW_UP,
    WRONG_ORDER,
    InitiativeData,
    InitiativeService,
    InitiativeView,
)
from people_analytics.services.recommendation_service import RecommendationService
from tests.test_analytics import ADMIN, HR, TODAY, YAML_TEXT, World, names

CODE = "E-" + "0a" * 10


@pytest.fixture
def world(db, settings):
    """Team A in S1 (March), S2 (June), S3 (September); team B only in S2."""
    w = World(db, settings)
    w.group("S1", "A", names(6), 50, workload=40)
    w.group("S2", "A", names(6), 50, workload=50)
    w.group("S2", "B", names(6, "b"), 50)
    w.group("S3", "A", names(6), 50, workload=70)
    w.save()
    w.initiatives = InitiativeService(w.service)
    yield w
    w.session.close()


def data(world, team="A", **changes):
    base = InitiativeData(
        title="Перегляд пріоритетів", description="Опис",
        team_id=world.team(team).id if team else None, owner_user_id=1,
        start_date=date(2026, 3, 10), metrics=("workload",), status=InitiativeStatus.IN_PROGRESS)
    return replace(base, **changes)


DONE = {"status": InitiativeStatus.COMPLETED, "end_date": date(2026, 6, 10)}


def made(world, principal=HR, **changes):
    team = changes.pop("team", "A")
    i = world.initiatives.create(HR, data(world, team, **changes), is_demo=False)
    return world.initiatives.get(principal, i)


# --------------------------------------------------------------------------- comparison


def test_nearest_surveys_before_and_after(world):
    view = made(world, **DONE)
    assert (view.baseline.code, view.follow_up.code, view.message) == ("S1", "S3", "")
    outcome, = view.outcomes
    assert (outcome.before, outcome.after, outcome.change.delta) == (40, 70, 30)
    assert outcome.change.trend is Trend.IMPROVED
    assert (view.team, view.owner) == ("A", "hr")


def test_boundary_days(world):
    s1, s2 = world.survey("S1").survey_date, world.survey("S2").survey_date
    view = made(world, start_date=s1, end_date=s2, status=InitiativeStatus.COMPLETED)
    assert (view.baseline.code, view.follow_up.code) == ("S1", "S3")  # the same day is «before»


def test_chosen_surveys_win(world):
    view = made(world, **DONE, follow_up_survey_id=world.survey("S2").id)
    assert view.follow_up.code == "S2" and view.outcomes[0].after == 50
    view = made(world, **DONE, baseline_survey_id=world.survey("S2").id)
    assert view.baseline.code == "S2" and view.outcomes[0].change.delta == 20


def test_missing_periods(world):
    running = made(world)
    assert running.message == NO_FOLLOW_UP and running.follow_up is None
    assert (running.outcomes[0].before, running.outcomes[0].change) == (40, None)
    early = made(world, start_date=date(2025, 1, 1))
    assert (early.message, early.outcomes) == (NO_BASELINE, ())
    other = made(world, team="B", start_date=date(2026, 3, 10))  # B was absent from S1
    assert other.message == NO_BASELINE
    mixed = made(world, baseline_survey_id=world.survey("S3").id,
                 end_date=date(2026, 3, 11), status=InitiativeStatus.COMPLETED)
    assert (mixed.message, mixed.outcomes) == (WRONG_ORDER, ())


def test_small_groups_give_a_message_not_numbers(world):
    world.group("S1", "C", names(3, "c"))
    world.group("S2", "C", names(6, "c"))
    world.group("S3", "C", names(3, "c"))
    world.save()
    after = made(world, team="C", **DONE)
    assert "Недостатньо відповідей" in after.message and after.outcomes == ()
    before = made(world, team="C", end_date=date(2026, 3, 20), status=InitiativeStatus.COMPLETED)
    change = before.outcomes[0].change
    assert (before.outcomes[0].before, change.delta) == (None, None)
    assert change.reasons == (Reason.SMALL_SAMPLE,)


def test_incomparable_methodology(world):
    rules = yaml.safe_load(YAML_TEXT)
    rules["version"] = "v99"
    rules["indices"]["workload"]["items"] = rules["indices"]["workload"]["items"][:-1]
    world.version = MethodologyRepository(world.session).register(
        parse_methodology(rules), yaml.safe_dump(rules, allow_unicode=True))
    world.survey("S4", on=date(2026, 11, 1))
    world.group("S4", "A", names(6), 50)
    world.save()
    view = made(world, start_date=date(2026, 9, 10), end_date=date(2026, 10, 1),
                status=InitiativeStatus.COMPLETED)
    assert view.outcomes[0].change.reasons == (Reason.METHODOLOGY_CHANGED,)


def test_report_about_a_period_knows_nothing_later(world):
    made(world, **DONE)
    made(world, start_date=date(2026, 7, 1))
    made(world, status=InitiativeStatus.PLANNED)
    surveys = {s.code: s for s in world.service.list_surveys(HR)}

    def seen(code):
        return world.initiatives.list_initiatives(HR, is_demo=False, team_id=world.team("A").id,
                                                  until=surveys[code])

    view, = seen("S2")
    assert (view.follow_up, view.message) == (None, NO_FOLLOW_UP)
    assert len(seen("S3")) == 2 and not seen("S1")


# --------------------------------------------------------------------------- rights


def test_manager_sees_only_initiatives_of_own_teams(world):
    own, foreign, everyone = (made(world, team=t) for t in ("A", "B", None))
    manager = world.manager("A")
    service = world.initiatives
    assert [v.id for v in service.list_initiatives(manager, is_demo=False)] == [own.id]
    assert len(service.list_initiatives(HR, is_demo=False)) == 3
    assert service.list_initiatives(HR, is_demo=True) == []
    attempts = [
        lambda: service.get(manager, foreign.id), lambda: service.get(manager, everyone.id),
        lambda: service.list_initiatives(manager, is_demo=False, team_id=world.team("B").id),
        lambda: service.create(manager, data(world), is_demo=False),
        lambda: service.update(manager, own.id, data(world)), lambda: service.owners(manager),
        lambda: service.list_initiatives(ADMIN, is_demo=False)]
    for attempt in attempts:
        with pytest.raises(PermissionDenied):
            attempt()
    world.session.expire_all()
    denied = world.session.scalars(
        select(AuditLog).where(AuditLog.action == "access_denied")).all()
    assert len(denied) == len(attempts)
    with pytest.raises(NotFoundError):
        service.get(HR, 999)


def test_anonymous_numbers_equal_those_of_the_manager(world):
    made(world, **DONE)
    args = {"is_demo": False, "team_id": world.team("A").id}
    assert world.initiatives.list_initiatives(HR, **args, anonymous=True) == (
        world.initiatives.list_initiatives(world.manager("A"), **args))


# --------------------------------------------------------------------------- changes


@pytest.mark.parametrize(("changes", "message"), [
    ({"title": "  "}, "назву"), ({"title": "х" * 256}, "255"),
    ({"description": "х" * 4001}, "4000"),
    ({"title": f"Розмова з {CODE}"}, "код працівника"),
    ({"description": CODE.upper()}, "код працівника"),
    ({"result_comment": CODE.replace("E-", "Е – ")}, "код працівника"),  # Cyrillic
    ({"start_date": None}, "дату початку"),
    ({"planned_end_date": date(2026, 3, 9)}, "Планове"),
    ({"status": InitiativeStatus.COMPLETED}, "фактичну дату"),
    ({**DONE, "end_date": date(2026, 3, 9)}, "раніше за початок"),
    ({"end_date": date(2026, 6, 1)}, "потребує статусу"),
    ({**DONE, "end_date": date(TODAY.year + 1, 1, 1)}, "майбутньому"),
    ({"metrics": ()}, "хоча б один"), ({"metrics": ("salary",)}, "Невідомий показник"),
    ({"team_id": 999}, "Команду"), ({"owner_user_id": 999}, "Відповідального"),
    ({"baseline_survey_id": 999}, "Опитування")])
def test_wrong_data_is_refused(world, changes, message):
    with pytest.raises(InvalidRequestError, match=message):
        world.initiatives.create(HR, data(world, **changes), is_demo=False)
    view = made(world)
    with pytest.raises(InvalidRequestError, match=message):
        world.initiatives.update(HR, view.id, data(world, **changes))
    assert world.initiatives.get(HR, view.id) == view


def test_chosen_surveys_must_match(world):
    demo = world.survey("D1", is_demo=True, on=date(2026, 2, 1))
    world.session.add(demo)
    world.session.commit()
    for changes in ({"baseline_survey_id": demo.id},
                    {"baseline_survey_id": world.survey("S3").id,
                     "follow_up_survey_id": world.survey("S2").id}):
        with pytest.raises(InvalidRequestError):
            world.initiatives.create(HR, data(world, **changes), is_demo=False)


def test_update_and_journal_without_texts(world):
    view = made(world)
    world.initiatives.update(HR, view.id, data(world, title="Нова назва", **DONE,
                                               result_comment="Підсумок"))
    changed = world.initiatives.get(HR, view.id)
    assert (changed.data.title, changed.data.status) == ("Нова назва", "completed")
    world.session.expire_all()
    records = world.session.scalars(select(AuditLog).where(AuditLog.action == "initiative")).all()
    assert [r.details["operation"] for r in records] == ["create", "update"]
    assert records[1].details["status"] == "completed" and records[1].target_id == str(view.id)
    for text in ("назва", "Підсумок", "Опис", "Перегляд"):
        assert text not in str([r.details for r in records])


def test_advice_is_stored_but_never_shown(world):
    survey = world.survey("S1").id
    advice = RecommendationService(world.service).group(HR, survey, world.team("A").id)[0]
    i = world.initiatives.create(HR, data(world), is_demo=False, advice=advice, survey_id=survey)
    row = world.session.get(HRInitiative, i)
    stored = world.session.get(Recommendation, row.recommendation_id)
    assert (stored.action, stored.data_basis, stored.survey_id, stored.generator_version) == (
        advice.action, advice.data_basis, survey, "rec-uk-1")
    assert advice.data_basis not in str(world.initiatives.get(world.manager("A"), i))
    assert not [f.name for f in fields(InitiativeView) if "recommend" in f.name]
    with pytest.raises(InvalidRequestError):
        world.initiatives.create(HR, data(world), is_demo=True, advice=advice, survey_id=survey)
