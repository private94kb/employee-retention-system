"""Models: rights, stored versions, files, forecasts, audit (TZ §10, §16.7, scenario 6).

Training and quality need ``MANAGE_MODELS``. Forecasts are about single people, so everything that
creates or shows them, or makes a model a working one, also needs ``VIEW_PREDICTIONS``.
"""

from __future__ import annotations

import hashlib
import io
import uuid
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime
from importlib.metadata import version
from typing import Any

import joblib
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from people_analytics.db.base import ModelStatus, utcnow
from people_analytics.db.models import (
    Employee,
    ModelVersion,
    Prediction,
    Submission,
    Survey,
)
from people_analytics.db.session import session_scope
from people_analytics.ml.config import MLConfig, ModelKind, get_ml_config
from people_analytics.ml.dataset import (
    FEATURES,
    Dataset,
    DatasetError,
    add_months,
    build_dataset,
    feature_frame,
    load_records,
)
from people_analytics.ml.explain import explain
from people_analytics.ml.predict import Reliability, attrition_level, reliability
from people_analytics.ml.readiness import Readiness, check_readiness
from people_analytics.ml.train import FittedModel, TrainingResult, train
from people_analytics.security import audit
from people_analytics.security.access_control import Permission, Principal, require
from people_analytics.services.analytics_service import (
    AnalyticsService,
    InvalidRequestError,
    NotFoundError,
)
from people_analytics.services.metrics_service import stored_methodology

TOP_CONTRIBUTIONS = 5
FILE_PROBLEM = "Файл моделі відсутній або змінений. Навчіть модель заново."
LIBRARY_PROBLEM = "Модель створено іншою версією бібліотеки. Навчіть її заново."


@dataclass(frozen=True)
class SurveyOption:
    id: int
    code: str
    survey_date: date
    known_until: date | None
    submissions: int


@dataclass(frozen=True)
class ModelView:
    id: int
    name: str
    kind: ModelKind
    algorithm: str
    status: ModelStatus
    training_date: datetime
    metrics: Mapping[str, Any]
    is_demo: bool
    limited: bool
    passed: bool
    surveys: tuple[str, ...]
    base_rate: float
    horizon_months: int | None

    @property
    def can_activate(self) -> bool:
        return (self.status is ModelStatus.DRAFT and self.passed and not self.limited
                and not self.is_demo)

    @property
    def can_predict(self) -> bool:
        return self.status in (ModelStatus.DEMO, ModelStatus.ACTIVE)


@dataclass(frozen=True)
class PredictionRun:
    created: int
    outdated: int  # the last questionnaire is older than the horizon
    incomparable: int  # other questions than in the training data, or no indices


@dataclass(frozen=True)
class ContributionView:
    feature: str
    title: str
    value: float | None
    raises: bool


@dataclass(frozen=True)
class PredictionView:
    kind: ModelKind
    probability: float | None
    value: float | None
    level: str | None
    snapshot_date: date
    horizon_months: int | None
    survey_code: str | None
    model_name: str
    algorithm: str
    status: ModelStatus
    base_rate: float
    created_at: datetime
    reliability: Reliability
    contributions: tuple[ContributionView, ...]


