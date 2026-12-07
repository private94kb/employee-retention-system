"""Recommendations for the organisation or a team (TZ §11, §13.2)."""

from __future__ import annotations

from typing import Any

import gradio as gr

from people_analytics.db.base import InitiativeStatus
from people_analytics.presentation import ADVICE_NOTE, no_advice_text
from people_analytics.security.access_control import Permission, Principal, SuppressedResult
from people_analytics.services.analytics_service import InvalidRequestError
from people_analytics.services.initiative_service import InitiativeData
from people_analytics.services.recommendation_service import Advice
from people_analytics.ui import components as c
from people_analytics.ui.base import ScopePage, select
from people_analytics.ui.context import ORGANIZATION, Query, sees_groups


class RecommendationsPage(ScopePage):
    key, title = "recommendations", "Рекомендації"

    def allowed(self, principal: Principal) -> bool:
        return sees_groups(principal) and principal.has(Permission.VIEW_RECOMMENDATIONS)

    def build(self) -> None:
        self.build_scope()
        cards = gr.HTML()
        with gr.Column(visible=False) as self.form, gr.Row(equal_height=True):
            self.theme = gr.Dropdown([], label="Порада", interactive=True)
            self.button = gr.Button("Створити ініціативу", variant="primary")
        self.outputs = [cards, self.form, self.theme]

    def empty(self, message: str) -> list[Any]:
        return self._without_form(c.page(c.banner(message)))

    @staticmethod
    def _without_form(html: str) -> list[Any]:
        return [html, gr.update(visible=False), select([])]

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        scope = inputs[0]
        report = self.ctx.report(principal, query, scope)
        advice = self._advice(principal, query, scope)
        header = c.report_header(query, self.scope_title(principal, query, scope), report)
        if isinstance(report, SuppressedResult) or isinstance(advice, SuppressedResult):
            return self._without_form(c.page(header))
        html = c.page(header, c.advice_cards(advice) or c.muted(no_advice_text(report)),
                      c.muted(ADVICE_NOTE), c.muted(c.ETHICS_NOTE))
        if not advice or not principal.has(Permission.MANAGE_INITIATIVES):
            return self._without_form(html)
        return [html, gr.update(visible=True), select([(a.title, a.theme) for a in advice])]

    def create(self, principal: Principal, query: Query | None, scope: int | None,
               theme: str | None) -> int:
        """Planned initiative made from the advice. The browser only names the theme."""
        if query is None or scope is None:
            raise InvalidRequestError(c.NO_DATA)
        found = self._advice(principal, query, scope)
        advice = next((a for a in found if a.theme == theme), None) if found else None
        if advice is None:
            raise InvalidRequestError("Цієї поради вже немає. Оновіть сторінку.")
        return self.ctx.initiatives.create(
            principal, InitiativeData(
                title=advice.title, description=f"{advice.problem}.\nДія: {advice.action}",
                team_id=None if scope == ORGANIZATION else scope,
                start_date=self.ctx.analytics.today(), status=InitiativeStatus.PLANNED,
                metrics=advice.metrics),
            is_demo=query.survey.is_demo, advice=advice, survey_id=query.survey.id)

    def _advice(self, principal: Principal, query: Query, scope: int
                ) -> tuple[Advice, ...] | SuppressedResult:
        return self.ctx.advice.group(
            principal, query.survey.id, None if scope == ORGANIZATION else scope,
            compare_to=query.compare_to, filters=query.filters)
