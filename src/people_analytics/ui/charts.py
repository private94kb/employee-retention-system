"""Plotly figures for aggregates. All indices share one 0–100 axis; hidden values stay hidden."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from html import escape

import plotly.graph_objects as go

from people_analytics.presentation import INDEX_ORDER, INDEX_PALETTE, LEVEL_COLORS, number
from people_analytics.security.access_control import SuppressedResult
from people_analytics.services.aggregation import FactorStat, LevelShare
from people_analytics.services.analytics_service import EmployeePeriod, PeriodResult, TeamResult

INK, MUTED, GRID, SURFACE = "#191919", "#666666", "#e6e6e6", "#ffffff"
BLUE = "#257de0"
# Up to a medium step only, so that dark labels stay readable on every cell.
SEQUENTIAL = [[0, "#eff6fe"], [0.5, "#b6d5f8"], [1, "#519ced"]]
PERCENT_TICKS = {"tickvals": [0, 25, 50, 75, 100], "ticktext": ["0%", "25%", "50%", "75%", "100%"]}
MAX_LINES = 4
_SYMBOLS = ("circle", "square", "diamond", "triangle-up", "cross", "x", "star", "pentagon",
            "hexagon", "triangle-down")

# One point of a line: period label, value, comparable with the previous period, hover text.
Point = tuple[str, float | None, bool, str]


def _layout(fig: go.Figure, title: str, height: int, **extra: object) -> go.Figure:
    fig.update_layout(
        title={"text": title, "font": {"size": 15, "color": INK}, "x": 0, "xref": "paper"},
        height=height, separators=", ", paper_bgcolor=SURFACE, plot_bgcolor=SURFACE,
        font={"family": "system-ui, Segoe UI, sans-serif", "color": INK, "size": 13},
        margin={"l": 10, "r": 20, "t": 50, "b": 10}, hoverlabel={"bgcolor": SURFACE}, **extra)
    fig.update_xaxes(gridcolor=GRID, zeroline=False, automargin=True, tickfont={"color": MUTED})
    fig.update_yaxes(gridcolor=GRID, zeroline=False, automargin=True, tickfont={"color": MUTED})
    return fig


def empty(message: str) -> go.Figure:
    fig = go.Figure()
    fig.add_annotation(text=escape(message), showarrow=False, font={"color": MUTED, "size": 14},
                       x=0.5, y=0.5, xref="paper", yref="paper")
    _layout(fig, "", 140)
    return fig.update_xaxes(visible=False).update_yaxes(visible=False)


def risk_distribution(rows: Sequence[tuple[str, Sequence[LevelShare]]], title: str) -> go.Figure:
    """One stacked bar per group; the first group is on top."""
    if not rows:
        return empty("Розподіл за рівнями ризику показати не можна.")
    fig = go.Figure()
    names = [escape(name) for name, _ in rows]
    for i, level in enumerate(rows[0][1]):
        cells = [levels[i] for _, levels in rows]
        fig.add_bar(
            y=names, x=[c.share for c in cells], name=level.label, orientation="h", width=0.6,
            marker={"color": LEVEL_COLORS.get(level.color, MUTED),
                    "line": {"color": SURFACE, "width": 2}},
            # A label that does not fit would overlap its neighbour; the tooltip has it anyway.
            text=[f"{number(c.share, 0)}%" if c.share >= 8 else "" for c in cells],
            textposition="inside", insidetextanchor="middle", textangle=0,
            textfont={"color": INK if level.color == "yellow" else "#ffffff"},
            customdata=[[c.count, number(c.share)] for c in cells],
            hovertemplate="%{y}<br>" + escape(level.label)
                          + ": %{customdata[0]} осіб, %{customdata[1]}%<extra></extra>")
    _layout(fig, title, 130 + 38 * len(rows), barmode="stack",
            legend={"orientation": "h", "y": 1.0, "yanchor": "bottom", "x": 1, "xanchor": "right",
                    "traceorder": "normal"})
    fig.update_xaxes(range=[0, 100], **PERCENT_TICKS)
    return fig.update_yaxes(autorange="reversed", showgrid=False, tickfont={"color": INK})


def team_heatmap(teams: Iterable[TeamResult]) -> go.Figure:
    """Teams × satisfaction indices. Risk indices have the opposite direction and are left out."""
    shown = [(t.name, t.report) for t in teams if not isinstance(t.report, SuppressedResult)]
    if not shown:
        return empty("Немає команд, результати яких можна показати.")
    codes = [c for c, s in shown[0][1].indices.items() if s.direction == "higher_is_better"]
    values = [[report.indices[c].value for c in codes] for _, report in shown]
    fig = go.Figure(go.Heatmap(
        z=values, y=[escape(name) for name, _ in shown],
        x=[escape(shown[0][1].indices[c].title).replace(" ", "<br>", 1) for c in codes],
        zmin=0, zmax=100, colorscale=SEQUENTIAL, xgap=2, ygap=2,
        text=[["—" if v is None else number(v, 0) for v in row] for row in values],
        texttemplate="%{text}", textfont={"color": INK},
        hovertemplate="%{y}<br>%{x}: %{z:.1f}%<extra></extra>",
        colorbar={"title": {"text": "%"}, "thickness": 12, "outlinewidth": 0}))
    _layout(fig, "Порівняння команд: середні індекси, більше — краще", 170 + 42 * len(shown))
    fig.update_xaxes(showgrid=False, tickangle=0, tickfont={"color": INK, "size": 11})
    return fig.update_yaxes(autorange="reversed", showgrid=False, tickfont={"color": INK})


def factor_bars(factors: Sequence[FactorStat], title: str, limit: int = 10) -> go.Figure:
    top = [f for f in factors if f.share is not None][:limit]
    if not top:
        return empty("Факторів із точною часткою, які можна показати, немає.")
    fig = go.Figure(go.Bar(
        y=[escape(f.label) for f in top], x=[f.share for f in top], orientation="h", width=0.6,
        marker={"color": BLUE, "cornerradius": 4}, text=[f"{number(f.share, 0)}%" for f in top],
        textposition="outside", cliponaxis=False, customdata=[[f.count, f.base] for f in top],
        hovertemplate="%{y}<br>%{customdata[0]} з %{customdata[1]} осіб<extra></extra>"))
    _layout(fig, title, 100 + 34 * len(top))
    fig.update_xaxes(range=[0, 105], **PERCENT_TICKS)
    return fig.update_yaxes(autorange="reversed", showgrid=False, tickfont={"color": INK})


def calibration(bins: Sequence[Mapping[str, float]]) -> go.Figure:
    """Expected and actual share of leavers in groups of equal size."""
    top = min(100, 10 * (int(max(max(b["predicted"], b["observed"]) for b in bins) * 10) + 1))
    fig = go.Figure(go.Scatter(
        x=[0, top], y=[0, top], mode="lines", line={"color": MUTED, "width": 1, "dash": "dash"},
        name="Ідеальний збіг", hoverinfo="skip"))
    fig.add_scatter(
        x=[b["predicted"] * 100 for b in bins], y=[b["observed"] * 100 for b in bins],
        mode="lines+markers", name="Модель", line={"color": BLUE, "width": 2},
        marker={"size": 9, "line": {"color": SURFACE, "width": 2}},
        customdata=[b["n"] for b in bins], cliponaxis=False,
        hovertemplate="Прогноз: %{x:.1f}%<br>Насправді: %{y:.1f}%<br>Анкет: %{customdata}"
                      "<extra></extra>")
    _layout(fig, "Калібрування: чи збігається прогнозована частка звільнень із фактичною", 360,
            legend={"orientation": "h", "y": 1.02, "yanchor": "bottom", "x": 0})
    fig.update_layout(margin={"t": 80})
    fig.update_xaxes(range=[0, top], ticksuffix="%", title="Середній прогноз у групі")
    return fig.update_yaxes(range=[0, top], ticksuffix="%", title="Звільнилися насправді")


# --------------------------------------------------------------------------- lines


def _style(code: str) -> tuple[str, str, str]:
    i = INDEX_ORDER.index(code) if code in INDEX_ORDER else sum(map(ord, code)) % len(INDEX_ORDER)
    dash = "solid" if i < len(INDEX_PALETTE) else "dash"
    return INDEX_PALETTE[i % len(INDEX_PALETTE)], dash, _SYMBOLS[i]


def _lines(series: Sequence[tuple[str, str, Sequence[Point]]], periods: Sequence[str],
           title: str) -> go.Figure:
    """``series``: index code, title, points. The line breaks where periods are incomparable."""
    if not any(value is not None for _, _, points in series for _, value, _, _ in points):
        return empty("Немає значень, які можна показати на графіку.")
    fig = go.Figure()
    for code, name, points in series:
        color, dash, symbol = _style(code)
        xs: list[str] = []
        ys: list[float | None] = []
        hover: list[str] = []
        for label, value, comparable, text in points:
            if not comparable and xs:
                xs, ys, hover = [*xs, label], [*ys, None], [*hover, ""]
            xs, ys, hover = [*xs, label], [*ys, value], [*hover, text]
        fig.add_scatter(
            x=xs, y=ys, name=escape(name), mode="lines+markers", connectgaps=False,
            line={"color": color, "width": 2, "dash": dash}, customdata=hover,
            marker={"size": 9, "symbol": symbol, "line": {"color": SURFACE, "width": 1}},
            hovertemplate=escape(name) + ": %{y:.1f}%%{customdata}<extra></extra>")
    _layout(fig, title, 400, hovermode="x unified",
            legend={"orientation": "h", "y": -0.15, "yanchor": "top", "x": 0})
    fig.update_xaxes(type="category", categoryorder="array", categoryarray=list(periods),
                     showgrid=False)
    return fig.update_yaxes(range=[0, 102], **PERCENT_TICKS)


def _period(survey: object) -> str:
    return f"{survey.survey_date:%d.%m.%Y}<br>{escape(survey.code)}"  # type: ignore[attr-defined]


def group_history(history: Sequence[PeriodResult], codes: Sequence[str], title: str) -> go.Figure:
    series = []
    for code in list(codes)[:MAX_LINES]:
        points: list[Point] = []
        name = code
        for p in history:
            label = _period(p.survey)
            summary = (None if isinstance(p.report, SuppressedResult)
                       else p.report.indices.get(code))
            if summary is None:
                points.append((label, None, False, ""))
                continue
            name = summary.title
            change = summary.change
            points.append((label, summary.value, bool(change and change.delta is not None),
                           f" (n = {summary.n_valid})"))
        series.append((code, name, points))
    return _lines(series, [_period(p.survey) for p in history], title)


def employee_history(periods: Sequence[EmployeePeriod], codes: Sequence[str]) -> go.Figure:
    series = []
    for code in list(codes)[:MAX_LINES]:
        found = [(p, p.indices[code]) for p in periods if code in p.indices]
        if found:
            series.append((code, found[-1][1].title, [
                (_period(p.survey), i.value, i.change.delta is not None, "") for p, i in found]))
    return _lines(series, [_period(p.survey) for p in periods], "Динаміка показників працівника")
