"""Individual profile, HR only (TZ §13.5, scenario 2).

Automatic assessments and the employee's own answers are separate sections.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

import gradio as gr
import pandas as pd

from people_analytics.db.base import EventOutcome, EventSource, ModelStatus
from people_analytics.ml.config import ModelKind
from people_analytics.ml.dataset import CHANGE
from people_analytics.presentation import (
    ADVICE_NOTE,
    ALGORITHM_LABELS,
    CONCLUSION_NOTE,
    CONTRIBUTION_NOTE,
    DEMO_MODEL_NOTE,
    KEY_INDICES,
    ORIGIN_LABELS,
    RELIABILITY_NOTES,
    STATUS_LABELS,
    conclusion_facts,
    conclusion_warnings,
    local_time,
)
from people_analytics.security.access_control import Permission, Principal
from people_analytics.services.analytics_service import (
    EmployeeAnswers,
    EmployeePeriod,
    EmployeeProfile,
    EmployeeRow,
    InvalidRequestError,
    SurveyOptions,
)
from people_analytics.services.dynamics_service import Change
from people_analytics.services.model_service import ContributionView, PredictionView
from people_analytics.services.nlp_service import TextResult, summary
from people_analytics.services.recommendation_service import Advice
from people_analytics.services.risk_service import FactorSource
from people_analytics.ui import charts
from people_analytics.ui import components as c
from people_analytics.ui.base import Page, hidden, select, shown
from people_analytics.ui.context import ANY, Query, sees_individuals

RISKS = {"burnout": "Вигорання", "attrition_intent": "Намір звільнитися"}
LEVEL_LABELS = {"low": "низький", "medium": "середній", "high": "високий",
                "critical": "критичний"}
COLUMNS = ["Працівник", "Команда", "Посада", "Грейд", "Залученість", "Вигорання",
           "Рівень вигорання", "Намір", "Рівень наміру", "Були раніше"]
COLUMN_WIDTHS = ["205px", "130px", "170px", "80px", "115px", "110px", "160px", "80px", "140px",
                 "125px"]
PREVIOUS = {"yes": True, "no": False}
OUTCOMES = {EventOutcome.LEFT: "звільнення", EventOutcome.STAYED: "працює далі",
            EventOutcome.UNKNOWN: "невідомо"}
NOT_SELECTED = "Оберіть працівника в таблиці або введіть його код і натисніть Enter."


class EmployeePage(Page):
    key, title = "employee", "Профіль працівника"

    def allowed(self, principal: Principal) -> bool:
        return sees_individuals(principal)

    def build(self) -> None:
        with gr.Row():
            self.team = gr.Dropdown([], label="Команда", interactive=True)
            self.risk = gr.Dropdown([], label="Рівень ризику", interactive=True)
            self.previous = gr.Dropdown([("Усі", ANY), ("Є", "yes"), ("Немає", "no")], value=ANY,
                                        label="Попередні дані", interactive=True)
        count = gr.HTML()
        self.people = gr.Dataframe(interactive=False, wrap=True, max_height=340, show_label=False,
                                   column_widths=COLUMN_WIDTHS)
        self.employee = gr.Textbox(label="Код працівника (псевдонім)", max_lines=1,
                                   placeholder="E-…")
        profile = gr.HTML()
        chart = gr.Plot(show_label=False, visible=False)
        with gr.Accordion("Фактичні відповіді анкети", open=False):
            answers = gr.HTML()
        self.inputs = [self.team, self.risk, self.previous, self.employee]
        self.option_outputs = [self.team, self.risk]
        self.profile_outputs = [profile, chart, answers]
        self.outputs = [count, self.people, *self.profile_outputs]

    def options(self, principal: Principal, options: SurveyOptions | None) -> list[Any]:
        teams = [(t.name, t.id) for t in options.teams] if options else []
        levels = [(f"{title}: {level.label.lower()}", f"{code}:{level.code}")
                  for code, title in RISKS.items()
                  for level in (options.risk_levels if options else ())]
        return [select([("Усі команди", 0), *teams]), select([("Усі", ANY), *levels])]

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        team_id, risk, previous, employee = inputs
        index, _, level = (risk or "").partition(":")
        rows = self.ctx.analytics.list_employees(
            principal, query.survey.id, team_id=team_id or None, filters=query.filters,
            risk_index=index or None, risk_level=level or None,
            has_previous=PREVIOUS.get(previous))
        header = c.page(c.query_header(query), c.muted(
            f"Період: {c.survey_label(query.survey)}. Знайдено працівників: {len(rows)}."))
        return [header, shown(employee_frame(rows)), *self.profile(principal, query, employee)]

    def profile(self, principal: Principal, query: Query | None, employee: str | None
                ) -> list[Any]:
        """Values of ``profile_outputs``."""
        employee = (employee or "").strip()
        if not employee or query is None:
            return [shown(c.page(c.muted(NOT_SELECTED))), hidden(), hidden()]
        service = self.ctx.analytics
        data = service.employee_profile(principal, employee)
        if data.periods:
            chart = shown(charts.employee_history(data.periods, KEY_INDICES))
            period = next((p for p in data.periods if p.survey.id == query.survey.id), None)
            body = [] if period else [c.banner(
                "У вибраному опитуванні анкети немає. Показано останню наявну.", "warning")]
            changes: Mapping[str, Change] = {
                code: i.change for code, i in (period or data.periods[-1]).indices.items()}
            if period and query.compare_to:
                changes = service.compare_employee(principal, employee, query.survey.id,
                                                   query.compare_to)
            current = period or data.periods[-1]
            body += [conclusion(data, current), assessment(data, current, changes)]
            if principal.has(Permission.VIEW_PREDICTIONS):
                body.append(forecasts(self.ctx.models.employee_predictions(principal, employee)))
            if principal.has(Permission.VIEW_RECOMMENDATIONS):
                body.append(advice_section(
                    self.ctx.advice.employee(principal, employee, current.survey.id)))
        else:
            chart = hidden()
            body = [c.banner("Анкет немає, є лише записи про події.")]
        answers = service.employee_answers(
            principal, employee, include_text=principal.has(Permission.VIEW_TEXT_RESPONSES))
        return [shown(c.page(general(data), *body, history_table(data), events_table(data),
                             flags_list(data), c.muted(c.ETHICS_NOTE))),
                chart, shown(answers_html(answers, data.factor_labels))]

    @staticmethod
    def selected(event: gr.SelectData) -> str:
        """Pseudonym from a clicked row (also after sorting in the browser)."""
        row = getattr(event, "row_value", None)
        if not row:
            raise InvalidRequestError("Не вдалося визначити вибраний рядок.")
        return str(row[0])


def employee_frame(rows: Sequence[EmployeeRow]) -> pd.DataFrame:
    def rounded(value: float | None) -> float | None:
        return None if value is None else round(value, 1)

    return pd.DataFrame([[
        r.pseudonymous_id, r.team, r.position or c.DASH, r.job_level or c.DASH,
        rounded(r.values.get("engagement")),
        *(cell for code in RISKS for cell in (
            rounded(r.values.get(code)), LEVEL_LABELS.get(r.levels.get(code) or "", c.DASH))),
        "так" if r.has_previous else "ні"] for r in rows], columns=COLUMNS)


# --------------------------------------------------------------------------- sections


def day(value: date | None) -> str:
    return f"{value:%d.%m.%Y}" if value else c.DASH


def general(data: EmployeeProfile) -> str:
    return c.heading(f"Працівник {data.pseudonymous_id}") + (
        c.banner("DEMO: синтетичний працівник.", "demo") if data.is_demo else "") + c.table(
        ("Команда", "Посада", "Рівень посади", "Стаж, років", "Статус"),
        [[c.esc(data.team), c.esc(data.position), c.esc(data.job_level),
          c.number(data.tenure_years), "працює" if data.active else "звільнення зафіксовано"]])


def conclusion(data: EmployeeProfile, period: EmployeePeriod) -> str:
    return "".join([
        c.heading("Висновок системи"), c.muted(f"Опитування: {c.survey_label(period.survey)}."),
        c.facts(conclusion_facts(period, data.factor_labels)),
        *(c.banner(text, "warning") for text in conclusion_warnings(period)),
        c.muted(CONCLUSION_NOTE)])


def advice_section(advice: Sequence[Advice]) -> str:
    return c.heading("Рекомендації для розмови") + (
        c.advice_cards(advice) + c.muted(ADVICE_NOTE) if advice
        else c.muted("За поточними факторами рекомендацій немає."))


def assessment(data: EmployeeProfile, period: EmployeePeriod,
               changes: Mapping[str, Change]) -> str:
    rows = []
    for code, i in period.indices.items():
        quality = STATUS_LABELS[i.status]
        rows.append([
            c.esc(i.title) + (f' <span class="pa-muted">({quality})</span>' if quality else ""),
            c.pct(i.value), *c.change_cells(changes.get(code)),
            c.assessment(i.level, i.level_label, i.is_problem), f"{i.n_valid} з {i.n_total}"])
    factors = c.table(("Фактор", "Звідки відомо"), [
        [c.esc(data.factor_labels.get(code, code)),
         ", ".join(ORIGIN_LABELS[s] for s in FactorSource if s in sources)]
        for code, sources in period.factors.items()])
    return "".join([
        c.heading("Автоматичні оцінки системи"),
        c.muted(f"Опитування: {c.survey_label(period.survey)}."),
        c.table(("Показник", "Поточне", "Попереднє", "Зміна", "Статус", "Оцінка",
                 "Враховано складових"), rows, numeric=(1, 2, 3, 6)),
        c.muted(f"Намір звільнитися. {c.INTENT_NOTE}"), c.muted(f"Вигорання. {c.BURNOUT_NOTE}"),
        c.heading("Фактори ризику"),
        factors if period.factors else c.muted("Факторів не виявлено.")])


def forecasts(rows: Sequence[PredictionView]) -> str:
    parts = [c.heading("Прогноз моделі")]
    if not rows:
        return "".join([*parts, c.muted("Прогнозу немає: його рахує HR на вкладці «Моделі», коли "
                                        "є придатна модель і свіжа анкета.")])
    for p in rows:
        attrition = p.kind is ModelKind.ATTRITION
        if p.status is ModelStatus.DEMO:
            parts.append(c.banner(DEMO_MODEL_NOTE, "demo"))
        level = LEVEL_LABELS.get(p.level or "", c.DASH)
        parts.append(c.facts([
            ("Що прогнозується", f"звільнення за власним бажанням протягом {p.horizon_months} міс. "
             "після анкети" if attrition else "індекс вигорання в наступному опитуванні"),
            ("Оцінка", f"{percent(p.probability)}; у середньому {percent(p.base_rate)}"
             if attrition else c.pct(p.value)),
            ("Рівень", f"{level} (порівняно із середньою часткою звільнень)" if attrition
             else level),
            ("Анкета", f"{p.survey_code or c.DASH}, {day(p.snapshot_date)}"),
            ("Модель", f"{p.model_name}, {ALGORITHM_LABELS[p.algorithm]}"),
            ("Розраховано", local_time(p.created_at))]))
        if p.reliability in RELIABILITY_NOTES:
            parts.append(c.banner(RELIABILITY_NOTES[p.reliability], "warning"))
        if p.contributions:
            parts += [c.table(("Що вплинуло на оцінку", "Значення", "Напрям"), [
                [c.esc(x.title), feature_value(x), "підвищує" if x.raises else "знижує"]
                for x in p.contributions]), c.muted(CONTRIBUTION_NOTE)]
    return "".join([*parts, c.muted(
        "Прогноз може помилятися й не гарантує, що подія станеться. Не приймайте лише за ним "
        "рішень про людину.")])


def percent(share: float | None) -> str:
    return c.pct(None if share is None else share * 100)


def feature_value(x: ContributionView) -> str:
    if x.value is None:
        return "немає даних"
    if x.feature in ("role_changed", "comp_changed", "has_previous"):
        return "так" if x.value else "ні"
    if x.feature.startswith(CHANGE):
        return c.points(x.value)
    return c.number(x.value) if x.feature == "tenure" else c.pct(x.value)


def history_table(data: EmployeeProfile) -> str:
    if not data.periods:
        return ""
    return c.heading("Історія опитувань") + c.table(
        ("Опитування", "Дата відповіді", "Команда", "Посада", "Залученість", *RISKS.values()),
        [[c.esc(c.survey_label(p.survey)), day(p.submitted_at), c.esc(p.team), c.esc(p.position),
          *(c.pct(p.indices[code].value) if code in p.indices else c.DASH
            for code in ("engagement", *RISKS))] for p in data.periods], numeric=(4, 5, 6))


def events_table(data: EmployeeProfile) -> str:
    if not data.events:
        return ""
    rows = []
    for e in data.events:
        codes = [*([e.primary_factor] if e.primary_factor else []), *e.additional_factors]
        rows.append([
            "Звільнення" if e.source is EventSource.HRIS else "Бажання звільнитися в минулому",
            day(e.event_date), day(e.response_date), day(e.termination_date),
            c.esc("; ".join(data.factor_labels.get(f, f) for f in codes)),
            c.esc(e.intention_level), OUTCOMES[e.outcome] if e.outcome else c.DASH])
    return c.heading("Події") + c.table(
        ("Подія", "Дата події", "Дата відповіді", "Дата звільнення", "Фактори", "Намір (1–5)",
         "Результат"), rows) + c.muted(
        "Минулі події описано з пам'яті, тому їхні дати можуть бути приблизними.")


def flags_list(data: EmployeeProfile) -> str:
    if not data.flags:
        return ""
    return c.heading("Суперечності у відповідях") + "".join(
        c.banner(f"{f.survey_code}: {f.message}" if f.survey_code else f.message, "warning")
        for f in data.flags)


def answers_html(data: EmployeeAnswers, labels: Mapping[str, str]) -> str:
    """The newest survey first. Open answers keep line breaks and are escaped."""

    def text(value: str | None) -> str:
        return (f'<span class="pa-text">{c.esc(value)}</span>' if value
                else '<span class="pa-muted">немає відповіді</span>')

    def analysis(result: TextResult | None) -> str:
        if result is None:
            return ""
        review = ("<br>" + c.status("yellow", "!", "Потребує перевірки")
                  if result.needs_review else "")
        return (f'<br><span class="pa-muted">Автоматичний аналіз. '
                f"{c.esc(summary(result, labels))}</span>{review}")

    parts = [c.muted("Відповіді показано так, як їх надано в анкеті.")]
    for p in reversed(data.periods):
        rows, block = [], None
        for a in p.answers:
            rows.append([c.esc(a.block) if a.block != block else "", c.esc(a.question),
                         text(a.answer) + analysis(a.analysis)])
            block = a.block
        parts += [c.heading(c.survey_label(p.survey)),
                  c.table(("Блок", "Питання", "Відповідь"), rows)]
    if data.event_texts:
        parts += [c.heading("Відповіді про минулі події"), c.table(
            ("Дата події", "Питання", "Відповідь"),
            [[day(t.event_date), c.esc(t.question), text(t.text)] for t in data.event_texts])]
    return c.page(*parts)
