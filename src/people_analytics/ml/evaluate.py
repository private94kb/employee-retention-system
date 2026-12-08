"""Quality of forecasts next to a simple baseline (TZ §10.6)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    precision_recall_curve,
    precision_recall_fscore_support,
    r2_score,
    roc_auc_score,
)

from people_analytics.ml.config import MLConfig

CALIBRATION_BINS = 5


def classification_metrics(y: np.ndarray, p: np.ndarray, threshold: float) -> dict[str, Any]:
    chosen = p >= threshold
    precision, recall, f1, _ = precision_recall_fscore_support(
        y, chosen.astype(float), average="binary", zero_division=0)
    tn, fp, fn, tp = confusion_matrix(y, chosen.astype(float), labels=[0, 1]).ravel()
    return {
        "accuracy": float((chosen == y).mean()), "precision": float(precision),
        "recall": float(recall), "f1": float(f1), "roc_auc": float(roc_auc_score(y, p)),
        "pr_auc": float(average_precision_score(y, p)), "brier": float(brier_score_loss(y, p)),
        "confusion": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)}}


def regression_metrics(y: np.ndarray, p: np.ndarray) -> dict[str, float]:
    error = p - y
    return {"mae": float(np.abs(error).mean()), "rmse": float(np.sqrt((error ** 2).mean())),
            "r2": float(r2_score(y, p))}


def best_threshold(y: np.ndarray, p: np.ndarray) -> float:
    """The probability with the highest F1: a balance of missed and false alarms."""
    precision, recall, thresholds = precision_recall_curve(y, p)
    total = precision + recall
    f1 = np.divide(2 * precision * recall, total, out=np.zeros_like(total), where=total > 0)
    return float(thresholds[int(np.argmax(f1[:-1]))])


def calibration_bins(y: np.ndarray, p: np.ndarray) -> list[dict[str, float]]:
    """Groups of equal size, from the lowest forecast: expected and actual share."""
    order = np.argsort(p, kind="stable")
    return [{"predicted": float(p[part].mean()), "observed": float(y[part].mean()),
             "n": len(part)}
            for part in np.array_split(order, CALIBRATION_BINS) if len(part)]


def bootstrap_interval(statistic: Callable[[np.ndarray], float], employees: np.ndarray,
                       config: MLConfig) -> tuple[float, float]:
    """Interval of ``statistic(row numbers)``; people are resampled together with all rows."""
    rng = np.random.default_rng(config.seed)
    _, person = np.unique(employees, return_inverse=True)
    order = np.argsort(person, kind="stable")
    rows = np.split(order, np.cumsum(np.bincount(person))[:-1])
    values = []
    for _ in range(config.bootstrap.samples):
        picked = rng.integers(0, len(rows), len(rows))
        values.append(statistic(np.concatenate([rows[i] for i in picked])))
    tail = (1 - config.bootstrap.level) / 2
    low, high = np.nanquantile(values, [tail, 1 - tail])
    return float(low), float(high)
