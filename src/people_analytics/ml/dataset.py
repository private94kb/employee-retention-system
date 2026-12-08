"""Observations for the models: features known on the day of the answer, and what happened later.

A row is one questionnaire at day ``t``. Features come from this questionnaire and the previous
one of the same person; nothing after ``t`` and nothing about terminations can become a feature.
The result is used only when it is certain: silence is not proof that a person stayed.
"""

from __future__ import annotations

import calendar
import enum
import hashlib
import json
import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from people_analytics.db.base import EventOutcome, EventSource, TerminationType
from people_analytics.db.models import (
    AttritionEvent,
    EmployeeMetric,
    MethodologyVersion,
    Question,
    Submission,
    Survey,
    SurveyResponse,
)
from people_analytics.ml.config import MLConfig, ModelKind

JOB_SEARCH_QUESTION = "B7_Q3"
# Engagement is left out: it is computed from the same seven areas (design §6).
INDEX_FEATURES = {
    "task": "Задоволеність завданнями", "workload": "Комфортність навантаження",
    "recovery": "Відновлення", "manager": "Взаємодія з менеджером",
    "team": "Взаємодія з командою", "compensation": "Задоволеність компенсацією",
    "development": "Можливості розвитку", "burnout": "Індекс вигорання",
    "attrition_intent": "Намір звільнитися"}
OWN_FEATURES = {
    "job_search": "Активність пошуку роботи", "tenure": "Стаж, років",
    "role_changed": "Зміна ролі за 3 місяці", "comp_changed": "Зміна компенсації за 6–12 місяців",
    "has_previous": "Є попередня анкета"}
CHANGE = "change_"
FEATURES: dict[str, str] = {
    **INDEX_FEATURES, **OWN_FEATURES,
    **{CHANGE + code: f"Зміна від минулої анкети: {title[0].lower()}{title[1:]}"
       for code, title in INDEX_FEATURES.items()}}
YES_NO = {"yes": 1.0, "no": 0.0}  # «prefer not to answer» is a missing value


class DatasetError(ValueError):
    """The chosen surveys cannot be used together; the message is safe to show."""


class Label(enum.StrEnum):
    LEFT = "left"
    STAYED = "stayed"
    # Reasons why an observation is not used:
    NO_COVERAGE = "no_coverage"
    CENSORED = "censored"
    COMPANY_DECISION = "company_decision"
    UNCLEAR = "unclear"
    LEFT_BEFORE = "left_before"
    NO_INDICES = "no_indices"
    NO_NEXT = "no_next"
    GAP = "gap"
    OTHER_QUESTIONS = "other_questions"


EXCLUSION_LABELS = {
    Label.NO_COVERAGE: "не вказано, до якої дати відомі всі звільнення",
    Label.CENSORED: "ще не минув увесь горизонт прогнозу",
    Label.COMPANY_DECISION: "звільнення з ініціативи компанії",
    Label.UNCLEAR: "тип звільнення невідомий або його не підтверджено кадровими даними",
    Label.LEFT_BEFORE: "звільнення раніше за анкету",
    Label.NO_INDICES: "бракує показників анкети",
    Label.NO_NEXT: "немає наступної анкети",
    Label.GAP: "між анкетами замало або забагато часу",
    Label.OTHER_QUESTIONS: "у наступній анкеті інші питання про вигорання"}


@dataclass(frozen=True)
class Wave:
    id: int
    code: str
    start: date
    end: date  # the last answer
    known_until: date | None


@dataclass(frozen=True)
class Record:
    """One questionnaire."""

    submission_id: int
    employee_id: int
    survey_id: int
    submitted_at: date
    features: Mapping[str, float]  # NaN: unknown
    index_hashes: Mapping[str, str | None]


@dataclass(frozen=True)
class Termination:
    on: date | None
    type: TerminationType | None
    confirmed: bool  # from the termination sheet, not from a retrospective answer


@dataclass(frozen=True)
class Dataset:
    kind: ModelKind
    X: pd.DataFrame
    y: np.ndarray
    employees: np.ndarray
    waves: np.ndarray  # survey id of every row
    submitted: np.ndarray
    known_on: np.ndarray  # the day when the result became known
    wave_info: Mapping[int, Wave]
    index_hashes: Mapping[str, str | None]
    excluded: Counter[Label] = field(default_factory=Counter)
    censored: Counter[int] = field(default_factory=Counter)  # per survey

    def __len__(self) -> int:
        return len(self.y)

    def hash(self) -> str:
        """Fingerprint of everything the training depends on."""
        digest = hashlib.sha256(json.dumps(
            [self.kind, list(self.X.columns), sorted(self.index_hashes.items())]).encode())
        for values in (self.X.to_numpy(float), self.y.astype(float)):
            # + 0.0 turns −0.0 into 0.0; every NaN gets the same bits.
            digest.update(np.where(np.isnan(values), np.nan, values + 0.0).tobytes())
        rows = zip(self.employees.tolist(), self.waves.tolist(), self.submitted, self.known_on,
                   strict=True)
        digest.update(json.dumps([[e, w, str(s), str(k)] for e, w, s, k in rows]).encode())
        return digest.hexdigest()


