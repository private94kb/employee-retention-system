"""What each report says (TZ §14). Input: results of ``AnalyticsService``; output: a document."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from people_analytics.methodology import Methodology
from people_analytics.presentation import (
    ADVICE_NOTE,
    BURNOUT_NOTE,
    CONCLUSION_NOTE,
    DASH,
    DEMO_NOTE,
    DISTRIBUTION_HIDDEN,
    ETHICS_NOTE,
    INITIATIVE_NOTE,
    INTENT_NOTE,
    KEY_INDICES,
    LEVEL_COLOR_NAMES,
    ORIGIN_LABELS,
    SOURCE_LABELS,
    STATUS_LABELS,
    TEAM_COLUMNS,
    TREND_SIGNS,
    advice_facts,
    conclusion_facts,
    conclusion_warnings,
    factor_notes_list,
    factor_people,
    factor_share,
    filters_text,
    index_notes_list,
    initiative_facts,
    no_advice_text,
    number,
    pct,
    points,
    problem_areas_text,
    survey_label,
)
from people_analytics.reports import charts
from people_analytics.reports.document import Document, Status
from people_analytics.security.access_control import SuppressedResult
from people_analytics.services.aggregation import GroupReport, SurveyInfo, percent
from people_analytics.services.analytics_service import (
    EmployeePeriod,
    EmployeeProfile,
    GroupFilters,
    OrganizationReport,
    PeriodResult,
    TeamResult,
)
from people_analytics.services.dynamics_service import REASON_MESSAGES, Change
from people_analytics.services.initiative_service import InitiativeView
from people_analytics.services.recommendation_config import get_library
from people_analytics.services.recommendation_service import PRIORITY_LABELS, Advice
from people_analytics.services.risk_service import FactorSource

MANAGER_LABEL = "Знеособлена версія для керівника"
HR_TEAM_LABEL = "Повна версія для HR. Не передавати керівнику"
HR_LABEL = "Лише для HR. Не передавати керівникам команд"
PERSON_LABEL = "Конфіденційно. Індивідуальний звіт лише для HR"


@dataclass(frozen=True)
class Context:
    """Common parameters of a report."""

    survey: SurveyInfo
    methodology: Methodology
    created: datetime
    min_group_size: int
    filters: GroupFilters = GroupFilters()


# --------------------------------------------------------------------------- reports


def team_document(ctx: Context, name: str, report: GroupReport,
                  history: Sequence[PeriodResult], *, anonymous: bool,
                  advice: Sequence[Advice] | None = None,
                  initiatives: Sequence[InitiativeView] | None = None) -> Document:
    """``None`` for advice or initiatives: the reader may not see them, no section."""
    doc = _document(ctx, f"Командний звіт: {name}", MANAGER_LABEL if anonymous else HR_TEAM_LABEL)
    doc.facts([("Команда", name), *_group_facts(ctx, report)])
    _warnings(doc, report)
    _indices(doc, report)
    _risks(doc, report)
    _group_history(doc, history)
    _factors(doc, report)
    _advice(doc, advice, no_advice_text(report))
    _initiatives(doc, initiatives)
    _method(doc, ctx, group=True)
    return doc


def organization_document(ctx: Context, result: OrganizationReport, summary: GroupReport,
                          history: Sequence[PeriodResult], contradictions: int,
                          advice: Sequence[Advice] | None = None) -> Document:
    doc = _document(ctx, "Організаційний звіт", HR_LABEL)
    doc.facts([("Працівників у базі", f"{result.total_employees} (усі, хто хоч раз проходив "
                                      "опитування або має запис про подію)"),
               *_group_facts(ctx, summary)])
    _warnings(doc, summary)
    _indices(doc, summary)
    _risks(doc, summary)
    _teams(doc, result.teams)
    _group_history(doc, history)
    _factors(doc, summary)
    _advice(doc, advice, no_advice_text(summary))
    _quality(doc, summary, result.teams, contradictions)
    _method(doc, ctx, group=True)
    return doc


def employee_document(ctx: Context, profile: EmployeeProfile, period: EmployeePeriod,
                      history: Sequence[EmployeePeriod], changes: Mapping[str, Change],
                      compared_with: SurveyInfo | None,
                      advice: Sequence[Advice] | None = None) -> Document:
    doc = _document(ctx, f"Індивідуальний звіт: {profile.pseudonymous_id}", PERSON_LABEL)
    doc.facts([
        ("Код працівника", f"{profile.pseudonymous_id} (псевдонім)"),
        ("Команда", period.team), ("Посада", period.position or DASH),
        ("Опитування", survey_label(period.survey)),
        ("Дата відповіді", f"{period.submitted_at:%d.%m.%Y}"),
        ("Порівняння", survey_label(compared_with) if compared_with
         else ctx.methodology.dynamics.no_previous_label),
        *_common_facts(ctx)])
    doc.heading("Висновок системи")
    doc.facts(conclusion_facts(period, profile.factor_labels))
    for warning in conclusion_warnings(period):
        doc.banner(warning, "warning")
    doc.notes(CONCLUSION_NOTE)
    doc.heading("Показники й ризики")
    rows: list[Sequence[str | Status]] = []
    for code, i in period.indices.items():
        quality = STATUS_LABELS[i.status]
        rows.append([i.title + (f" ({quality})" if quality else ""), pct(i.value),
                     *_change_cells(changes.get(code)),
                     _assessment(i.level, i.level_label, i.is_problem),
                     f"{i.n_valid} з {i.n_total}"])
    doc.table(("Показник", "Поточне", "Попереднє", "Зміна", "Статус", "Оцінка", "Враховано"),
              rows, (44, 18, 23, 23, 31, 25, 22), numeric=(1, 2, 3, 6))
    doc.notes(f"Індикатор наміру звільнитися. {INTENT_NOTE}", f"Ризик вигорання. {BURNOUT_NOTE}",
              "«Враховано» — скільки складових показника (відповідей або напрямів) мали значення.")
    doc.heading("Основні фактори ризику")
    if period.factors:
        doc.table(("Фактор", "Звідки відомо"), [
            [profile.factor_labels.get(code, code),
             ", ".join(ORIGIN_LABELS[s] for s in FactorSource if s in sources)]
            for code, sources in period.factors.items()], (1, 1))
    else:
        doc.text("Факторів не виявлено.")
    _advice(doc, advice, "За поточними факторами рекомендацій немає.")
    _employee_history(doc, history)
    flags = [f.message for f in profile.flags if f.survey_code == ctx.survey.code]
    incomplete = [i.title for i in period.indices.values() if STATUS_LABELS[i.status]]
    if flags or incomplete:
        doc.heading("Обмеження даних цієї анкети")
        for message in flags:
            doc.banner(message, "warning")
        if incomplete:
            doc.text(f"Неповні або відсутні дані: {'; '.join(incomplete)}.")
    _method(doc, ctx, group=False)
    return doc


# --------------------------------------------------------------------------- common parts


def _document(ctx: Context, title: str, label: str) -> Document:
    doc = Document(title, created=ctx.created, label=label, is_demo=ctx.survey.is_demo)
    if ctx.survey.is_demo:
        doc.banner(DEMO_NOTE, "demo")
    return doc


def _common_facts(ctx: Context) -> list[tuple[str, str]]:
    m = ctx.methodology
    return [("Методика", f"{m.title} ({m.version})"),
            ("Дата створення звіту", f"{ctx.created:%d.%m.%Y %H:%M}")]


def _group_facts(ctx: Context, report: GroupReport) -> list[tuple[str, str]]:
    facts = [("Період", survey_label(report.survey)), ("Респондентів", str(report.n)),
             ("Охоплення", _coverage(report.coverage))]
    if report.previous:
        parts = [survey_label(report.previous)]
        if report.previous_n is not None:
            parts.append(f"респондентів: {report.previous_n}")
        if report.previous_coverage is not None:
            parts.append(f"охоплення: {pct(report.previous_coverage)}")
        if report.composition_change is not None:
            parts.append(f"склад респондентів змінився на {pct(report.composition_change)}")
        facts.append(("Порівняння", "; ".join(parts)))
    else:
        facts.append(("Порівняння", ctx.methodology.dynamics.no_previous_label))
    if ctx.filters.active:
        facts.append(("Фільтри респондентів", filters_text(ctx.filters)))
    return [*facts, *_common_facts(ctx)]


def _coverage(value: float | None) -> str:
    return "не визначено" if value is None else pct(value)


def _warnings(doc: Document, report: GroupReport) -> None:
    for reason in report.warnings:
        doc.banner(REASON_MESSAGES[reason], "warning")


def _change_status(change: Change | None, lead: str = "") -> Status:
    if change is None:
        return Status(DASH, lead=lead)
    if change.trend is None or change.color is None:
        return Status(change.label, lead=lead)
    text = " ".join([change.label, *(f"({m})" for m in change.messages)])
    return Status(text, TREND_SIGNS[change.trend], change.color, lead)


def _change_cells(change: Change | None) -> list[str | Status]:
    """Cells «previous», «change», «status»."""
    if change is None:
        return [DASH, DASH, DASH]
    return [pct(change.previous), points(change.delta), _change_status(change)]


def _assessment(level: str | None, label: str | None, is_problem: bool) -> str | Status:
    if level:
        return Status(f"{label or level} рівень", "■", LEVEL_COLOR_NAMES.get(level, "red"))
    return Status("Проблемна сфера", "!", "red") if is_problem else DASH


# --------------------------------------------------------------------------- group sections


def _indices(doc: Document, report: GroupReport) -> None:
    doc.heading("Середні показники")
    doc.table(
        ("Показник", "Поточне", "Попереднє", "Зміна", "Статус", "Оцінка"),
        [[s.title + (" (попередній показник)" if s.preliminary else ""), pct(s.value),
          *_change_cells(s.change), _assessment(s.level, s.level_label, s.is_problem)]
         for s in report.indices.values()], (54, 19, 23, 24, 34, 30), numeric=(1, 2, 3))
    doc.notes("Для ризику вигорання й наміру звільнитися краще менше значення, для решти "
              "показників — більше.", *index_notes_list(report))
    doc.heading("Проблемні сфери")
    doc.text(problem_areas_text(report))


def _risks(doc: Document, report: GroupReport) -> None:
    doc.heading("Розподіл за рівнями ризику")
    shown = [(s, s.distribution) for s in report.indices.values() if s.distribution]
    if shown:
        doc.image(charts.risk_distribution([(s.title, levels) for s, levels in shown]))
        doc.table(("Показник", "Рівень", "Осіб", "Частка"), [
            [s.title if not i else "", Status(v.label, "■", v.color), str(v.count), pct(v.share)]
            for s, levels in shown for i, v in enumerate(levels)], (60, 40, 20, 20),
            numeric=(2, 3))
    hidden = [s.title for s in report.indices.values() if s.distribution_hidden]
    if hidden:
        doc.text(f"{'; '.join(hidden)}. {DISTRIBUTION_HIDDEN}")
    elif not shown:
        doc.text("Валідних відповідей замало.")


def _group_history(doc: Document, history: Sequence[PeriodResult]) -> None:
    doc.heading("Динаміка основних показників")
    visible = [p.report for p in history if isinstance(p.report, GroupReport)]
    codes = [c for c in KEY_INDICES if any(c in r.indices for r in visible)]
    titles = {c: next(r.indices[c].title for r in reversed(visible) if c in r.indices)
              for c in codes}

    def point(result: PeriodResult, code: str) -> tuple[float | None, bool]:
        if isinstance(result.report, SuppressedResult) or code not in result.report.indices:
            return None, False
        summary = result.report.indices[code]
        return summary.value, bool(summary.change and summary.change.delta is not None)

    _history_chart(doc, [p.survey for p in history],
                   [(c, titles[c], [point(p, c) for p in history]) for c in codes])
    rows = []
    for p in history:
        if isinstance(p.report, SuppressedResult):
            rows.append([survey_label(p.survey), "замало відповідей", *[DASH] * (len(codes) + 1)])
            continue
        rows.append([survey_label(p.survey), str(p.report.n), _coverage(p.report.coverage),
                     *(pct(point(p, c)[0]) for c in codes)])
    doc.table(("Опитування", "Респондентів", "Охоплення", *(titles[c] for c in codes)), rows,
              (50, 27, 26, *[27] * len(codes)), numeric=range(1, 3 + len(codes)))
    doc.notes("Зміна середнього може бути пов'язана зі зміною складу респондентів, а не зі "
              "зміною стану тих самих людей.")


def _history_chart(doc: Document, surveys: Sequence[SurveyInfo],
                   series: Sequence[charts.Series]) -> None:
    if len(surveys) < 2:
        return  # one point is not a trend; the table has the values
    doc.image(charts.history([f"{s.survey_date:%d.%m.%Y}" for s in surveys], series))
    notes = ["Лінія переривається там, де періоди не можна порівнювати."]
    if len(surveys) > charts.MAX_PERIODS:
        notes.append(f"На графіку останні {charts.MAX_PERIODS} опитувань, у таблиці — усі.")
    doc.notes(*notes)


def _factors(doc: Document, report: GroupReport) -> None:
    doc.heading("Найчастіші фактори ризику")
    if not report.factors:
        doc.text("Факторів, які можна показати, немає.")
    else:
        if any(not f.majority for f in report.factors):
            doc.image(charts.factor_bars(report.factors))
        sources = [] if any(f.by_source is None for f in report.factors) else list(FactorSource)
        n = len(sources)
        doc.table(
            ("Фактор", "Осіб", "Частка", *(SOURCE_LABELS[s].capitalize() for s in sources),
             "Зміна", "Статус"),
            [[f.label, factor_people(f), factor_share(f),
              *(str((f.by_source or {}).get(s, 0)) for s in sources), *_change_cells(f.change)[1:]]
             for f in report.factors],
            (42, 20, 18, *[20] * n, 23, 32), numeric=range(1, 4 + n))
    doc.notes(*factor_notes_list(report))


def _advice(doc: Document, advice: Sequence[Advice] | None, nothing: str) -> None:
    if advice is None:
        return
    doc.heading("Рекомендації")
    for a in advice:
        doc.facts([("Тема", f"{a.title}. Пріоритет: {PRIORITY_LABELS[a.priority]}"),
                   *advice_facts(a)])
    if not advice:
        doc.text(nothing)
    doc.notes(f"{ADVICE_NOTE} Версія бібліотеки: {get_library().version}.")


def _initiatives(doc: Document, initiatives: Sequence[InitiativeView] | None) -> None:
    if initiatives is None:
        return
    doc.heading("HR-ініціативи")
    if not initiatives:
        doc.text("Ініціатив, початих до цього опитування, немає.")
        return
    for view in initiatives:
        doc.facts([("Ініціатива", view.data.title), *initiative_facts(view)[1:]])
        if view.message:
            doc.text(view.message)
        if view.outcomes:
            doc.table(("Показник", "До", "Після", "Зміна", "Статус"), [
                [o.title, pct(o.before), pct(o.after), points(o.change.delta) if o.change else DASH,
                 _change_status(o.change) if o.change else o.message or DASH]
                for o in view.outcomes], (60, 20, 20, 25, 45), numeric=(1, 2, 3))
    doc.notes(INITIATIVE_NOTE, "Статус і коментар наведено на дату створення звіту.")


def _teams(doc: Document, teams: Sequence[TeamResult]) -> None:
    doc.heading("Порівняння команд")
    shown = [(t.name, t.report) for t in teams if isinstance(t.report, GroupReport)]
    if shown:
        for picture in charts.team_heatmaps(shown):
            doc.image(picture)
        doc.notes("Середні показники задоволеності, %: темніша клітинка — більше значення.")
    rows: list[Sequence[str | Status]] = []
    for team in teams:
        if isinstance(team.report, SuppressedResult):
            rows.append([team.name, *[DASH] * (2 + len(TEAM_COLUMNS)), "Замало відповідей"])
            continue
        r = team.report
        rows.append([team.name, str(r.n), pct(r.coverage),
                     *(_change_status(r.indices[c].change, pct(r.indices[c].value))
                       if c in r.indices else DASH for c in TEAM_COLUMNS),
                     "; ".join(r.indices[c].title for c in r.problem_areas) or DASH])
    doc.table(("Команда", "Осіб", "Охоплення", *TEAM_COLUMNS.values(), "Проблемні сфери"), rows,
              (30, 13, 23, 28, 28, 28, 36), numeric=(1, 2))
    doc.notes("Команду враховано за її складом на момент опитування.")


def _quality(doc: Document, report: GroupReport, teams: Sequence[TeamResult],
             contradictions: int) -> None:
    doc.heading("Якість і повнота даних")
    hidden = sum(isinstance(t.report, SuppressedResult) for t in teams)
    doc.facts([
        ("Охоплення", _coverage(report.coverage)),
        ("Команди без результатів", f"{hidden} з {len(teams)} (замало відповідей)"),
        ("Суперечності у відповідях", f"{contradictions} (за всіма анкетами цього опитування; "
                                      "потребують перевірки, відповіді не змінено)")])
    doc.table(("Показник", "Респондентів із показником", "Частка", "З них за неповними даними"), [
        [s.title, DASH if s.n_valid is None else f"{s.n_valid} з {report.n}",
         DASH if s.n_valid is None else pct(percent(s.n_valid, report.n)),
         DASH if s.n_unreliable is None else str(s.n_unreliable)]
        for s in report.indices.values()], (60, 42, 25, 42), numeric=(1, 2, 3))


# --------------------------------------------------------------------------- employee, method


def _employee_history(doc: Document, periods: Sequence[EmployeePeriod]) -> None:
    doc.heading("Динаміка")
    codes = [c for c in KEY_INDICES if any(c in p.indices for p in periods)]
    titles = {c: next(p.indices[c].title for p in reversed(periods) if c in p.indices)
              for c in codes}
    _history_chart(doc, [p.survey for p in periods], [
        (c, titles[c], [(p.indices[c].value, p.indices[c].change.delta is not None)
                        if c in p.indices else (None, False) for p in periods]) for c in codes])
    doc.table(("Опитування", "Команда", "Посада", *(titles[c] for c in codes)), [
        [survey_label(p.survey), p.team, p.position or DASH,
         *(pct(p.indices[c].value) if c in p.indices else DASH for c in codes)]
        for p in periods], (40, 30, 42, *[25] * len(codes)), numeric=range(3, 3 + len(codes)))


def _method(doc: Document, ctx: Context, *, group: bool) -> None:
    m = ctx.methodology
    doc.heading("Методика розрахунку та обмеження")
    levels = "; ".join(f"{v.label.lower()} — від {number(v.min, 0)} до {number(v.max, 0)}"
                       for v in m.enabled_risk_levels)
    doc.notes(
        "Відповіді переведено в шкалу 0–100. Показник напряму — середнє наявних відповідей, "
        f"якщо заповнено щонайменше {number(m.min_valid_ratio * 100, 0)}% його питань; інакше "
        "показник не розраховується. Пропуски не замінюються.",
        "Індекс залученості — зважене середнє показників напрямів, індикатор наміру "
        "звільнитися — зважене середнє відповідей про звільнення. Ваги попередні, їх не "
        "валідовано.",
        f"Рівні ризику: {levels} (верхня межа, крім останньої, не входить). Це технічні межі "
        "прототипу, а не наукові нормативи.",
        f"Проблемна сфера — задоволеність нижча за {number(m.problem_threshold, 0)}% або високий "
        "рівень ризику. Це привід розібратися, а не доказ чиєїсь провини.",
        f"Зміна до {number(m.dynamics.threshold_pp, 0)} в. п. включно вважається несуттєвою.",
        f"Питання про вигорання авторські, це не валідована психометрична шкала. {BURNOUT_NOTE}")
    if group:
        doc.notes(
            f"Результати груп, де менше ніж {ctx.min_group_size} респондентів, не показуються.",
            "Охоплення — частка від відомих системі працівників. Ті, хто ніколи не відповідав, "
            "невідомі, тому воно може бути завищеним. Для першого опитування не визначається.")
    doc.banner(ETHICS_NOTE)
