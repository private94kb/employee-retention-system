"""Stage 8: readiness, separation of people and time, honest metrics (TZ §10.4–10.7, §20.5)."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from people_analytics.ml import train as training
from people_analytics.ml.config import ModelKind, get_ml_config
from people_analytics.ml.dataset import FEATURES, Dataset, DatasetError, Wave, add_months
from people_analytics.ml.evaluate import (
    best_threshold,
    calibration_bins,
    classification_metrics,
    regression_metrics,
)
from people_analytics.ml.explain import explain
from people_analytics.ml.features import FeaturePreparer
from people_analytics.ml.predict import Reliability, attrition_level, reliability
from people_analytics.ml.readiness import check_readiness
from people_analytics.ml.split import employee_folds, holdout, holdout_folds
from people_analytics.ml.train import fit_model, train

RULES = get_ml_config()
CONFIG = RULES.model_copy(update={  # the same rules, less computing
    "bootstrap": RULES.bootstrap.model_copy(update={"samples": 200}),
    "algorithms": {**RULES.algorithms, "forest": {"n_estimators": 20, "min_samples_leaf": 10}}})
ATTRITION, BURNOUT = ModelKind.ATTRITION, ModelKind.BURNOUT
STARTS = (date(2025, 1, 1), date(2025, 4, 1), date(2025, 7, 10), date(2025, 10, 10))


def make(kind=ATTRITION, n=120, waves=4, signal=2.0, seed=0, shuffle=False):
    """``n`` people in every wave; the result depends on burnout with the given strength."""
    rng = np.random.default_rng(seed)
    person = rng.normal(size=n)
    frames, y, known = [], [], []
    for w in range(waves):
        z = person + rng.normal(scale=0.5, size=n)
        X = pd.DataFrame(rng.normal(50, 15, (n, len(FEATURES))), columns=list(FEATURES))
        X["burnout"] = np.clip(50 + 15 * z, 0, 100)
        X["has_previous"] = float(w > 0)
        frames.append(X)
        if kind is ATTRITION:
            y.append((rng.random(n) < 1 / (1 + np.exp(1.5 - signal * z))).astype(float))
            known += [add_months(STARTS[w], 6)] * n
        else:
            y.append(np.clip(50 + 8 * z + 0.4 * signal * (X["task"] - 50)
                             + rng.normal(scale=4, size=n), 0, 100))
            known += [add_months(STARTS[w], 3)] * n
    result = np.concatenate(y)
    if shuffle:
        result = rng.permutation(result)
    ids = np.repeat(np.arange(waves), n)
    return Dataset(
        kind, pd.concat(frames, ignore_index=True), result, np.tile(np.arange(n), waves), ids,
        np.array([STARTS[i] for i in ids], dtype=object), np.array(known, dtype=object),
        {w: Wave(w, f"W{w}", STARTS[w], STARTS[w] + timedelta(days=10), None)
         for w in range(waves)}, {})


def subset(data, rows):
    return Dataset(data.kind, data.X.iloc[rows].reset_index(drop=True), data.y[rows],
                   data.employees[rows], data.waves[rows], data.submitted[rows],
                   data.known_on[rows], data.wave_info, data.index_hashes, data.excluded,
                   data.censored)


def check(data, code):
    return next(c for c in check_readiness(data, CONFIG).checks if c.code == code)


# --------------------------------------------------------------------------- separation


@pytest.mark.parametrize("kind", [ATTRITION, BURNOUT])
def test_people_and_time_do_not_leak(kind):
    data = make(kind)
    part = holdout(data, CONFIG)
    assert part.wave.id == 3
    limit = part.wave.start if kind is ATTRITION else part.wave.end
    folds = holdout_folds(data, part, CONFIG)
    assert sorted(np.concatenate([test for _, test in folds])) == list(part.test)
    for rows, test in folds:
        assert not set(data.employees[rows]) & set(data.employees[test])
        assert max(data.known_on[rows]) <= limit < min(data.known_on[test])
        assert max(data.submitted[rows]) < min(data.submitted[test])


def test_result_known_on_the_first_day_of_the_test_wave_is_too_late():
    data = make()
    data.known_on[data.waves == 1] = STARTS[3]
    assert set(data.waves[holdout(data, CONFIG).train]) == {0}


def test_wave_with_mostly_unknown_results_is_not_the_test():
    data = make()
    data.censored[3] = 30  # 120 of 150 are known: exactly the limit
    assert holdout(data, CONFIG).wave.id == 3
    data.censored[3] = 31
    assert holdout(data, CONFIG).wave.id == 2


def test_folds_have_different_people_and_events():
    data = make()
    for rows, test in employee_folds(data.y, data.employees, CONFIG, classes=True):
        assert not set(data.employees[rows]) & set(data.employees[test])
        assert data.y[test].sum() > 0


# --------------------------------------------------------------------------- readiness


def test_enough_data():
    result = check_readiness(make(), CONFIG)
    assert result.ready and not result.limited and not result.missing


def test_limit_of_observations():
    assert check(subset(make(), np.arange(100)), "observations").ok
    found = check(subset(make(), np.arange(99)), "observations")
    assert (found.have, found.need, found.ok) == (99, 100, False)


def test_limit_of_employees():
    data = make()
    assert check(subset(data, np.flatnonzero(data.employees < 50)), "employees").ok
    assert not check(subset(data, np.flatnonzero(data.employees < 49)), "employees").ok


def test_limit_of_events():
    data = make()
    data.y[:] = 0
    data.y[:30] = 1
    assert check(data, "events").ok
    data.y[0] = 0
    assert not check(data, "events").ok


def test_both_parts_need_both_results():
    data = make()
    test = np.flatnonzero(data.waves == 3)
    data.y[test] = 0
    data.y[test[:10]] = 1
    assert check(data, "test_part").ok
    data.y[test[0]] = 0
    assert check(data, "test_part").have == 9
    data.y[:] = 1  # everyone left
    assert check(data, "train_part").have == 0


def test_neighbouring_waves_are_too_close_for_the_horizon():
    data = make(waves=2)
    result = check_readiness(data, CONFIG)
    assert not result.ready and check(data, "train_part").have == 0
    assert any("6-місячний" in hint for hint in result.missing)
    with pytest.raises(DatasetError):
        train(data, result, CONFIG)


def test_no_data_at_all():
    for kind in ModelKind:
        result = check_readiness(subset(make(kind), np.arange(0)), CONFIG)
        assert not result.ready and result.part is None


def test_one_transition_is_limited():
    result = check_readiness(make(BURNOUT, waves=1), CONFIG)
    assert result.ready and result.limited and "чернеткою" in result.warnings[0]
    assert not check_readiness(make(BURNOUT, waves=2), CONFIG).limited


def test_sparse_feature_is_reported():
    data = make()
    data.X.loc[data.X.index[: len(data) // 2 + 1], "tenure"] = np.nan
    assert any("Стаж" in w for w in check_readiness(data, CONFIG).warnings)


# --------------------------------------------------------------------------- features


def test_preparer_learns_only_from_training_rows():
    X = make().X.copy()
    X.loc[::10, ["tenure", "change_task"]] = np.nan
    X["comp_changed"] = np.nan
    fitted = FeaturePreparer().fit(X.iloc[:100])
    assert "comp_changed" not in fitted.features_
    assert fitted.marked_ == ["tenure"]
    assert fitted.medians_["tenure"] == X["tenure"].iloc[:100].median()
    table = fitted.transform(X.iloc[:100])
    assert np.allclose(table.mean(axis=0), 0) and not np.isnan(table).any()


def test_test_rows_never_reach_the_fit(monkeypatch):
    """Training of every evaluation model sees neither the test wave nor the test people."""
    data, seen = make(), []
    original = training.fit_model

    def spy(kind, algorithm, X, y, employees, config):
        seen.append(set(X.index))
        return original(kind, algorithm, X, y, employees, config)

    monkeypatch.setattr(training, "fit_model", spy)
    readiness = check_readiness(data, CONFIG)
    train(data, readiness, CONFIG)
    test = set(readiness.part.test)
    assert all(not rows & test for rows in seen[:-1])
    assert seen[-1] == set(range(len(data)))  # the final fit, after the evaluation


# --------------------------------------------------------------------------- metrics


def test_classification_metrics():
    y, p = np.array([0, 0, 1, 1.0]), np.array([0.1, 0.4, 0.35, 0.8])
    m = classification_metrics(y, p, 0.4)
    assert m["confusion"] == {"tn": 1, "fp": 1, "fn": 1, "tp": 1}
    assert (m["accuracy"], m["precision"], m["recall"], m["f1"]) == (0.5, 0.5, 0.5, 0.5)
    assert m["roc_auc"] == 0.75 and m["pr_auc"] == pytest.approx(5 / 6)
    assert m["brier"] == pytest.approx((0.01 + 0.16 + 0.4225 + 0.04) / 4)
    assert best_threshold(y, p) == 0.35


def test_regression_metrics():
    m = regression_metrics(np.array([0, 10, 20.0]), np.array([3, 10, 16.0]))
    assert m["mae"] == pytest.approx(7 / 3) and m["rmse"] == pytest.approx((25 / 3) ** 0.5)
    assert m["r2"] == pytest.approx(1 - 25 / 200)


def test_calibration_bins():
    p = np.linspace(0, 1, 50)
    bins = calibration_bins((p > 0.5).astype(float), p)
    assert [b["n"] for b in bins] == [10] * 5
    assert (bins[0]["observed"], bins[-1]["observed"]) == (0, 1)


# --------------------------------------------------------------------------- training


@pytest.fixture(scope="module")
def attrition():
    data = make(n=250)
    return data, train(data, check_readiness(data, CONFIG), CONFIG)


def test_real_signal_passes(attrition):
    data, result = attrition
    assert result.passed and not result.limited
    m, test = result.metrics, data.waves == 3
    assert m["baseline"]["pr_auc"] == pytest.approx(data.y[test].mean())
    assert m["baseline"]["roc_auc"] == 0.5 and m["baseline"]["recall"] == 0
    assert m["evaluation"]["wave"] == "W3" and m["evaluation"]["n_test"] == 250
    assert m["interval"]["low"] < m["model"]["pr_auc"] - m["baseline"]["pr_auc"]
    assert Counter(c["chosen"] for c in m["candidates"]) == {True: 1, False: 2}


def test_random_results_do_not_pass(monkeypatch):
    """Over many runs: a single one may look good by chance, a leak would show in the average."""
    monkeypatch.setattr(training, "CANDIDATES", {ATTRITION: ("logistic",), BURNOUT: ("ridge",)})
    for kind in ModelKind:
        results = []
        for seed in range(20):
            data = make(kind, n=250, seed=seed, shuffle=True)
            results.append(train(data, check_readiness(data, CONFIG), CONFIG))
        assert sum(r.passed for r in results) <= 1
        if kind is ATTRITION:
            auc = np.mean([r.metrics["model"]["roc_auc"] for r in results])
            assert auc == pytest.approx(0.5, abs=0.03)


def test_training_is_reproducible(attrition):
    data, result = attrition
    again = train(data, check_readiness(data, CONFIG), CONFIG)
    assert again.metrics == result.metrics
    assert np.array_equal(again.model.predict(data.X), result.model.predict(data.X))


def test_burnout_training():
    data = make(BURNOUT)
    result = train(data, check_readiness(data, CONFIG), CONFIG)
    assert result.passed and result.metrics["best_baseline"] in ("as_now", "mean")
    assert result.metrics["model"]["mae"] < result.metrics["baselines"]["as_now"]["mae"]
    p = result.model.predict(data.X)
    assert p.min() >= 0 and p.max() <= 100


def test_limited_burnout_training():
    data = make(BURNOUT, waves=1)
    result = train(data, check_readiness(data, CONFIG), CONFIG)
    assert result.limited and result.model.algorithm == "ridge"
    assert result.metrics["evaluation"]["type"] == "other_people"


# --------------------------------------------------------------------------- explanations


def fitted(algorithm, kind=ATTRITION):
    data = make(kind)
    data.X.loc[::7, "tenure"] = np.nan
    return data, fit_model(kind, algorithm, data.X, data.y, data.employees, CONFIG)


def typical(model, data):
    row = data.X.iloc[[1]].copy()
    for feature in model.preparer.features_:
        row[feature] = model.preparer.medians_[feature]
    return row


def test_linear_contributions_add_up():
    data, model = fitted("logistic")
    for i in (0, 1):  # without and with the tenure
        row = data.X.iloc[[i]]
        total = sum(c.effect for c in explain(model, row)) + model.estimator["model"].intercept_[0]
        p = model.predict(row)[0]
        assert total == pytest.approx(np.log(p / (1 - p)))
    assert next(c for c in explain(model, data.X.iloc[[0]]) if c.feature == "tenure").value is None


@pytest.mark.parametrize("algorithm", ["logistic", "forest", "boosting"])
def test_main_feature_and_direction(algorithm):
    data, model = fitted(algorithm)
    row = typical(model, data)
    for value, sign in ((95, 1), (5, -1)):
        row["burnout"] = float(value)
        top = explain(model, row)[0]
        assert top.feature == "burnout" and top.effect * sign > 0 and top.value == value


def test_level_is_relative_to_the_average():
    assert [attrition_level(p, 0.15, CONFIG) for p in (0.149, 0.15, 0.299, 0.3)] \
        == ["low", "medium", "medium", "high"]


def test_reliability():
    data, model = fitted("logistic")
    row = typical(model, data)
    assert reliability(model, row, CONFIG) is Reliability.OK
    row["tenure"] = 1e3
    assert reliability(model, row, CONFIG) is Reliability.OUTSIDE
    row[[c for c in row if c.startswith("change_")]] = np.nan  # 9 of 23
    assert reliability(model, row, CONFIG) is Reliability.MISSING
