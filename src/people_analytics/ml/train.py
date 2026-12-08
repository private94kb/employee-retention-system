"""Choice of the algorithm, honest evaluation, final fit (design §8).

The order matters: the algorithm and the threshold are chosen on the training part, the test wave
is predicted once, and only then the final model learns from all known results.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import (
    HistGradientBoostingClassifier,
    RandomForestClassifier,
    RandomForestRegressor,
)
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import average_precision_score
from sklearn.pipeline import Pipeline

from people_analytics.ml.config import MLConfig, ModelKind
from people_analytics.ml.dataset import Dataset, DatasetError
from people_analytics.ml.evaluate import (
    best_threshold,
    bootstrap_interval,
    calibration_bins,
    classification_metrics,
    regression_metrics,
)
from people_analytics.ml.features import FeaturePreparer
from people_analytics.ml.readiness import Readiness
from people_analytics.ml.split import Folds, employee_folds, holdout_folds

# The first one is the simple model the others have to beat.
CANDIDATES = {ModelKind.ATTRITION: ("logistic", "forest", "boosting"),
              ModelKind.BURNOUT: ("ridge", "forest")}
LINEAR = ("logistic", "ridge")


@dataclass
class FittedModel:
    """What is stored in the model file."""

    kind: ModelKind
    algorithm: str
    estimator: Any  # takes the raw feature table
    preparer: FeaturePreparer  # typical values and ranges of the training data
    base_rate: float  # share of leavers, or the mean index
    threshold: float | None = None

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        if self.kind is ModelKind.ATTRITION:
            return self.estimator.predict_proba(X)[:, 1]
        return np.clip(self.estimator.predict(X), 0, 100)


@dataclass(frozen=True)
class Criterion:
    title: str
    value: float
    need: float
    ok: bool


@dataclass(frozen=True)
class TrainingResult:
    model: FittedModel
    metrics: dict[str, Any]  # ready for JSON
    criteria: tuple[Criterion, ...]
    limited: bool

    @property
    def passed(self) -> bool:
        return all(c.ok for c in self.criteria)


def fit_model(kind: ModelKind, algorithm: str, X: pd.DataFrame, y: np.ndarray,
              employees: np.ndarray, config: MLConfig) -> FittedModel:
    params, seed = config.algorithms[algorithm], config.seed
    share = config.readiness.feature_share
    classes = kind is ModelKind.ATTRITION
    if classes and min(y.sum(), len(y) - y.sum()) < config.folds:
        raise DatasetError("У навчальній частині замало звільнень або тих, хто залишився.")
    # No class weights: they would distort the probabilities.
    model = {
        "logistic": lambda: LogisticRegression(max_iter=2000, **params),
        "ridge": lambda: Ridge(**params),
        "forest": lambda: (RandomForestClassifier if classes else RandomForestRegressor)(
            random_state=seed, n_jobs=1, **params),
        "boosting": lambda: HistGradientBoostingClassifier(
            random_state=seed, early_stopping=False, **params),
    }[algorithm]()
    estimator: Any = Pipeline([("prepare", FeaturePreparer(share)), ("model", model)])
    if classes and algorithm not in LINEAR:
        estimator = CalibratedClassifierCV(
            estimator, method="sigmoid", cv=employee_folds(y, employees, config, classes=True))
    estimator.fit(X, y)
    return FittedModel(kind, algorithm, estimator, FeaturePreparer(share).fit(X), float(y.mean()))


def predict_folds(data: Dataset, algorithm: str, folds: Folds, config: MLConfig) -> np.ndarray:
    """Forecast for every test row of the folds; NaN for the others."""
    result = np.full(len(data), np.nan)
    for rows, test in folds:
        model = fit_model(data.kind, algorithm, data.X.iloc[rows], data.y[rows],
                          data.employees[rows], config)
        result[test] = model.predict(data.X.iloc[test])
    return result


def train(data: Dataset, readiness: Readiness, config: MLConfig) -> TrainingResult:
    if not readiness.ready:
        raise DatasetError("Даних для навчання недостатньо.")
    if readiness.limited:
        return _train_limited(data, config)
    part = readiness.part
    assert part is not None
    algorithm, forecast, candidates = select_algorithm(data, part.train, config)
    predicted = predict_folds(data, algorithm, holdout_folds(data, part, config), config)
    y, p, people = data.y[part.test], predicted[part.test], data.employees[part.test]
    evaluation: dict[str, Any] = {
        "type": "later_wave", "wave": part.wave.code, "n_train": len(part.train),
        "n_test": len(part.test), "employees_test": len(np.unique(people))}
    average = float(data.y[part.train].mean())
    threshold = None
    if data.kind is ModelKind.ATTRITION:
        threshold = best_threshold(data.y[part.train], forecast[part.train])
        metrics, criteria = _evaluate_attrition(y, p, people, threshold, average, config)
        evaluation |= {"events_train": int(data.y[part.train].sum()), "events_test": int(y.sum())}
    else:
        metrics, criteria = _evaluate_burnout(
            y, p, people, data.X["burnout"].to_numpy()[part.test], np.full(len(y), average),
            config)
    metrics |= {"candidates": candidates, "evaluation": evaluation}
    return _finish(data, algorithm, threshold, metrics, criteria, config, limited=False)


def _train_limited(data: Dataset, config: MLConfig) -> TrainingResult:
    """One transition: other people, the same period. Nothing is chosen, so nothing is biased."""
    folds = employee_folds(data.y, data.employees, config, classes=False)
    algorithm = CANDIDATES[data.kind][0]
    p = predict_folds(data, algorithm, folds, config)
    mean = np.empty(len(data))
    for rows, test in folds:
        mean[test] = data.y[rows].mean()
    metrics, criteria = _evaluate_burnout(
        data.y, p, data.employees, data.X["burnout"].to_numpy(), mean, config)
    metrics |= {"candidates": [], "evaluation": {
        "type": "other_people", "n_train": len(data), "n_test": len(data),
        "employees_test": len(np.unique(data.employees))}}
    return _finish(data, algorithm, None, metrics, criteria, config, limited=True)


def _finish(data: Dataset, algorithm: str, threshold: float | None, metrics: dict[str, Any],
            criteria: Sequence[Criterion], config: MLConfig, *, limited: bool) -> TrainingResult:
    model = fit_model(data.kind, algorithm, data.X, data.y, data.employees, config)
    model.threshold = threshold
    metrics["criteria"] = [{"title": c.title, "value": c.value, "need": c.need, "ok": c.ok}
                           for c in criteria]
    return TrainingResult(model, metrics, tuple(criteria), limited)


def select_algorithm(data: Dataset, rows: np.ndarray, config: MLConfig,
                     ) -> tuple[str, np.ndarray, list[dict[str, Any]]]:
    """The simple model, unless another one is better by more than one standard error.

    Returns the algorithm, its forecasts for ``rows`` and the scores of all candidates.
    """
    classes = data.kind is ModelKind.ATTRITION
    folds = [(rows[a], rows[b]) for a, b in employee_folds(
        data.y[rows], data.employees[rows], config, classes=classes)]
    forecasts, scores = {}, {}
    for name in CANDIDATES[data.kind]:
        p = forecasts[name] = predict_folds(data, name, folds, config)
        # Higher is better for both.
        scores[name] = np.array([
            average_precision_score(data.y[test], p[test]) if classes
            else -np.abs(p[test] - data.y[test]).mean() for _, test in folds])
    best, gain = CANDIDATES[data.kind][0], 0.0
    simple = scores[best]
    for name in CANDIDATES[data.kind][1:]:
        difference = scores[name] - simple
        error = difference.std(ddof=1) / np.sqrt(len(folds))
        if difference.mean() > max(error, gain):
            best, gain = name, float(difference.mean())
    return best, forecasts[best], [
        {"algorithm": name, "score": float(abs(s.mean())), "chosen": name == best}
        for name, s in scores.items()]


# --------------------------------------------------------------------------- criteria


def _evaluate_attrition(y: np.ndarray, p: np.ndarray, employees: np.ndarray, threshold: float,
                        base_rate: float, config: MLConfig,
                        ) -> tuple[dict[str, Any], list[Criterion]]:
    # «Everyone has the average risk»: below any threshold above it, so it finds nobody.
    constant = np.full(len(y), base_rate)
    model = classification_metrics(y, p, threshold)
    baseline = classification_metrics(y, constant, np.nextafter(base_rate, 2))

    def gain(rows: np.ndarray) -> float:
        events = y[rows].mean()
        return average_precision_score(y[rows], p[rows]) - events if events else np.nan

    low, high = bootstrap_interval(gain, employees, config)
    ratio, need = model["pr_auc"] / baseline["pr_auc"], config.activation.pr_auc_ratio
    metrics = {"model": model, "baseline": baseline, "threshold": threshold,
               "interval": {"title": "Різниця PR-AUC", "low": low, "high": high},
               "calibration": calibration_bins(y, p)}
    return metrics, [
        Criterion("PR-AUC відносно базового, разів", ratio, need, ratio >= need),
        Criterion("Нижня межа інтервалу різниці PR-AUC", low, 0.0, low > 0),
        Criterion("Brier не вищий за базовий", model["brier"], baseline["brier"],
                  model["brier"] <= baseline["brier"])]


def _evaluate_burnout(y: np.ndarray, p: np.ndarray, employees: np.ndarray, current: np.ndarray,
                      mean: np.ndarray, config: MLConfig,
                      ) -> tuple[dict[str, Any], list[Criterion]]:
    baselines = {"as_now": current, "mean": mean}
    scores = {name: regression_metrics(y, value) for name, value in baselines.items()}
    best = min(scores, key=lambda name: scores[name]["mae"])
    gain = np.abs(baselines[best] - y) - np.abs(p - y)
    low, high = bootstrap_interval(lambda rows: float(gain[rows].mean()), employees, config)
    model = regression_metrics(y, p)
    reduction = 1 - model["mae"] / scores[best]["mae"] if scores[best]["mae"] else 0.0
    need = config.activation.mae_reduction
    metrics = {"model": model, "baselines": scores, "best_baseline": best,
               "interval": {"title": "Різниця MAE", "low": low, "high": high}}
    return metrics, [
        Criterion("Зменшення MAE відносно кращого базового прогнозу, частка", reduction, need,
                  reduction >= need),
        Criterion("Нижня межа інтервалу різниці MAE", low, 0.0, low > 0)]