def add_months(day: date, months: int) -> date:
    """The same day of a later month, or its last day (31 August + 6 → 28 February)."""
    total = day.month - 1 + months
    year, month = day.year + total // 12, total % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def attrition_label(day: date, known_until: date | None, terminations: Sequence[Termination],
                    horizon_months: int) -> Label:
    """What happened in (day, day + horizon] (design §5.1)."""
    end = add_months(day, horizon_months)
    confirmed = sorted((t for t in terminations if t.confirmed and t.on), key=lambda t: t.on)
    if any(t.on <= day for t in confirmed):
        return Label.LEFT_BEFORE
    if known_until is None:
        return Label.NO_COVERAGE
    if end > known_until:
        return Label.CENSORED
    if confirmed and confirmed[0].on <= end:
        types = {t.type for t in confirmed if t.on == confirmed[0].on}
        if types == {TerminationType.VOLUNTARY}:
            return Label.LEFT
        return (Label.COMPANY_DECISION if types == {TerminationType.INVOLUNTARY}
                else Label.UNCLEAR)
    for t in terminations:
        if not t.confirmed and (t.on <= end if t.on else not confirmed):
            return Label.UNCLEAR
    return Label.STAYED


# --------------------------------------------------------------------------- reading


def load_waves(session: Session, survey_ids: Iterable[int]) -> dict[int, Wave]:
    ids = sorted(set(survey_ids))
    surveys = session.scalars(
        select(Survey).where(Survey.id.in_(ids)).order_by(Survey.survey_date, Survey.id)).all()
    if not ids or len(surveys) != len(ids):
        raise DatasetError("Оберіть хоча б одне наявне опитування.")
    if len({s.is_demo for s in surveys}) > 1:
        raise DatasetError("DEMO і реальні дані не можна поєднувати в одній моделі.")
    last: dict[int, date] = {}
    for survey_id, day in session.execute(
            select(Submission.survey_id, Submission.submitted_at)
            .where(Submission.survey_id.in_(ids))):
        last[survey_id] = max(day, last.get(survey_id, day))
    return {s.id: Wave(s.id, s.code, s.survey_date, last.get(s.id, s.survey_date),
                       s.terminations_known_until) for s in surveys}


def load_records(session: Session, *, is_demo: bool) -> list[Record]:
    """All questionnaires of one data type with their features, oldest first."""
    chosen = select(Submission.id).join(Survey).where(Survey.is_demo == is_demo)
    indices: dict[int, dict[str, float]] = defaultdict(dict)
    hashes: dict[int, dict[str, str | None]] = defaultdict(dict)
    metrics = (
        select(EmployeeMetric.submission_id, EmployeeMetric.metric_name, EmployeeMetric.value,
               EmployeeMetric.item_set_hash)
        .join(Survey, EmployeeMetric.survey_id == Survey.id)
        .join(MethodologyVersion, Survey.methodology_version_id == MethodologyVersion.id)
        .where(Survey.is_demo == is_demo, EmployeeMetric.metric_name.in_(INDEX_FEATURES),
               EmployeeMetric.calculation_version == MethodologyVersion.version))
    for submission_id, code, value, item_hash in session.execute(metrics):
        indices[submission_id][code] = math.nan if value is None else value
        hashes[submission_id][code] = item_hash
    job_search = dict(session.execute(
        select(SurveyResponse.submission_id, SurveyResponse.score)
        .join(Question, SurveyResponse.question_id == Question.id)
        .where(Question.code == JOB_SEARCH_QUESTION, SurveyResponse.submission_id.in_(chosen)))
        .all())

    records: list[Record] = []
    previous: dict[int, Record] = {}
    for s in session.execute(
            select(Submission.id, Submission.employee_id, Submission.survey_id,
                   Submission.submitted_at, Submission.tenure_years_snapshot, Submission.context)
            .where(Submission.id.in_(chosen)).order_by(Submission.submitted_at, Submission.id)):
        before = previous.get(s.employee_id)
        if before is not None and before.submitted_at >= s.submitted_at:
            before = None  # two surveys on one day: there is no «earlier» one
        context = s.context or {}
        features = {code: indices[s.id].get(code, math.nan) for code in INDEX_FEATURES}
        own = hashes[s.id]
        features |= {
            "job_search": _number(job_search.get(s.id)),
            "tenure": _number(s.tenure_years_snapshot),
            "role_changed": YES_NO.get(context.get("role_changed_3m"), math.nan),
            "comp_changed": YES_NO.get(context.get("comp_changed_6_12m"), math.nan),
            "has_previous": float(before is not None),
            **{CHANGE + code: features[code] - before.features[code]
               if before is not None and own.get(code) == before.index_hashes.get(code)
               else math.nan for code in INDEX_FEATURES}}
        record = Record(s.id, s.employee_id, s.survey_id, s.submitted_at, features, dict(own))
        records.append(record)
        previous[s.employee_id] = record
    return records


