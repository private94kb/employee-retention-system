"""Main panel (TZ §13.3): the organisation for HR, own teams for a manager."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import gradio as gr

from people_analytics.presentation import KEY_INDICES
from people_analytics.security.access_control import Principal, SuppressedResult
from people_analytics.services.aggregation import GroupReport
from people_analytics.services.analytics_service import TeamResult
from people_analytics.ui import charts
from people_analytics.ui import components as c
from people_analytics.ui.base import NO_TEAMS, Page, hidden, shown
from people_analytics.ui.context import Query, sees_groups, sees_organization

TOP_TEAMS = 3
TOP_FACTORS = 5
ADMIN_TEXT = ("Ваша роль не дає доступу до анкет і аналітики. На вкладці «Моделі» можна "
              "перевірити готовність даних, навчити модель і переглянути її якість, а на вкладці "
              "«Налаштування» — керувати користувачами, резервними копіями й журналом дій.")


class DashboardPage(Page):
    key, title = "dashboard", "Головна панель"

    def allowed(self, principal: Principal) -> bool:
        return True

    def build(self) -> None:
        self.outputs = [gr.HTML(), gr.Plot(show_label=False, visible=False), gr.HTML()]

    def render_or_empty(self, principal: Principal, query: Query | None, *inputs: Any
                        ) -> list[Any]:
        if not sees_groups(principal):
            return self.empty(ADMIN_TEXT)
        return super().render_or_empty(principal, query, *inputs)

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        if sees_organization(principal):
            return self._organization(principal, query)
        return self._teams(principal, query)

    def _organization(self, principal: Principal, query: Query) -> list[Any]:
        result = self.ctx.analytics.organization_report(
            principal, query.survey.id, compare_to=query.compare_to, filters=query.filters)
        report = result.summary
        header = c.report_header(query, "Уся організація", report)
        if isinstance(report, SuppressedResult):
            return [c.page(header), hidden(), hidden()]
        top = c.cards(
            c.card("Працівників у базі", str(result.total_employees),
                   "усі, хто хоч раз проходив опитування або має запис про подію"),
            c.card("Респондентів", str(report.n), "пройшли вибране опитування"),
            c.card("Дата опитування", f"{query.survey.survey_date:%d.%m.%Y}",
                   c.esc(query.survey.code)))
        details = c.page(
            c.heading("Ключові проблемні сфери"), c.problem_areas(report),
            c.heading("Найчастіші фактори"), c.factor_table(report.factors[:TOP_FACTORS]),
            c.heading("Команди з найбільш вираженими проблемами"), worst_teams(result.teams),
            c.index_notes(report), c.muted(c.ETHICS_NOTE))
        return [c.page(header, top, key_cards(report)), shown(distribution_chart(report)),
                shown(details)]

    def _teams(self, principal: Principal, query: Query) -> list[Any]:
        teams = self.ctx.analytics.survey_options(principal, query.survey.id).teams
        if not teams:
            return self.empty(NO_TEAMS)
        parts, notes = [c.query_header(query)], ""
        for team in teams:
            report = self.ctx.report(principal, query, team.id)
            parts.append(c.report_header(query, f"Команда «{team.name}»", report, banners=False))
            if not isinstance(report, SuppressedResult):
                parts += [key_cards(report), "<h4>Проблемні сфери</h4>", c.problem_areas(report)]
                notes = c.index_notes(report)
        return [c.page(*parts), hidden(), shown(c.page(notes, c.muted(c.ETHICS_NOTE)))]


def key_cards(report: GroupReport) -> str:
    return c.cards(*(c.index_card(report.indices[code]) for code in KEY_INDICES
                     if code in report.indices))


def distribution_chart(report: GroupReport) -> Any:
    return charts.risk_distribution(
        [(s.title, s.distribution) for s in report.indices.values() if s.distribution],
        "Розподіл респондентів за рівнями ризику")


def worst_teams(teams: Sequence[TeamResult]) -> str:
    """Most problem areas first, then the lowest engagement. An order for attention, no score."""
    found = [(t.name, t.report) for t in teams
             if isinstance(t.report, GroupReport) and t.report.problem_areas]

    def order(item: tuple[str, GroupReport]) -> tuple[int, float]:
        engagement = item[1].indices.get("engagement")
        value = engagement.value if engagement else None
        return -len(item[1].problem_areas), 100.0 if value is None else value

    if not found:
        return c.muted("Команд із показниками в проблемній зоні немає.")
    rows = [[c.esc(name), str(report.n), str(len(report.problem_areas)),
             c.esc("; ".join(report.indices[code].title for code in report.problem_areas))]
            for name, report in sorted(found, key=order)[:TOP_TEAMS]]
    return c.table(("Команда", "Респондентів", "Проблемних сфер", "Які саме"), rows,
                   numeric=(1, 2)) + c.muted(
        "Порядок: за кількістю проблемних сфер, далі за найнижчою залученістю.")
