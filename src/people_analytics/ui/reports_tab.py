"""PDF reports (TZ §14, scenario 5). The period and slices come from the top of the page."""

from __future__ import annotations

from typing import Any

import gradio as gr

from people_analytics.security.access_control import Permission, Principal
from people_analytics.services.analytics_service import (
    ANONYMOUS_FILTERS,
    InvalidRequestError,
    SurveyOptions,
)
from people_analytics.services.reporting_service import Audience, ReportKind
from people_analytics.ui import components as c
from people_analytics.ui.base import NO_TEAMS, Page, hidden, publish, select, shown
from people_analytics.ui.context import Query, sees_groups, sees_individuals, sees_organization

KIND_LABELS = {ReportKind.TEAM: "Командний", ReportKind.ORGANIZATION: "Організаційний",
               ReportKind.EMPLOYEE: "Індивідуальний"}
AUDIENCE_LABELS = {Audience.MANAGER: "Для керівника (знеособлена)",
                   Audience.HR: "Повна, лише для HR"}
FULL_VERSION = ("Повна версія показує малі групи, наприклад «високий ризик: 1 особа». "
                "Не передавайте її керівнику команди.")
NO_FILTERS_FOR_PERSON = ("Фільтри респондентів лише скорочують список працівників, на сам звіт "
                         "вони не впливають.")


class ReportsPage(Page):
    key, title = "reports", "Формування звітів"

    def allowed(self, principal: Principal) -> bool:
        return sees_groups(principal) and principal.has(Permission.GENERATE_REPORTS)

    def build(self) -> None:
        note = gr.HTML()
        with gr.Column() as self.form:
            self.kind = gr.Radio([], label="Тип звіту", interactive=True)
            with gr.Row():
                self.team = gr.Dropdown([], label="Команда", interactive=True)
                self.audience = gr.Radio(
                    [(label, a.value) for a, label in AUDIENCE_LABELS.items()],
                    value=Audience.MANAGER.value, label="Версія", interactive=True,
                    visible=False)
                self.employee = gr.Dropdown([], label="Працівник (псевдонім)", interactive=True,
                                            visible=False)
            self.button = gr.Button("Сформувати PDF", variant="primary")
            self.file = gr.File(label="Готовий звіт", interactive=False, visible=False)
        self.inputs = [self.kind, self.team, self.audience, self.employee]
        self.option_outputs = [self.kind, self.team]
        # Any change of the parameters hides the previous file: it would not match them.
        self.outputs = [note, self.form, self.team, self.audience, self.employee, self.file]

    def options(self, principal: Principal, options: SurveyOptions | None) -> list[Any]:
        kinds = [ReportKind.TEAM]
        if sees_organization(principal) and sees_individuals(principal):
            kinds.append(ReportKind.ORGANIZATION)
        if sees_individuals(principal):
            kinds.append(ReportKind.EMPLOYEE)
        return [select([(KIND_LABELS[k], k.value) for k in kinds]),
                select([(t.name, t.id) for t in options.teams] if options else [])]

    def empty(self, message: str) -> list[Any]:
        return [c.page(c.banner(message)), gr.update(visible=False), *[gr.update()] * 3, hidden()]

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        kind, team_id, audience, employee = inputs
        is_team, is_person = kind == ReportKind.TEAM, kind == ReportKind.EMPLOYEE
        full = sees_individuals(principal)
        if is_team and team_id is None and not full:
            return self.empty(NO_TEAMS)
        people = gr.update(visible=False)
        if is_person:
            rows = self.ctx.analytics.list_employees(principal, query.survey.id,
                                                     filters=query.filters)
            people = {**select([(" · ".join(filter(None, (r.pseudonymous_id, r.team, r.position))),
                                 r.pseudonymous_id) for r in rows], employee), "visible": True}
        notes = [c.query_header(query), c.muted(
            f"Період: {c.survey_label(query.survey)}. Період і порівняння змінюються вгорі "
            "сторінки. Файл не зберігається в системі: завантажте його одразу.")]
        if is_team and full and audience == Audience.HR:
            notes.append(c.banner(FULL_VERSION, "warning"))
        elif is_team and query.filters.active:
            notes.append(c.banner(ANONYMOUS_FILTERS, "warning"))
        elif is_person and query.filters.active:
            notes.append(c.banner(NO_FILTERS_FOR_PERSON))
        return [c.page(*notes), gr.update(visible=True), gr.update(visible=is_team),
                gr.update(visible=is_team and full), people, hidden()]

    def generate(self, principal: Principal, kind: str | None, team_id: int | None,
                 audience: str | None, employee: str | None, *selection: Any) -> Any:
        """Update of ``file``."""
        query = self.ctx.query(principal, *selection)
        if query is None:
            raise InvalidRequestError(c.NO_DATA)
        reports, survey = self.ctx.reports, query.survey.id
        if kind == ReportKind.TEAM:
            if not team_id:
                raise InvalidRequestError("Оберіть команду.")
            report = reports.team_report(
                principal, team_id, survey, compare_to=query.compare_to, filters=query.filters,
                audience=Audience.HR if audience == Audience.HR else Audience.MANAGER)
        elif kind == ReportKind.ORGANIZATION:
            report = reports.organization_report(principal, survey, compare_to=query.compare_to,
                                                 filters=query.filters)
        elif kind == ReportKind.EMPLOYEE:
            if not employee:
                raise InvalidRequestError("Оберіть працівника.")
            report = reports.employee_report(principal, employee, survey,
                                             compare_to=query.compare_to)
        else:
            raise InvalidRequestError("Оберіть тип звіту.")
        return shown(str(publish(report.name, report.content)))
