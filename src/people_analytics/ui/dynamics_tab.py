"""Comparison of periods (TZ §8, scenario 4)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import gradio as gr

from people_analytics.security.access_control import Principal, SuppressedResult
from people_analytics.services.aggregation import GroupReport
from people_analytics.services.analytics_service import PeriodResult, SurveyOptions
from people_analytics.ui import charts
from people_analytics.ui import components as c
from people_analytics.ui.base import ScopePage, shown
from people_analytics.ui.context import Query, sees_groups
from people_analytics.ui.dashboard import KEY_INDICES


class DynamicsPage(ScopePage):
    key, title = "dynamics", "Динаміка показників"

    def allowed(self, principal: Principal) -> bool:
        return sees_groups(principal)

    def build(self) -> None:
        with gr.Row():
            self.build_scope()
            self.indices = gr.Dropdown([], multiselect=True, max_choices=charts.MAX_LINES,
                                       label=f"Показники на графіку (до {charts.MAX_LINES})",
                                       interactive=True)
        self.inputs.append(self.indices)
        self.option_outputs.append(self.indices)
        self.outputs = [gr.HTML(), gr.Plot(show_label=False), gr.HTML()]

    def options(self, principal: Principal, options: SurveyOptions | None) -> list[Any]:
        choices = [(i.label, i.code) for i in options.indices] if options else []
        codes = [code for _, code in choices]
        return [*super().options(principal, options),
                gr.update(choices=choices, value=[k for k in KEY_INDICES if k in codes])]

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        scope, codes = inputs
        report = self.ctx.report(principal, query, scope)
        history = self.ctx.history(principal, query, scope)
        parts = [c.report_header(query, self.scope_title(principal, query, scope), report)]
        if not isinstance(report, SuppressedResult):
            parts += [c.index_table(report), high_risk_table(report), c.index_notes(report)]
        chart = (charts.group_history(history, codes, "Показники за всіма опитуваннями") if codes
                 else charts.empty("Оберіть хоча б один показник."))
        return [c.page(*parts), shown(chart), shown(c.page(
            c.heading("Вибірка за періодами"), sample_table(history),
            c.muted("Лінія на графіку переривається там, де періоди не можна порівнювати."),
            c.muted("Зміна середнього не обов'язково означає зміну стану тих самих людей: міг "
                    "змінитися склад респондентів.")))]


def high_risk_table(report: GroupReport) -> str:
    rows = [[c.esc(s.title), c.pct(change.current), *c.change_cells(change)]
            for s in report.indices.values() if (change := s.high_share_change)]
    return c.heading("Частка людей з високим ризиком") + c.table(
        ("Показник", "Поточна", "Попередня", "Зміна", "Статус"), rows,
        numeric=(1, 2, 3)) if rows else ""


def sample_table(history: Sequence[PeriodResult]) -> str:
    rows = []
    for p in history:
        label = c.esc(c.survey_label(p.survey))
        if isinstance(p.report, SuppressedResult):
            rows.append([label, c.DASH, c.DASH, c.DASH, c.esc(p.report.message)])
        else:
            rows.append([label, str(p.report.n), c.pct(p.report.coverage),
                         c.pct(p.report.composition_change),
                         c.esc(" ".join(c.REASON_MESSAGES[w] for w in p.report.warnings))])
    return c.table(("Опитування", "Респондентів", "Охоплення", "Зміна складу", "Застереження"),
                   rows, numeric=(1, 2, 3))
