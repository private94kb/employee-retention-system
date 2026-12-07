"""Stage 7: conclusion about one employee (design §6)."""

from __future__ import annotations

import itertools

import pytest

from people_analytics.db.base import MetricStatus
from people_analytics.methodology import load_methodology
from people_analytics.services.conclusion_service import (
    RelatedFactor,
    State,
    TextAgreement,
    conclude,
)
from people_analytics.services.metrics_service import IndexValue
from people_analytics.services.nlp_service import get_analyzer
from people_analytics.services.risk_service import FactorSource, submission_factors
from tests.test_analytics import HR, World

M = load_methodology()
GOOD, BAD = "Почуваюся добре.", "Почуваюся погано."


def conclusion(burnout=0.0, engagement=75.0, intent=0.0, choices=None, **texts):
    values = {"burnout": burnout, "engagement": engagement, "attrition_intent": intent}
    indices = {code: IndexValue(code, v, MetricStatus.INSUFFICIENT if v is None else
                                MetricStatus.OK, 5, 5) for code, v in values.items()}
    results = {q: get_analyzer().analyze(t, q) for q, t in texts.items()}
    present = {f for q in ("OPEN_8", "B7_Q5_COMMENT") if results.get(q)
               for f in results[q].confident_factors}
    factors = submission_factors(M, indices, choices or {}, text_factors=present)
    return conclude(M, indices, factors, results)


@pytest.mark.parametrize(("burnout", "engagement", "state"), [
    (33, 50, State.GOOD), (33, 49.9, State.MIXED),
    (34, 50, State.MIXED), (66, 49.9, State.POOR),
    (67, 50, State.POOR), (100, 0, State.POOR)])
def test_state_by_scales(burnout, engagement, state):
    result = conclusion(burnout, engagement)
    assert (result.state, result.agreement) == (state, TextAgreement.NONE)


def test_wish_to_leave_is_not_a_part_of_the_state():
    for burnout, engagement in itertools.product((0, 50, 100), (25, 75)):
        assert conclusion(burnout, engagement, 0).state is conclusion(
            burnout, engagement, 100).state


@pytest.mark.parametrize(("burnout", "text", "state", "agreement", "review"), [
    (0, None, State.GOOD, TextAgreement.NONE, False),
    (0, "Працюю над проєктом.", State.GOOD, TextAgreement.NONE, False),
    (0, GOOD, State.GOOD, TextAgreement.CONFIRMS, False),
    (100, BAD, State.POOR, TextAgreement.CONFIRMS, False),
    (0, BAD, State.GOOD, TextAgreement.CONTRADICTS, False),
    (100, GOOD, State.POOR, TextAgreement.CONTRADICTS, False),
    (50, BAD, State.MIXED, TextAgreement.NONE, False),
    (None, GOOD, State.GOOD, TextAgreement.ONLY_TEXT, True),
    (None, BAD, State.POOR, TextAgreement.ONLY_TEXT, True),
    (None, "Робота цікава, але інколи важко.", State.MIXED, TextAgreement.ONLY_TEXT, True),
    (None, "Мы очень устали.", State.UNKNOWN, TextAgreement.NONE, True),
    (None, None, State.UNKNOWN, TextAgreement.NONE, False),
])
def test_text_confirms_or_contradicts_but_does_not_average(burnout, text, state, agreement,
                                                           review):
    result = conclusion(burnout, **({"OPEN_8": text} if text else {}))
    assert (result.state, result.agreement, result.needs_review) == (state, agreement, review)


def test_past_answers_do_not_decide_the_current_state():
    assert conclusion(None, OPEN_1=BAD, OPEN_4=BAD).state is State.UNKNOWN


def test_related_factors():
    texts = {"OPEN_4": "Постійні переробки. Немає балансу.", "OPEN_2": "Зарплата низька.",
             "B7_Q5_COMMENT": "Не бачу перспектив.", "OPEN_8": "Бракує ресурсів."}
    calm = conclusion(0, 75, 0, {"B7_Q5": ["team"]}, **texts)
    assert calm.burnout_related == calm.intent_related == ()
    result = conclusion(50, 75, 50, {"B7_Q4": ["workload"], "B7_Q5": ["team"]}, **texts)
    assert result.burnout_related == (
        RelatedFactor("workload", (FactorSource.MENTION,), past=True),
        RelatedFactor("lack_resources", (FactorSource.TEXT,), past=False),
        RelatedFactor("work_life_balance", (), past=True))
    assert result.intent_related == (
        RelatedFactor("team", (FactorSource.MAIN,), past=False),
        RelatedFactor("compensation", (), past=True),
        RelatedFactor("no_career", (FactorSource.TEXT,), past=False))


def test_profile_has_a_conclusion_and_texts_do_not_change_indices(db, settings):
    world = World(db, settings)
    world.answer("S1", "A", "x", burnout=100)
    before = world.save().employee_profile(HR, "E-x").periods[0]
    assert before.conclusion.state is State.POOR
    world.text("S1", "x", OPEN_8="Почуваюся добре. Зарплата низька.", OPEN_4="Часті переробки.")
    after = world.save().employee_profile(HR, "E-x").periods[0]
    assert after.indices == before.indices
    assert [r.code for r in after.conclusion.burnout_related] == ["workload"]
    assert after.factors["compensation"] == {FactorSource.TEXT}

    answers = world.service.employee_answers(HR, "E-x", include_text=True).periods[0].answers
    analysed = {a.question_code: a.analysis for a in answers if a.analysis}
    assert set(analysed) == {"OPEN_8", "OPEN_4"}
    assert analysed["OPEN_4"].key_phrases == ("переробки",)
    plain = world.service.employee_answers(HR, "E-x").periods[0].answers
    assert not any(a.analysis for a in plain)
    world.session.close()
