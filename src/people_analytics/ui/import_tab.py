"""Import of survey files (TZ §4.1, scenario 1).

The uploaded file holds source employee ids. It is deleted from Gradio's cache right after it has
been read: the preview kept in the session contains everything that the commit needs.
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Any

import gradio as gr
import pandas as pd

from people_analytics.db.base import DatasetType, ImportStatus
from people_analytics.security.access_control import Permission, Principal
from people_analytics.services.analytics_service import InvalidRequestError
from people_analytics.services.import_service import (
    REPORT_HEADER,
    SEVERITY_LABELS,
    DuplicatePolicy,
    ImportBlockedError,
    ImportFailedError,
    ImportPreview,
    ImportResult,
)
from people_analytics.services.validation_service import Severity
from people_analytics.ui import components as c
from people_analytics.ui.base import Page
from people_analytics.ui.context import Query, sees_individuals

MAX_ISSUES_SHOWN = 200
PREVIEW_TTL = 3600  # seconds; answers should not stay in memory for long
PREVIEW_EXPIRED = "Перегляд застарів. Завантажте файл ще раз."
KIND_LABELS = {DatasetType.REAL: "Реальні дані", DatasetType.DEMO: "DEMO (синтетичні)"}
SAMPLE_COLUMNS = {"row": "Рядок", "employee": "Працівник (псевдонім)", "survey": "Опитування",
                  "date": "Дата", "team": "Команда", "answers": "Відповідей",
                  "flags": "Суперечностей"}
STATUS_TEXT = {
    ImportStatus.COMMITTED: ("Імпорт завершено.", "success"),
    ImportStatus.PARTIAL: ("Імпорт завершено частково: деякі рядки або значення пропущено.",
                           "success"),
    ImportStatus.CANCELLED: ("Імпорт скасовано: у файлі є записи, які вже збережено. Базу не "
                             "змінено. Щоб продовжити, оберіть іншу дію з дублікатами.",
                             "warning"),
}


class ImportPage(Page):
    key, title = "import", "Імпорт даних"

    def allowed(self, principal: Principal) -> bool:
        return principal.has(Permission.IMPORT_DATA)

    def build(self) -> None:
        self.preview_state = gr.State(None, time_to_live=PREVIEW_TTL)
        gr.Markdown("### 1. Завантажте файл\nПідтримуються .xlsx, .xls і .csv. Спершу система "
                    "лише перевірить файл: до підтвердження в базу нічого не записується.")
        with gr.Row():
            self.file = gr.File(label=f"Файл опитування (до {self.ctx.settings.max_upload_mb} МБ)",
                                file_types=[".xlsx", ".xls", ".csv"], height=150, scale=2)
            self.kind = gr.Radio(
                [("Не вказано", ""), *((label, k.value) for k, label in KIND_LABELS.items())],
                value="", label="Тип даних",
                info="Для CSV оберіть до завантаження. Для Excel тип береться з аркуша «Інфо».")
        self.result = gr.HTML()
        with gr.Column(visible=False) as self.review:
            gr.Markdown("### 2. Перевірте результат")
            self.summary = gr.HTML()
            with gr.Accordion("Перші анкети", open=False):
                self.sample = gr.Dataframe(interactive=False, show_label=False, max_height=320)
            self.issues = gr.Dataframe(interactive=False, wrap=True, max_height=360,
                                       label="Помилки й попередження")
            with gr.Row():
                self.report_format = gr.Radio([("Excel", "xlsx"), ("CSV", "csv")], value="xlsx",
                                              label="Формат звіту про помилки")
                self.report_button = gr.Button("Сформувати звіт про помилки")
                self.report_file = gr.File(label="Звіт", interactive=False, visible=False)
            with gr.Column(visible=False) as self.confirmation:
                gr.Markdown("### 3. Підтвердьте імпорт")
                self.policy = gr.Radio(
                    [("Скасувати імпорт", DuplicatePolicy.CANCEL.value),
                     ("Пропустити дублікати, додати лише нові", DuplicatePolicy.SKIP.value),
                     ("Замінити наявні дані", DuplicatePolicy.REPLACE.value)],
                    value=DuplicatePolicy.CANCEL.value, label="Що робити з дублікатами")
                self.confirm_replace = gr.Checkbox(
                    label="Підтверджую заміну: попередні відповіді буде видалено без відновлення")
                self.confirm_partial = gr.Checkbox(
                    label="Підтверджую, що рядки й значення з помилками не буде імпортовано")
                self.confirm_reimport = gr.Checkbox(
                    label="Підтверджую повторний імпорт цього самого файлу")
                self.commit_button = gr.Button("Імпортувати", variant="primary")
        with gr.Accordion("Суперечності у збережених відповідях", open=False):
            self.outputs = [gr.Dataframe(interactive=False, wrap=True, max_height=360,
                                         show_label=False)]
        self.confirmations = [self.policy, self.confirm_replace, self.confirm_partial,
                              self.confirm_reimport]
        self.preview_outputs = [
            self.file, self.preview_state, self.result, self.review, self.summary, self.sample,
            self.issues, self.report_file, self.confirmation, *self.confirmations]
        self.commit_outputs = [self.result, self.preview_state, self.review]

    def render_or_empty(self, principal: Principal, query: Query | None, *inputs: Any
                        ) -> list[Any]:
        """Contradictions of all surveys, so the selected period does not matter."""
        if not sees_individuals(principal):
            return [None]
        rows = [[f.pseudonymous_id, f.survey_code or c.DASH, f.message,
                 ", ".join(f.question_codes)]
                for f in self.ctx.analytics.consistency_flags(principal)]
        return [pd.DataFrame(rows, columns=["Працівник", "Опитування", "Суперечність",
                                            "Питання"])]

    # -- handlers --------------------------------------------------------------------

    def preview(self, principal: Principal, path: str | None, kind: str | None) -> list[Any]:
        """Values of ``preview_outputs``."""
        if not path:
            raise InvalidRequestError("Файл не завантажено.")
        try:
            preview = self.ctx.imports.preview(
                principal, path, dataset_type=DatasetType(kind) if kind else None)
        finally:
            discard_upload(path)
        possible = preview.can_commit_with_reimport
        return [
            None, preview, None, gr.update(visible=True), preview_summary(preview),
            pd.DataFrame([[str(row[k]) for k in SAMPLE_COLUMNS] for row in preview.sample()],
                         columns=list(SAMPLE_COLUMNS.values())),
            gr.update(value=issue_frame(preview), visible=bool(preview.issues)),
            gr.update(value=None, visible=False), gr.update(visible=possible),
            gr.update(value=DuplicatePolicy.CANCEL.value, visible=bool(preview.conflicts)),
            gr.update(value=False, visible=False),
            gr.update(value=False, visible=preview.needs_partial_confirmation),
            gr.update(value=False, visible=possible and not preview.can_commit)]

    def commit(self, principal: Principal, preview: ImportPreview | None, policy: str,
               confirm_replace: bool, confirm_partial: bool, confirm_reimport: bool
               ) -> list[Any]:
        """Values of ``commit_outputs``. If nothing was saved, the preview stays open."""
        if preview is None:
            return [c.page(c.banner(PREVIEW_EXPIRED, "warning")), None, gr.update(visible=False)]
        try:
            result = self.ctx.imports.commit(
                principal, preview, policy=policy, confirm_replace=bool(confirm_replace),
                confirm_partial=bool(confirm_partial), confirm_reimport=bool(confirm_reimport))
        except ImportBlockedError as exc:
            return [c.page(c.banner(str(exc), "warning")), preview, gr.update()]
        except ImportFailedError as exc:
            return [c.page(c.banner(str(exc), "error")), preview, gr.update()]
        saved = result.status is not ImportStatus.CANCELLED
        return [result_html(result), None if saved else preview, gr.update(visible=not saved)]

    def export(self, principal: Principal, preview: ImportPreview | None, fmt: str) -> Any:
        if preview is None:
            raise InvalidRequestError(PREVIEW_EXPIRED)
        path = self.ctx.imports.export_issues(principal, preview, fmt)
        return gr.update(value=str(publish(path)), visible=True)


def discard_upload(path: str) -> None:
    """Delete the uploaded copy, but only inside Gradio's own cache."""
    file, cache = Path(path).resolve(), Path(gr.utils.get_upload_folder()).resolve()
    if file.is_relative_to(cache) and file != cache:
        file.unlink(missing_ok=True)


