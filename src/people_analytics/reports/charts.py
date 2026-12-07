"""Static charts for PDF reports (PNG). Every number is also in a table next to the chart.

Uses ``Figure`` directly: ``pyplot`` keeps global state and is not safe in server threads.
"""

from __future__ import annotations

import io
import textwrap
from collections.abc import Sequence
from typing import Any

import matplotlib as mpl
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.figure import Figure

from people_analytics.presentation import INDEX_ORDER, INDEX_PALETTE, LEVEL_COLORS, number
from people_analytics.services.aggregation import FactorStat, GroupReport, LevelShare

mpl.rcParams["text.parse_math"] = False  # «$» in a team name is not a formula

INK, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
WIDTH = 7.1  # inches, about the text width of the page
DPI = 200
SEQUENTIAL = LinearSegmentedColormap.from_list("pa", ["#eff6fe", "#b6d5f8", "#519ced"])
MARKERS = "osD^PX*phv"
MAX_PERIODS = 8
MAX_FACTORS = 10
HEATMAP_ROWS = 20  # more would not fit a page

# Index code, title, (value, comparable with the previous period) for each period.
Series = tuple[str, str, Sequence[tuple[float | None, bool]]]


def _figure(height: float) -> tuple[Figure, Any]:
    figure = Figure(figsize=(WIDTH, height), layout="constrained")
    FigureCanvasAgg(figure)
    axes = figure.add_subplot()
    axes.spines[:].set_visible(False)
    axes.tick_params(length=0, labelsize=8, labelcolor=INK)
    axes.set_axisbelow(True)
    return figure, axes


def _png(figure: Figure) -> bytes:
    buffer = io.BytesIO()
    figure.savefig(buffer, format="png", dpi=DPI)
    return buffer.getvalue()


def _percent_axis(axis: Any) -> None:
    axis.set_ticks([0, 25, 50, 75, 100], ["0%", "25%", "50%", "75%", "100%"], color=MUTED)
    axis.grid(color=GRID, linewidth=0.8)


def _wrap(text: str, width: int) -> str:
    return "\n".join(textwrap.wrap(text, width)[:2]) or text


def line_points(points: Sequence[tuple[float | None, bool]]) -> tuple[list[float], list[float]]:
    """Coordinates of a line; NaN breaks it where two periods must not be compared."""
    xs: list[float] = []
    ys: list[float] = []
    for x, (value, comparable) in enumerate(points):
        if not comparable and xs:
            xs.append(x)
            ys.append(float("nan"))
        xs.append(x)
        ys.append(float("nan") if value is None else value)
    return xs, ys


def risk_distribution(rows: Sequence[tuple[str, Sequence[LevelShare]]]) -> bytes:
    """One stacked bar per risk index."""
    figure, axes = _figure(0.8 + 0.45 * len(rows))
    left = [0.0] * len(rows)
    for i, level in enumerate(rows[0][1]):
        shares = [levels[i].share for _, levels in rows]
        axes.barh(range(len(rows)), shares, left=left, height=0.6, label=level.label,
                  color=LEVEL_COLORS.get(level.color, MUTED), edgecolor="white", linewidth=1.5)
        for y, share in enumerate(shares):
            if share >= 8:  # a narrower segment has no room; the table has the number
                axes.text(left[y] + share / 2, y, f"{number(share, 0)}%", ha="center",
                          va="center", fontsize=8,
                          color=INK if level.color == "yellow" else "white")
        left = [a + b for a, b in zip(left, shares, strict=True)]
    axes.set_yticks(range(len(rows)), [_wrap(name, 26) for name, _ in rows])
    axes.invert_yaxis()
    axes.set_xlim(0, 100)
    _percent_axis(axes.xaxis)
    figure.legend(loc="outside upper right", ncols=len(rows[0][1]), fontsize=8, frameon=False)
    return _png(figure)


def history(periods: Sequence[str], series: Sequence[Series]) -> bytes:
    """Lines by period, the latest ``MAX_PERIODS`` of them."""
    figure, axes = _figure(3.1)
    periods = periods[-MAX_PERIODS:]
    for code, title, points in series:
        i = INDEX_ORDER.index(code) if code in INDEX_ORDER else 0
        xs, ys = line_points(points[-MAX_PERIODS:])
        axes.plot(xs, ys, label=title, color=INDEX_PALETTE[i % len(INDEX_PALETTE)], linewidth=2,
                  marker=MARKERS[i], markersize=7, markeredgecolor="white")
    axes.set_xticks(range(len(periods)), periods)
    axes.set_xlim(-0.3, len(periods) - 0.7)
    axes.set_ylim(-3, 103)
    _percent_axis(axes.yaxis)
    figure.legend(loc="outside lower left", ncols=3, fontsize=8, frameon=False)
    return _png(figure)


def factor_bars(factors: Sequence[FactorStat]) -> bytes:
    """Share of respondents per factor, the most frequent ones. Hidden shares are left out."""
    top = [f for f in factors if f.share is not None][:MAX_FACTORS]
    figure, axes = _figure(0.5 + 0.32 * len(top))
    axes.barh(range(len(top)), [f.share for f in top], height=0.6, color=INDEX_PALETTE[0])
    for y, factor in enumerate(top):
        axes.text(factor.share + 1, y, f"{number(factor.share, 0)}%", va="center", fontsize=8,
                  color=INK)
    axes.set_yticks(range(len(top)), [_wrap(f.label, 34) for f in top])
    axes.invert_yaxis()
    axes.set_xlim(0, 108)
    _percent_axis(axes.xaxis)
    return _png(figure)


def team_heatmaps(teams: Sequence[tuple[str, GroupReport]]) -> list[bytes]:
    """Teams × satisfaction indices, several pictures if there are many teams."""
    codes = [c for c, s in teams[0][1].indices.items() if s.direction == "higher_is_better"]
    titles = ["\n".join(textwrap.wrap(teams[0][1].indices[c].title, 13)) for c in codes]
    return [_heatmap(teams[i:i + HEATMAP_ROWS], codes, titles)
            for i in range(0, len(teams), HEATMAP_ROWS)]


def _heatmap(teams: Sequence[tuple[str, GroupReport]], codes: Sequence[str],
             titles: Sequence[str]) -> bytes:
    values = [[report.indices[c].value for c in codes] for _, report in teams]
    figure, axes = _figure(0.8 + 0.36 * len(teams))
    axes.pcolormesh([[float("nan") if v is None else v for v in row] for row in values],
                    vmin=0, vmax=100, cmap=SEQUENTIAL, edgecolors="white", linewidth=2)
    for y, row in enumerate(values):
        for x, value in enumerate(row):
            axes.text(x + 0.5, y + 0.5, number(value, 0), ha="center", va="center", fontsize=8,
                      color=INK)
    axes.set_xticks([x + 0.5 for x in range(len(codes))], titles, fontsize=6.3)
    axes.set_yticks([y + 0.5 for y in range(len(teams))], [_wrap(n, 24) for n, _ in teams])
    axes.invert_yaxis()
    axes.xaxis.tick_top()
    return _png(figure)
