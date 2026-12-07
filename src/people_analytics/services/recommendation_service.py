"""Recommendations picked from the library for what a report shows (TZ §11).

The rules only see a finished ``GroupReport`` or ``EmployeePeriod``. A manager therefore cannot
get advice based on anything that the manager's own report hides.
"""

from __future__ import annotations

import enum
from collections.abc import Iterable
from dataclasses import dataclass

from people_analytics.presentation import ORIGIN_LABELS, pct
from people_analytics.security.access_control import (
    Permission,
    Principal,
    SuppressedResult,
    require,
)
from people_analytics.services.aggregation import FactorStat, GroupReport
from people_analytics.services.analytics_service import (
    NO_FILTERS,
    AnalyticsService,
    EmployeePeriod,
    GroupFilters,
    NotFoundError,
)
from people_analytics.services.recommendation_config import Bounds, Library, Theme, get_library
from people_analytics.services.risk_service import FactorSource

HIGH_LEVELS = ("high", "critical")


class Priority(enum.StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


PRIORITY_LABELS = {Priority.HIGH: "високий", Priority.MEDIUM: "середній",
                   Priority.LOW: "помірний"}


@dataclass(frozen=True)
class Advice:
    """All fields of TZ §11.4."""

    theme: str
    title: str
    factor: str | None  # the leading factor; None for the wish to leave
    problem: str
    data_basis: str
    action: str
    expected_result: str
    responsible_role: str
    timeframe: str
    verification: str
    priority: Priority
    score: float  # for the order only, never shown
    metrics: tuple[str, ...]
    note: str | None


def group_advice(report: GroupReport, library: Library | None = None) -> tuple[Advice, ...]:
    """Advice for factors that concern enough respondents, the most important first."""
    library = library or get_library()
    found = []
    for code, theme in library.themes.items():
        if theme.risk_index:
            hit = _high_risk(report, theme.risk_index, library)
        else:
            hit = _factors(report, theme, library)
        if hit is None:
            continue
        floor, frequency, confidence, factor, basis = hit
        level = library.share_bounds.index(floor)
        summary = report.indices.get(theme.index) if theme.index else None
        severity = _severity(summary.value if summary else None,
                             summary.direction if summary else "", library)
        if summary and summary.value is not None:
            basis += f" {summary.title}: {pct(summary.value)}."
        found.append(_advice(
            code, theme, factor, basis, theme.actions[level],
            library.roles.hr if theme.hr_only else library.roles.levels[level],
            library.timeframes.levels[level], severity * frequency * confidence,
            library.priority.bounds["group"], {c: s.title for c, s in report.indices.items()}))
    return _top(found, library.limits["group"])


def employee_advice(period: EmployeePeriod, library: Library | None = None) -> tuple[Advice, ...]:
    """Advice for a talk with one employee. Only current factors, for HR only."""
    library = library or get_library()
    rules = library.priority
    found = []
    for code, theme in library.themes.items():
        index = period.indices.get(theme.index) if theme.index else None
        if theme.risk_index:
            risk = period.indices.get(theme.risk_index)
            if risk is None or risk.level not in HIGH_LEVELS:
                continue
            factor, frequency, confidence = None, 1.0, 1.0
            basis = f"{risk.title}: {pct(risk.value)}, високий рівень."
        else:
            own = [f for f in theme.factors if f in period.factors]
            if not own:
                continue
            factor = own[0]
            sources = frozenset().union(*(period.factors[f] for f in own))
            kind = ("main" if FactorSource.MAIN in sources
                    else "several" if len(sources) > 1 else "single")
            frequency = rules.employee_frequency[kind]
            confidence = rules.text_only_confidence if sources == {FactorSource.TEXT} else 1.0
            origins = ", ".join(ORIGIN_LABELS[s] for s in FactorSource if s in sources)
            basis = origins[0].upper() + origins[1:] + "."
            if index and index.value is not None:
                basis += f" {index.title}: {pct(index.value)}."
        severity = _severity(index.value if index else None, index.direction if index else "",
                             library)
        found.append(_advice(
            code, theme, factor, basis, theme.employee, library.roles.hr,
            library.timeframes.employee, severity * frequency * confidence,
            rules.bounds["employee"], {c: i.title for c, i in period.indices.items()}))
    return _top(found, library.limits["employee"])


# --------------------------------------------------------------------------- rules

Hit = tuple[float, float, float, str | None, str]  # floor, frequency, confidence, factor, basis


def _factors(report: GroupReport, theme: Theme, library: Library) -> Hit | None:
    """Related factors often come from the same answers, so the most frequent one decides."""
    own = [f for f in report.factors if f.code in theme.factors and f.floor]
    if not own:
        return None
    lead = own[0]  # the report is ordered by frequency
    if lead.share is None or lead.count is None:
        basis = f"{_about(own)} більшості респондентів."
        return lead.floor, lead.floor / 100, 1.0, lead.code, basis
    confidence = 1 - (1 - library.priority.text_only_confidence) * lead.text_only / lead.count
    basis = f"{_about(own)} {pct(lead.share)} респондентів ({lead.count} з {lead.base})."
    return lead.floor, lead.share / 100, confidence, lead.code, basis


def _about(factors: list[FactorStat]) -> str:
    also = f" (також «{'», «'.join(f.label for f in factors[1:])}»)" if factors[1:] else ""
    return f"Фактор «{factors[0].label}»{also} стосується"


def _high_risk(report: GroupReport, code: str, library: Library) -> Hit | None:
    summary = report.indices.get(code)
    if summary is None or not summary.distribution:
        return None  # hidden from this reader or too few answers
    count = sum(v.count for v in summary.distribution if v.code in HIGH_LEVELS)
    base = sum(v.count for v in summary.distribution)
    share = count / base * 100 if base else 0.0
    floor = max((b for b in library.share_bounds if share >= b), default=None)
    if floor is None:
        return None
    return floor, share / 100, 1.0, None, (
        f"Високий рівень мають {pct(share)} респондентів ({count} з {base}).")


def _severity(value: float | None, direction: str, library: Library) -> float:
    if value is None:
        return library.priority.no_index_severity
    return (100 - value if direction == "higher_is_better" else value) / 100


def _advice(code: str, theme: Theme, factor: str | None, basis: str, action: str, role: str,
            timeframe: str, score: float, bounds: Bounds, titles: dict[str, str]) -> Advice:
    score = round(score, 6)  # so that 0.8 × 0.5 reaches the bound 0.4
    priority = (Priority.HIGH if score >= bounds.high
                else Priority.MEDIUM if score >= bounds.medium else Priority.LOW)
    names = ", ".join(f"«{titles.get(m, m)}»" for m in theme.metrics)
    rarely = "" if theme.risk_index else " Фактор згадують рідше."
    return Advice(
        code, theme.title, factor, theme.problem, basis, action,
        f"Покращення показника {names}.{rarely}", role, timeframe,
        f"Порівняти показник {names} у наступному опитуванні; помітною вважається зміна понад "
        "5 в. п.", priority, score, theme.metrics, theme.note)


def _top(advice: Iterable[Advice], limit: int) -> tuple[Advice, ...]:
    return tuple(sorted(advice, key=lambda a: -a.score)[:limit])


# --------------------------------------------------------------------------- access


class RecommendationService:
    def __init__(self, analytics: AnalyticsService):
        self.analytics = analytics

    def group(self, principal: Principal, survey_id: int, team_id: int | None = None, *,
              compare_to: int | None = None, filters: GroupFilters = NO_FILTERS,
              anonymous: bool = False) -> tuple[Advice, ...] | SuppressedResult:
        """Advice for a team or, without ``team_id``, for the organisation."""
        self._authorize(principal, team_id)
        if team_id is None:
            report = self.analytics.organization_report(
                principal, survey_id, compare_to=compare_to, filters=filters).summary
        else:
            report = self.analytics.team_report(principal, team_id, survey_id,
                                                compare_to=compare_to, filters=filters,
                                                anonymous=anonymous)
        return report if isinstance(report, SuppressedResult) else group_advice(report)

    def employee(self, principal: Principal, pseudonymous_id: str,
                 survey_id: int) -> tuple[Advice, ...]:
        self._authorize(principal, pseudonymous_id)
        profile = self.analytics.employee_profile(principal, pseudonymous_id)
        period = next((p for p in profile.periods if p.survey.id == survey_id), None)
        if period is None:
            raise NotFoundError("Працівник не проходив вибране опитування.")
        return employee_advice(period)

    def _authorize(self, principal: Principal, target_id: object) -> None:
        with self.analytics.access(principal, "recommendations", target_id):
            require(principal, Permission.VIEW_RECOMMENDATIONS)
