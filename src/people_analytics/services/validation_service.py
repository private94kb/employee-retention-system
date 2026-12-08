"""Validation of an uploaded workbook (TZ §4.1.1–4.1.2, §6.1–6.2). Pure: no database, no files.

Every finding is an :class:`ImportIssue` with the sheet, row, column, value, description and a
hint. Its :class:`Effect` says what happens to the data:

* ``BLOCKS_FILE`` — nothing can be imported;
* ``REJECTS_ROW`` — the row lacks an id / date / team and is left out;
* ``SKIPS_ROW`` — a repeated row of the same file, the first one is used;
* ``DROPS_VALUE`` — a value outside its scale is treated as missing, the row is kept;
* ``CONFLICT`` — the record already exists in the database (the duplicate policy decides);
* ``NOTE`` — nothing is lost: a blank answer, an ignored column, a contradiction to review.

Contradictory answers are flagged, never corrected. Source employee ids are replaced with
pseudonyms here, so parsed data never carries them.
"""

from __future__ import annotations

import enum
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from people_analytics import data_schema as ds
from people_analytics.db.base import DatasetType, EventSource
from people_analytics.methodology import (
    EncodedAnswer,
    EncodingError,
    Methodology,
    is_blank,
    normalize_label,
)
from people_analytics.security.pseudonymization import Pseudonymizer, normalize_identifier

MIN_DATE = date(2000, 1, 1)
DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S")
MAX_ID_LENGTH = 64
MAX_NAME_LENGTH = 128
EXCEL_ERRORS = frozenset({"#N/A", "#NAME?", "#NULL!", "#NUM!", "#REF!", "#VALUE!", "#DIV/0!"})
ACTIVE_SEARCH = frozenset({"active", "interviewing", "has_offer"})
# Metadata with its own Submission column; the rest goes to ``Submission.context``.
SUBMISSION_FIELDS = frozenset({"employee_id", "team", "position", "job_level", "tenure_years",
                               "survey_date", "survey_id"})


class Severity(enum.StrEnum):
    CRITICAL = "critical"
    WARNING = "warning"


class Effect(enum.StrEnum):
    BLOCKS_FILE = "blocks_file"
    REJECTS_ROW = "rejects_row"
    SKIPS_ROW = "skips_row"
    DROPS_VALUE = "drops_value"
    CONFLICT = "conflict"
    NOTE = "note"


CRITICAL_EFFECTS = frozenset({Effect.BLOCKS_FILE, Effect.REJECTS_ROW})
# Part of the file is not imported: the user has to confirm it explicitly.
LOSSY_EFFECTS = frozenset({Effect.REJECTS_ROW, Effect.SKIPS_ROW, Effect.DROPS_VALUE})


@dataclass(frozen=True)
class ImportIssue:
    code: str
    effect: Effect
    message: str
    hint: str = ""
    sheet: str | None = None
    row: int | None = None  # row number as shown in Excel
    column: str | None = None
    value: Any = None

    @property
    def severity(self) -> Severity:
        return Severity.CRITICAL if self.effect in CRITICAL_EFFECTS else Severity.WARNING


@dataclass(frozen=True)
class RawSheet:
    """A sheet as read from the file: header cells and data rows with their Excel numbers."""

    header: tuple[Any, ...]
    rows: tuple[tuple[int, tuple[Any, ...]], ...]


@dataclass(frozen=True)
class RawWorkbook:
    sheets: Mapping[str, RawSheet]
    info: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ParsedFlag:
    rule_code: str
    message: str
    columns: tuple[str, ...]


@dataclass
class ParsedSubmission:
    row: int
    employee: str  # pseudonym
    survey: str
    submitted_at: date
    team: str
    position: str | None = None
    job_level: str | None = None
    tenure_years: float | None = None
    context: dict[str, str] = field(default_factory=dict)
    answers: dict[str, EncodedAnswer] = field(default_factory=dict)  # non-missing only
    flags: list[ParsedFlag] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str]:
        return self.employee, self.survey