class ModelService:
    def __init__(self, analytics: AnalyticsService, config: MLConfig | None = None):
        self.analytics = analytics
        self.config = config or get_ml_config()

    # -- data ------------------------------------------------------------------------

    def surveys(self, principal: Principal, *, is_demo: bool) -> list[SurveyOption]:
        with self.analytics.access(principal, "model_surveys") as session:
            require(principal, Permission.MANAGE_MODELS)
            counts = dict(session.execute(
                select(Submission.survey_id, func.count()).group_by(Submission.survey_id)).all())
            return [SurveyOption(s.id, s.code, s.survey_date, s.terminations_known_until,
                                 counts.get(s.id, 0))
                    for s in session.scalars(select(Survey).where(Survey.is_demo == is_demo)
                                             .order_by(Survey.survey_date, Survey.id))]

    def set_known_until(self, principal: Principal, survey_ids: Iterable[int],
                        day: date | None) -> None:
        """All terminations of the respondents are recorded up to ``day`` (None: not known)."""
        self._authorize(principal, "known_terminations")
        ids = sorted(set(survey_ids))
        with session_scope(self.analytics.session_factory) as session:
            surveys = session.scalars(select(Survey).where(Survey.id.in_(ids))).all()
            if not ids or len(surveys) != len(ids):
                raise InvalidRequestError("Оберіть хоча б одне наявне опитування.")
            if day is not None and day > self.analytics.today():
                raise InvalidRequestError("Дата не може бути в майбутньому.")
            if day is not None and day < max(s.survey_date for s in surveys):
                raise InvalidRequestError("Дата не може бути раніше за опитування.")
            for survey in surveys:
                survey.terminations_known_until = day
            audit.record_for(session, principal, audit.AuditAction.SETTINGS_CHANGE,
                             target_type="terminations_known_until",
                             details={"surveys": [s.code for s in surveys], "until": day})

    def readiness(self, principal: Principal, kind: ModelKind,
                  survey_ids: Iterable[int]) -> Readiness:
        with self.analytics.access(principal, "model_readiness") as session:
            require(principal, Permission.MANAGE_MODELS)
            return self._prepare(session, kind, survey_ids)[1]

    def _prepare(self, session: Session, kind: ModelKind,
                 survey_ids: Iterable[int]) -> tuple[Dataset, Readiness]:
        try:
            data = build_dataset(session, kind, survey_ids, self.config)
        except DatasetError as exc:
            raise InvalidRequestError(str(exc)) from None
        return data, check_readiness(data, self.config)

    # -- training --------------------------------------------------------------------

    def train(self, principal: Principal, kind: ModelKind, survey_ids: Iterable[int]) -> int:
        """Train, evaluate and store a new version; returns its id."""
        ids = sorted(set(survey_ids))
        with self.analytics.access(principal, "model_train") as session:
            require(principal, Permission.MANAGE_MODELS)
            data, readiness = self._prepare(session, kind, ids)
            is_demo = session.get_one(Survey, ids[0]).is_demo
        if not readiness.ready:
            self._journal_training(principal, kind, None, {"reason": "not_enough_data"})
            raise InvalidRequestError(
                "Даних для навчання недостатньо. " + " ".join(readiness.missing))
        try:
            result = train(data, readiness, self.config)
        except DatasetError as exc:
            self._journal_training(principal, kind, None, {"reason": "unusable_split"})
            raise InvalidRequestError(str(exc)) from None
        return self._store(principal, data, result, is_demo=is_demo)

    def _store(self, principal: Principal, data: Dataset, result: TrainingResult, *,
               is_demo: bool) -> int:
        buffer = io.BytesIO()
        joblib.dump(result.model, buffer)
        content, now = buffer.getvalue(), utcnow()
        name = f"{data.kind}-{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        folder = self.analytics.settings.models_dir
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name}.joblib"
        path.write_bytes(content)
        try:
            with session_scope(self.analytics.session_factory) as session:
                row = ModelVersion(
                    name=name, model_type=data.kind.value, algorithm=result.model.algorithm,
                    status=_initial_status(result, is_demo), training_date=now,
                    training_dataset_version=self.config.version, dataset_hash=data.hash(),
                    metrics=result.metrics, artifact_path=path.name,
                    artifact_sha256=hashlib.sha256(content).hexdigest(),
                    created_by=principal.user_id, parameters={
                        "is_demo": is_demo, "limited": result.limited, "passed": result.passed,
                        "surveys": [w.code for w in data.wave_info.values()],
                        "features": result.model.preparer.features_,
                        "index_hashes": dict(data.index_hashes),
                        "base_rate": result.model.base_rate, "observations": len(data),
                        "employees": len(set(data.employees.tolist())),
                        "config": self.config.model_dump(mode="json"),
                        "libraries": _libraries()})
                session.add(row)
                session.flush()
                self._record_training(session, principal, data.kind, row.id, {
                    "status": row.status, "algorithm": row.algorithm, "is_demo": is_demo,
                    "observations": len(data), "surveys": row.parameters["surveys"]})
                return row.id
        except BaseException:
            with suppress(OSError):
                path.unlink()
            raise

    def _journal_training(self, principal: Principal, kind: ModelKind, model_id: int | None,
                          details: Mapping[str, Any]) -> None:
        with session_scope(self.analytics.session_factory) as session:
            self._record_training(session, principal, kind, model_id, details)

    @staticmethod
    def _record_training(session: Session, principal: Principal, kind: ModelKind,
                         model_id: int | None, details: Mapping[str, Any]) -> None:
        audit.record_for(session, principal, audit.AuditAction.MODEL_TRAIN,
                         success=model_id is not None, target_type="model", target_id=model_id,
                         details={"kind": kind, **details})

    # -- versions --------------------------------------------------------------------

    def list_models(self, principal: Principal, kind: ModelKind, *, is_demo: bool,
                    ) -> list[ModelView]:
        """Newest first."""
        with self.analytics.access(principal, "models") as session:
            require(principal, Permission.MANAGE_MODELS)
            views = [_view(m) for m in session.scalars(
                select(ModelVersion).where(ModelVersion.model_type == kind.value)
                .order_by(ModelVersion.training_date.desc(), ModelVersion.id.desc()))]
            return [v for v in views if v.is_demo == is_demo]

    def activate(self, principal: Principal, model_id: int) -> None:
        """Make a model the working one. The previous one becomes a draft again."""
        self._authorize(principal, "model_activate", model_id)
        with session_scope(self.analytics.session_factory) as session:
            row = _model(session, model_id)
            view = _view(row)
            if not view.can_activate:
                raise InvalidRequestError(_why_not_active(view))
            self._load(row)  # a model that cannot be used must not become the working one
            for other in session.scalars(select(ModelVersion).where(
                    ModelVersion.model_type == row.model_type,
                    ModelVersion.status == ModelStatus.ACTIVE)):
                other.status = ModelStatus.DRAFT
                self._journal_status(session, principal, other)
            row.status = ModelStatus.ACTIVE
            self._journal_status(session, principal, row)

    @staticmethod
    def _journal_status(session: Session, principal: Principal, row: ModelVersion) -> None:
        audit.record_for(session, principal, audit.AuditAction.MODEL_STATUS_CHANGE,
                         target_type="model", target_id=row.id,
                         details={"model": row.name, "status": row.status})

    def _load(self, row: ModelVersion) -> FittedModel:
        """The stored model. The content is checked first: unpickling can execute code."""
        try:
            path = self.analytics.settings.models_dir / (row.artifact_path or "")
            content = path.read_bytes()
        except OSError:
            raise InvalidRequestError(FILE_PROBLEM) from None
        if hashlib.sha256(content).hexdigest() != row.artifact_sha256:
            raise InvalidRequestError(FILE_PROBLEM)
        if row.parameters.get("libraries") != _libraries():
            raise InvalidRequestError(LIBRARY_PROBLEM)
        return joblib.load(io.BytesIO(content))

    # -- forecasts -------------------------------------------------------------------

    def predict(self, principal: Principal, model_id: int) -> PredictionRun:
        """Forecasts for the latest questionnaire of everyone who still works."""
        self._authorize(principal, "model_predict", model_id)
        with session_scope(self.analytics.session_factory) as session:
            row = _model(session, model_id)
            view = _view(row)
            if not view.can_predict:
                raise InvalidRequestError("Прогнози дає лише активна або демонстраційна модель.")
            model = self._load(row)
            working = set(session.scalars(select(Employee.id).where(
                Employee.active.is_(True), Employee.is_demo == view.is_demo)))
            latest = {r.employee_id: r for r in load_records(session, is_demo=view.is_demo)
                      if r.employee_id in working}
            hashes = row.parameters["index_hashes"]
            chosen, outdated, incomparable = [], 0, 0
            for record in latest.values():
                if self._expired(view, record.submitted_at):
                    outdated += 1
                elif dict(record.index_hashes) != hashes:
                    incomparable += 1
                else:
                    chosen.append(record)
            session.execute(delete(Prediction).where(Prediction.model_version_id == row.id))
            if chosen:
                levels = self._burnout_levels(session, {r.survey_id for r in chosen})
                X = feature_frame(chosen)
                for i, (record, value) in enumerate(zip(chosen, model.predict(X), strict=True)):
                    person = X.iloc[[i]]
                    prediction = Prediction(
                        employee_id=record.employee_id, survey_id=record.survey_id,
                        prediction_type=view.kind.value, model_version_id=row.id,
                        feature_snapshot_date=record.submitted_at,
                        horizon_months=view.horizon_months,
                        reliability_status=reliability(model, person, self.config).value,
                        explanation={"contributions": [
                            {"feature": c.feature, "value": c.value, "effect": c.effect}
                            for c in explain(model, person)[:TOP_CONTRIBUTIONS] if c.effect]})
                    if view.kind is ModelKind.ATTRITION:
                        prediction.probability = float(value)
                        prediction.risk_level = attrition_level(float(value), model.base_rate,
                                                                self.config)
                    else:
                        prediction.predicted_value = float(value)
                        prediction.risk_level = levels[record.survey_id].risk_level(
                            float(value)).code
                    session.add(prediction)
            run = PredictionRun(len(chosen), outdated, incomparable)
            audit.record_for(session, principal, audit.AuditAction.MODEL_PREDICT,
                             target_type="model", target_id=row.id,
                             details={"model": row.name, "created": run.created,
                                      "outdated": outdated, "incomparable": incomparable})
            return run

    def _expired(self, model: ModelView, answered: date) -> bool:
        """The forecast period is over. The synthetic company does not live on: never for DEMO."""
        months = model.horizon_months or self.config.burnout_gap_months.max
        return not model.is_demo and add_months(answered, months) <= self.analytics.today()

    @staticmethod
    def _burnout_levels(session: Session, survey_ids: Iterable[int]) -> dict[int, Any]:
        """Methodology of every survey: it defines the limits of the levels."""
        return {s.id: stored_methodology(s.methodology_version)
                for s in session.scalars(select(Survey).where(Survey.id.in_(survey_ids)))}

    def employee_predictions(self, principal: Principal,
                             pseudonymous_id: str) -> list[PredictionView]:
        """The newest forecast of each kind that still has a meaning: made by a usable model,
        about somebody who still works, for a period that is not over."""
        with self.analytics.access(principal, "predictions", pseudonymous_id) as session:
            require(principal, Permission.VIEW_INDIVIDUAL, Permission.VIEW_PREDICTIONS)
            rows = session.execute(
                select(Prediction, ModelVersion, Survey.code)
                .join(ModelVersion, Prediction.model_version_id == ModelVersion.id)
                .join(Employee, Prediction.employee_id == Employee.id)
                .outerjoin(Survey, Prediction.survey_id == Survey.id)
                .where(Employee.pseudonymous_id == pseudonymous_id, Employee.active.is_(True),
                       ModelVersion.status.in_((ModelStatus.ACTIVE, ModelStatus.DEMO)))
                .order_by(Prediction.created_at.desc(), Prediction.id.desc()))
            found: dict[str, PredictionView] = {}
            for prediction, model, survey_code in rows:
                if (prediction.prediction_type not in found
                        and not self._expired(_view(model), prediction.feature_snapshot_date)):
                    found[prediction.prediction_type] = _prediction(prediction, model,
                                                                    survey_code)
            return [found[kind] for kind in ModelKind if kind in found]

    def _authorize(self, principal: Principal, operation: str, target_id: object = None) -> None:
        with self.analytics.access(principal, operation, target_id):
            require(principal, Permission.MANAGE_MODELS, Permission.VIEW_PREDICTIONS)


