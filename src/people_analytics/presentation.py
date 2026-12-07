"""Wording, number formats and colours shared by the web pages and the PDF reports.

Plain text only: each medium does its own escaping.
"""

from __future__ import annotations

import re

from people_analytics.db.base import MetricStatus
from people_analytics.services.aggregation import GroupReport, SurveyInfo
from people_analytics.services.analytics_service import GroupFilters
from people_analytics.services.dynamics_service import Trend
from people_analytics.services.risk_service import FactorSource

DASH = "—"
DEMO_NOTE = "DEMO: синтетичні дані, створені генератором. Це не реальні працівники."
ETHICS_NOTE = ("Показники допомагають знайти проблеми й підтримати людей. Вони не є діагнозом і "
               "не можуть бути єдиною підставою для кадрових рішень.")
INTENT_NOTE = ("Це поточний індикатор наміру за відповідями анкети, а не прогноз фактичного "
               "звільнення.")
BURNOUT_NOTE = "Це оцінка за відповідями анкети, а не медичний діагноз."
# The same text for a small level and for a single common one: the reason itself would be a hint.
DISTRIBUTION_HIDDEN = ("Розподіл за рівнями приховано, щоб за ним не можна було оцінити ризик "
                       "окремих людей.")
DIRECTION_LABELS = {"higher_is_better": "більше — краще", "lower_is_better": "менше — краще"}
TREND_SIGNS = {Trend.IMPROVED: "✔", Trend.WORSENED: "✖", Trend.STABLE: "●"}
SOURCE_LABELS = {
    FactorSource.INDEX: "за індексами",
    FactorSource.MENTION: "згадали в анкеті",
    FactorSource.MAIN: "назвали головним",
}
SMALL_FACTORS_NOTE = "Показано лише фактори, що стосуються достатньої кількості людей."
FACTORS_NOTE = ("Одна людина може мати кілька факторів. Частота не доводить, що фактор є "
                "причиною.")
STATUS_LABELS = {
    MetricStatus.OK: "",
    MetricStatus.UNRELIABLE: "неповні дані",
    MetricStatus.INSUFFICIENT: "недостатньо даних",
}
ORIGIN_LABELS = {
    FactorSource.INDEX: "розраховано за індексами",
    FactorSource.MENTION: "згадано в анкеті",
    FactorSource.MAIN: "названо головним в анкеті",
}

KEY_INDICES = ("engagement", "burnout", "attrition_intent")
TEAM_COLUMNS = {"engagement": "Залученість", "burnout": "Ризик вигорання",
                "attrition_intent": "Намір звільнитися"}
# Lower bound inclusive, upper bound exclusive.
TENURE_BANDS: dict[str, tuple[str, float | None, float | None]] = {
    "lt1": ("до 1 року", None, 1),
    "1to3": ("від 1 до 3 років", 1, 3),
    "3to5": ("від 3 до 5 років", 3, 5),
    "ge5": ("5 років і більше", 5, None),
}

LEVEL_COLORS = {"green": "#0aac23", "yellow": "#fbb315", "red": "#dc3c3d", "darkred": "#8e1b1c"}
LEVEL_COLOR_NAMES = {"low": "green", "medium": "yellow", "high": "red", "critical": "darkred"}
# A colour belongs to the index, so it stays the same whatever is selected. There are more
# indices than safe colours; dashes and markers separate the repeated ones.
INDEX_PALETTE = ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17",
                 "#6a4ce2", "#ec4647")
INDEX_ORDER = ("engagement", "burnout", "attrition_intent", "task", "workload", "recovery",
               "manager", "team", "compensation", "development")


def number(value: float | None, digits: int = 1) -> str:
    if value is None:
        return DASH
    text = f"{value:.{digits}f}"
    if float(text) == 0:
        text = text.lstrip("-")
    return text.replace("-", "−").replace(".", ",")


def pct(value: float | None) -> str:
    return DASH if value is None else number(value) + "%"


def points(delta: float | None) -> str:
    """Change in percentage points (TZ §8.2)."""
    if delta is None:
        return DASH
    text = number(delta)
    return ("+" if delta > 0 and text.strip("0,") else "") + text + " в. п."


def survey_label(survey: SurveyInfo) -> str:
    name = survey.code if survey.name == survey.code else f"{survey.code} ({survey.name})"
    return f"{survey.survey_date:%d.%m.%Y} · {name}" + (" · DEMO" if survey.is_demo else "")


def filters_text(filters: GroupFilters) -> str:
    parts = []
    if filters.position:
        parts.append(f"посада — {filters.position}")
    if filters.job_level:
        parts.append(f"рівень — {filters.job_level}")
    for label, low, high in TENURE_BANDS.values():
        if (low, high) == (filters.tenure_min, filters.tenure_max):
            parts.append(f"стаж — {label}")
    return "; ".join(parts)


def index_notes_list(report: GroupReport) -> list[str]:
    """Explanations that must accompany the numbers."""
    rows = report.indices.values()
    # References to the specification mean nothing to a user of the system.
    notes = [f"{s.title}. {re.sub(r' *[(]ТЗ [^)]*[)]', '', s.note)}" for s in rows if s.note]
    if any(s.preliminary for s in rows):
        notes.append("«Попередній показник» — ваги формули ще не валідовано.")
    notes += [f"{s.title}: для {s.n_unreliable} з {s.n_valid} респондентів розраховано за "
              "неповними даними." for s in rows if s.n_unreliable]
    if any(s.value is None for s in rows):
        notes.append("Прочерк означає, що валідних відповідей замало.")
    return notes


def problem_areas_text(report: GroupReport) -> str:
    if not report.problem_areas:
        return "Показників у проблемній зоні немає."
    return "; ".join(f"{report.indices[code].title} ({pct(report.indices[code].value)})"
                     for code in report.problem_areas) + "."