def publish(path: Path) -> Path:
    """Copy into the cache under an unguessable folder; ``exports_dir`` itself is never served."""
    folder = Path(gr.utils.get_upload_folder()) / uuid.uuid4().hex
    folder.mkdir(parents=True)
    return Path(shutil.copy(path, folder / path.name))


def issue_frame(preview: ImportPreview) -> pd.DataFrame:
    """Critical issues first; the full list is in the report file."""
    issues = sorted(preview.issues, key=lambda i: i.severity is Severity.WARNING)
    return pd.DataFrame(
        [[SEVERITY_LABELS[i.severity],
          *(c.DASH if v is None else str(v)[:200] for v in (i.sheet, i.row, i.column, i.value)),
          i.message, i.hint] for i in issues[:MAX_ISSUES_SHOWN]], columns=list(REPORT_HEADER))


def preview_summary(preview: ImportPreview) -> str:
    critical = sum(i.severity is Severity.CRITICAL for i in preview.issues)
    kind = KIND_LABELS[preview.dataset_type] if preview.dataset_type else "не визначено"
    if not preview.can_commit_with_reimport:
        verdict = ("Імпорт неможливий: виправте критичні помилки й завантажте файл ще раз.",
                   "error")
    elif not preview.can_commit:
        verdict = ("Цей файл уже імпортовано. Повторний імпорт потрібно підтвердити.", "warning")
    elif preview.issues:
        verdict = ("Імпорт можливий. Перегляньте зауваження нижче.", "warning")
    else:
        verdict = ("Помилок не знайдено, файл готовий до імпорту.", "success")
    notes = [f"Нові {what}: {', '.join(items)}." for what, items in
             (("опитування", preview.new_surveys), ("команди", preview.new_teams)) if items]
    if len(preview.issues) > MAX_ISSUES_SHOWN:
        notes.append(f"У таблиці перші {MAX_ISSUES_SHOWN} зауважень, повний список — у звіті.")
    return c.page(
        c.banner(*verdict), c.muted(f"Файл: {preview.file_name}. Тип даних: {kind}."),
        c.cards(
            c.card("Рядків у файлі", str(preview.rows_total)),
            c.card("Коректних анкет", str(len(preview.data.submissions))),
            c.card("Коректних подій", str(len(preview.data.events))),
            c.card("Зауважень", str(len(preview.issues)), f"з них критичних: {critical}"),
            c.card("Уже є в базі", str(len(preview.conflicts)))),
        *map(c.muted, notes))


def result_html(result: ImportResult) -> str:
    text, kind = STATUS_TEXT[result.status]
    counts = "" if result.status is ImportStatus.CANCELLED else c.cards(
        c.card("Імпортовано рядків", str(result.successful_rows),
               f"з {result.total_rows}; індекси розраховано"),
        c.card("Відхилено", str(result.failed_rows)),
        c.card("Пропущено", str(result.skipped_rows)),
        c.card("Замінено", str(result.replaced_rows)))
    return c.page(c.banner(f"{text} Номер у журналі: {result.import_id}.", kind), counts)