@dataclass
class ParsedEvent:
    sheet: str
    row: int
    employee: str  # pseudonym
    source: EventSource
    values: dict[str, Any]  # AttritionEvent columns
    team: str | None = None
    flags: list[ParsedFlag] = field(default_factory=list)

    @property
    def key(self) -> tuple[Any, ...]:
        return event_key(self.employee, self.source, self.values.get)


def event_key(employee: str, source: EventSource, get: Callable[[str], Any]) -> tuple[Any, ...]:
    """Identity of an event: the same key in another import is the same event."""
    if source is EventSource.HRIS:
        return employee, source, get("actual_termination_date")
    return employee, source, get("response_date"), get("event_date"), get("primary_factor")


@dataclass
class ValidationResult:
    dataset_type: DatasetType | None = None
    submissions: list[ParsedSubmission] = field(default_factory=list)
    events: list[ParsedEvent] = field(default_factory=list)
    issues: list[ImportIssue] = field(default_factory=list)
    sheet_rows: dict[str, int] = field(default_factory=dict)  # non-blank rows per sheet
    known_until: date | None = None  # terminations are complete up to this day

    @property
    def rows_total(self) -> int:
        return sum(self.sheet_rows.values())

    def rows_with(self, effect: Effect) -> int:
        return len({(i.sheet, i.row) for i in self.issues if i.effect is effect})


# --------------------------------------------------------------------------- value helpers


def clean_name(value: Any) -> str:
    """Display form of a name: NFC, single spaces. Compare with ``normalize_label``."""
    return " ".join(unicodedata.normalize("NFC", str(value)).split())


def parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        for fmt in DATE_FORMATS:
            try:
                return datetime.strptime(value.strip(), fmt).date()
            except ValueError:
                continue
    return None


def _is_control(char: str) -> bool:
    return char == "�" or (unicodedata.category(char) == "Cc" and char not in "\n\r\t")


def _has_invisible(text: str) -> bool:
    """Control, zero-width and unassigned characters: two ids that look equal but differ."""
    return any(c == "�" or unicodedata.category(c).startswith("C") for c in text)


def _parse_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", "."))
        except ValueError:
            return None
    return None


def _match_code(value: Any, options: Mapping[str, str]) -> str | None:
    wanted = normalize_label(int(value) if isinstance(value, float) and value.is_integer()
                             else value)
    for code, label in options.items():
        if wanted in (normalize_label(code), normalize_label(label)):
            return code
    return None


def _allowed(labels: Iterable[str]) -> str:
    return "Допустимі значення: " + "; ".join(labels) + "."


# --------------------------------------------------------------------------- row reader