# --------------------------------------------------------------------------- helpers


def _libraries() -> dict[str, str]:
    """Versions a model file depends on."""
    return {name: version(name) for name in ("scikit-learn", "numpy", "pandas")}


def _initial_status(result: TrainingResult, is_demo: bool) -> ModelStatus:
    if is_demo:
        return ModelStatus.DEMO
    return ModelStatus.DRAFT if result.limited or result.passed else ModelStatus.REJECTED


def _model(session: Session, model_id: int) -> ModelVersion:
    row = session.get(ModelVersion, model_id)
    if row is None:
        raise NotFoundError("Модель не знайдено.")
    return row


def _view(row: ModelVersion) -> ModelView:
    p, kind = row.parameters, ModelKind(row.model_type)
    return ModelView(
        row.id, row.name, kind, row.algorithm, row.status, row.training_date, row.metrics,
        p["is_demo"], p["limited"], p["passed"], tuple(p["surveys"]), p["base_rate"],
        p["config"]["horizon_months"] if kind is ModelKind.ATTRITION else None)


def _why_not_active(view: ModelView) -> str:
    if view.is_demo:
        return "Модель навчено на синтетичних даних, її не можна активувати."
    if view.status is ModelStatus.ACTIVE:
        return "Модель уже активна."
    if view.limited:
        return "Модель не перевірено на пізнішому періоді, її не можна активувати."
    return "Модель не виконала критеріїв якості, її не можна активувати."


def _prediction(row: Prediction, model: ModelVersion, survey_code: str | None) -> PredictionView:
    contributions: Sequence[Mapping[str, Any]] = row.explanation.get("contributions", ())
    assert row.feature_snapshot_date is not None
    return PredictionView(
        ModelKind(row.prediction_type), row.probability, row.predicted_value, row.risk_level,
        row.feature_snapshot_date, row.horizon_months, survey_code, model.name, model.algorithm,
        model.status, model.parameters["base_rate"], row.created_at,
        Reliability(row.reliability_status),
        tuple(ContributionView(c["feature"], FEATURES.get(c["feature"], c["feature"]),
                               c["value"], c["effect"] > 0) for c in contributions))
