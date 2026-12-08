"""Which features moved a forecast, and in which direction (TZ §10.7). Not causes."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import pandas as pd

from people_analytics.ml.train import LINEAR, FittedModel


@dataclass(frozen=True)
class Contribution:
    feature: str
    value: float | None  # None: there was no answer
    effect: float  # > 0 raises the forecast


def explain(model: FittedModel, row: pd.DataFrame) -> list[Contribution]:
    """Contributions of one person (a table with one row), the strongest first.

    Linear models: coefficient × distance from the average, in the units of the linear sum.
    Others: how the forecast changes if the feature is replaced by its typical value.
    """
    effects: dict[str, float] = defaultdict(float)
    if model.algorithm in LINEAR:
        prepare, linear = model.estimator["prepare"], model.estimator["model"]
        parts = prepare.transform(row)[0] * linear.coef_.ravel()
        for feature, part in zip(prepare.sources_, parts, strict=True):
            effects[feature] += float(part)
    else:
        features = model.preparer.features_
        variants = pd.concat([row] * (len(features) + 1), ignore_index=True)
        for i, feature in enumerate(features, start=1):
            variants.loc[i, feature] = model.preparer.medians_[feature]
        forecast = model.predict(variants)
        effects |= {f: float(forecast[0] - forecast[i]) for i, f in enumerate(features, start=1)}
    values = row.iloc[0]
    return sorted((Contribution(f, None if math.isnan(values[f]) else float(values[f]), e)
                   for f, e in effects.items()), key=lambda c: -abs(c.effect))
