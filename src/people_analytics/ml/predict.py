"""Level and reliability of a forecast for one person."""

from __future__ import annotations

import enum

import pandas as pd

from people_analytics.ml.config import MLConfig
from people_analytics.ml.train import FittedModel


class Reliability(enum.StrEnum):
    OK = "ok"
    MISSING = "missing"
    OUTSIDE = "outside"  # values the model has never seen


def attrition_level(probability: float, base_rate: float, config: MLConfig) -> str:
    """Relative to the average: with 15 % of leavers a limit of 67 % would never be reached."""
    ratio = probability / base_rate
    levels = config.attrition_levels
    return "high" if ratio >= levels.high else "medium" if ratio >= levels.medium else "low"


def reliability(model: FittedModel, row: pd.DataFrame, config: MLConfig) -> Reliability:
    known = model.preparer
    values = row.iloc[0][known.features_]
    if values.isna().mean() > config.max_missing_features:
        return Reliability.MISSING
    outside = (values < known.low_) | (values > known.high_)
    return Reliability.OUTSIDE if outside.any() else Reliability.OK
