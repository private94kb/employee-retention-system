"""Group aggregates of one survey and their comparison with another one. No database.

Nothing here returns employee ids. ``strict`` is the mode for readers without access to
individual data (managers): small cells are hidden as well, because «high risk: 1» in a team of
six points at a person even though the team itself passes the anonymity threshold (TZ §1.3).
The same holds for a factor of *almost everybody*, so its exact share is replaced by «majority».
Open answers never influence strict results: comparing periods would otherwise tell how many
people wrote about something.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from people_analytics.db.base import MetricStatus
from people_analytics.methodology import Methodology
from people_analytics.security.access_control import count_respondents, is_suppressed
from people_analytics.services.dynamics_service import (
    Change,
    Reason,
    compare,
    composition_change,
)
from people_analytics.services.metrics_service import PRECISION, IndexValue
from people_analytics.services.risk_service import (
    FactorMap,
    FactorSource,
    is_high_risk,
    is_problem,
    submission_factors,
)

# --------------------------------------------------------------------------- input


@dataclass(frozen=True)
class SurveyInfo:
    id: int
    code: str
    name: str
    survey_date: date
    is_demo: bool
    methodology_version: str


@dataclass(frozen=True)
class Respondent:
    """One questionnaire; internal, never returned to the caller of a service."""

    employee_id: int
    submission_id: int
    submitted_at: date
    team_id: int
    position: str | None
    job_level: str | None
    tenure_years: float | None
    indices: Mapping[str, IndexValue]
    choices: Mapping[str, tuple[str, ...]]
    # Confident factors of open answers about the present, and the dictionaries that found them.
    text_factors: frozenset[str] = frozenset()
    text_versions: frozenset[str] = frozenset()

    def value(self, index_code: str) -> float | None:
        index = self.indices.get(index_code)
        return index.value if index else None


@dataclass(frozen=True)
class Group:
    """Respondents of one survey after filters; ``total`` is their number before filters."""

    survey: SurveyInfo
    methodology: Methodology
    respondents: tuple[Respondent, ...]
    total: int
    min_size: int
    text_questions: frozenset[str] = frozenset()  # open questions about the present it contains

    @property
    def n(self) -> int:
        return count_respondents(r.employee_id for r in self.respondents)

    @property
    def suppressed(self) -> bool:
        return is_suppressed(self.n, self.min_size, total=self.total)


# --------------------------------------------------------------------------- output


@dataclass(frozen=True)
class LevelShare:
    code: str
    label: str
    color: str
    count: int
    share: float  # % of respondents with a valid index


@dataclass(frozen=True)
class IndexSummary:
    """Mean of an index. ``value`` is ``None`` if too few respondents have a valid index."""

    code: str
    title: str
    direction: str
    value: float | None
    n_valid: int | None
    n_unreliable: int | None  # of them computed from incomplete domains
    is_problem: bool
    preliminary: bool
    note: str
    change: Change | None
    # Risk indices only.
    level: str | None = None
    level_label: str | None = None
    distribution: tuple[LevelShare, ...] | None = None
    distribution_hidden: bool = False
    high_share_change: Change | None = None


@dataclass(frozen=True)
class FactorStat:
    """``count`` and ``share`` are ``None`` if exact numbers would describe nearly everybody."""

    code: str
    label: str
    count: int | None
    base: int
    share: float | None  # % of respondents
    by_source: Mapping[FactorSource, int] | None  # None in strict mode
    change: Change | None = None
    floor: float = 0.0  # the highest of ``share_bounds`` that the share reaches
    text_only: int = 0  # people for whom only an open answer names the factor

    @property
    def majority(self) -> bool:
        return self.share is None


@dataclass(frozen=True)
class GroupReport:
    survey: SurveyInfo
    previous: SurveyInfo | None
    n: int
    previous_n: int | None  # None if there is no previous period or it is suppressed
    coverage: float | None  # % of known staff; None if there is nothing to compare with
    previous_coverage: float | None
    composition_change: float | None  # % of changed respondents
    indices: Mapping[str, IndexSummary]
    problem_areas: tuple[str, ...]  # index codes, the most pronounced first
    factors: tuple[FactorStat, ...]  # the most frequent first
    small_factors_hidden: bool
    factors_hidden: bool  # the group is so small that any visible factor describes everybody
    factors_compared_without_texts: bool  # the periods had different open questions
    warnings: tuple[Reason, ...]


# --------------------------------------------------------------------------- one period


def percent(part: int, whole: int) -> float:
    return round(part / whole * 100, PRECISION) if whole else 0.0


def count_factors(maps: Iterable[FactorMap]) -> dict[str, Counter[FactorSource | None]]:
    """Factor → respondents per source; key ``None`` counts each respondent once."""
    counts: dict[str, Counter[FactorSource | None]] = {}
    for factors in maps:
        for code, sources in factors.items():
            counts.setdefault(code, Counter()).update([None, *sources])
    return counts


def factor_stats(
    methodology: Methodology,
    maps: Iterable[FactorMap],
    *,
    min_count: int = 1,
    with_sources: bool = True,
    change: Callable[[str, float], Change | None] = lambda code, share: None,
    share_bounds: Sequence[float] = (),
    min_others: int = 0,
) -> tuple[FactorStat, ...]:
    """Frequencies of factors; each element of ``maps`` is one person.

    Exact numbers are hidden if fewer than ``min_others`` people do *not* have the factor.
    """
    maps = list(maps)
    counts = count_factors(maps)
    stats = []
    for code, factor in methodology.factors.items():
        count = counts[code][None] if code in counts else 0
        if count < min_count:
            continue
        share = percent(count, len(maps))
        floor = max((b for b in share_bounds if share >= b), default=0.0)
        if len(maps) - count < min_others:
            stats.append(FactorStat(code, factor.label, None, len(maps), None, None, floor=floor))
            continue
        sources = {s: counts[code][s] for s in FactorSource} if with_sources else None
        text_only = sum(m.get(code) == {FactorSource.TEXT} for m in maps)
        stats.append(FactorStat(code, factor.label, count, len(maps), share, sources,
                                change(code, share), floor, text_only))
    # Stable: catalogue order for ties and, within a level, for hidden numbers.
    return tuple(sorted(stats, key=lambda s: (s.count is not None, -(s.count or s.floor))))


class _Period:
    """Publishable numbers of one period; hidden ones are ``None``."""

    def __init__(self, group: Group, strict: bool):
        self.group, self.strict = group, strict
        self.valid = {code: [r for r in group.respondents if r.value(code) is not None]
                      for code in group.methodology.indices}

    def mean(self, code: str) -> float | None:
        rows = self.valid.get(code, [])
        if len(rows) < self.group.min_size:
            return None
        return round(sum(r.value(code) or 0.0 for r in rows) / len(rows), PRECISION)

    def distribution(self, code: str) -> tuple[LevelShare, ...] | None:
        rows = self.valid.get(code, [])
        if len(rows) < self.group.min_size:
            return None
        m = self.group.methodology
        counts = Counter(level.code for r in rows if (level := m.risk_level(r.value(code))))
        # One common level would tell the risk of every member, a small cell — of a few.
        if self.strict and (len(counts) < 2 or min(counts.values()) < self.group.min_size):
            return None
        return tuple(LevelShare(lvl.code, lvl.label, lvl.color, counts[lvl.code],
                                percent(counts[lvl.code], len(rows)))
                     for lvl in m.enabled_risk_levels)

    def high_share(self, code: str) -> float | None:
        if self.distribution(code) is None:
            return None
        rows = self.valid[code]
        return percent(sum(is_high_risk(self.group.methodology, r.value(code)) for r in rows),
                       len(rows))

    def hidden_distributions(self) -> set[str]:
        return {code for code, index in self.group.methodology.indices.items()
                if index.risk and self.distribution(code) is None}

    def factor_maps(self, exclude: set[str], *, texts: bool) -> list[FactorMap]:
        return [submission_factors(self.group.methodology, r.indices, r.choices,
                                   exclude_indices=exclude,
                                   text_factors=r.text_factors if texts else ())
                for r in self.group.respondents]


# --------------------------------------------------------------------------- report


def build_report(
    current: Group,
    previous: Group | None,
    *,
    strict: bool,
    coverage: float | None = None,
    previous_coverage: float | None = None,
    share_bounds: Sequence[float] = (),
) -> GroupReport:
    """Report for a group that has already passed the anonymity guard."""
    if current.suppressed:
        raise ValueError("Агрегати малої групи не можна розраховувати.")
    m = current.methodology
    now = _Period(current, strict)
    # A suppressed previous period must not leak even a single number.
    before = _Period(previous, strict) if previous and not previous.suppressed else None

    blocked: list[Reason] = []
    changed: float | None = None
    if previous and before is None:
        blocked.append(Reason.SMALL_SAMPLE)
    elif previous:
        changed = composition_change([r.employee_id for r in previous.respondents],
                                     [r.employee_id for r in current.respondents])
        if changed > m.dynamics.max_composition_change:
            blocked.append(Reason.COMPOSITION_CHANGED)

    def change(value: float | None, old: float | None, direction: str, *,
               comparable: bool) -> Change | None:
        if value is None:
            return None
        reasons = list(blocked)
        if previous and not comparable:
            reasons.insert(0, Reason.METHODOLOGY_CHANGED)
        if before and old is None and not reasons:
            reasons.append(Reason.SMALL_SAMPLE)
        return compare(value, old, direction, m.dynamics, blocked=reasons)

    old_m = previous.methodology if previous else m
    indices: dict[str, IndexSummary] = {}
    for code, index in m.indices.items():
        value = now.mean(code)
        same = same_formula(code, m, old_m)
        rows = now.valid[code]
        risk: dict[str, Any] = {}
        if index.risk and value is not None:
            level = m.risk_level(value)
            assert level is not None
            distribution = now.distribution(code)
            risk = {
                "level": level.code, "level_label": level.label, "distribution": distribution,
                "distribution_hidden": distribution is None,
                "high_share_change": change(
                    now.high_share(code), before.high_share(code) if before else None,
                    "lower_is_better", comparable=same and m.risk_levels == old_m.risk_levels),
            }
        unreliable = sum(r.indices[code].status is MetricStatus.UNRELIABLE for r in rows)
        indices[code] = IndexSummary(
            code=code, title=index.title, direction=index.direction, value=value,
            n_valid=None if value is None else len(rows),
            n_unreliable=None if value is None else unreliable,
            is_problem=is_problem(m, code, value), preliminary=index.preliminary,
            note=index.note,
            change=change(value, before.mean(code) if before else None, index.direction,
                          comparable=same),
            **risk)

    # «Emotional exhaustion» counts people with high burnout, so it would reveal a distribution
    # hidden above. The same exclusion applies to both periods to keep them comparable.
    exclude: set[str] = set()
    if strict:
        exclude = now.hidden_distributions() | (before.hidden_distributions() if before else set())
    same_texts = before is None or previous is None or _same_texts(current, previous)
    texts = not strict and same_texts  # whether the comparison includes open answers
    now_maps = now.factor_maps(exclude, texts=not strict)
    compared = count_factors(now.factor_maps(exclude, texts=texts))
    old_maps = before.factor_maps(exclude, texts=texts) if before else []
    old_counts = count_factors(old_maps)
    factors_comparable = _factor_rules(m) == _factor_rules(old_m)
    min_count = current.min_size if strict else 1

    def factor_change(code: str, share: float) -> Change | None:
        count = old_counts[code][None] if code in old_counts else 0
        if not same_texts and not strict:
            share = percent(compared[code][None] if code in compared else 0, len(now_maps))
            if not share and not count:
                return None  # known only from texts that the other period does not have
        if strict and before and len(old_maps) - count < min_count:
            return None  # the old share is hidden as well
        hidden = before is None or (strict and count < min_count)
        return change(share, None if hidden else percent(count, len(old_maps)),
                      "lower_is_better", comparable=factors_comparable)

    # With the smallest allowed group «at least min_size people» would mean «everybody».
    factors_hidden = strict and len(now_maps) <= current.min_size

    return GroupReport(
        survey=current.survey,
        previous=previous.survey if previous else None,
        n=current.n,
        previous_n=previous.n if previous and before else None,
        coverage=coverage,
        previous_coverage=previous_coverage if before else None,
        composition_change=None if changed is None else round(changed * 100, PRECISION),
        indices=indices,
        problem_areas=_problem_areas(m, indices),
        factors=() if factors_hidden else factor_stats(
            m, now_maps, min_count=min_count, with_sources=not strict, change=factor_change,
            share_bounds=share_bounds, min_others=current.min_size if strict else 0),
        small_factors_hidden=strict,
        factors_hidden=factors_hidden,
        factors_compared_without_texts=not strict and not same_texts,
        warnings=tuple(blocked),
    )


def same_formula(code: str, m: Methodology, other: Methodology) -> bool:
    """An index is comparable only if its items, scales and formula are equal (TZ §8.5)."""
    if m is other:
        return True
    return code in other.indices and m.item_set_hash(code) == other.item_set_hash(code)


def _factor_rules(m: Methodology) -> tuple[Any, ...]:
    """Everything that decides whether a factor is reported, except for open answers."""
    return (tuple((code, m.item_set_hash(code)) for code in sorted(m.index_factor_map)),
            tuple(sorted((q.id, repr(q.signature())) for q in m.questions.values()
                         if q.scale.type == "multi_choice")),
            m.problem_threshold, m.risk_levels, tuple(sorted(m.index_factor_map.items())))


def _same_texts(a: Group, b: Group) -> bool:
    """Open answers are comparable if the questions and the dictionary are the same."""
    versions = {v for group in (a, b) for r in group.respondents for v in r.text_versions}
    return a.text_questions == b.text_questions and len(versions) <= 1


def _problem_areas(m: Methodology, indices: Mapping[str, IndexSummary]) -> tuple[str, ...]:
    """Problem domains (not the composite index), the worst first on a common 0–100 scale."""

    def goodness(code: str) -> float:
        value = indices[code].value
        assert value is not None
        return value if indices[code].direction == "higher_is_better" else 100 - value

    return tuple(sorted((code for code, s in indices.items()
                         if s.is_problem and m.indices[code].kind != "composite"), key=goodness))
