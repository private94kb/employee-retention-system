"""Structure of the input Excel workbook (template, DEMO file and future import).

Sheets: «Відповіді» (one row = one submission), «Ретроспективні події» (TZ §5.10),
«Звільнення» (actual terminations), «Довідник» (questions and allowed values), «Інфо»
(dataset type, methodology version, DEMO flag). Response columns are generated from the
methodology, so a new methodology version automatically yields a new template.
Headers are stable codes (``employee_id``, ``B2_Q1`` …); human titles go to the reference sheet
and header comments.
"""

from __future__ import annotations

from dataclasses import dataclass

from people_analytics.methodology import Methodology, Scale

SHEET_RESPONSES = "Відповіді"
SHEET_RETRO = "Ретроспективні події"
SHEET_TERMINATIONS = "Звільнення"
SHEET_REFERENCE = "Довідник"
SHEET_INFO = "Інфо"
SHEET_NAMES = (SHEET_RESPONSES, SHEET_RETRO, SHEET_TERMINATIONS, SHEET_REFERENCE, SHEET_INFO)

MULTI_SEPARATOR = "; "

# Code → label enumerations for the non-survey sheets.
DATE_PRECISION = {
    "exact": "Точна дата",
    "month": "Місяць",
    "quarter": "Квартал",
    "approx": "Приблизно",
}
RETRO_OUTCOMES = {
    "stayed": "Залишився(-лася)",
    "left": "Звільнився(-лася)",
    "unknown": "Невідомо",
}
TERMINATION_TYPES = {
    "voluntary": "За власним бажанням",
    "involuntary": "З ініціативи компанії",
    "other": "Інше",
}

# Keys of the «Інфо» sheet (column A); column B holds values.
INFO_DATASET_TYPE = "dataset_type"
INFO_METHODOLOGY_VERSION = "methodology_version"
INFO_ITEM_SET_HASH = "item_set_hash"
INFO_KNOWN_UNTIL = "terminations_known_until"  # every termination up to this day is listed
DATASET_DEMO = "DEMO"
DATASET_TEMPLATE = "TEMPLATE"
DATASET_REAL = "REAL"


@dataclass(frozen=True)
class ColumnSpec:
    code: str
    title: str
    dtype: str  # text | number | integer | date | choice | multi_choice
    required: str = "optional"  # required | desirable | optional
    list_name: str | None = None  # named list on «Довідник» used for a dropdown
    question_id: str | None = None
    min: float | None = None
    max: float | None = None


@dataclass(frozen=True)
class SheetSpec:
    name: str
    description: str
    columns: tuple[ColumnSpec, ...]

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(c.code for c in self.columns)


def scale_values(scale: Scale) -> list[str | int]:
    """Values offered in a dropdown for a scale (numbers for numeric scales, else labels)."""
    if scale.type == "numeric":
        assert scale.min is not None and scale.max is not None
        return list(range(scale.min, scale.max + 1))
    return [opt.label for opt in scale.options]


def response_columns(methodology: Methodology) -> tuple[ColumnSpec, ...]:
    columns: list[ColumnSpec] = []
    for field in methodology.metadata:
        if field.type == "category":
            assert field.scale is not None
            columns.append(ColumnSpec(field.id, field.title, "choice", field.required,
                                      list_name=field.scale.id))
        else:
            dtype = {"number": "number", "date": "date"}.get(field.type, "text")
            columns.append(ColumnSpec(field.id, field.title, dtype, field.required,
                                      min=field.min, max=field.max))
    for question in methodology.questions.values():
        scale = question.scale
        if scale.type == "numeric":
            spec = ColumnSpec(
                question.id, question.text, "integer", list_name=scale.id,
                question_id=question.id, min=scale.min, max=scale.max,
            )
        elif scale.type == "single_choice":
            spec = ColumnSpec(question.id, question.text, "choice", list_name=scale.id,
                              question_id=question.id)
        elif scale.type == "multi_choice":
            # Excel has no multi-select dropdown; a single choice still gets one.
            list_name = scale.id if question.choice_limit == 1 else None
            dtype = "choice" if question.choice_limit == 1 else "multi_choice"
            spec = ColumnSpec(question.id, question.text, dtype, list_name=list_name,
                              question_id=question.id)
        else:
            spec = ColumnSpec(question.id, question.text, "text", question_id=question.id)
        columns.append(spec)
    return tuple(columns)


def retro_columns(methodology: Methodology) -> tuple[ColumnSpec, ...]:
    return (
        ColumnSpec("employee_id", "Псевдонімізований ID працівника", "text", "required"),
        ColumnSpec("response_date", "Дата відповіді (коли описано подію)", "date", "required"),
        ColumnSpec("event_date", "Дата або початок періоду події", "date", "required"),
        ColumnSpec("event_date_precision", "Точність дати події", "choice", "required",
                   list_name="date_precision"),
        ColumnSpec("primary_factor", "Головна причина бажання звільнитися", "choice",
                   "desirable", list_name="factors"),
        ColumnSpec("additional_factors", "Додаткові фактори (через «; »)", "multi_choice"),
        ColumnSpec("intention_level", "Інтенсивність наміру звільнитися (1–5)", "integer",
                   list_name="likert5", min=1, max=5),
        ColumnSpec("decided_to_leave", "Чи прийняв(-ла) рішення звільнитися", "choice",
                   list_name="yes_no"),
        ColumnSpec("outcome", "Результат: залишився чи звільнився", "choice", "desirable",
                   list_name="retro_outcome"),
        ColumnSpec("actual_termination_date", "Фактична дата звільнення, якщо відома", "date"),
        ColumnSpec("final_decision_factor", "Що вплинуло на остаточне рішення", "text"),
        ColumnSpec("situation_changed", "Чи змінилася ситуація після події", "text"),
    )


def termination_columns() -> tuple[ColumnSpec, ...]:
    return (
        ColumnSpec("employee_id", "Псевдонімізований ID працівника", "text", "required"),
        ColumnSpec("termination_date", "Дата звільнення", "date", "required"),
        ColumnSpec("termination_type", "Тип звільнення", "choice", "desirable",
                   list_name="termination_type"),
        ColumnSpec("team", "Команда на момент звільнення", "text", "desirable"),
    )


def reference_lists(methodology: Methodology) -> dict[str, list[str | int]]:
    """Named lists placed on «Довідник» (dropdown sources and allowed values)."""
    lists: dict[str, list[str | int]] = {}
    for scale in methodology.scales.values():
        if scale.type != "text":
            lists[scale.id] = scale_values(scale)
    lists["factors"] = [f.label for f in methodology.factors.values()]
    lists["date_precision"] = list(DATE_PRECISION.values())
    lists["retro_outcome"] = list(RETRO_OUTCOMES.values())
    lists["termination_type"] = list(TERMINATION_TYPES.values())
    return lists


def workbook_sheets(methodology: Methodology) -> tuple[SheetSpec, ...]:
    """Data sheets of the workbook in order (reference and info sheets are built separately)."""
    return (
        SheetSpec(SHEET_RESPONSES, "Один рядок — одна анкета одного працівника в одному "
                  "опитуванні.", response_columns(methodology)),
        SheetSpec(SHEET_RETRO, "Ретроспективні події: минулі моменти бажання звільнитися. "
                  "Не є повноцінними історичними спостереженнями (ТЗ §5.10).",
                  retro_columns(methodology)),
        SheetSpec(SHEET_TERMINATIONS, "Фактичні звільнення (з HR-системи).",
                  termination_columns()),
    )
