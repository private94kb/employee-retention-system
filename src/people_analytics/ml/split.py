"""Separation of people and time (TZ §10.5, design §8)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sklearn.model_selection import GroupKFold, StratifiedGroupKFold

from people_analytics.ml.config import MLConfig, ModelKind
from people_analytics.ml.dataset import Dataset, Wave

Folds = list[tuple[np.ndarray, np.ndarray]]


@dataclass(frozen=True)
class Holdout:
    """The latest wave with known results, and the rows a model could have learned from then."""

    wave: Wave
    train: np.ndarray  # row numbers
    test: np.ndarray


def holdout(data: Dataset, config: MLConfig) -> Holdout | None:
    rules = config.readiness
    for wave in sorted(data.wave_info.values(), key=lambda w: (w.start, w.id), reverse=True):
        inside = data.waves == wave.id
        known = int(inside.sum())
        if data.kind is ModelKind.ATTRITION:
            if not known or known / (known + data.censored[wave.id]) < rules.closed_share:
                continue
            test, train = inside, data.known_on < wave.start
        else:
            if known < rules.per_part:
                continue
            # The forecast is made when the wave has been collected. By then the results of the
            # previous transition are known, while those of this wave are still ahead.
            test, train = inside & (data.known_on > wave.end), data.known_on <= wave.end
        return Holdout(wave, np.flatnonzero(train.astype(bool)),
                       np.flatnonzero(test.astype(bool)))
    return None


def employee_folds(y: np.ndarray, employees: np.ndarray, config: MLConfig, *,
                   classes: bool) -> Folds:
    """Folds without common people; for classes every fold gets a similar share of events."""
    splitter = StratifiedGroupKFold if classes else GroupKFold
    folds = splitter(n_splits=config.folds, shuffle=True, random_state=config.seed)
    return list(folds.split(np.zeros(len(y)), y, employees))


def holdout_folds(data: Dataset, part: Holdout, config: MLConfig) -> Folds:
    """Every test person is predicted from other people and earlier waves only."""
    return [(part.train[~np.isin(data.employees[part.train], data.employees[part.test[fold]])],
             part.test[fold])
            for _, fold in employee_folds(data.y[part.test], data.employees[part.test], config,
                                          classes=data.kind is ModelKind.ATTRITION)]
