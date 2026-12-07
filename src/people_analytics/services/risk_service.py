"""Rule-based risk levels and risk factors (TZ §7.6, §9.1).

Levels describe the *current* answers. They are neither a forecast of actual attrition (TZ §7.5)
nor a diagnosis (TZ §5.7). A factor marks a problem area, not a proven cause or somebody's fault.
"""

from __future__ import annotations

import enum
from collections.abc import Iterable, Mapping

from people_analytics.methodology import Methodology
from people_analytics.services.metrics_service import IndexValue


class FactorSource(enum.StrEnum):
    INDEX = "index"  # a low domain index or a high risk index
    MENTION = "mention"  # one of several options chosen by the employee (B7_Q4)
    MAIN = "main"  # the single most important factor named by the employee (B7_Q5)
    TEXT = "text"  # named in an open answer about the present, found by the dictionary


FactorMap = dict[str, frozenset[FactorSource]]


def is_high_risk(methodology: Methodology, value: float | None) -> bool:
    """Level «high» or above it (if «critical» is enabled)."""
    level = methodology.risk_level(value)
    if level is None:
        return False
    levels = methodology.enabled_risk_levels
    high = next((lvl for lvl in levels if lvl.code == "high"),
                max(levels, key=lambda lvl: lvl.min))
    return level.min >= high.min


def is_problem(methodology: Methodology, index_code: str, value: float | None) -> bool:
    """High risk for a risk index, below ``problem_threshold`` for a satisfaction index."""
    if value is None:
        return False
    if methodology.indices[index_code].risk:
        return is_high_risk(methodology, value)
    if methodology.indices[index_code].direction == "lower_is_better":
        return value > 100 - methodology.problem_threshold
    return value < methodology.problem_threshold


def submission_factors(methodology: Methodology, indices: Mapping[str, IndexValue],
                       choices: Mapping[str, Iterable[str]], *,
                       exclude_indices: Iterable[str] = (),
                       text_factors: Iterable[str] = ()) -> FactorMap:
    """Factors of one questionnaire with the reasons why each was reported.

    ``choices`` maps multi-choice question ids to chosen option codes. ``exclude_indices`` drops
    factors derived from given indices (they would be circular or disclose a hidden value).
    """
    found: dict[str, set[FactorSource]] = {}
    excluded = set(exclude_indices)
    for code, factors in methodology.index_factor_map.items():
        index = indices.get(code)
        if code not in excluded and index and is_problem(methodology, code, index.value):
            for factor in factors:
                found.setdefault(factor, set()).add(FactorSource.INDEX)
    for question_id, codes in choices.items():
        single = methodology.question(question_id).choice_limit == 1
        for factor in methodology.choice_factors(question_id, codes):
            found.setdefault(factor, set()).add(
                FactorSource.MAIN if single else FactorSource.MENTION)
    for factor in text_factors:
        found.setdefault(factor, set()).add(FactorSource.TEXT)
    return {code: frozenset(found[code]) for code in methodology.factors if code in found}
