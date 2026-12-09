"""HTML building blocks. Everything that comes from data goes through ``esc``.

Colour never stands alone: each status has a sign and a word (TZ §17.3, PLAN §4).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from html import escape
from typing import Any

from people_analytics.presentation import (  # noqa: F401  (pages use some of them as ``c.…``)
    BURNOUT_NOTE,
    DASH,
    DEMO_NOTE,
    DIRECTION_LABELS,
    DISTRIBUTION_HIDDEN,
    ETHICS_NOTE,
    INTENT_NOTE,
    LEVEL_COLOR_NAMES,
    SOURCE_LABELS,
    TREND_SIGNS,
    advice_facts,
    factor_notes_list,
    factor_people,
    factor_share,
    filters_text,
    index_notes_list,
    number,
    pct,
    points,
    problem_areas_text,
    survey_label,
)
from people_analytics.security.access_control import SuppressedResult
from people_analytics.services.aggregation import (
    FactorStat,
    GroupReport,
    IndexSummary,
    LevelShare,
)
from people_analytics.services.dynamics_service import REASON_MESSAGES, Change
from people_analytics.services.recommendation_service import PRIORITY_LABELS, Advice
from people_analytics.services.risk_service import FactorSource
from people_analytics.ui.context import Query

NO_DATA = ("Даних ще немає. Після того як HR імпортує файл опитування, тут з'являться "
           "результати.")
CSS = """
.pa-banner{border:1px solid var(--border-color-primary);border-left:4px solid #257de0;
  border-radius:6px;padding:8px 12px;margin:6px 0;background:var(--block-background-fill)}