class _Row:
    """Typed access to the cells of one row; every problem is reported and remembered."""

    def __init__(self, sheet: str, number: int, cells: Mapping[str, Any],
                 issues: list[ImportIssue], today: date):
        self.sheet, self.number, self.cells = sheet, number, cells
        self.issues, self.today = issues, today
        self.rejected = False

    def report(self, code: str, effect: Effect, column: str, message: str, hint: str) -> None:
        self.issues.append(ImportIssue(code, effect, message, hint, self.sheet, self.number,
                                       column, self.cells.get(column)))
        if effect is Effect.REJECTS_ROW:
            self.rejected = True

    def _blank(self, column: str, required: bool, note: bool) -> None:
        if required:
            self.report("missing_required", Effect.REJECTS_ROW, column,
                        "Не заповнено обов'язкове поле.", "Заповніть клітинку.")
        elif note and column in self.cells:
            self.report("missing_value", Effect.NOTE, column, "Значення не заповнено.",
                        "Якщо дані відомі, додайте їх; інакше поле залишиться порожнім.")

    def _invalid(self, column: str, required: bool, message: str, hint: str,
                 code: str = "invalid_value") -> None:
        self.report(code, Effect.REJECTS_ROW if required else Effect.DROPS_VALUE, column,
                    message, hint)

    def name(self, column: str, *, required: bool = False, note: bool = True,
             max_length: int = MAX_NAME_LENGTH) -> str | None:
        """Identifier, team or position: short, printable, with at least one letter or digit."""
        raw = self.cells.get(column)
        if is_blank(raw):
            return self._blank(column, required, note)
        if isinstance(raw, date | bool) or str(raw).strip() in EXCEL_ERRORS:
            return self._invalid(column, required, "Очікується текст.",
                                 "Перевірте формат клітинки та формулу.")
        text = normalize_identifier(raw)
        if _has_invisible(text):
            return self._invalid(column, required, "Є невидимі або пошкоджені символи.",
                                 "Введіть значення заново вручну.", "invalid_characters")
        if len(text) > max_length or not any(c.isalnum() for c in text):
            return self._invalid(column, required, "Некоректна назва або ідентифікатор.",
                                 f"До {max_length} символів, має бути хоча б одна літера чи цифра.")
        return text

    def date(self, column: str, *, required: bool = False, future: bool = False) -> date | None:
        raw = self.cells.get(column)
        if is_blank(raw):
            return self._blank(column, required, note=False)
        value = parse_date(raw)
        if value is None:
            return self._invalid(column, required, "Не вдалося розпізнати дату.",
                                 "Формат: РРРР-ММ-ДД або ДД.ММ.РРРР.", "invalid_date")
        if value < MIN_DATE or (value > self.today and not future):
            return self._invalid(column, required, "Дата поза допустимим періодом.",
                                 f"Від {MIN_DATE.isoformat()} до сьогодні.", "invalid_date")
        return value

    def decimal(self, column: str, low: float | None, high: float | None) -> float | None:
        raw = self.cells.get(column)
        if is_blank(raw):
            return self._blank(column, False, note=True)
        value = _parse_number(raw)
        if (value is None or not (low is None or value >= low)
                or not (high is None or value <= high)):
            return self._invalid(column, False, "Некоректне число.",
                                 f"Очікується число від {low} до {high}.")
        return value

    def choice(self, column: str, options: Mapping[str, str], *, required: bool = False,
               note: bool = True) -> str | None:
        raw = self.cells.get(column)
        if is_blank(raw):
            return self._blank(column, required, note)
        code = _match_code(raw, options)
        if code is None:
            return self._invalid(column, required, "Значення немає в довіднику.",
                                 _allowed(options.values()))
        return code

    def choices(self, column: str, options: Mapping[str, str]) -> list[str]:
        raw = self.cells.get(column)
        if is_blank(raw):
            return []
        text = str(raw)
        parts = [p for p in text.split(";" if ";" in text else ",") if p.strip()]
        codes = [_match_code(p, options) for p in parts]
        if None in codes:
            self._invalid(column, False, "Одного зі значень немає в довіднику.",
                          _allowed(options.values()))
            return []
        return list(dict.fromkeys(c for c in codes if c is not None))

    def text(self, column: str) -> str | None:
        raw = self.cells.get(column)
        if is_blank(raw):
            return None
        text = str(raw).strip()
        if text in EXCEL_ERRORS:
            return self._invalid(column, False, "У клітинці помилка Excel замість тексту.",
                                 "Виправте формулу або введіть текст.")
        cleaned = "".join(c for c in text if not _is_control(c)).strip()
        if cleaned != text:
            self.report("invalid_characters", Effect.NOTE, column,
                        "Текст містить пошкоджені символи, їх буде вилучено.",
                        "Перевірте кодування файлу.")
        return cleaned or None


# --------------------------------------------------------------------------- validator


