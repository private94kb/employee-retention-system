"""HR initiatives (TZ §12): list, comparison before and after, and a form for HR."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

import gradio as gr

from people_analytics.db.base import InitiativeStatus
from people_analytics.presentation import (
    INITIATIVE_NOTE,
    INITIATIVE_STATUS_LABELS,
    initiative_facts,
    initiative_period,
)
from people_analytics.security.access_control import Permission, Principal
from people_analytics.services.analytics_service import InvalidRequestError, SurveyOptions
from people_analytics.services.initiative_service import (
    InitiativeData,
    InitiativeView,
    MetricOutcome,
)
from people_analytics.ui import components as c
from people_analytics.ui.base import Page, select
from people_analytics.ui.context import ORGANIZATION, Query, sees_groups

NEW = 0  # value of the selector; real ids start from 1
ALL_TEAMS = 0
AUTO = 0
NOBODY = 0
NO_INITIATIVES = "Ініціатив ще немає."
DATE_FORMAT = "%d.%m.%Y"
PRIVACY_HINT = ("Назву, опис і результат бачить керівник команди. Не вказуйте імен, кодів "
                "працівників і їхніх відповідей.")


class InitiativesPage(Page):
    key, title = "initiatives", "HR-ініціативи"

    def allowed(self, principal: Principal) -> bool:
        return sees_groups(principal) and principal.has(Permission.VIEW_INITIATIVES)

    def build(self) -> None:
        self.team_filter = gr.Dropdown([], label="Показати", interactive=True)
        table = gr.HTML()
        self.selected = gr.Dropdown([], label="Ініціатива", interactive=True)
        details = gr.HTML()
        with gr.Column(visible=False) as self.form:
            gr.HTML(c.page(c.heading("Дані ініціативи"), c.banner(PRIVACY_HINT)))
            title = gr.Textbox(label="Назва", max_lines=1)
            description = gr.Textbox(label="Проблема й опис дій", lines=3)
            with gr.Row():
                team = gr.Dropdown([], label="Команда", interactive=True)
                owner = gr.Dropdown([], label="Відповідальний", interactive=True)
                status = gr.Dropdown([(v, k.value) for k, v in INITIATIVE_STATUS_LABELS.items()],
                                     label="Статус", interactive=True)
            with gr.Row():
                start, planned_end, end = (
                    gr.Textbox(label=label, max_lines=1, placeholder="ДД.ММ.РРРР")
                    for label in ("Початок", "Планове завершення", "Фактичне завершення"))
            metrics = gr.Dropdown([], multiselect=True, label="Пов'язані показники",
                                  interactive=True)
            with gr.Row():
                baseline = gr.Dropdown([], label="Опитування «до»", interactive=True)
                follow_up = gr.Dropdown([], label="Опитування «після»", interactive=True)
            comment = gr.Textbox(label="Результат і коментар", lines=2)
            self.save_button = gr.Button("Зберегти", variant="primary")
        self.fields = [title, description, team, owner, status, start, planned_end, end, metrics,
                       baseline, follow_up, comment]
        self.inputs = [self.team_filter, self.selected]
        self.saved_outputs = [self.team_filter, self.selected]
        self.option_outputs = [self.team_filter]
        self.outputs = [table, self.selected, details, self.form, *self.fields]

    def options(self, principal: Principal, options: SurveyOptions | None) -> list[Any]:
        return [select([("Усі доступні ініціативи", ALL_TEAMS),
                        *((t.name, t.id) for t in (options.teams if options else ()))])]

    def empty(self, message: str) -> list[Any]:
        return [c.page(c.banner(message)), gr.update(visible=False), "",
                gr.update(visible=False), *[gr.skip()] * len(self.fields)]

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        team_id, selected = inputs
        rows = self.ctx.initiatives.list_initiatives(
            principal, is_demo=query.survey.is_demo, team_id=team_id or None)
        manages = principal.has(Permission.MANAGE_INITIATIVES)
        table = c.page(
            c.banner(c.DEMO_NOTE, "demo") if query.survey.is_demo else "",
            initiatives_table(rows) if rows else c.muted(NO_INITIATIVES))
        choices = [(f"{v.data.title} · {v.team or 'уся організація'} · № {v.id}", v.id)
                   for v in rows]
        if manages:
            choices.insert(0, ("Нова ініціатива", NEW))
        choice = select(choices, selected)
        view = next((v for v in rows if v.id == choice["value"]), None)
        details = c.page(initiative_details(view) if view else "")
        return [table, {**choice, "visible": bool(choices)}, details, gr.update(visible=manages),
                *(self._form(principal, query, view) if manages
                  else [gr.skip()] * len(self.fields))]

    def _form(self, principal: Principal, query: Query, view: InitiativeView | None) -> list[Any]:
        data = view.data if view else InitiativeData("", start_date=self.ctx.analytics.today())
        options = self.ctx.analytics.survey_options(principal, query.survey.id)
        surveys = [(c.survey_label(s), s.id) for s in self.ctx.analytics.list_surveys(principal)
                   if s.is_demo == query.survey.is_demo]
        owners = [("Не призначено", NOBODY),
                  *((o.username, o.id) for o in self.ctx.initiatives.owners(principal))]
        if view and view.owner and data.owner_user_id not in [i for _, i in owners]:
            owners.append((f"{view.owner} (вимкнений)", data.owner_user_id or NOBODY))
        indices = [(i.label, i.code) for i in options.indices]
        indices += [(m, m) for m in data.metrics if m not in [code for _, code in indices]]
        return [
            gr.update(value=data.title), gr.update(value=data.description),
            select([("Уся організація", ORGANIZATION), *((t.name, t.id) for t in options.teams)],
                   data.team_id or ORGANIZATION),
            select(owners, data.owner_user_id or NOBODY), gr.update(value=data.status.value),
            *(gr.update(value=f"{d:{DATE_FORMAT}}" if d else "")
              for d in (data.start_date, data.planned_end_date, data.end_date)),
            gr.update(choices=indices, value=list(data.metrics)),
            select([("Останнє до початку", AUTO), *surveys], data.baseline_survey_id or AUTO),
            select([("Перше після завершення", AUTO), *surveys],
                   data.follow_up_survey_id or AUTO),
            gr.update(value=data.result_comment)]

    def save(self, principal: Principal, query: Query | None, team_filter: int | None,
             selected: int | None, *fields: Any) -> list[Any]:
        """Values of ``saved_outputs``. The page itself is rendered afterwards: an error must
        not be marked on every field of the form."""
        if query is None:
            raise InvalidRequestError(c.NO_DATA)
        data = form_data(*fields)
        if selected:
            self.ctx.initiatives.update(principal, selected, data)
            message = "Зміни збережено."
        else:
            selected = self.ctx.initiatives.create(principal, data, is_demo=query.survey.is_demo)
            message = "Ініціативу створено."
        gr.Info(message, title="Готово")
        if team_filter != data.team_id:
            team_filter = ALL_TEAMS  # otherwise the initiative might be missing from the list
        return [team_filter, self.render(principal, query, team_filter, selected)[1]]


# --------------------------------------------------------------------------- form


def form_data(title: str | None, description: str | None, team: int | None, owner: int | None,
              status: str | None, start: str | None, planned_end: str | None, end: str | None,
              metrics: Sequence[str] | None, baseline: int | None, follow_up: int | None,
              comment: str | None) -> InitiativeData:
    if status not in list(InitiativeStatus):
        raise InvalidRequestError("Оберіть статус.")
    if team is None:  # an empty selector must not mean «the whole organisation»
        raise InvalidRequestError("Оберіть команду або всю організацію.")
    return InitiativeData(
        title=title or "", description=description or "", team_id=team or None,
        owner_user_id=owner or None, start_date=parse_day(start, "Початок"),
        planned_end_date=parse_day(planned_end, "Планове завершення"),
        end_date=parse_day(end, "Фактичне завершення"), status=InitiativeStatus(status),
        metrics=tuple(metrics or ()), result_comment=comment or "",
        baseline_survey_id=baseline or None, follow_up_survey_id=follow_up or None)


def parse_day(text: str | None, label: str) -> date | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, DATE_FORMAT).date()
    except ValueError:
        raise InvalidRequestError(f"{label}: вкажіть дату у форматі ДД.ММ.РРРР.") from None


# --------------------------------------------------------------------------- sections


def initiatives_table(rows: Sequence[InitiativeView]) -> str:
    return c.table(("Ініціатива", "Команда", "Статус", "Період", "Відповідальний", "Результат"), [
        [c.esc(v.data.title), c.esc(v.team or "Уся організація"),
         INITIATIVE_STATUS_LABELS[v.data.status], initiative_period(v.data), c.esc(v.owner),
         "<br>".join(f"{c.esc(o.title)}: {c.change_status(o.change)}" for o in v.outcomes
                     if o.change) or c.esc(v.message)] for v in rows])


def initiative_details(view: InitiativeView) -> str:
    return "".join([
        c.heading(view.data.title), c.facts(initiative_facts(view)),
        "<h4>До і після</h4>", c.banner(view.message) if view.message else "",
        outcomes_table(view.outcomes) if view.outcomes else "", c.muted(INITIATIVE_NOTE)])


def outcomes_table(outcomes: Sequence[MetricOutcome]) -> str:
    return c.table(("Показник", "До", "Після", "Зміна", "Статус"), [
        [c.esc(o.title), c.pct(o.before), c.pct(o.after),
         c.points(o.change.delta) if o.change else c.DASH,
         c.change_status(o.change) if o.change else c.esc(o.message)] for o in outcomes],
        numeric=(1, 2, 3))
