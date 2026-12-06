"""Index calculation (TZ §7) and storage of the results in ``employee_metrics``.

``compute_indices`` is a pure function of the methodology and the 0–100 scores of one
questionnaire. Storage always uses the methodology *snapshot* of the survey, so that editing the
configuration never changes how already collected questionnaires are interpreted (TZ §7.3).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from people_analytics.db.base import MetricStatus, utcnow
from people_analytics.db.models import (
    EmployeeMetric,
    MethodologyVersion,
    Question,
    Submission,
    Survey,
    SurveyResponse,
)
from people_analytics.db.session import session_scope
from people_analytics.methodology import IndexDef, Methodology, parse_methodology
from people_analytics.security.access_control import Permission, Principal, require

# Removes binary noise (100.00000000000001, a change of 5.000000000000007) before values are
# compared with thresholds; far below the precision of the questionnaire.
PRECISION = 6
CHUNK = 500  # SQLite limits the number of bound parameters


@dataclass(frozen=True)
class IndexValue:
    """``value`` is ``None`` iff ``status`` is ``insufficient``.

    ``n_valid`` / ``n_total`` count answers, for a composite index — component indices.
    """

    code: str
    value: float | None
    status: MetricStatus
    n_valid: int
    n_total: int


def compute_indices(methodology: Methodology,
                    scores: Mapping[str, float | None]) -> dict[str, IndexValue]:
    """All indices of one questionnaire. A missing answer is skipped, never counted as 0."""
    result = {code: _from_items(index, scores)
              for code, index in methodology.indices.items() if index.kind != "composite"}
    for code, index in methodology.indices.items():
        if index.kind == "composite":
            result[code] = _from_components(index, result)
    return {code: result[code] for code in methodology.indices}


def _from_items(index: IndexDef, scores: Mapping[str, float | None]) -> IndexValue:
    parts = []
    for item in index.items:
        score = scores.get(item.question_id)
        if score is None:
            continue
        weight = item.weight if index.kind == "weighted" else 1.0
        assert weight is not None  # guaranteed by methodology validation
        parts.append((100.0 - score if item.reverse else score, weight))
    n_total = len(index.items)
    if not parts or len(parts) / n_total < index.min_valid_ratio:
        return IndexValue(index.code, None, MetricStatus.INSUFFICIENT, len(parts), n_total)
    return IndexValue(index.code, _weighted_mean(parts), MetricStatus.OK, len(parts), n_total)


def _from_components(index: IndexDef, computed: Mapping[str, IndexValue]) -> IndexValue:
    parts = [(value, weight) for code, weight in index.components.items()
             if (value := computed[code].value) is not None]
    n_total = len(index.components)
    if len(parts) < (index.min_components or n_total):
        status = MetricStatus.INSUFFICIENT
    elif len(parts) < n_total:
        status = MetricStatus(index.partial_status)
    else:
        status = MetricStatus.OK
    value = None if status is MetricStatus.INSUFFICIENT else _weighted_mean(parts)
    return IndexValue(index.code, value, status, len(parts), n_total)


def _weighted_mean(parts: Iterable[tuple[float, float]]) -> float:
    """Weights are renormalised to the available parts."""
    parts = list(parts)
    return round(sum(v * w for v, w in parts) / sum(w for _, w in parts), PRECISION)


# --------------------------------------------------------------------------- storage


@lru_cache(maxsize=16)
def _parse_snapshot(yaml_text: str) -> Methodology:
    return parse_methodology(yaml.safe_load(yaml_text))


def stored_methodology(version: MethodologyVersion) -> Methodology:
    """The methodology exactly as it was when the version was registered."""
    return _parse_snapshot(version.yaml_snapshot)


def store_metrics(session: Session, submission_ids: Iterable[int]) -> int:
    """Calculate and save the indices of the given submissions; returns how many were processed.

    Repeated calls update the rows of the same methodology version instead of adding new ones.
    The caller is responsible for permissions and for the transaction.
    """
    ids = sorted(set(submission_ids))
    for start in range(0, len(ids), CHUNK):
        _store_chunk(session, ids[start:start + CHUNK])
    session.flush()
    return len(ids)


def _store_chunk(session: Session, ids: list[int]) -> None:
    scores: dict[int, dict[str, float]] = {}
    for submission_id, code, score in session.execute(
            select(SurveyResponse.submission_id, Question.code, SurveyResponse.score)
            .join(Question, SurveyResponse.question_id == Question.id)
            .where(SurveyResponse.submission_id.in_(ids), SurveyResponse.score.is_not(None))):
        scores.setdefault(submission_id, {})[code] = score
    stored = {(m.submission_id, m.metric_name, m.calculation_version): m
              for m in session.scalars(
                  select(EmployeeMetric).where(EmployeeMetric.submission_id.in_(ids)))}
    rows = session.execute(
        select(Submission, MethodologyVersion)
        .join(Survey, Submission.survey_id == Survey.id)
        .join(MethodologyVersion, Survey.methodology_version_id == MethodologyVersion.id)
        .where(Submission.id.in_(ids)))
    for submission, version in rows:
        indices = compute_indices(stored_methodology(version), scores.get(submission.id, {}))
        for code, index in indices.items():
            metric = stored.get((submission.id, code, version.version))
            if metric is None:
                metric = EmployeeMetric(
                    submission_id=submission.id, employee_id=submission.employee_id,
                    survey_id=submission.survey_id, metric_name=code,
                    calculation_version=version.version)
                session.add(metric)
            metric.value, metric.status = index.value, index.status
            metric.n_valid, metric.n_total = index.n_valid, index.n_total
            metric.item_set_hash = version.index_hashes.get(code)
            metric.calculated_at = utcnow()


class MetricsService:
    def __init__(self, session_factory: sessionmaker[Session]):
        self.session_factory = session_factory

    def calculate_missing(self, principal: Principal) -> int:
        """Calculate indices of questionnaires that have none (imported before stage 4)."""
        require(principal, Permission.IMPORT_DATA)
        with session_scope(self.session_factory) as session:
            return store_metrics(session, session.scalars(
                select(Submission.id).where(~select(EmployeeMetric.id).where(
                    EmployeeMetric.submission_id == Submission.id).exists())).all())
