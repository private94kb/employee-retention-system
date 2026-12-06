"""Stage 4: change between periods, colours and comparability (TZ §8, §20.3)."""

from __future__ import annotations

import pytest

from people_analytics.methodology import load_methodology
from people_analytics.services.dynamics_service import (
    Reason,
    Trend,
    compare,
    composition_change,
)

CONFIG = load_methodology().dynamics
UP, DOWN = "higher_is_better", "lower_is_better"


@pytest.mark.parametrize(("previous", "current", "direction", "delta", "color"), [
    (84, 63, UP, -21, "red"),
    (35, 85, UP, 50, "green"),
    (70, 73, UP, 3, "yellow"),
    (70, 66, UP, -4, "yellow"),
    (80, 40, DOWN, -40, "green"),
    (40, 80, DOWN, 40, "red"),
    # TZ §8.3 calls this example red, but its own ±5 rule and §20.3 make it yellow
    # (confirmed by the user for stage 4).
    (70, 73, DOWN, 3, "yellow"),
    (70, 66, DOWN, -4, "yellow"),
    # Exactly ±5 is still a neutral change, anything beyond is not.
    (70, 75, UP, 5, "yellow"),
    (70, 65, UP, -5, "yellow"),
    (70, 75, DOWN, 5, "yellow"),
    (70, 65, DOWN, -5, "yellow"),
    (70, 75.01, UP, 5.01, "green"),
    (70, 64.99, UP, -5.01, "red"),
    (70, 75.01, DOWN, 5.01, "red"),
    (70, 64.99, DOWN, -5.01, "green"),
    (0.1, 5.1, UP, 5, "yellow"),
    (64.1, 69.1, UP, 5, "yellow"),  # 5.000000000000007 in binary floating point
    (70, 70, UP, 0, "yellow"),
])
def test_color(previous, current, direction, delta, color):
    change = compare(current, previous, direction, CONFIG)
    assert change.delta == pytest.approx(delta)
    assert change.color == color
    assert change.reasons == ()


def test_no_previous_value_has_no_color():
    change = compare(70, None, UP, CONFIG)
    assert change.label == "Немає попередніх даних"
    assert (change.delta, change.trend, change.color) == (None, None, None)
    assert change.messages == ("Немає попередніх даних",)


def test_no_current_value_has_no_color():
    change = compare(None, 70, UP, CONFIG)
    assert change.reasons == (Reason.NO_CURRENT,)
    assert (change.delta, change.color) == (None, None)


def test_zero_is_a_value():
    assert compare(0, 80, DOWN, CONFIG).trend is Trend.IMPROVED
    assert compare(80, 0, DOWN, CONFIG).trend is Trend.WORSENED


def test_blocked_comparison_shows_the_reason_instead_of_a_change():
    change = compare(20, 80, UP, CONFIG, blocked=[Reason.METHODOLOGY_CHANGED])
    assert (change.delta, change.trend, change.color) == (None, None, None)
    assert "методика" in change.messages[0]


def test_warning_does_not_block():
    change = compare(20, 80, UP, CONFIG, warnings=[Reason.UNRELIABLE])
    assert (change.color, change.reasons) == ("red", (Reason.UNRELIABLE,))


@pytest.mark.parametrize(("previous", "current", "expected"), [
    (range(10), range(10), 0),
    (range(10), range(4, 12), 0.4),  # 10 → 8 people, 6 in common
    (range(10), range(5), 0.5),
    (range(5), range(10), 0.5),
    (range(5), range(5, 10), 1),
    ([], [], 0),
])
def test_composition_change(previous, current, expected):
    assert composition_change(previous, current) == pytest.approx(expected)
