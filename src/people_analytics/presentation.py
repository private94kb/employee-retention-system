"""Wording, number formats and colours shared by the web pages and the PDF reports.

Plain text only: each medium does its own escaping.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from people_analytics.db.base import InitiativeStatus, MetricStatus, ModelStatus, Role
from people_analytics.ml.config import ModelKind
from people_analytics.ml.predict import Reliability
from people_analytics.security.audit import AuditAction
from people_analytics.services.aggregation import FactorStat, GroupReport, SurveyInfo
from people_analytics.services.analytics_service import EmployeeIndex, EmployeePeriod, GroupFilters
from people_analytics.services.conclusion_service import RelatedFactor, State, TextAgreement
from people_analytics.services.dynamics_service import Trend
from people_analytics.services.recommendation_config import get_library
from people_analytics.services.risk_service import FactorSource

if TYPE_CHECKING:  # these services use this module
    from people_analytics.services.initiative_service import InitiativeData, InitiativeView
    from people_analytics.services.recommendation_service import Advice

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
    FactorSource.TEXT: "написали в тексті",
}
SMALL_FACTORS_NOTE = "Показано лише фактори, що стосуються достатньої кількості людей."
MAJORITY = "більшість"
MAJORITY_NOTE = ("«Більшість» замість точної частки: вона показала б відповідь майже кожного.")
FACTORS_HIDDEN = ("Фактори приховано: за такої кількості респондентів вони розкривали б відповіді "
                  "кожного.")
WITHOUT_TEXTS_NOTE = ("Зміну факторів розраховано без відкритих відповідей, бо в цих періодах "
                      "були різні відкриті питання або версії словника.")
TEXT_FACTORS_NOTE = ("«Написали в тексті» — фактори, які словник упевнено знайшов у відкритих "
                     "відповідях про теперішній стан.")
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
    FactorSource.TEXT: "знайдено у відкритій відповіді",
}
SHORT_SOURCES = {FactorSource.INDEX: "шкали", FactorSource.MENTION: "згадано в анкеті",
                 FactorSource.MAIN: "головний фактор", FactorSource.TEXT: "текст"}
STATE_LABELS = {State.GOOD: "добрий", State.MIXED: "змішаний", State.POOR: "поганий",
                State.UNKNOWN: "недостатньо даних"}
CONTRADICTION = "Текст і шкали розходяться, варто уточнити в розмові."
CONCLUSION_NOTE = "Це збіги у відповідях, а не доведені причини і не діагноз."
ADVICE_NOTE = ("Рекомендації підібрано за правилами з бібліотеки. Це варіанти для обговорення, а "
               "не готові рішення. Межі й пріоритети попередні.")
INITIATIVE_NOTE = "Зміна після ініціативи не доводить, що її спричинила саме ініціатива."
INITIATIVE_STATUS_LABELS = {
    InitiativeStatus.PLANNED: "заплановано", InitiativeStatus.IN_PROGRESS: "у роботі",
    InitiativeStatus.COMPLETED: "завершено", InitiativeStatus.CANCELLED: "скасовано"}

ROLE_LABELS = {Role.HR: "HR", Role.MANAGER: "менеджер", Role.ADMIN: "адміністратор"}
AUDIT_ACTION_LABELS = {
    AuditAction.LOGIN_SUCCESS: "Вхід", AuditAction.LOGIN_FAILED: "Невдалий вхід",
    AuditAction.ACCESS_DENIED: "Відмова в доступі", AuditAction.IMPORT: "Імпорт",
    AuditAction.EXPORT: "Експорт", AuditAction.REPORT: "PDF-звіт",
    AuditAction.INITIATIVE: "HR-ініціатива", AuditAction.SETTINGS_CHANGE: "Зміна налаштувань",
    AuditAction.USER_CREATE: "Новий користувач", AuditAction.USER_UPDATE: "Зміна користувача",
    AuditAction.PERMISSION_CHANGE: "Зміна прав", AuditAction.MODEL_TRAIN: "Навчання моделі",
    AuditAction.MODEL_STATUS_CHANGE: "Зміна статусу моделі",
    AuditAction.MODEL_PREDICT: "Розрахунок прогнозів",
    AuditAction.IDENTITY_ACCESS: "Доступ до відповідності осіб",
    AuditAction.BACKUP: "Резервна копія",
}
MODEL_KIND_LABELS = {ModelKind.ATTRITION: "Відтік", ModelKind.BURNOUT: "Вигорання"}
MODEL_STATUS_LABELS = {
    ModelStatus.DRAFT: "чернетка", ModelStatus.DEMO: "демонстраційна",
    ModelStatus.ACTIVE: "активна", ModelStatus.REJECTED: "відхилена"}
ALGORITHM_LABELS = {
    "logistic": "логістична регресія", "ridge": "гребенева регресія",
    "forest": "випадковий ліс", "boosting": "градієнтний бустинг"}
DEMO_MODEL_NOTE = "Демонстраційна модель на синтетичних даних. Її прогнози нікого не стосуються."
CONTRIBUTION_NOTE = ("Внесок у прогноз, а не причина. Пов'язані показники ділять внесок між собою, "
                     "тому напрям окремого показника може здаватися нелогічним.")
RELIABILITY_NOTES = {
    Reliability.MISSING: "Надійність знижена: бракує багатьох даних, зокрема може не бути "
                         "попередньої анкети.",
    Reliability.OUTSIDE: "Надійність знижена: у навчальних даних не було таких значень."}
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


def local_time(value: datetime) -> str:
    """Stored times are UTC without a time zone."""
    return f"{value.replace(tzinfo=UTC).astimezone():%d.%m.%Y %H:%M}"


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


def factor_people(factor: FactorStat) -> str:
    return MAJORITY if factor.majority else f"{factor.count} з {factor.base}"


def factor_share(factor: FactorStat) -> str:
    return MAJORITY if factor.majority else pct(factor.share)


def factor_notes_list(report: GroupReport) -> list[str]:
    if report.factors_hidden:
        return [FACTORS_HIDDEN]
    return [*([SMALL_FACTORS_NOTE] if report.small_factors_hidden else []),
            *([MAJORITY_NOTE] if any(f.majority for f in report.factors) else []),
            *([TEXT_FACTORS_NOTE] if any((f.by_source or {}).get(FactorSource.TEXT)
                                         for f in report.factors) else []),
            *([WITHOUT_TEXTS_NOTE] if report.factors_compared_without_texts else []),
            FACTORS_NOTE]


def problem_areas_text(report: GroupReport) -> str:
    if not report.problem_areas:
        return "Показників у проблемній зоні немає."
    return "; ".join(f"{report.indices[code].title} ({pct(report.indices[code].value)})"
                     for code in report.problem_areas) + "."


# --------------------------------------------------------------------------- stage 7


def conclusion_facts(period: EmployeePeriod, labels: Mapping[str, str]) -> list[tuple[str, str]]:
    """Conclusion about one employee: names and values, no quotes."""
    result = period.conclusion
    burnout, engagement, intent = (period.indices.get(code) for code in (
        "burnout", "engagement", "attrition_intent"))
    basis = f"Вигорання: {_level(burnout)}; залученість: {pct(engagement and engagement.value)}."
    if result.agreement is TextAgreement.CONFIRMS:
        basis += " Текст це підтверджує."
    elif result.agreement is TextAgreement.ONLY_TEXT:
        basis += " Стан визначено лише за текстом, потребує перевірки."
    facts = [("Стан", STATE_LABELS[result.state]), ("Намір звільнитися", _level(intent)),
             ("Підстава", basis)]
    for title, related in (("Пов'язано з вигоранням", result.burnout_related),
                           ("Пов'язано з наміром звільнитися", result.intent_related)):
        if related:
            facts.append((title, "; ".join(_related(r, labels) for r in related)))
    return facts


def conclusion_warnings(period: EmployeePeriod) -> list[str]:
    result = period.conclusion
    return [*([CONTRADICTION] if result.agreement is TextAgreement.CONTRADICTS else []),
            *(["Потребує перевірки: текст про поточний стан не вдалося впевнено оцінити."]
              if result.needs_review and result.agreement is not TextAgreement.ONLY_TEXT else [])]


def _level(index: EmployeeIndex | None) -> str:
    if index is None or index.value is None:
        return "недостатньо даних"
    return f"{(index.level_label or '').lower()} рівень ({pct(index.value)})"


def _related(factor: RelatedFactor, labels: Mapping[str, str]) -> str:
    origins = [SHORT_SOURCES[s] for s in factor.sources] + ["минула ситуація"] * factor.past
    return f"{labels.get(factor.code, factor.code).lower()} ({', '.join(origins)})"


def advice_facts(advice: Advice) -> list[tuple[str, str]]:
    """All fields of TZ §11.4 except for the title and the priority."""
    facts = [("Проблема", advice.problem), ("Дані", advice.data_basis), ("Дія", advice.action),
             ("Очікуваний результат", advice.expected_result),
             ("Хто і коли", f"{advice.responsible_role}, {advice.timeframe}"),
             ("Перевірка", advice.verification)]
    return [*facts, ("Примітка", advice.note)] if advice.note else facts


def no_advice_text(report: GroupReport) -> str:
    """Never «there are no problems»: part of the factors may be hidden or rare."""
    if report.factors_hidden:
        return FACTORS_HIDDEN
    share = f"{number(get_library().share_bounds[0], 0)}%"
    if report.small_factors_hidden:
        return ("Серед факторів, які можна показати, немає таких, що стосуються щонайменше "
                f"{share} респондентів.")
    return f"Факторів, які стосуються щонайменше {share} респондентів, не виявлено."


def initiative_period(data: InitiativeData) -> str:
    start = f"{data.start_date:%d.%m.%Y}" if data.start_date else DASH
    if data.end_date:
        return f"{start} – {data.end_date:%d.%m.%Y}"
    if data.planned_end_date:
        return f"{start} – {data.planned_end_date:%d.%m.%Y} (план)"
    return f"з {start}"


def initiative_facts(view: InitiativeView) -> list[tuple[str, str]]:
    data = view.data
    return [
        ("Команда", view.team or "Уся організація"), ("Опис", data.description or DASH),
        ("Статус", INITIATIVE_STATUS_LABELS[data.status]), ("Період", initiative_period(data)),
        ("Відповідальний", view.owner or DASH),
        ("Опитування «до»", survey_label(view.baseline) if view.baseline else DASH),
        ("Опитування «після»", survey_label(view.follow_up) if view.follow_up else DASH),
        ("Результат і коментар", data.result_comment or DASH)]
