"""Analytics of one team (TZ §3.2, level 2; scenario 3)."""

from __future__ import annotations

from typing import Any

import gradio as gr

from people_analytics.security.access_control import Principal, SuppressedResult
from people_analytics.services.aggregation import GroupReport
from people_analytics.services.analytics_service import NotFoundError
from people_analytics.ui import charts
from people_analytics.ui import components as c
from people_analytics.ui.base import ScopePage, hidden, shown
from people_analytics.ui.context import ORGANIZATION, Query, sees_groups
from people_analytics.ui.dashboard import KEY_INDICES, distribution_chart


class TeamPage(ScopePage):
    key, title = "team", "Аналітика команд"
    with_organization = False

    def allowed(self, principal: Principal) -> bool:
        return sees_groups(principal)

    def build(self) -> None:
        self.build_scope()
        self.outputs = [gr.HTML(), gr.Plot(show_label=False), gr.Plot(show_label=False),
                        gr.HTML()]

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        team_id = inputs[0]
        if team_id == ORGANIZATION:
            raise NotFoundError("Команду не знайдено.")
        report = self.ctx.report(principal, query, team_id)
        header = c.report_header(query, self.scope_title(principal, query, team_id), report)
        if isinstance(report, SuppressedResult):
            return [c.page(header), hidden(), hidden(), hidden()]
        has_distribution = any(s.distribution for s in report.indices.values())
        history = charts.group_history(self.ctx.history(principal, query, team_id), KEY_INDICES,
                                       "Динаміка основних показників команди")
        return [
            c.page(header, c.index_table(report), c.heading("Проблемні сфери"),
                   c.problem_areas(report), c.index_notes(report)),
            shown(distribution_chart(report)) if has_distribution else hidden(),
            shown(history),
            shown(c.page(hidden_distribution_note(report), c.heading("Фактори ризику"),
                         c.factor_table(report.factors), factor_notes(report),
                         c.muted(c.ETHICS_NOTE)))]


def hidden_distribution_note(report: GroupReport) -> str:
    names = [s.title for s in report.indices.values() if s.distribution_hidden]
    return c.banner(f"{'; '.join(names)}. {c.DISTRIBUTION_HIDDEN}") if names else ""


def factor_notes(report: GroupReport) -> str:
    return (c.muted("Показано лише фактори, що стосуються достатньої кількості людей.")
            if report.small_factors_hidden else "") + c.muted(
        "Одна людина може мати кілька факторів. Частота не доводить, що фактор є причиною.")
