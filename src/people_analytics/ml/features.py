"""Preparation of features inside a pipeline: everything is learned from the training rows."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin

from people_analytics.ml.dataset import CHANGE


class FeaturePreparer(TransformerMixin, BaseEstimator):
    """Drop sparse features, fill gaps with the median, mark gaps, scale.

    A missing change needs no mark: ``has_previous`` already says it.
    """

    def __init__(self, min_share: float = 0.5):
        self.min_share = min_share

    def fit(self, X: pd.DataFrame, y: Any = None) -> FeaturePreparer:
        share = X.notna().mean()
        self.features_ = [c for c in X.columns if share[c] >= self.min_share]
        kept = X[self.features_]
        self.medians_ = kept.median()
        self.low_, self.high_ = kept.min(), kept.max()
        self.marked_ = [c for c in self.features_ if share[c] < 1 and not c.startswith(CHANGE)]
        # The feature behind every output column: a gap belongs to the feature it is about.
        self.sources_ = [*self.features_, *self.marked_]
        raw = self._raw(X)
        self.mean_, spread = raw.mean(axis=0), raw.std(axis=0)
        self.scale_ = np.where(spread > 1e-9, spread, 1.0)
        return self

    def _raw(self, X: pd.DataFrame) -> np.ndarray:
        return np.hstack([X[self.features_].fillna(self.medians_).to_numpy(float),
                          X[self.marked_].isna().to_numpy(float)])

    def transform(self, X: pd.DataFrame) -> np.ndarray:
        return (self._raw(X) - self.mean_) / self.scale_
