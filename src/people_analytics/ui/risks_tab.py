"""Two tabs of one kind: attrition intent and burnout (TZ §13.2, items 6 and 7)."""

from __future__ import annotations

from typing import Any

import gradio as gr

from people_analytics.security.access_control import Principal, SuppressedResult
from people_analytics.ui import charts
from people_analytics.ui import components as c
from people_analytics.ui.base import ScopePage, hidden, shown
from people_analytics.ui.context import (
    ORGANIZATION,
    AppContext,
    Query,
    sees_groups,
    sees_individuals,
)
from people_analytics.ui.employee_tab import COLUMN_WIDTHS, employee_frame


class RiskPage(ScopePage):
    def __init__(self, ctx: AppContext, key: str, title: str, index: str, note: str):
        super().__init__(ctx)
        self.key, self.title, self.index, self.note = key, title, index, note

    def allowed(self, principal: Principal) -> bool:
        return sees_groups(principal)

    def build(self) -> None:
        self.build_scope()
        summary = gr.HTML()
        distribution = gr.Plot(show_label=False)
        history = gr.Plot(show_label=False)
        people_title = gr.HTML()
        # Employees with a high level; filled for HR only.
        self.people = gr.Dataframe(interactive=False, visible=False, wrap=True, max_height=420,
                                   show_label=False, column_widths=COLUMN_WIDTHS)
        self.outputs = [summary, distribution, history, people_title, self.people]

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        scope = inputs[0]
        title = self.scope_title(principal, query, scope)
        teams = []
        if scope == ORGANIZATION:
            result = self.ctx.analytics.organization_report(
                principal, query.survey.id, compare_to=query.compare_to, filters=query.filters)
            report = result.summary
            teams = [(t.name, t.report) for t in result.teams]
        else:
            report = self.ctx.report(principal, query, scope)
        header = c.report_header(query, title, report) + c.banner(self.note)
        if isinstance(report, SuppressedResult):
            return [c.page(header), *[hidden()] * 4]
        summary = report.indices[self.index]
        levels = [(name, distribution) for name, r in [(title, report), *teams]
                  if not isinstance(r, SuppressedResult)
                  and (distribution := r.indices[self.index].distribution)]
        detail = (c.distribution_table(summary.distribution) if summary.distribution
                  else c.banner(c.DISTRIBUTION_HIDDEN) if summary.distribution_hidden else "")
        history = charts.group_history(self.ctx.history(principal, query, scope), [self.index],
                                       f"{summary.title}: середнє за періодами")
        return [
            c.page(header, c.cards(c.index_card(summary)), detail,
                   c.muted("Межі рівнів технічні, це не наукові нормативи."),
                   c.muted(c.ETHICS_NOTE)),
            shown(charts.risk_distribution(levels, f"{summary.title}: розподіл за рівнями"))
            if levels else hidden(),
            shown(history), *self._people(principal, query, scope)]

    def _people(self, principal: Principal, query: Query, scope: int) -> list[Any]:
        if not sees_individuals(principal):
            return [hidden(), hidden()]
        rows = self.ctx.analytics.list_employees(
            principal, query.survey.id, team_id=scope or None, filters=query.filters,
            risk_index=self.index, risk_level="high")
        note = ("Бачить лише HR. Натисніть рядок, щоб відкрити профіль." if rows
                else "Працівників із високим рівнем немає.")
        return [shown(c.page(c.heading("Працівники з високим рівнем"), c.muted(note))),
                shown(employee_frame(rows)) if rows else hidden()]
