"""Conclusion about one employee: current state and factors related to the risks. No database.

For HR only. The state describes answers; it is neither a diagnosis nor a judgement of a person.
The wish to leave is shown next to it and is deliberately not a part of it: somebody may feel well
and still plan to leave. If the text and the scales disagree, both are shown, nothing is averaged.
"""

from __future__ import annotations

import enum
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from people_analytics.methodology import Methodology
from people_analytics.services.metrics_service import IndexValue
from people_analytics.services.nlp_service import Sentiment, TextResult
from people_analytics.services.risk_service import (
    FactorMap,
    FactorSource,
    is_high_risk,
    is_problem,
)

STATE_QUESTION = "OPEN_8"
LEAVE_COMMENT = "B7_Q5_COMMENT"
BURNOUT_FACTORS = ("workload", "lack_resources", "work_life_balance")
PAST_BURNOUT_QUESTIONS = ("OPEN_4",)
PAST_LEAVE_QUESTIONS = ("OPEN_1", "OPEN_2", "OPEN_6")


class State(enum.StrEnum):
    GOOD = "good"
    MIXED = "mixed"
    POOR = "poor"
    UNKNOWN = "unknown"


class TextAgreement(enum.StrEnum):
    NONE = "none"  # no text, or it says neither yes nor no
    CONFIRMS = "confirms"
    CONTRADICTS = "contradicts"
    ONLY_TEXT = "only_text"  # not enough scale answers


TEXT_STATES = {Sentiment.POSITIVE: State.GOOD, Sentiment.NEGATIVE: State.POOR,
               Sentiment.MIXED: State.MIXED}


@dataclass(frozen=True)
class RelatedFactor:
    code: str
    sources: tuple[FactorSource, ...]  # where the present answers name it
    past: bool  # named in an answer about a past situation


@dataclass(frozen=True)
class Conclusion:
    state: State
    agreement: TextAgreement
    needs_review: bool
    burnout_related: tuple[RelatedFactor, ...]
    intent_related: tuple[RelatedFactor, ...]


def conclude(methodology: Methodology, indices: Mapping[str, IndexValue], factors: FactorMap,
             texts: Mapping[str, TextResult | None]) -> Conclusion:
    """``factors``: current factors of the questionnaire; ``texts``: question → analysis."""
    text = texts.get(STATE_QUESTION)
    told = TEXT_STATES.get(text.sentiment) if text and text.sentiment else None
    state = _scale_state(methodology, indices)
    agreement = TextAgreement.NONE
    if state is State.UNKNOWN and told:
        state, agreement = told, TextAgreement.ONLY_TEXT
    elif told is state:
        agreement = TextAgreement.CONFIRMS
    elif {told, state} == {State.GOOD, State.POOR}:
        agreement = TextAgreement.CONTRADICTS

    burnout: tuple[RelatedFactor, ...] = ()
    if _elevated(methodology, "burnout", indices):
        burnout = _related(
            methodology, {c: s for c, s in factors.items() if c in BURNOUT_FACTORS},
            _named(texts, PAST_BURNOUT_QUESTIONS))
    intent: tuple[RelatedFactor, ...] = ()
    if _elevated(methodology, "attrition_intent", indices):
        comment = _named(texts, (LEAVE_COMMENT,))
        present = {code: frozenset({*({FactorSource.MAIN} & sources),
                                    *({FactorSource.TEXT} if code in comment else ())})
                   for code, sources in factors.items()}
        intent = _related(methodology, present, _named(texts, PAST_LEAVE_QUESTIONS))
    return Conclusion(state, agreement,
                      agreement is TextAgreement.ONLY_TEXT or bool(text and text.needs_review),
                      burnout, intent)


def _value(indices: Mapping[str, IndexValue], code: str) -> float | None:
    return indices[code].value if code in indices else None


def _scale_state(m: Methodology, indices: Mapping[str, IndexValue]) -> State:
    burnout, engagement = _value(indices, "burnout"), _value(indices, "engagement")
    if burnout is None or engagement is None:
        return State.UNKNOWN
    low_engagement = is_problem(m, "engagement", engagement)
    if is_high_risk(m, burnout):
        return State.POOR
    if _elevated(m, "burnout", indices):
        return State.POOR if low_engagement else State.MIXED
    return State.MIXED if low_engagement else State.GOOD


def _elevated(m: Methodology, code: str, indices: Mapping[str, IndexValue]) -> bool:
    """Above the lowest risk level."""
    level = m.risk_level(_value(indices, code))
    return level is not None and level.min > min(v.min for v in m.enabled_risk_levels)


def _named(texts: Mapping[str, TextResult | None], questions: Iterable[str]) -> set[str]:
    return {factor for q in questions if (result := texts.get(q))
            for factor in result.confident_factors}


def _related(m: Methodology, present: FactorMap, past: set[str]) -> tuple[RelatedFactor, ...]:
    return tuple(
        RelatedFactor(code, tuple(s for s in FactorSource if s in present.get(code, ())),
                      code in past)
        for code in m.factors if present.get(code) or code in past)