class WorkbookValidator:
    def __init__(self, methodology: Methodology, today: date):
        self.m = methodology
        self.today = today
        self.specs = {spec.name: spec for spec in ds.workbook_sheets(methodology)}

    def dataset_type(self, raw: RawWorkbook, declared: DatasetType | None,
                     issues: list[ImportIssue]) -> DatasetType | None:
        """DEMO / REAL from the file itself; ``declared`` only if the file does not say."""
        value = raw.info.get(ds.INFO_DATASET_TYPE)
        if is_blank(value) and declared is not None:
            return declared
        text = "" if is_blank(value) else str(value).strip().upper()
        if text in (ds.DATASET_DEMO, ds.DATASET_REAL):
            return DatasetType(text)
        issues.append(ImportIssue(
            "dataset_type", Effect.BLOCKS_FILE, "Не визначено, чи це DEMO, чи реальні дані.",
            f"На аркуші «{ds.SHEET_INFO}» вкажіть dataset_type: REAL для реальних даних, "
            "DEMO для синтетичних (для CSV тип обирають під час імпорту).",
            ds.SHEET_INFO, column=ds.INFO_DATASET_TYPE, value=value))
        return None

    def validate(self, raw: RawWorkbook, pseudonymizer: Pseudonymizer,
                 dataset_type: DatasetType | None) -> ValidationResult:
        result = ValidationResult(dataset_type=dataset_type)
        self._check_methodology(raw, result.issues)
        rows = {name: self._read_sheet(raw, spec, result)
                for name, spec in self.specs.items()}
        if result.rows_total == 0:
            result.issues.append(ImportIssue(
                "no_data_rows", Effect.BLOCKS_FILE, "У файлі немає рядків з даними.",
                f"Заповніть аркуш «{ds.SHEET_RESPONSES}»."))
        if any(i.effect is Effect.BLOCKS_FILE and i.code != "methodology_mismatch"
               for i in result.issues):
            return result

        submissions = [self._submission(r, pseudonymizer) for r in rows[ds.SHEET_RESPONSES]]
        result.submissions = self._unique_submissions(
            [s for s in submissions if s is not None], result.issues)
        self._note_missing_texts(rows[ds.SHEET_RESPONSES], result.issues)
        events = [self._retro(r, pseudonymizer) for r in rows[ds.SHEET_RETRO]]
        events += [self._termination(r, pseudonymizer) for r in rows[ds.SHEET_TERMINATIONS]]
        result.events = self._unique_events([e for e in events if e is not None], result.issues)
        result.known_until = self._known_until(raw, result.issues)

        for item, sheet in [*((s, ds.SHEET_RESPONSES) for s in result.submissions),
                            *((e, e.sheet) for e in result.events)]:
            for flag in item.flags:
                result.issues.append(ImportIssue(
                    flag.rule_code, Effect.NOTE, flag.message,
                    "Перевірте дані. Система їх не змінює, а лише позначає.",
                    sheet, item.row, ", ".join(flag.columns)))
        if not result.submissions and not result.events:
            result.issues.append(ImportIssue(
                "no_valid_rows", Effect.BLOCKS_FILE, "Жоден рядок не придатний до імпорту.",
                "Виправте критичні помилки в рядках і завантажте файл знову."))
        return result

    # -- structure -------------------------------------------------------------------

    def _check_methodology(self, raw: RawWorkbook, issues: list[ImportIssue]) -> None:
        for key, expected in ((ds.INFO_METHODOLOGY_VERSION, self.m.version),
                              (ds.INFO_ITEM_SET_HASH, self.m.item_set_hash())):
            value = raw.info.get(key)
            if is_blank(value):
                issues.append(ImportIssue(
                    "methodology_unknown", Effect.NOTE,
                    f"У файлі не вказано {key}; використано активну методику {self.m.version}.",
                    "Переконайтеся, що анкета відповідає цій версії.", ds.SHEET_INFO, column=key))
            elif str(value).strip() != expected:
                issues.append(ImportIssue(
                    "methodology_mismatch", Effect.BLOCKS_FILE,
                    f"Файл створено за іншою методикою, ніж активна {self.m.version}.",
                    "Візьміть шаблон активної версії або змініть PA_METHODOLOGY_VERSION.",
                    ds.SHEET_INFO, column=key, value=value))

    def _known_until(self, raw: RawWorkbook, issues: list[ImportIssue]) -> date | None:
        """The day up to which the file lists all terminations, if it can be trusted."""
        value = raw.info.get(ds.INFO_KNOWN_UNTIL)
        if is_blank(value):
            return None
        day = parse_date(value)
        if day is None or not MIN_DATE <= day <= self.today:
            message = "Некоректна дата, до якої відомі всі звільнення."
            hint = "Вкажіть дату не пізніше сьогодні у форматі РРРР-ММ-ДД."
        elif any(i.sheet == ds.SHEET_TERMINATIONS and i.effect is Effect.REJECTS_ROW
                 for i in issues):
            message = ("Дату, до якої відомі всі звільнення, не збережено: частину рядків "
                       f"аркуша «{ds.SHEET_TERMINATIONS}» відхилено.")
            hint = "Виправте ці рядки й імпортуйте файл знову."
        else:
            return day
        issues.append(ImportIssue("known_until", Effect.DROPS_VALUE, message, hint,
                                  ds.SHEET_INFO, column=ds.INFO_KNOWN_UNTIL, value=value))
        return None

    def _read_sheet(self, raw: RawWorkbook, spec: ds.SheetSpec,
                    result: ValidationResult) -> list[_Row]:
        issues = result.issues
        is_main = spec.name == ds.SHEET_RESPONSES
        sheet = raw.sheets.get(spec.name)
        if sheet is None:
            if is_main:
                issues.append(ImportIssue(
                    "missing_sheet", Effect.BLOCKS_FILE, f"Немає аркуша «{spec.name}».",
                    "Використайте шаблон і не перейменовуйте аркуші.", spec.name))
            return []

        filled = [(n, cells) for n, cells in sheet.rows if not all(map(is_blank, cells))]
        result.sheet_rows[spec.name] = len(filled)
        if filled:
            blank = sum(1 for n, cells in sheet.rows
                        if n < filled[-1][0] and all(map(is_blank, cells)))
            if blank:
                issues.append(ImportIssue(
                    "blank_rows", Effect.NOTE, f"Порожні рядки між даними: {blank}.",
                    "Рядки пропущено. Їх можна видалити.", spec.name))
        elif not is_main:
            return []

        known = {code.casefold(): code for code in spec.codes}
        positions: dict[str, int] = {}
        for index, title in enumerate(sheet.header):
            if is_blank(title):
                if any(index < len(c) and not is_blank(c[index]) for _, c in filled):
                    issues.append(ImportIssue(
                        "unknown_column", Effect.NOTE,
                        f"Колонка {index + 1} без заголовка, її не імпортовано.",
                        "Додайте код поля в перший рядок або видаліть колонку.", spec.name, 1))
                continue
            code = known.get(str(title).strip().casefold())
            if code is None:
                issues.append(ImportIssue(
                    "unknown_column", Effect.NOTE, "Невідома колонка, її не імпортовано.",
                    f"Перевірте код за аркушем «{ds.SHEET_REFERENCE}».", spec.name, 1,
                    str(title)))
            elif code in positions:
                issues.append(ImportIssue(
                    "duplicate_column", Effect.BLOCKS_FILE, "Колонка повторюється.",
                    "Залиште одну колонку з цим кодом.", spec.name, 1, code))
            else:
                positions[code] = index
        for column in spec.columns:
            if column.code in positions:
                continue
            key_column = column.required == "required" or (
                column.question_id is not None and self.m.question(column.question_id).is_scored)
            issues.append(ImportIssue(
                "missing_column", Effect.BLOCKS_FILE if key_column else Effect.NOTE,
                f"Немає колонки «{column.title}».",
                "Додайте колонку з цим кодом (див. шаблон).", spec.name, 1, column.code))
        return [
            _Row(spec.name, n, {code: cells[i] if i < len(cells) else None
                                for code, i in positions.items()}, issues, self.today)
            for n, cells in filled
        ]

    # -- rows ------------------------------------------------------------------------

    def _employee(self, row: _Row, pseudonymizer: Pseudonymizer) -> str | None:
        source_id = row.name("employee_id", required=True, max_length=MAX_ID_LENGTH)
        return pseudonymizer.pseudonymize(source_id) if source_id else None

    def _submission(self, row: _Row, pseudonymizer: Pseudonymizer) -> ParsedSubmission | None:
        employee = self._employee(row, pseudonymizer)
        survey = row.name("survey_id", required=True, max_length=MAX_ID_LENGTH)
        submitted_at = row.date("survey_date", required=True)
        team = row.name("team", required=True)
        if row.rejected:
            return None
        assert employee and survey and submitted_at and team

        meta = {f.id: f for f in self.m.metadata}
        choices: dict[str, str] = {}
        for item in self.m.metadata:
            if item.scale is not None:
                code = row.choice(item.id, {o.code: o.label for o in item.scale.options})
                if code is not None:
                    choices[item.id] = code
        tenure = meta.get("tenure_years")
        parsed = ParsedSubmission(
            row=row.number, employee=employee, survey=survey, submitted_at=submitted_at,
            team=clean_name(team), position=row.name("position"),
            job_level=choices.get("job_level"),
            tenure_years=row.decimal("tenure_years", tenure.min, tenure.max) if tenure else None,
            context={k: v for k, v in choices.items() if k not in SUBMISSION_FIELDS},
        )
        for question in self.m.questions.values():
            answer = self._answer(row, question.id)
            if answer is not None and not answer.is_missing:
                parsed.answers[question.id] = answer
        parsed.flags = self._answer_flags(parsed.answers)
        return parsed

    def _answer(self, row: _Row, question_id: str) -> EncodedAnswer | None:
        question = self.m.question(question_id)
        if question.scale.type == "text":
            return EncodedAnswer(question_id, text=row.text(question_id))
        raw = row.cells.get(question_id)
        if is_blank(raw):
            if question_id in row.cells:
                row.report("missing_value", Effect.NOTE, question_id, "Немає відповіді.",
                           "Пропуск не замінюється нулем чи середнім значенням.")
            return None
        try:
            return self.m.encode(question_id, raw)
        except EncodingError:
            scale = question.scale
            hint = (f"Очікується ціле число від {scale.min} до {scale.max}."
                    if scale.type == "numeric" else _allowed(o.label for o in scale.options))
            if scale.type == "multi_choice":
                hint += f" Не більше {question.choice_limit}."
            row.report("invalid_value", Effect.DROPS_VALUE, question_id,
                       "Відповідь не відповідає шкалі, її буде враховано як пропуск.", hint)
            return None

    def _note_missing_texts(self, rows: list[_Row], issues: list[ImportIssue]) -> None:
        """Open answers are often blank: one summary per question instead of one per row."""
        for question in self.m.questions.values():
            if question.scale.type != "text":
                continue
            missing = sum(question.id in r.cells and is_blank(r.cells[question.id])
                          for r in rows if not r.rejected)
            if missing:
                issues.append(ImportIssue(
                    "missing_value", Effect.NOTE,
                    f"Немає текстової відповіді в {missing} рядках.",
                    "Відкриті питання необов'язкові.", ds.SHEET_RESPONSES, column=question.id))

    @staticmethod
    def _answer_flags(answers: Mapping[str, EncodedAnswer]) -> list[ParsedFlag]:
        empty = EncodedAnswer("")
        thoughts = answers.get("B7_Q1", empty).code
        flags = []
        if thoughts == "no" and answers.get("B7_Q3", empty).code in ACTIVE_SEARCH:
            flags.append(ParsedFlag(
                "quit_no_but_job_search",
                "Не замислювався(-лася) про звільнення, але активно шукає роботу.",
                ("B7_Q1", "B7_Q3")))
        if thoughts == "decided" and answers.get("B7_Q2", empty).value == 5:
            flags.append(ParsedFlag(
                "decided_but_likely_stay",
                "Прийняв(-ла) рішення звільнитися, але майже напевно залишиться.",
                ("B7_Q1", "B7_Q2")))
        return flags

    def _retro(self, row: _Row, pseudonymizer: Pseudonymizer) -> ParsedEvent | None:
        employee = self._employee(row, pseudonymizer)
        response_date = row.date("response_date", required=True)
        event_date = row.date("event_date", required=True)
        precision = row.choice("event_date_precision", ds.DATE_PRECISION, required=True)
        if row.rejected:
            return None
        assert employee and response_date and event_date
        factors = {f.code: f.label for f in self.m.factors.values()}
        yes_no = {o.code: o.label for o in self.m.scales["yes_no"].options}
        intention = row.choice("intention_level", {str(i): str(i) for i in range(1, 6)},
                               note=False)
        left_on = row.date("actual_termination_date", future=True)
        event = ParsedEvent(row.sheet, row.number, employee, EventSource.RETROSPECTIVE, {
            "event_type": "desire_to_leave",
            "response_date": response_date,
            "event_date": event_date,
            "event_date_precision": precision,
            "primary_factor": row.choice("primary_factor", factors),
            "additional_factors": row.choices("additional_factors", factors),
            "intention_level": int(intention) if intention else None,
            "decided_to_leave": row.choice("decided_to_leave", yes_no, note=False),
            "outcome": row.choice("outcome", ds.RETRO_OUTCOMES),
            "actual_termination_date": left_on,
            "final_decision_factor": row.text("final_decision_factor"),
            "situation_changed": row.text("situation_changed"),
        })
        if left_on is not None and left_on < event_date:
            event.flags.append(ParsedFlag(
                "termination_before_event", "Дата звільнення передує даті описаної події.",
                ("event_date", "actual_termination_date")))
        return event

    def _termination(self, row: _Row, pseudonymizer: Pseudonymizer) -> ParsedEvent | None:
        employee = self._employee(row, pseudonymizer)
        left_on = row.date("termination_date", required=True, future=True)
        if row.rejected:
            return None
        assert employee and left_on
        team = row.name("team")
        return ParsedEvent(row.sheet, row.number, employee, EventSource.HRIS, {
            "event_type": "termination",
            "outcome": "left",
            "actual_termination_date": left_on,
            "termination_type": row.choice("termination_type", ds.TERMINATION_TYPES),
        }, team=clean_name(team) if team else None)

    # -- duplicates inside the file --------------------------------------------------

    @staticmethod
    def _unique_submissions(items: list[ParsedSubmission],
                            issues: list[ImportIssue]) -> list[ParsedSubmission]:
        first: dict[tuple[str, str], ParsedSubmission] = {}
        for item in items:
            kept = first.setdefault(item.key, item)
            if kept is item:
                continue
            issues.append(ImportIssue(
                "duplicate_in_file", Effect.SKIPS_ROW,
                f"Той самий працівник і опитування, що в рядку {kept.row}. "
                "Буде використано перший рядок.",
                "Залиште у файлі одну правильну анкету.", ds.SHEET_RESPONSES, item.row,
                "employee_id", item.survey))
            if (normalize_label(kept.team) != normalize_label(item.team)
                    and all(f.rule_code != "same_survey_different_team" for f in kept.flags)):
                kept.flags.append(ParsedFlag(
                    "same_survey_different_team",
                    "Той самий працівник має різні команди в межах одного опитування.",
                    ("employee_id", "survey_id", "team")))
        return list(first.values())

    @staticmethod
    def _unique_events(items: list[ParsedEvent], issues: list[ImportIssue]) -> list[ParsedEvent]:
        first: dict[tuple[Any, ...], ParsedEvent] = {}
        for item in items:
            kept = first.setdefault(item.key, item)
            if kept is not item:
                issues.append(ImportIssue(
                    "duplicate_in_file", Effect.SKIPS_ROW,
                    f"Та сама подія, що в рядку {kept.row}. Буде використано перший рядок.",
                    "Видаліть повтор або уточніть дату чи причину.", item.sheet, item.row,
                    "employee_id"))
        return list(first.values())


def count_codes(issues: Iterable[ImportIssue]) -> dict[str, int]:
    return dict(sorted(Counter(i.code for i in issues).items()))