def load_terminations(session: Session) -> dict[int, list[Termination]]:
    result: dict[int, list[Termination]] = defaultdict(list)
    for e in session.scalars(select(AttritionEvent)):
        confirmed = e.source_type is EventSource.HRIS
        if e.actual_termination_date is not None or e.outcome is EventOutcome.LEFT:
            result[e.employee_id].append(
                Termination(e.actual_termination_date, e.termination_type, confirmed))
    return result


def _number(value: float | None) -> float:
    return math.nan if value is None else float(value)


def feature_frame(records: Sequence[Record]) -> pd.DataFrame:
    return pd.DataFrame([[r.features[code] for code in FEATURES] for r in records],
                        columns=list(FEATURES), dtype=float)


# --------------------------------------------------------------------------- results


def build_dataset(session: Session, kind: ModelKind, survey_ids: Iterable[int],
                  config: MLConfig) -> Dataset:
    waves = load_waves(session, survey_ids)
    is_demo = session.get_one(Survey, next(iter(waves))).is_demo
    records = [r for r in load_records(session, is_demo=is_demo) if r.survey_id in waves]
    if kind is ModelKind.ATTRITION:
        return attrition_dataset(records, waves, load_terminations(session), config)
    return burnout_dataset(records, waves, config)


def attrition_dataset(records: Sequence[Record], waves: Mapping[int, Wave],
                      terminations: Mapping[int, Sequence[Termination]],
                      config: MLConfig) -> Dataset:
    rows, excluded, censored = [], Counter(), Counter()
    for r in records:
        label = attrition_label(r.submitted_at, waves[r.survey_id].known_until,
                                terminations.get(r.employee_id, ()), config.horizon_months)
        if label in (Label.LEFT, Label.STAYED) and _no_indices(r):
            label = Label.NO_INDICES
        if label not in (Label.LEFT, Label.STAYED):
            excluded[label] += 1
            censored[r.survey_id] += label is Label.CENSORED
            continue
        rows.append((r, float(label is Label.LEFT),
                     add_months(r.submitted_at, config.horizon_months)))
    return _dataset(ModelKind.ATTRITION, rows, waves, excluded, censored)


def burnout_dataset(records: Sequence[Record], waves: Mapping[int, Wave],
                    config: MLConfig) -> Dataset:
    """Pairs of neighbouring questionnaires; the result is the index of the second one."""
    people: dict[int, list[Record]] = defaultdict(list)
    for r in records:
        people[r.employee_id].append(r)
    gap = config.burnout_gap_months
    rows, excluded = [], Counter()
    for r in records:
        later = [x for x in people[r.employee_id] if x.submitted_at > r.submitted_at]
        if not later:
            excluded[Label.NO_NEXT] += 1
            continue
        following = min(later, key=lambda x: (x.submitted_at, x.submission_id))
        target = following.features["burnout"]
        if not (add_months(r.submitted_at, gap.min) <= following.submitted_at
                <= add_months(r.submitted_at, gap.max)):
            excluded[Label.GAP] += 1
        elif r.index_hashes.get("burnout") != following.index_hashes.get("burnout"):
            excluded[Label.OTHER_QUESTIONS] += 1
        elif math.isnan(target) or math.isnan(r.features["burnout"]):
            excluded[Label.NO_INDICES] += 1  # «as now» could not be compared either
        else:
            rows.append((r, target, following.submitted_at))
    return _dataset(ModelKind.BURNOUT, rows, waves, excluded, Counter())


def _no_indices(record: Record) -> bool:
    return all(math.isnan(record.features[code]) for code in INDEX_FEATURES)


def _dataset(kind: ModelKind, rows: Sequence[tuple[Record, float, date]],
             waves: Mapping[int, Wave], excluded: Counter[Label],
             censored: Counter[int]) -> Dataset:
    records = [r for r, _, _ in rows]
    hashes: dict[str, str | None] = {}
    for r in records:
        for code, value in r.index_hashes.items():
            if hashes.setdefault(code, value) != value:
                raise DatasetError(
                    f"В обраних опитуваннях показник «{INDEX_FEATURES[code]}» рахується за "
                    "різними питаннями. Оберіть опитування з однаковими питаннями.")
    return Dataset(
        kind, feature_frame(records), np.array([y for _, y, _ in rows], dtype=float),
        np.array([r.employee_id for r in records], dtype=int),
        np.array([r.survey_id for r in records], dtype=int),
        np.array([r.submitted_at for r in records], dtype=object),
        np.array([k for _, _, k in rows], dtype=object), waves, hashes, excluded, censored)
