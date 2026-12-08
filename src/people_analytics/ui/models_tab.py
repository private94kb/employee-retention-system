"""Models (TZ §13.2 item 12, scenario 6): readiness of data, training, quality, forecasts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import gradio as gr

from people_analytics.ml.config import ModelKind, get_ml_config
from people_analytics.ml.dataset import EXCLUSION_LABELS
from people_analytics.ml.readiness import Readiness
from people_analytics.presentation import (
    ALGORITHM_LABELS,
    DEMO_MODEL_NOTE,
    MODEL_KIND_LABELS,
    MODEL_STATUS_LABELS,
    local_time,
)
from people_analytics.security.access_control import Permission, Principal
from people_analytics.services.analytics_service import InvalidRequestError, SurveyOptions
from people_analytics.services.model_service import ModelView, SurveyOption
from people_analytics.ui import charts
from people_analytics.ui import components as c
from people_analytics.ui.base import Page, hidden, select, shown
from people_analytics.ui.context import Query
from people_analytics.ui.initiatives_tab import DATE_FORMAT, parse_day

DEMO, REAL = "demo", "real"
SCORES = {"pr_auc": "PR-AUC", "roc_auc": "ROC-AUC", "recall": "Recall", "precision": "Precision",
          "f1": "F1", "accuracy": "Accuracy", "brier": "Brier (менше — краще)",
          "mae": "MAE, пунктів", "rmse": "RMSE, пунктів", "r2": "R²"}
BASELINES = {"as_now": "«Як зараз»", "mean": "Середнє"}
NO_SURVEYS = "Опитувань цього типу ще немає."
CHOOSE_SURVEYS = "Оберіть хоча б одне опитування."
NO_MODELS = "Моделей ще немає."


class ModelsPage(Page):
    key, title = "models", "Моделі"

    def allowed(self, principal: Principal) -> bool:
        return principal.has(Permission.MANAGE_MODELS)

    def build(self) -> None:
        header = gr.HTML()
        with gr.Row():
            kind = gr.Radio([(v, k.value) for k, v in MODEL_KIND_LABELS.items()],
                            value=ModelKind.ATTRITION.value, label="Модель", interactive=True)
            self.source = gr.Radio([("DEMO", DEMO), ("Реальні", REAL)], value=REAL, label="Дані",
                                   interactive=True)
        self.surveys = gr.CheckboxGroup([], label="Опитування", interactive=True)
        with gr.Row(visible=False, equal_height=True) as known_row:
            self.known = gr.Textbox(label="Для вибраних опитувань усі звільнення відомі до",
                                    placeholder="ДД.ММ.РРРР", max_lines=1)
            self.known_button = gr.Button("Зберегти дату", scale=0, min_width=160)
        readiness = gr.HTML()
        self.train_button = gr.Button("Навчити модель", variant="primary", interactive=False)
        self.model = gr.Dropdown([], label="Версія моделі", interactive=True)
        details = gr.HTML()
        chart = gr.Plot(show_label=False, visible=False)
        with gr.Row():
            self.activate_button = gr.Button("Активувати", visible=False)
            self.predict_button = gr.Button("Розрахувати прогнози", visible=False)
        self.inputs = [kind, self.source, self.surveys, self.model]
        self.option_outputs = [self.source, self.surveys]
        self.outputs = [header, self.surveys, known_row, self.known, readiness, self.train_button,
                        self.model, details, chart, self.activate_button, self.predict_button]

    def options(self, principal: Principal, options: SurveyOptions | None) -> list[Any]:
        """Real data first, if there are any; all surveys are chosen."""
        if not self.allowed(principal):
            return [gr.skip(), gr.skip()]
        real = self.ctx.models.surveys(principal, is_demo=False)
        found = real or self.ctx.models.surveys(principal, is_demo=True)
        return [gr.update(value=REAL if real or not found else DEMO),
                survey_choices(found, [s.id for s in found])]

    def render_or_empty(self, principal: Principal, query: Query | None, *inputs: Any
                        ) -> list[Any]:
        """The period at the top does not matter here: an administrator does not even have it."""
        return self.render(principal, query, *inputs)

    def render(self, principal: Principal, query: Query | None, *inputs: Any) -> list[Any]:
        kind_code, source, chosen, model_id = inputs
        kind, is_demo = ModelKind(kind_code), source == DEMO
        service = self.ctx.models
        found = service.surveys(principal, is_demo=is_demo)
        known = {s.id for s in found}
        chosen = list(chosen or ())
        if not set(chosen) <= known:  # the other data type was shown before
            chosen = sorted(known)
        result = service.readiness(principal, kind, chosen) if chosen else None
        dates = {s.known_until for s in found if s.id in chosen}
        day = dates.pop() if len(dates) == 1 else None
        models = service.list_models(principal, kind, is_demo=is_demo)
        choice = select([(model_label(m), m.id) for m in models], model_id)
        view = next((m for m in models if m.id == choice["value"]), None)
        about_people = principal.has(Permission.VIEW_PREDICTIONS)
        header = c.page(
            c.banner(c.DEMO_NOTE, "demo") if is_demo else "",
            c.muted("Вибір періоду й фільтри вгорі сторінки на цю вкладку не впливають.")
            if query else "")
        bins = view.metrics.get("calibration") if view else None
        return [
            header, survey_choices(found, chosen),
            gr.update(visible=about_people and bool(chosen) and kind is ModelKind.ATTRITION),
            gr.update(value=f"{day:{DATE_FORMAT}}" if day else ""),
            c.page(readiness_html(result) if result
                   else c.banner(CHOOSE_SURVEYS if found else NO_SURVEYS)),
            gr.update(interactive=bool(result and result.ready)),
            {**choice, "visible": bool(models)},
            c.page(c.heading("Результати моделі"), model_html(view) if view
                   else c.muted(NO_MODELS)),
            shown(charts.calibration(bins)) if bins else hidden(),
            gr.update(visible=bool(about_people and view and view.can_activate)),
            gr.update(visible=bool(about_people and view and view.can_predict))]

    # -- actions: the page is rendered again afterwards ----------------------------------

    def save_known(self, principal: Principal, chosen: Sequence[int] | None, text: str | None
                   ) -> None:
        day, ids = parse_day(text, "Дата"), set(chosen or ())
        if day is None:  # the field is also empty when the dates differ
            dates = {s.known_until for is_demo in (False, True)
                     for s in self.ctx.models.surveys(principal, is_demo=is_demo) if s.id in ids}
            if len(dates) > 1:
                raise InvalidRequestError("У вибраних опитувань різні дати. Вкажіть дату або "
                                          "оберіть одне опитування.")
        self.ctx.models.set_known_until(principal, ids, day)
        gr.Info("Дату збережено." if (text or "").strip() else "Дату прибрано.", title="Готово")

    def train(self, principal: Principal, kind_code: str, chosen: Sequence[int] | None) -> Any:
        """Selects the new version."""
        kind = ModelKind(kind_code)
        model_id = self.ctx.models.train(principal, kind, chosen or ())
        for is_demo in (False, True):
            models = self.ctx.models.list_models(principal, kind, is_demo=is_demo)
            if model_id in [m.id for m in models]:
                gr.Info("Модель навчено й перевірено.", title="Готово")
                return select([(model_label(m), m.id) for m in models], model_id)
        raise InvalidRequestError("Модель не знайдено. Оновіть сторінку.")

    def activate(self, principal: Principal, model_id: int | None) -> None:
        self.ctx.models.activate(principal, model_id or 0)
        gr.Info("Модель активовано.", title="Готово")

    def predict(self, principal: Principal, model_id: int | None) -> None:
        run = self.ctx.models.predict(principal, model_id or 0)
        skipped = [f"{n} — {why}" for n, why in (
            (run.outdated, "анкета застаріла"), (run.incomparable, "інші питання в анкеті")) if n]
        gr.Info(f"Прогнозів: {run.created}. Вони показані в профілях працівників."
                + (f" Без прогнозу: {'; '.join(skipped)}." if skipped else ""), title="Готово")


# --------------------------------------------------------------------------- sections


def survey_choices(found: Sequence[SurveyOption], chosen: Sequence[int]) -> Any:
    def label(s: SurveyOption) -> str:
        known = f"звільнення до {s.known_until:{DATE_FORMAT}}" if s.known_until \
            else "дату звільнень не вказано"
        return f"{s.code} · {s.survey_date:{DATE_FORMAT}} · анкет: {s.submissions} · {known}"

    return gr.update(choices=[(label(s), s.id) for s in found], value=list(chosen),
                     visible=bool(found))


def model_label(model: ModelView) -> str:
    return (f"{local_time(model.training_date)} · {ALGORITHM_LABELS[model.algorithm]} · "
            f"{MODEL_STATUS_LABELS[model.status]} · № {model.id}")


def yes(ok: bool) -> str:
    return c.status("green", "✔", "так") if ok else c.status("red", "✖", "ні")


def readiness_html(result: Readiness) -> str:
    parts = [c.heading("Готовність даних"), c.table(
        ("Перевірка", "Є", "Потрібно", "Виконано"),
        [[c.esc(x.title), str(x.have), f"від {x.need}", yes(x.ok)] for x in result.checks],
        numeric=(1, 2))]
    if not result.ready:
        parts.append(c.banner("Даних для навчання недостатньо. Індекси, ризики й фактори "
                              "розраховуються, як і раніше.", "warning"))
        parts.append("<h4>Що зібрати</h4><ul>" + "".join(
            f"<li>{c.esc(hint)}</li>" for hint in result.missing) + "</ul>")
    parts += [c.banner(text, "warning") for text in result.warnings]
    if result.excluded:
        parts.append("<h4>Анкети, які не використано</h4>" + c.table(
            ("Причина", "Кількість"),
            [[c.esc(EXCLUSION_LABELS[label]), str(n)]
             for label, n in sorted(result.excluded.items(), key=lambda x: -x[1])], numeric=(1,)))
    return "".join(parts)


def model_html(view: ModelView) -> str:
    m, evaluation = view.metrics, view.metrics["evaluation"]
    later = evaluation["type"] == "later_wave"
    attrition = view.kind is ModelKind.ATTRITION
    facts = [
        ("Версія", view.name), ("Алгоритм", ALGORITHM_LABELS[view.algorithm]),
        ("Статус", MODEL_STATUS_LABELS[view.status]), ("Опитування", ", ".join(view.surveys)),
        ("Прогноз", f"звільнення за власним бажанням протягом {view.horizon_months} міс."
         if attrition else "індекс вигорання в наступному опитуванні"),
        ("Перевірка", f"хвиля {evaluation['wave']}: {evaluation['n_test']} анкет людей, яких "
         f"модель не бачила; навчання — до {evaluation['n_train']} раніших анкет інших людей"
         if later
         else f"{evaluation['n_test']} анкет: інші люди, але той самий період")]
    warnings = []
    if view.is_demo:
        warnings.append(c.banner(DEMO_MODEL_NOTE, "demo"))
    if view.limited:
        warnings.append(c.banner("Модель не перевірено на пізнішому періоді. Активувати її не "
                                 "можна.", "warning"))
    events = evaluation.get("events_test")
    if events is not None and events < get_ml_config().readiness.events:
        warnings.append(c.banner(
            f"У перевірній хвилі лише {events} звільнень. За такої кількості добрий результат "
            "може бути випадковим.", "warning"))
    baselines = {"Базовий прогноз": m["baseline"]} if attrition else {
        BASELINES[code]: scores for code, scores in m["baselines"].items()}
    interval = m["interval"]
    return "".join([
        c.facts(facts), *warnings, "<h4>Якість порівняно з базовим прогнозом</h4>",
        scores_table(m["model"], baselines),
        c.muted(f"{interval['title']}: 95 % інтервал від {c.number(interval['low'], 3)} до "
                f"{c.number(interval['high'], 3)}."),
        confusion_html(m) if attrition else "", criteria_html(view), candidates_html(view),
        c.muted("Метрики отримано на анкетах, яких модель не бачила. Після перевірки модель "
                "навчено ще раз на всіх анкетах із відомим результатом."
                + ("" if attrition else " Це прогноз індексу анкети, а не медичний діагноз."))])


def scores_table(model: Mapping[str, Any], baselines: Mapping[str, Mapping[str, Any]]) -> str:
    return c.table(("Метрика", "Модель", *baselines), [
        [title, c.number(model[code], 3), *(c.number(b[code], 3) for b in baselines.values())]
        for code, title in SCORES.items() if code in model],
        numeric=range(1, 2 + len(baselines)))


def confusion_html(metrics: Mapping[str, Any]) -> str:
    x = metrics["model"]["confusion"]
    return "<h4>Матриця помилок</h4>" + c.table(
        ("Насправді", "Модель: звільниться", "Модель: залишиться"),
        [["Звільнилися", str(x["tp"]), str(x["fn"])], ["Залишилися", str(x["fp"]), str(x["tn"])]],
        numeric=(1, 2)) + c.muted(
        f"«Звільниться» — ймовірність від {c.number(metrics['threshold'] * 100)}%. Поріг обрано на "
        "навчальних даних як баланс пропущених і хибних сигналів.")


def criteria_html(view: ModelView) -> str:
    return "<h4>Критерії активації</h4>" + c.table(
        ("Критерій", "Значення", "Межа", "Виконано"),
        [[c.esc(x["title"]), c.number(x["value"], 3), c.number(x["need"], 3), yes(x["ok"])]
         for x in view.metrics["criteria"]], numeric=(1, 2)) + c.muted(
        "Межі технічні, це не наукові нормативи.")


def candidates_html(view: ModelView) -> str:
    rows = view.metrics["candidates"]
    if not rows:
        return ""
    score = "PR-AUC" if view.kind is ModelKind.ATTRITION else "MAE, пунктів (менше — краще)"
    return "<h4>Вибір алгоритму на навчальних даних</h4>" + c.table(
        ("Алгоритм", score, "Обрано"),
        [[ALGORITHM_LABELS[x["algorithm"]], c.number(x["score"], 3),
          "так" if x["chosen"] else ""] for x in rows], numeric=(1,)) + c.muted(
        "Складніший алгоритм обирається, лише якщо він помітно кращий за простий.")
