"""Risk factors (TZ §9): frequencies and, for HR, comparison of segments."""

from __future__ import annotations

from typing import Any

import gradio as gr

from people_analytics.security.access_control import Principal, SuppressedResult
from people_analytics.services.analytics_service import FactorSegment, SegmentComparison
from people_analytics.ui import charts
from people_analytics.ui import components as c
from people_analytics.ui.base import ScopePage, hidden, shown
from people_analytics.ui.context import ORGANIZATION, Query, sees_groups, sees_individuals
from people_analytics.ui.team_tab import factor_notes


class FactorsPage(ScopePage):
    key, title = "factors", "Причини та фактори"

    def allowed(self, principal: Principal) -> bool:
        return sees_groups(principal)

    def build(self) -> None:
        self.build_scope()
        self.outputs = [gr.HTML(), gr.Plot(show_label=False), gr.HTML()]

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        scope = inputs[0]
        report = self.ctx.report(principal, query, scope)
        header = c.report_header(query, self.scope_title(principal, query, scope), report)
        details, chart = [], hidden()
        if not isinstance(report, SuppressedResult):
            chart = shown(charts.factor_bars(
                report.factors, "Частка респондентів, яких стосується фактор"))
            details += [c.factor_table(report.factors), factor_notes(report)]
        if scope == ORGANIZATION and sees_individuals(principal):
            details.append(c.heading("Порівняння сегментів (уся організація)"))
            if query.filters.active:
                details.append(c.banner("Сегменти розраховано без урахування фільтрів."))
            details += map(segments, self.ctx.analytics.factor_segments(
                principal, query.survey.id))
        return [c.page(header), chart, shown(c.page(*details))]


def segments(comparison: SegmentComparison) -> str:
    pair = comparison.segments
    parts = [f"<h4>{c.esc(pair[0].title)} / {c.esc(pair[1].title)}</h4>"]
    parts += [c.muted(f"{s.title}: {s.factors.message}") for s in pair
              if isinstance(s.factors, SuppressedResult)]
    shares = [_shares(s) for s in pair]
    labels = dict.fromkeys(label for s in shares for label in s or ())
    if labels:
        rows = [[c.esc(label), *(c.DASH if s is None else c.pct(s.get(label, 0.0))
                                 for s in shares)] for label in labels]
        parts.append(c.table(("Фактор", *map(_column, pair)), rows, numeric=(1, 2)))
    return "".join([*parts, *map(c.muted, comparison.notes)])


def _shares(segment: FactorSegment) -> dict[str, float] | None:
    if isinstance(segment.factors, SuppressedResult):
        return None
    return {f.label: f.share for f in segment.factors}


def _column(segment: FactorSegment) -> str:
    return segment.title + (f" (n = {segment.base})" if segment.base is not None else "")
