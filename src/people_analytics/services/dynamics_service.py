"""Change between two periods and its colour (TZ §8). Pure functions, no database."""

from __future__ import annotations

import enum
from collections.abc import Collection, Hashable
from dataclasses import dataclass

from people_analytics.methodology import DynamicsConfig
from people_analytics.services.metrics_service import PRECISION


class Trend(enum.StrEnum):
    IMPROVED = "improved"
    WORSENED = "worsened"
    STABLE = "stable"


class Reason(enum.StrEnum):
    """Why there is no change, or why it should be read with care."""

    NO_PREVIOUS = "no_previous"
    NO_CURRENT = "no_current"
    METHODOLOGY_CHANGED = "methodology_changed"
    SMALL_SAMPLE = "small_sample"
    COMPOSITION_CHANGED = "composition_changed"
    UNRELIABLE = "unreliable"  # only a warning, the comparison is still shown


TREND_LABELS = {
    Trend.IMPROVED: "Покращення",
    Trend.WORSENED: "Погіршення",
    Trend.STABLE: "Без суттєвих змін",
}
REASON_MESSAGES = {
    Reason.NO_CURRENT: "Недостатньо даних за поточний період.",
    Reason.METHODOLOGY_CHANGED:
        "Порівняння неможливе: змінилися методика, питання або шкала показника.",
    Reason.SMALL_SAMPLE: "Порівняння неможливе: замало відповідей в одному з періодів.",
    Reason.COMPOSITION_CHANGED:
        "Порівняння неможливе: склад респондентів змінився занадто сильно.",
    Reason.UNRELIABLE: "Показник розраховано за неповними даними, зміна може бути неточною.",
}


@dataclass(frozen=True)
class Change:
    """``delta`` is in percentage points; ``trend`` and ``color`` are set iff it is."""

    current: float | None
    previous: float | None
    label: str
    delta: float | None = None
    trend: Trend | None = None
    color: str | None = None
    reasons: tuple[Reason, ...] = ()

    @property
    def messages(self) -> tuple[str, ...]:
        return tuple(REASON_MESSAGES.get(r, self.label) for r in self.reasons)


def classify(delta: float, direction: str, threshold: float) -> Trend:
    """Trend by the *useful* change; exactly ±threshold is still stable."""
    useful = delta if direction == "higher_is_better" else -delta
    if useful > threshold:
        return Trend.IMPROVED
    return Trend.WORSENED if useful < -threshold else Trend.STABLE


def compare(current: float | None, previous: float | None, direction: str,
            config: DynamicsConfig, *, blocked: Collection[Reason] = (),
            warnings: Collection[Reason] = ()) -> Change:
    """Compare two values; with any ``blocked`` reason no change or colour is given (TZ §8.5)."""
    if blocked:
        reasons = tuple(blocked)
        return Change(current, previous, REASON_MESSAGES[reasons[0]], reasons=reasons)
    if previous is None:
        return Change(current, None, config.no_previous_label, reasons=(Reason.NO_PREVIOUS,))
    if current is None:
        return Change(None, previous, REASON_MESSAGES[Reason.NO_CURRENT],
                      reasons=(Reason.NO_CURRENT,))
    delta = round(current - previous, PRECISION)
    trend = classify(delta, direction, config.threshold_pp)
    return Change(current, previous, TREND_LABELS[trend], delta, trend, config.colors[trend],
                  tuple(warnings))


def composition_change(previous: Collection[Hashable], current: Collection[Hashable]) -> float:
    """Share of changed respondents: ``1 − common / larger wave`` (assumption A5)."""
    before, after = set(previous), set(current)
    larger = max(len(before), len(after))
    return 1 - len(before & after) / larger if larger else 0.0