.pa-banner.warning{border-left-color:#fbb315}.pa-banner.error{border-left-color:#dc3c3d}
.pa-banner.success{border-left-color:#0aac23}
.pa-banner.demo{border-left-color:#6a4ce2;font-weight:600}
.pa-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px;
  margin:10px 0}
.pa-card{border:1px solid var(--border-color-primary);border-radius:8px;padding:12px 14px;
  background:var(--block-background-fill)}
.pa-card .t{font-size:.9em;color:#5c5c5c}
.pa-card .v{font-size:1.75em;font-weight:650;line-height:1.3}
.pa-card .s{font-size:.85em;color:#5c5c5c;margin-top:4px}
.pa-card.wide{margin:10px 0}.pa-card h4{margin:0 0 6px}
dl.pa-facts{display:grid;grid-template-columns:minmax(130px,210px) 1fr;gap:5px 14px;margin:6px 0}
dl.pa-facts dt{color:#5c5c5c}dl.pa-facts dd{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.pa-scroll{overflow-x:auto}
table.pa-table{width:100%;border:0!important;border-collapse:collapse;margin:8px 0;font-size:.95em}
table.pa-table :is(thead,tbody,tr){border:0!important}
table.pa-table th,table.pa-table td{padding:7px 10px;text-align:left;vertical-align:top;
  border:0;border-bottom:1px solid var(--border-color-primary)}
table.pa-table th{font-weight:600;color:#5c5c5c}
table.pa-table .num{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
.pa-status{white-space:nowrap;color:var(--body-text-color)}
.pa-status i{font-style:normal;display:inline-block;width:1.45em;height:1.45em;margin-right:.4em;
  line-height:1.45em;border-radius:50%;text-align:center;font-size:.8em;color:#fff}
.pa-status.green i{background:#0a8a1c}.pa-status.red i{background:#dc3c3d}
.pa-status.yellow i{background:#fbb315;color:#191919}.pa-status.darkred i{background:#8e1b1c}
.pa-muted{color:#5c5c5c}
.pa-text{white-space:pre-wrap;overflow-wrap:anywhere}
.pa h3{margin:16px 0 4px}.pa h4{margin:12px 0 4px}
footer{display:none!important}
/* Gradio measures the tabs in an invisible copy. Keyboard focus in it would scroll the copy, and
   tabs would disappear from the «…» menu. */
.tab-container.visually-hidden{visibility:hidden}
"""


def esc(value: Any) -> str:
    return DASH if value is None or value == "" else escape(str(value))


# --------------------------------------------------------------------------- blocks


def page(*parts: str) -> str:
    return f'<div class="pa">{"".join(p for p in parts if p)}</div>'


def banner(text: str, kind: str = "info") -> str:
    return f'<div class="pa-banner {kind}">{escape(text)}</div>'


def heading(text: str) -> str:
    return f"<h3>{escape(text)}</h3>"


def muted(text: str) -> str:
    return f'<p class="pa-muted">{escape(text)}</p>'


def table(headers: Sequence[str], rows: Iterable[Sequence[str]], *,
          numeric: Iterable[int] = ()) -> str:
    """``rows`` are ready HTML cells; ``numeric`` are right-aligned column numbers."""
    right = set(numeric)

    def line(tag: str, cells: Sequence[str]) -> str:
        return "<tr>" + "".join(
            f'<{tag}{" class=num" if i in right else ""}>{cell}</{tag}>'
            for i, cell in enumerate(cells)) + "</tr>"

    body = "".join(line("td", row) for row in rows)
    return (f'<div class="pa-scroll"><table class="pa-table"><thead>'
            f'{line("th", [escape(h) for h in headers])}</thead>'
            f"<tbody>{body}</tbody></table></div>")


def card(title: str, value: str, *details: str) -> str:
    """``details`` are ready HTML."""
    return (f'<div class="pa-card"><div class="t">{escape(title)}</div>'
            f'<div class="v">{escape(value)}</div>'
            + "".join(f'<div class="s">{d}</div>' for d in details if d) + "</div>")


def cards(*items: str) -> str:
    return f'<div class="pa-cards">{"".join(items)}</div>'


def facts(rows: Iterable[tuple[str, str]]) -> str:
    """Names and plain-text values."""
    return '<dl class="pa-facts">' + "".join(
        f"<dt>{escape(name)}</dt><dd>{escape(value)}</dd>" for name, value in rows) + "</dl>"


def advice_cards(advice: Iterable[Advice]) -> str:
    return "".join(
        f'<div class="pa-card wide"><h4>{escape(a.title)} '
        f'<span class="pa-muted">· пріоритет: {PRIORITY_LABELS[a.priority]}</span></h4>'
        f"{facts(advice_facts(a))}</div>" for a in advice)


def status(color: str, sign: str, text: str) -> str:
    return (f'<span class="pa-status {escape(color)}"><i aria-hidden="true">{escape(sign)}</i>'
            f'{escape(text)}</span>')


def change_status(change: Change | None) -> str:
    """Coloured label, or the reason why there is no comparison."""
    if change is None:
        return DASH
    if change.trend is None or change.color is None:
        return f'<span class="pa-muted">{escape(change.label)}</span>'
    warning = " ".join(change.messages)
    return status(change.color, TREND_SIGNS[change.trend], change.label) + (
        f'<br><span class="pa-muted">{escape(warning)}</span>' if warning else "")


def change_line(change: Change | None) -> str:
    """Previous value, delta and status for a card."""
    if change is None:
        return ""
    if change.delta is None:
        return change_status(change)
    return f"було {pct(change.previous)}, {points(change.delta)}<br>{change_status(change)}"


def change_cells(change: Change | None) -> list[str]:
    """Cells «previous», «change», «status»."""
    if change is None:
        return [DASH, DASH, DASH]
    return [pct(change.previous), points(change.delta), change_status(change)]


def level_status(code: str | None, label: str | None, color: str = "") -> str:
    if code is None:
        return DASH
    color = color or LEVEL_COLOR_NAMES.get(code, "red")
    return status(color, (label or code)[0].upper(), label or code)


def assessment(level: str | None, level_label: str | None, is_problem: bool) -> str:
    if level:
        return level_status(level, level_label)
    return status("red", "!", "Проблемна сфера") if is_problem else DASH


# --------------------------------------------------------------------------- reports


def query_header(query: Query) -> str:
    """Data type and slices. Shown even when the result itself is suppressed."""
    return "".join([
        banner(DEMO_NOTE, "demo")
        if query.survey.is_demo else "",
        banner(f"Застосовано фільтри: {filters_text(query.filters)}.")
        if query.filters.active else ""])


def report_header(query: Query, title: str, report: GroupReport | SuppressedResult, *,
                  banners: bool = True) -> str:
    top = query_header(query) if banners else ""
    if isinstance(report, SuppressedResult):
        return (top + heading(title)
                + muted(f"Період: {survey_label(query.survey)}.")
                + banner(report.message, "warning"))
    facts = [f"Період: {survey_label(report.survey)}", f"респондентів: {report.n}",
             f"охоплення: {pct(report.coverage)}" if report.coverage is not None
             else "охоплення: не визначено"]
    compared = ""
    if report.previous:
        old = [f"Порівняння: {survey_label(report.previous)}"]
        if report.previous_n is not None:
            old.append(f"респондентів: {report.previous_n}")
        if report.previous_coverage is not None:
            old.append(f"охоплення: {pct(report.previous_coverage)}")
        if report.composition_change is not None:
            old.append(f"склад респондентів змінився на {pct(report.composition_change)}")
        compared = muted("; ".join(old) + ".")
    return "".join([
        top, heading(title), muted("; ".join(facts) + "."), compared,
        *(banner(REASON_MESSAGES[r], "warning") for r in report.warnings)])


def index_card(summary: IndexSummary) -> str:
    level = (level_status(summary.level, f"{summary.level_label} рівень")
             if summary.level and summary.level_label else "")
    return card(summary.title, pct(summary.value), level, change_line(summary.change),
                escape(DIRECTION_LABELS[summary.direction]
                       + (" · попередній показник" if summary.preliminary else "")))


def index_notes(report: GroupReport) -> str:
    """Explanations that must accompany the numbers."""
    return "".join(muted(n) for n in index_notes_list(report))


def index_table(report: GroupReport) -> str:
    rows = []
    for s in report.indices.values():
        title = escape(s.title) + (' <span class="pa-muted">(попередній показник)</span>'
                                   if s.preliminary else "")
        rows.append([title, pct(s.value), *change_cells(s.change),
                     assessment(s.level, s.level_label, s.is_problem),
                     f'<span class="pa-muted">{DIRECTION_LABELS[s.direction]}</span>'])
    return table(("Показник", "Поточне", "Попереднє", "Зміна", "Статус", "Оцінка", "Напрям"),
                 rows, numeric=(1, 2, 3))


def problem_areas(report: GroupReport) -> str:
    return (f"<p>{escape(problem_areas_text(report))}</p>" if report.problem_areas
            else muted(problem_areas_text(report)))


def distribution_table(distribution: Sequence[LevelShare]) -> str:
    return table(("Рівень", "Осіб", "Частка"),
                 [[level_status(v.code, v.label, v.color), str(v.count), pct(v.share)]
                  for v in distribution], numeric=(1, 2))


def factor_table(factors: Sequence[FactorStat], *, with_change: bool = True) -> str:
    if not factors:
        return muted("Факторів, які можна показати, немає.")
    with_sources = all(f.by_source is not None for f in factors)
    headers = ["Фактор", "Осіб", "Частка"]
    if with_sources:
        headers += [SOURCE_LABELS[s].capitalize() for s in FactorSource]
    numeric = list(range(1, len(headers)))
    if with_change:
        numeric += [len(headers), len(headers) + 1]
        headers += ["Попередня частка", "Зміна", "Статус"]
    rows = []
    for f in factors:
        sources: Mapping[FactorSource, int] = f.by_source or {}
        rows.append([escape(f.label), factor_people(f), factor_share(f),
                     *([str(sources.get(s, 0)) for s in FactorSource] if with_sources else []),
                     *(change_cells(f.change) if with_change else [])])
    return table(headers, rows, numeric=numeric)
