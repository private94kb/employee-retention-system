"""Analytics of the whole organisation (TZ §3.2, level 3)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import gradio as gr

from people_analytics.security.access_control import Principal, SuppressedResult
from people_analytics.services.analytics_service import TeamResult
from people_analytics.ui import charts
from people_analytics.ui import components as c
from people_analytics.ui.base import Page, shown
from people_analytics.ui.context import Query, sees_organization

TEAM_COLUMNS = {"engagement": "Залученість", "burnout": "Ризик вигорання",
                "attrition_intent": "Намір звільнитися"}


class CompanyPage(Page):
    key, title = "company", "Аналітика компанії"

    def allowed(self, principal: Principal) -> bool:
        return sees_organization(principal)

    def build(self) -> None:
        self.outputs = [gr.HTML(), gr.Plot(show_label=False), gr.HTML()]

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        result = self.ctx.analytics.organization_report(
            principal, query.survey.id, compare_to=query.compare_to, filters=query.filters)
        report = result.summary
        summary = [c.report_header(query, "Уся організація", report)]
        if not isinstance(report, SuppressedResult):
            summary += [c.index_table(report), c.heading("Ключові проблемні сфери"),
                        c.problem_areas(report), c.index_notes(report)]
        return [c.page(*summary), shown(charts.team_heatmap(result.teams)), shown(c.page(
            c.heading("Команди"), team_table(result.teams),
            c.muted("Команду враховано за її складом на момент опитування.")))]


def team_table(teams: Sequence[TeamResult]) -> str:
    rows = []
    for team in teams:
        if isinstance(team.report, SuppressedResult):
            rows.append([c.esc(team.name), *[c.DASH] * (2 + len(TEAM_COLUMNS)),
                         f'<span class="pa-muted">{c.esc(team.report.message)}</span>'])
            continue
        indices = team.report.indices
        rows.append([
            c.esc(team.name), str(team.report.n), c.pct(team.report.coverage),
            *(f"{c.pct(indices[code].value)}<br>{c.change_status(indices[code].change)}"
              for code in TEAM_COLUMNS),
            c.esc("; ".join(indices[code].title for code in team.report.problem_areas))])
    return c.table(("Команда", "Респондентів", "Охоплення", *TEAM_COLUMNS.values(),
                    "Проблемні сфери"), rows, numeric=(1, 2))
