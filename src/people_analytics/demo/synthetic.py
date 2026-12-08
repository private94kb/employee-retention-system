"""Excel template and DEMO (synthetic) survey data generator.

Everything produced here is SYNTHETIC and marked «DEMO»: in the file name, on the «Інфо»
sheet and in the workbook properties. It must never be presented as real employee data, and
models trained on it get the ``demo`` status only.

Run: ``uv run python -m people_analytics.demo.synthetic [--seed 42] [--out-dir DIR] [--long]``

Generative model (simplified, for realistic correlations only — not a scientific model):
each employee has a general latent attitude ``g`` plus a per-domain component; team offsets
and per-wave team trends shift domains; burnout is driven by low workload/recovery; intent to
leave is driven by low engagement and high burnout. Leaving between waves depends on intent.
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.packaging.custom import StringProperty
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.worksheet.datavalidation import DataValidation

from people_analytics import data_schema as ds
from people_analytics.methodology import Methodology, get_methodology

DEMO_TAG = "DEMO"
DOMAINS = ("task", "workload", "recovery", "manager", "team", "compensation", "development")
VALIDATION_ROWS = 2000
OBSERVATION_END = date(2026, 11, 30)


@dataclass(frozen=True)
class TeamSpec:
    name: str
    size: int
    positions: tuple[str, ...]
    offsets: dict[str, float] = field(default_factory=dict)
    trend: dict[str, float] = field(default_factory=dict)  # added to a domain per wave
    small: bool = False


TEAMS: tuple[TeamSpec, ...] = (
    TeamSpec("Розробка", 40, ("Розробник", "QA-інженер", "DevOps-інженер"),
             {"workload": -0.2, "development": 0.3}),
    TeamSpec("Підтримка клієнтів", 35, ("Спеціаліст підтримки", "Старший спеціаліст підтримки"),
             {"workload": -0.5, "recovery": -0.4}, {"workload": -0.35, "recovery": -0.3}),
    TeamSpec("Продажі", 30, ("Менеджер з продажу", "Аккаунт-менеджер"),
             {"compensation": 0.2, "manager": -0.3}),
    TeamSpec("Маркетинг", 22, ("Маркетолог", "Контент-менеджер", "Дизайнер"),
             {"manager": -0.7}, {"manager": 0.6}),
    TeamSpec("Фінанси", 19, ("Бухгалтер", "Фінансовий аналітик"), {"development": -0.4}),
    TeamSpec("Юридичний відділ", 4, ("Юрист",), small=True),
)

WAVES: tuple[tuple[str, date], ...] = (
    ("DEMO-2026-W1", date(2026, 3, 16)),
    ("DEMO-2026-W2", date(2026, 6, 15)),
    ("DEMO-2026-W3", date(2026, 9, 14)),
)



@dataclass(frozen=True)
class DemoPlan:
    """Size and period of the simulated company. The rules of behaviour are always the same."""

    waves: tuple[tuple[str, date], ...] = WAVES
    observation_end: date = OBSERVATION_END
    scale: float = 1.0  # size of every team except the small one
    trend_scale: float = 1.0  # keeps the total change of a team over a longer period realistic
    id_prefix: str = "DEMO-E"
    tag: str = ""


SHORT_PLAN = DemoPlan()
# Enough history to train and test models with a horizon of 6 months (stage 8).
LONG_PLAN = DemoPlan(
    waves=tuple((f"DEMO-LONG-W{i}", day) for i, day in enumerate((
        date(2024, 12, 16), date(2025, 3, 17), date(2025, 6, 16), date(2025, 9, 15),
        date(2025, 12, 15), date(2026, 3, 16), date(2026, 6, 15), date(2026, 9, 14)), start=1)),
    scale=2.5, trend_scale=2 / 7, id_prefix="DEMO-L", tag="long_")

# Domain → option code of the «stay factors» scale.
DOMAIN_STAY_OPTION = {
    "task": "role", "workload": "workload", "recovery": "workload", "manager": "manager",
    "team": "team", "compensation": "compensation", "development": "development",
}
EXTRA_FACTORS = ("no_recognition", "org_changes", "unclear_expectations", "low_autonomy")

# Ukrainian open-answer templates per factor (DEMO only; the NLP dictionary lives elsewhere).
FACTOR_TEXTS: dict[str, dict[str, tuple[str, ...]]] = {
    "workload": {
        "cause": ("Постійні переробки й завдань стало вдвічі більше.",
                  "Обсяг роботи значно зріс, а людей у команді не додали.",
                  "Дедлайни горять щотижня, доводиться працювати ввечері."),
        "improve": ("Перерозподілити навантаження в команді.",
                    "Реалістичніше планувати терміни й обсяг завдань."),
    },
    "manager": {
        "cause": ("Менеджер не дає зворотного зв'язку і не підтримує в складних ситуаціях.",
                  "Складно обговорювати проблеми з керівником.",
                  "Керівник рідко буває доступним, рішення приймаються без пояснень."),
        "improve": ("Регулярні зустрічі один на один з менеджером.",
                    "Більше відкритості та підтримки з боку керівника."),
    },
    "team": {
        "cause": ("В команді напружена атмосфера і часті конфлікти.",
                  "Колеги не допомагають, кожен сам за себе.",
                  "Непорозуміння в команді ніхто не вирішує."),
        "improve": ("Покращити атмосферу в команді, проводити спільні зустрічі.",
                    "Чіткіше домовлятися про правила взаємодії в команді."),
    },
    "compensation": {
        "cause": ("Зарплата нижча за ринок, а перегляд компенсації постійно відкладають.",
                  "Компенсація не відповідає моєму внеску.",
                  "Незрозуміло, за якими правилами переглядають зарплату."),
        "improve": ("Переглянути компенсацію відповідно до ринку.",
                    "Пояснити прозорі правила перегляду зарплати."),
    },
    "no_development": {
        "cause": ("Немає можливостей для навчання і професійного розвитку.",
                  "Я не розвиваюся, роблю одне й те саме."),
        "improve": ("Бюджет на навчання і курси.", "Індивідуальний план розвитку."),
    },
    "no_career": {
        "cause": ("Не бачу кар'єрних перспектив у компанії.",
                  "Підвищення неможливе, кар'єрного зростання немає."),
        "improve": ("Зрозумілий кар'єрний трек і критерії підвищення.",),
    },
    "uninteresting_tasks": {
        "cause": ("Завдання стали нецікавими й рутинними.",
                  "Мої навички не використовуються, задачі не відповідають досвіду."),
        "improve": ("Більше цікавих завдань, можливість змінити роль.",),
    },
    "low_autonomy": {
        "cause": ("Не можу впливати на свої пріоритети, все вирішують за мене.",),
        "improve": ("Більше самостійності в ухваленні рішень.",),
    },
    "no_recognition": {
        "cause": ("Мою роботу ніхто не помічає і не цінує.",),
        "improve": ("Визнання результатів і подяка за роботу.",),
    },
    "org_changes": {
        "cause": ("Після реорганізації незрозуміло, хто за що відповідає.",),
        "improve": ("Краще пояснювати організаційні зміни.",),
    },
    "unclear_expectations": {
        "cause": ("Очікування від мене постійно змінюються і не пояснюються.",),
        "improve": ("Чітко сформулювати цілі та очікування.",),
    },
    "lack_resources": {
        "cause": ("Бракує ресурсів і інструментів для виконання завдань.",),
        "improve": ("Забезпечити потрібні інструменти й доступи.",),
    },
    "work_life_balance": {
        "cause": ("Немає балансу між роботою та особистим життям, не встигаю відпочити.",
                  "Робота забирає вихідні, не вдається відновитися."),
        "improve": ("Не писати в робочих чатах після робочого дня.",
                    "Можливість гнучкого графіка."),
    },
    "emotional_exhaustion": {
        "cause": ("Відчуваю постійну втому й емоційне виснаження.",
                  "Після роботи сил немає ні на що, навіть після вихідних.",
                  "Постійне напруження і стрес."),
        "improve": ("Можливість взяти відпустку й справді відпочити.",
                    "Зменшити кількість термінових завдань."),
    },
    "other": {
        "cause": ("Особисті обставини, переїзд.", "Хотілося спробувати щось нове."),
        "improve": ("Важко сказати.",),
    },
}
OPEN1_INTROS = ("Це було кілька місяців тому.", "Вперше замислився(-лася) взимку.",
                "Пам'ятаю, це сталося після складного проєкту.", "")
OPEN3_ANSWERS = ("Проблема накопичувалася протягом кількох місяців.",
                 "Це був одноразовий випадок.", "Скоріше накопичувалося поступово.",
                 "Спочатку одноразово, потім почало повторюватися.")
OPEN6_ANSWERS = ("Вирішив(-ла) залишитися, бо після розмови з менеджером стало краще.",
                 "Поки що залишаюся, але продовжую думати про зміну роботи.",
                 "Залишився(-лася) через команду, з колегами комфортно.",
                 "Вплинув перегляд зарплати.")
LEFT_DECISION_ANSWERS = ("Отримав(-ла) кращу пропозицію від іншого роботодавця.",
                         "Ситуація не змінилася, тому вирішив(-ла) піти.",
                         "Остаточно вплинуло вигорання, потрібна була перерва.")
OPEN7_ANSWERS = ("Так, навантаження трохи зменшилося.", "Ні, ситуація не змінилася.",
                 "Стало гірше, завдань ще більше.", "Так, з'явився новий менеджер і стало краще.",
                 "Частково, але основні проблеми залишилися.")
EMPTY_ANSWERS = ("немає", "-", "Нічого")
# Current state (OPEN_8). A negative text is completed with the causes of the respondent.
STATE_TEXTS = {
    "good": ("Почуваюся добре, робота подобається.",
             "Загалом усе добре, задоволений(-а) роботою і командою.",
             "Мені комфортно, маю підтримку й цікаві завдання."),
    "mixed": ("Буває по-різному: робота цікава, але інколи важко.",
              "Загалом нормально, але є напруження."),
    "poor": ("Почуваюся погано.", "Зараз мені важко.", "Почуваюся виснажено."),
}
STATE_MISMATCHES = 6  # texts that deliberately contradict the scales


@dataclass
class Employee:
    emp_id: str
    team: str
    position: str
    hire_date: date
    g: float
    flight: float
    components: dict[str, float]
    drift: dict[str, float] = field(default_factory=lambda: dict.fromkeys(DOMAINS, 0.0))
    team_since_wave: int = 0
    left_on: date | None = None
    transferred_at_wave: int | None = None


@dataclass
class DemoDataset:
    responses: list[dict[str, Any]]
    retro: list[dict[str, Any]]
    terminations: list[dict[str, Any]]
    info: dict[str, Any]


def _clip_round(x: float, lo: int = 1, hi: int = 5) -> int:
    return int(min(hi, max(lo, round(x))))


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


class DemoGenerator:
    def __init__(self, methodology: Methodology, seed: int = 42,
                 plan: DemoPlan = SHORT_PLAN):
        self.m = methodology
        self.plan = plan
        self.seed = seed
        self.rng = np.random.default_rng(seed)
        self.teams = {t.name: t for t in TEAMS}
        self.employees: dict[str, Employee] = {}
        self._next_id = 1
        self.anomalies: dict[str, int] = {}
        self.missing_cells = 0
        self.scored_cells = 0
        mean_indices = {c: i for c, i in methodology.indices.items() if i.kind == "mean"}
        missing = [d for d in (*DOMAINS, "burnout") if d not in mean_indices]
        if missing:
            raise ValueError(f"Методика не містить індексів, потрібних генератору: {missing}")
        self.question_domain = {
            qid: code for code, index in mean_indices.items() for qid in index.question_ids
        }

    # -- population ------------------------------------------------------------------

    def _new_employee(self, team: TeamSpec, hire_date: date, honeymoon: float = 0.0) -> Employee:
        emp_id = f"{self.plan.id_prefix}{self._next_id:04d}"
        self._next_id += 1
        emp = Employee(
            emp_id=emp_id,
            team=team.name,
            position=str(self.rng.choice(team.positions)),
            hire_date=hire_date,
            g=float(self.rng.normal(honeymoon, 1.0)),
            flight=float(self.rng.normal(0.0, 1.0)),
            components={d: float(self.rng.normal()) for d in DOMAINS},
        )
        self.employees[emp_id] = emp
        return emp

    def _domains(self, emp: Employee, wave: int) -> dict[str, float]:
        team = self.teams[emp.team]
        waves_in_team = max(0, wave - emp.team_since_wave)
        return {
            d: 0.55 * emp.g + 0.75 * emp.components[d] + team.offsets.get(d, 0.0)
            + team.trend.get(d, 0.0) * self.plan.trend_scale * waves_in_team + emp.drift[d]
            for d in DOMAINS
        }

    def _latents(self, emp: Employee, wave: int) -> tuple[dict[str, float], float, float]:
        domains = self._domains(emp, wave)
        burnout = (-0.45 * domains["workload"] - 0.45 * domains["recovery"] - 0.2 * emp.g
                   + float(self.rng.normal(0, 0.4)))
        engagement = sum(domains.values()) / len(domains)
        intent = (-0.55 * engagement + 0.45 * burnout + 0.5 * emp.flight
                  + float(self.rng.normal(0, 0.4)))
        return domains, burnout, intent

    def _active(self, on: date) -> list[Employee]:
        return [e for e in self.employees.values()
                if e.hire_date <= on and (e.left_on is None or e.left_on > on)]

    # -- answers ---------------------------------------------------------------------

    def _maybe_missing(self, value: Any) -> Any:
        self.scored_cells += 1
        if self.rng.random() < 0.03:
            self.missing_cells += 1
            return None
        return value

    def _option_label(self, scale_id: str, value: int) -> str:
        scale = self.m.scales[scale_id]
        return next(o.label for o in scale.options if o.value == value)

    def _stay_label(self, code: str) -> str:
        return self.m.scales["stay_factors"].option(code).label

    def _text(self, factor: str, kind: str) -> str:
        return str(self.rng.choice(FACTOR_TEXTS[factor][kind]))

    def _respondent_factors(self, domains: dict[str, float], burnout: float) -> list[str]:
        weakest = sorted(domains, key=domains.get)[:2]
        factors = [self.m.index_factor_map[d][0] for d in weakest]
        if burnout > 0.5:
            factors.insert(0, "emotional_exhaustion")
        if self.rng.random() < 0.15:
            factors.append(str(self.rng.choice(EXTRA_FACTORS)))
        return list(dict.fromkeys(factors))

    def _response_row(self, emp: Employee, wave: int) -> dict[str, Any]:
        survey_id, wave_date = self.plan.waves[wave]
        domains, burnout, intent = self._latents(emp, wave)
        submitted = wave_date + timedelta(days=int(self.rng.integers(0, 11)))
        tenure = round((submitted - emp.hire_date).days / 365.25, 1)
        level = ("junior" if tenure < 1.5 else "middle" if tenure < 4
                 else str(self.rng.choice(["senior", "lead", "senior"])))
        row: dict[str, Any] = {
            "employee_id": emp.emp_id,
            "team": emp.team,
            "position": emp.position if self.rng.random() > 0.02 else None,
            "job_level": self.m.scales["job_level"].option(level).label,
            "tenure_years": tenure if self.rng.random() > 0.02 else None,
            "survey_date": submitted,
            "survey_id": survey_id,
            "role_changed_3m": "Так" if emp.transferred_at_wave == wave
            or self.rng.random() < 0.05 else "Ні",
            "comp_changed_6_12m": str(self.rng.choice(
                ["Так", "Ні", "Не хочу відповідати"], p=[0.2, 0.7, 0.1])),
        }
        for qid, domain in self.question_domain.items():
            if domain == "burnout":
                value = _clip_round(2.5 + 0.9 * burnout + self.rng.normal(0, 0.6))
                row[qid] = self._maybe_missing(self._option_label("frequency5", value))
            else:
                value = _clip_round(3.45 + 0.85 * domains[domain] + self.rng.normal(0, 0.6))
                row[qid] = self._maybe_missing(value)
        quit_value = _clip_round(1.7 + 1.0 * intent + self.rng.normal(0, 0.6))
        row["B7_Q1"] = self._maybe_missing(self._option_label("quit_thoughts", quit_value))
        row["B7_Q2"] = self._maybe_missing(_clip_round(4.0 - 0.9 * intent
                                                       + self.rng.normal(0, 0.6)))
        row["B7_Q3"] = self._maybe_missing(self._option_label(
            "job_search", _clip_round(1.6 + 0.95 * intent + self.rng.normal(0, 0.6))))

        weakest = sorted(domains, key=domains.get)
        n_choices = int(self.rng.integers(1, 4))
        stay = list(dict.fromkeys(DOMAIN_STAY_OPTION[d] for d in weakest[:n_choices + 1]))
        stay = stay[:n_choices]
        if self.rng.random() < 0.05:
            stay = [*stay[:2], "other"]
        row["B7_Q4"] = ds.MULTI_SEPARATOR.join(self._stay_label(c) for c in stay)
        row["B7_Q5"] = self._stay_label(DOMAIN_STAY_OPTION[weakest[0]])
        factors = self._respondent_factors(domains, burnout)
        row["B7_Q5_COMMENT"] = self._text(factors[0], "cause") if self.rng.random() < 0.3 else None

        burnout_high = burnout > 0.4
        open_answers: dict[str, str | None] = dict.fromkeys(
            (f"OPEN_{i}" for i in range(1, 8)), None
        )
        if quit_value >= 2:
            if self.rng.random() < 0.45:
                intro = str(self.rng.choice(OPEN1_INTROS))
                open_answers["OPEN_1"] = f"{intro} {self._text(factors[0], 'cause')}".strip()
            if self.rng.random() < 0.45:
                open_answers["OPEN_2"] = " ".join(self._text(f, "cause") for f in factors[:2])
            if self.rng.random() < 0.35:
                open_answers["OPEN_3"] = str(self.rng.choice(OPEN3_ANSWERS))
        if burnout_high and self.rng.random() < 0.5:
            source = "emotional_exhaustion" if "emotional_exhaustion" in factors else factors[0]
            open_answers["OPEN_4"] = self._text(source, "cause")
        if self.rng.random() < 0.35:
            open_answers["OPEN_5"] = (str(self.rng.choice(EMPTY_ANSWERS))
                                      if self.rng.random() < 0.08
                                      else self._text(factors[0], "improve"))
        if quit_value >= 2 and self.rng.random() < 0.2:
            open_answers["OPEN_6"] = str(self.rng.choice(OPEN6_ANSWERS))
        if wave > 0 and self.rng.random() < 0.15:
            open_answers["OPEN_7"] = str(self.rng.choice(OPEN7_ANSWERS))
        row.update(open_answers)
        row["_intent"] = intent
        row["_factors"] = factors
        row["_state"] = ("poor" if burnout > 0.6 else
                         "good" if burnout < 0 and sum(domains.values()) > 0 else "mixed")
        return row

    def _add_current_state(self, rows: list[dict[str, Any]]) -> None:
        """Answers to OPEN_8. An own random stream keeps all other DEMO data unchanged."""
        if "OPEN_8" not in self.m.questions:
            return
        rng = np.random.default_rng([self.seed, 8])
        clear = [i for i, r in enumerate(rows) if r["_state"] != "mixed"]
        opposite = {int(i) for i in rng.choice(clear, size=STATE_MISMATCHES, replace=False)}
        for i, row in enumerate(rows):
            state = row["_state"]
            if i in opposite:
                state = "poor" if state == "good" else "good"
            elif rng.random() >= 0.6:
                row["OPEN_8"] = None
                continue
            text = str(rng.choice(STATE_TEXTS[state]))
            if state != "good":
                text += " " + str(rng.choice(FACTOR_TEXTS[row["_factors"][0]]["cause"]))
            row["OPEN_8"] = text
        self.anomalies["text_scale_mismatch"] = STATE_MISMATCHES

    # -- simulation ------------------------------------------------------------------

    def _between_waves(self, wave: int, intents: dict[str, float]) -> list[dict[str, Any]]:
        """Drift, leavers, transfers and hires after ``wave``. Returns termination rows."""
        starts = [day for _, day in self.plan.waves] + [self.plan.observation_end]
        start, end = starts[wave], starts[wave + 1]
        span = (end - start).days
        terminations: list[dict[str, Any]] = []
        for emp in self._active(start):
            for d in DOMAINS:
                emp.drift[d] += float(self.rng.normal(0, 0.3))
            intent = intents.get(emp.emp_id)
            if intent is None:
                intent = self._latents(emp, wave)[2]
            if self.rng.random() < _sigmoid(-3.0 + 1.4 * intent):
                emp.left_on = start + timedelta(days=int(self.rng.integers(14, span)))
                voluntary = self.rng.random() < 0.85
                terminations.append({
                    "employee_id": emp.emp_id,
                    "termination_date": emp.left_on,
                    "termination_type": ds.TERMINATION_TYPES[
                        "voluntary" if voluntary else "involuntary"],
                    "team": emp.team,
                })
        if wave + 1 >= len(self.plan.waves):
            return terminations
        # A few transfers between (non-small) teams.
        movable = [e for e in self._active(end) if not self.teams[e.team].small]
        for pick in self.rng.choice(len(movable), size=3, replace=False):
            emp = movable[int(pick)]
            targets = [t.name for t in TEAMS if not t.small and t.name != emp.team]
            emp.team = str(self.rng.choice(targets))
            emp.position = str(self.rng.choice(self.teams[emp.team].positions))
            emp.team_since_wave = wave + 1
            emp.transferred_at_wave = wave + 1
        # Hires replace ~90 % of leavers (never into the small team).
        big_teams = [t for t in TEAMS if not t.small]
        for _ in range(round(len(terminations) * 0.9)):
            team = big_teams[int(self.rng.integers(len(big_teams)))]
            hire = start + timedelta(days=int(self.rng.integers(15, span - 7)))
            emp = self._new_employee(team, hire, honeymoon=0.3)
            emp.team_since_wave = wave + 1
        return terminations

    def _plant_contradictions(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        later = [i for i, r in enumerate(rows) if r["survey_id"] != self.plan.waves[0][0]]
        picks = [int(i) for i in self.rng.choice(later, size=6, replace=False)]
        quit_no = self._option_label("quit_thoughts", 1)
        decided = self._option_label("quit_thoughts", 5)
        for i in picks[:3]:  # "never thought of leaving" + active job search (TZ §6.2)
            rows[i]["B7_Q1"] = quit_no
            rows[i]["B7_Q3"] = self._option_label("job_search", int(self.rng.choice([3, 4])))
        for i in picks[3:5]:  # "decided to leave" + very likely to stay
            rows[i]["B7_Q1"] = decided
            rows[i]["B7_Q2"] = 5
        self.anomalies["quit_no_but_job_search"] = 3
        self.anomalies["decided_but_likely_stay"] = 2
        # Same employee, same survey, different team (TZ §6.2) — a duplicate for the importer.
        source = rows[picks[5]]
        duplicate = dict(source)
        duplicate["team"] = next(t.name for t in TEAMS if t.name != source["team"] and not t.small)
        rows.insert(picks[5] + 1, duplicate)
        self.anomalies["same_survey_different_team"] = 1
        return rows

    def _retro_events(self, first_wave_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        candidates = sorted(first_wave_rows, key=lambda r: r["_intent"], reverse=True)[:45]
        precisions = list(ds.DATE_PRECISION)
        earliest = date(2024, 6, 1)
        events: list[dict[str, Any]] = []
        for row in candidates:
            emp = self.employees[row["employee_id"]]
            for _ in range(2 if self.rng.random() < 0.15 else 1):
                response_date: date = row["survey_date"]
                latest = response_date - timedelta(days=14)
                start = max(earliest, emp.hire_date)
                if latest <= start:
                    continue
                event = start + timedelta(days=int(self.rng.integers(0, (latest - start).days)))
                precision = str(self.rng.choice(precisions, p=[0.25, 0.35, 0.2, 0.2]))
                if precision == "month":
                    event = event.replace(day=1)
                elif precision == "quarter":
                    event = date(event.year, 3 * ((event.month - 1) // 3) + 1, 1)
                elif precision == "approx":
                    event = event.replace(day=15)
                factors = row["_factors"]
                left = emp.left_on is not None
                events.append({
                    "employee_id": emp.emp_id,
                    "response_date": response_date,
                    "event_date": event,
                    "event_date_precision": ds.DATE_PRECISION[precision],
                    "primary_factor": self.m.factors[factors[0]].label,
                    "additional_factors": ds.MULTI_SEPARATOR.join(
                        self.m.factors[f].label for f in factors[1:3]) or None,
                    "intention_level": int(self.rng.integers(2, 6))
                    if self.rng.random() > 0.2 else None,
                    "decided_to_leave": "Так" if left or self.rng.random() < 0.15 else "Ні",
                    "outcome": ds.RETRO_OUTCOMES["left" if left else "stayed"],
                    "actual_termination_date": emp.left_on,
                    "final_decision_factor": str(self.rng.choice(
                        LEFT_DECISION_ANSWERS if left else OPEN6_ANSWERS))
                    if self.rng.random() < 0.5 else None,
                    "situation_changed": str(self.rng.choice(OPEN7_ANSWERS))
                    if self.rng.random() < 0.5 else None,
                })
        # Termination date before the described event (TZ §6.2).
        leavers = [e for e in events if e["actual_termination_date"] is not None]
        if leavers:
            target = leavers[0]
            target["event_date"] = target["actual_termination_date"] + timedelta(days=30)
            target["event_date_precision"] = ds.DATE_PRECISION["approx"]
            self.anomalies["termination_before_event"] = 1
        return events

    def generate(self) -> DemoDataset:
        first_wave = self.plan.waves[0][1]
        for team in TEAMS:
            for _ in range(team.size if team.small else round(team.size * self.plan.scale)):
                years = float(self.rng.uniform(0.2, 12.0))
                self._new_employee(team, first_wave - timedelta(days=int(years * 365.25)))

        responses: list[dict[str, Any]] = []
        terminations: list[dict[str, Any]] = []
        first_wave_rows: list[dict[str, Any]] = []
        for wave, (_, wave_date) in enumerate(self.plan.waves):
            intents: dict[str, float] = {}
            for emp in self._active(wave_date):
                if self.rng.random() < 0.9:  # response rate
                    row = self._response_row(emp, wave)
                    intents[emp.emp_id] = row["_intent"]
                    responses.append(row)
                    if wave == 0:
                        first_wave_rows.append(row)
            terminations += self._between_waves(wave, intents)

        retro = self._retro_events(first_wave_rows)
        self._add_current_state(responses)
        responses = self._plant_contradictions(responses)
        for row in responses:
            row.pop("_intent", None)
            row.pop("_factors", None)
            row.pop("_state", None)

        hires = sum(1 for e in self.employees.values() if e.hire_date > first_wave)
        info = {
            ds.INFO_DATASET_TYPE: ds.DATASET_DEMO,
            "warning": "DEMO: синтетичні дані, згенеровані програмно. Це не реальні працівники "
                       "і не реальні відповіді; не використовувати для висновків.",
            ds.INFO_METHODOLOGY_VERSION: self.m.version,
            ds.INFO_ITEM_SET_HASH: self.m.item_set_hash(),
            ds.INFO_KNOWN_UNTIL: self.plan.observation_end.isoformat(),
            "generated_at": datetime.now().replace(microsecond=0).isoformat(),
            "generator": "people_analytics.demo.synthetic",
            "seed": self.seed,
            "waves": ", ".join(f"{sid} ({d.isoformat()})" for sid, d in self.plan.waves),
            "employees_total": len(self.employees),
            "teams": ", ".join(f"{t.name}" for t in TEAMS),
            "response_rows": len(responses),
            "terminations": len(terminations),
            "hires_after_first_wave": hires,
            "transfers": sum(1 for e in self.employees.values() if e.transferred_at_wave),
            "missing_ratio_scored": round(self.missing_cells / max(1, self.scored_cells), 4),
            "retro_events": len(retro),
            **{f"anomaly_{k}": v for k, v in self.anomalies.items()},
        }
        return DemoDataset(responses, retro, terminations, info)


# --------------------------------------------------------------------------- workbook

HEADER_FONT = Font(bold=True)
HEADER_FILL = PatternFill("solid", fgColor="DDEBF7")
DEMO_FILL = PatternFill("solid", fgColor="FCE4D6")


def _write_reference(ws, methodology: Methodology) -> dict[str, str]:
    """Question catalog (A–F) and named value lists (from column H). Returns list → range."""
    headers = ("code", "block", "text", "scale", "required", "notes")
    ws.append(headers)
    for field_ in methodology.metadata:
        ws.append((field_.id, "B1", field_.title,
                   field_.scale.id if field_.scale else field_.type, field_.required, ""))
    for q in methodology.questions.values():
        notes = []
        if q.reverse:
            notes.append("зворотне кодування")
        if q.choice_limit:
            notes.append(f"до {q.choice_limit} варіант(ів), розділювач «;»")
        ws.append((q.id, q.block, q.text, q.scale.id, "optional", "; ".join(notes)))
    for cell in ws[1]:
        cell.font, cell.fill = HEADER_FONT, HEADER_FILL
    ws.column_dimensions["C"].width = 80

    ranges: dict[str, str] = {}
    sheet = quote_sheetname(ds.SHEET_REFERENCE)
    for offset, (name, values) in enumerate(ds.reference_lists(methodology).items()):
        col = get_column_letter(8 + offset)
        ws[f"{col}1"] = name
        ws[f"{col}1"].font, ws[f"{col}1"].fill = HEADER_FONT, HEADER_FILL
        for row, value in enumerate(values, start=2):
            ws[f"{col}{row}"] = value
        ranges[name] = f"{sheet}!${col}$2:${col}${len(values) + 1}"
        ws.column_dimensions[col].width = 28
    return ranges


def _write_data_sheet(ws, spec: ds.SheetSpec, rows: list[dict[str, Any]],
                      ranges: dict[str, str]) -> None:
    ws.append(spec.codes)
    for idx, column in enumerate(spec.columns, start=1):
        cell = ws.cell(row=1, column=idx)
        cell.font, cell.fill = HEADER_FONT, HEADER_FILL
        note = f"{column.title}\nОбов'язковість: {column.required}"
        cell.comment = Comment(note, "people_analytics")
        ws.column_dimensions[get_column_letter(idx)].width = max(12, min(30, len(column.code) + 4))
    for row in rows:
        ws.append([row.get(code) for code in spec.codes])
    last_row = max(VALIDATION_ROWS, len(rows) + 1)
    for idx, column in enumerate(spec.columns, start=1):
        letter = get_column_letter(idx)
        if column.dtype == "date":
            for (cell,) in ws.iter_rows(min_row=2, max_row=len(rows) + 1, min_col=idx,
                                        max_col=idx):
                cell.number_format = "yyyy-mm-dd"
        if column.list_name and column.list_name in ranges:
            dv = DataValidation(type="list", formula1=ranges[column.list_name], allow_blank=True,
                                showErrorMessage=True, errorTitle="Недопустиме значення",
                                error="Оберіть значення зі списку (аркуш «Довідник»).")
            ws.add_data_validation(dv)
            dv.add(f"{letter}2:{letter}{last_row}")
    ws.freeze_panes = "B2"


def build_workbook(methodology: Methodology, dataset: DemoDataset | None = None) -> Workbook:
    """Workbook with all sheets. Without ``dataset`` it is an empty template."""
    wb = Workbook()
    wb.remove(wb.active)
    sheets = {name: wb.create_sheet(name) for name in ds.SHEET_NAMES}
    ranges = _write_reference(sheets[ds.SHEET_REFERENCE], methodology)
    data = {
        ds.SHEET_RESPONSES: dataset.responses if dataset else [],
        ds.SHEET_RETRO: dataset.retro if dataset else [],
        ds.SHEET_TERMINATIONS: dataset.terminations if dataset else [],
    }
    for spec in ds.workbook_sheets(methodology):
        _write_data_sheet(sheets[spec.name], spec, data[spec.name], ranges)

    info_ws = sheets[ds.SHEET_INFO]
    info_ws.append(("key", "value"))
    if dataset:
        info = dataset.info
    else:
        info = {
            ds.INFO_DATASET_TYPE: ds.DATASET_TEMPLATE,
            ds.INFO_METHODOLOGY_VERSION: methodology.version,
            ds.INFO_ITEM_SET_HASH: methodology.item_set_hash(),
            ds.INFO_KNOWN_UNTIL: None,
            "note": "Порожній шаблон. Для реальних даних змініть dataset_type на REAL. "
                    "Заголовки — коди полів; описи — на аркуші «Довідник» і в коментарях. "
                    "terminations_known_until — дата, до якої на аркуші «Звільнення» є всі "
                    "звільнення; без неї опитування не йде в модель відтоку.",
        }
    for key, value in info.items():
        info_ws.append((key, value))
    for cell in info_ws[1]:
        cell.font, cell.fill = HEADER_FONT, HEADER_FILL
    info_ws.column_dimensions["A"].width = 32
    info_ws.column_dimensions["B"].width = 100
    for row in info_ws.iter_rows(min_row=2, max_col=2):
        row[1].alignment = Alignment(wrap_text=True)

    wb.properties.creator = "people_analytics"
    wb.properties.subject = f"People Analytics survey, methodology {methodology.version}"
    if dataset:
        wb.properties.title = f"{DEMO_TAG} — синтетичні дані опитування (не реальні працівники)"
        wb.properties.keywords = f"{DEMO_TAG}; synthetic"
        wb.properties.description = dataset.info["warning"]
        wb.custom_doc_props.append(StringProperty(name=DEMO_TAG, value="true"))
        wb.custom_doc_props.append(StringProperty(name="dataset_type", value=ds.DATASET_DEMO))
        for cell in info_ws[2]:
            cell.fill = DEMO_FILL
    else:
        wb.properties.title = f"Шаблон опитування People Analytics ({methodology.version})"
        wb.custom_doc_props.append(StringProperty(name="dataset_type", value=ds.DATASET_TEMPLATE))
    return wb


def demo_filename(methodology: Methodology, seed: int, plan: DemoPlan = SHORT_PLAN) -> str:
    return f"{DEMO_TAG}_{plan.tag}survey_{methodology.version}_seed{seed}.xlsx"


def template_filename(methodology: Methodology) -> str:
    return f"template_survey_{methodology.version}.xlsx"


def write_template(out_dir: Path, methodology: Methodology | None = None) -> Path:
    methodology = methodology or get_methodology()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / template_filename(methodology)
    build_workbook(methodology).save(path)
    return path


def write_demo(out_dir: Path, seed: int = 42, methodology: Methodology | None = None,
               plan: DemoPlan = SHORT_PLAN) -> Path:
    methodology = methodology or get_methodology()
    out_dir.mkdir(parents=True, exist_ok=True)
    dataset = DemoGenerator(methodology, seed, plan).generate()
    path = out_dir / demo_filename(methodology, seed, plan)
    build_workbook(methodology, dataset).save(path)
    return path


def main(argv: list[str] | None = None) -> None:
    from people_analytics.settings import get_settings

    parser = argparse.ArgumentParser(description="Шаблон Excel і DEMO-дані (синтетичні).")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out-dir", type=Path, default=None,
                        help="Каталог для файлів (за замовчуванням data/imports)")
    parser.add_argument("--template-only", action="store_true", help="Лише порожній шаблон")
    parser.add_argument("--long", action="store_true",
                        help="Довга історія (8 хвиль) для навчання моделей")
    args = parser.parse_args(argv)
    out_dir = args.out_dir or get_settings().imports_dir
    print(f"Шаблон: {write_template(out_dir)}")
    if not args.template_only:
        plan = LONG_PLAN if args.long else SHORT_PLAN
        print(f"DEMO-дані (синтетичні): {write_demo(out_dir, args.seed, plan=plan)}")


if __name__ == "__main__":
    main()
