"""Stage 8: rights, versions, files and forecasts of models (TZ §10, §16.7, scenario 6)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from types import SimpleNamespace

import joblib
import numpy as np
import pytest
from sqlalchemy import func, select

from people_analytics.db.base import EventOutcome, EventSource, ModelStatus, Role, TerminationType
from people_analytics.db.models import (
    AttritionEvent,
    AuditLog,
    Employee,
    ModelVersion,
    Prediction,
    Submission,
    Survey,
)
from people_analytics.db.seed import seed_demo
from people_analytics.db.session import init_database, session_scope
from people_analytics.demo.synthetic import LONG_PLAN, write_demo
from people_analytics.ml.config import ModelKind, get_ml_config
from people_analytics.security.access_control import PermissionDenied, Principal
from people_analytics.security.auth import load_principal
from people_analytics.services import model_service
from people_analytics.services.analytics_service import (
    AnalyticsService,
    InvalidRequestError,
    NotFoundError,
)
from people_analytics.services.import_service import ImportService
from people_analytics.services.model_service import FILE_PROBLEM, LIBRARY_PROBLEM, ModelService
from people_analytics.settings import Settings
from tests.conftest import fast_hash
from tests.test_analytics import ADMIN, HR, World

ATTRITION, BURNOUT = ModelKind.ATTRITION, ModelKind.BURNOUT
RULES = get_ml_config()
CONFIG = RULES.model_copy(update={
    "bootstrap": RULES.bootstrap.model_copy(update={"samples": 200}),
    "algorithms": {**RULES.algorithms, "forest": {"n_estimators": 10, "min_samples_leaf": 10}}})
MANAGER = Principal.build(2, "manager", Role.MANAGER, [1])
WAVES = {"R1": date(2025, 8, 1), "R2": date(2025, 11, 1), "R3": date(2026, 3, 1),
         "R4": date(2026, 9, 1)}


class RealWorld:
    """Four waves of 150 «real» people; unhappy ones leave much more often."""

    def __init__(self, db, settings):
        w = self.world = World(db, settings)
        rng = np.random.default_rng(1)
        mood = {f"p{i}": rng.normal() for i in range(400)}
        working, reserve = list(mood)[:150], list(mood)[150:]
        for code, day in WAVES.items():
            w.survey(code, on=day).terminations_known_until = date(2026, 12, 1)
            for name in list(working):
                z = mood[name] + rng.normal(scale=0.3)
                score = float(np.clip(round((55 - 18 * z) / 5) * 5, 0, 100))
                w.answer(code, "A", name, score, burnout=100 - score, attrition_intent=score)
                if rng.random() < 1 / (1 + np.exp(2.2 - 2.5 * z)):
                    w.session.add(AttritionEvent(
                        employee_id=w.person(name).id, source_type=EventSource.HRIS,
                        outcome=EventOutcome.LEFT, termination_type=TerminationType.VOLUNTARY,
                        actual_termination_date=day + timedelta(days=int(rng.integers(5, 80)))))
                    w.person(name).active = False
                    working.remove(name)
                    working.append(reserve.pop())
        w.save()
        self.db, self.settings, self.session = db, settings, w.session
        self.service = ModelService(w.service, CONFIG)
        self.ids = [w.survey(c).id for c in WAVES]


@pytest.fixture(scope="module")
def module_world(tmp_path_factory):
    settings = Settings(_env_file=None, data_dir=tmp_path_factory.mktemp("models") / "data")
    db = init_database(settings)
    real = RealWorld(db, settings)
    real.model_id = real.service.train(HR, ATTRITION, real.ids)
    real.session.commit()
    yield real
    real.session.close()
    db.dispose()


@pytest.fixture
def real(module_world):
    """The trained world; statuses, files and forecasts are restored after each test."""
    folder = module_world.settings.models_dir
    files = {p.name: p.read_bytes() for p in folder.iterdir()}
    yield module_world
    for path in folder.iterdir():
        path.unlink()
    for name, content in files.items():
        (folder / name).write_bytes(content)
    with session_scope(module_world.db.session_factory) as s:
        for model in (Prediction, AuditLog):
            for row in s.scalars(select(model)):
                s.delete(row)
        s.flush()
        for row in s.scalars(select(ModelVersion)):
            if row.id == module_world.model_id:
                row.status = ModelStatus.DRAFT
            else:
                s.delete(row)


def change(real, model_id=None, **values):
    with session_scope(real.db.session_factory) as s:
        row = s.get_one(ModelVersion, model_id or real.model_id)
        parameters = values.pop("parameters", {})
        row.parameters = {**row.parameters, **parameters}
        for key, value in values.items():
            setattr(row, key, value)


def copy_model(real, **values):
    with session_scope(real.db.session_factory) as s:
        row = s.get_one(ModelVersion, real.model_id)
        data = {c.key: getattr(row, c.key) for c in ModelVersion.__table__.columns
                if c.key != "id"}
        new = ModelVersion(**{**data, "name": f"copy-{len(values)}", **values})
        s.add(new)
        s.flush()
        return new.id


def view(real, model_id=None, is_demo=False):
    return next(m for m in real.service.list_models(HR, ATTRITION, is_demo=is_demo)
                if m.id == (model_id or real.model_id))


def count(real, table):
    with real.db.session_factory() as s:
        return s.scalar(select(func.count()).select_from(table))


def journal(real, action):
    with real.db.session_factory() as s:
        return s.scalars(select(AuditLog).where(AuditLog.action == action)).all()


# --------------------------------------------------------------------------- training


def test_good_real_model_waits_for_a_decision(real):
    model = view(real)
    assert (model.status, model.passed, model.can_activate) == (ModelStatus.DRAFT, True, True)
    assert model.surveys == tuple(WAVES) and model.horizon_months == 6
    with real.db.session_factory() as s:
        row = s.get_one(ModelVersion, real.model_id)
        assert row.dataset_hash and row.training_dataset_version == "ml-1"
        assert row.parameters["config"]["seed"] == 42
        assert "scikit-learn" in row.parameters["libraries"]
        json.dumps(row.metrics, allow_nan=False)


def test_repeated_training_gives_the_same_numbers(real):
    again = view(real, real.service.train(HR, ATTRITION, real.ids))
    assert again.metrics == view(real).metrics
    with real.db.session_factory() as s:
        assert len(set(s.scalars(select(ModelVersion.dataset_hash)))) == 1
    entry, = journal(real, "model_train")
    assert entry.success and entry.details["status"] == "draft"


def test_not_enough_data(real):
    files = len(list(real.settings.models_dir.iterdir()))
    with pytest.raises(InvalidRequestError, match="недостатньо.*Ще одна хвиля"):
        real.service.train(HR, ATTRITION, real.ids[:1])
    assert count(real, ModelVersion) == 1
    assert len(list(real.settings.models_dir.iterdir())) == files
    assert not journal(real, "model_train")[0].success


@pytest.mark.parametrize("ids", [[], [999]])
def test_wrong_surveys(real, ids):
    with pytest.raises(InvalidRequestError):
        real.service.readiness(HR, ATTRITION, ids)
    with pytest.raises(InvalidRequestError):
        real.service.train(HR, ATTRITION, ids)


def test_failed_saving_leaves_no_file(real, monkeypatch):
    def fail(*_args, **_kwargs):
        raise RuntimeError("boom")

    files = len(list(real.settings.models_dir.iterdir()))
    monkeypatch.setattr(ModelService, "_record_training", staticmethod(fail))
    with pytest.raises(RuntimeError):
        real.service.train(HR, ATTRITION, real.ids)
    assert len(list(real.settings.models_dir.iterdir())) == files


def test_bad_model_is_rejected(real):
    strict = CONFIG.model_copy(update={
        "activation": CONFIG.activation.model_copy(update={"pr_auc_ratio": 1000})})
    model_id = ModelService(real.world.service, strict).train(HR, ATTRITION, real.ids)
    model = view(real, model_id)
    assert (model.status, model.can_activate) == (ModelStatus.REJECTED, False)
    with pytest.raises(InvalidRequestError, match="критеріїв"):
        real.service.activate(HR, model_id)


def test_one_transition_stays_a_draft(real):
    # R1 → R2 is the only pair.
    model_id = real.service.train(HR, BURNOUT, real.ids[:2])
    model = real.service.list_models(HR, BURNOUT, is_demo=False)[0]
    assert model.id == model_id and model.limited and model.status is ModelStatus.DRAFT
    with pytest.raises(InvalidRequestError, match="пізнішому періоді"):
        real.service.activate(HR, model_id)


# --------------------------------------------------------------------------- rights


def test_rights(real):
    s = real.service
    assert s.surveys(ADMIN, is_demo=False) and s.list_models(ADMIN, ATTRITION, is_demo=False)
    assert s.readiness(ADMIN, ATTRITION, real.ids).ready
    denied = [
        (MANAGER, lambda p: s.surveys(p, is_demo=False)),
        (MANAGER, lambda p: s.readiness(p, ATTRITION, real.ids)),
        (MANAGER, lambda p: s.train(p, ATTRITION, real.ids)),
        (MANAGER, lambda p: s.list_models(p, ATTRITION, is_demo=False)),
        *((p, action) for p in (MANAGER, ADMIN) for action in (
            lambda p: s.set_known_until(p, real.ids, None), lambda p: s.activate(p, real.model_id),
            lambda p: s.predict(p, real.model_id), lambda p: s.employee_predictions(p, "E-p0")))]
    for principal, action in denied:
        with pytest.raises(PermissionDenied):
            action(principal)
    assert len(journal(real, "access_denied")) == len(denied)
    assert view(real).status is ModelStatus.DRAFT


# --------------------------------------------------------------------------- known terminations


def test_known_until(real):
    def stored():
        return {o.known_until for o in real.service.surveys(HR, is_demo=False)}

    real.service.set_known_until(HR, real.ids, date(2026, 10, 1))
    assert stored() == {date(2026, 10, 1)}
    for day, message in ((date(2026, 12, 7), "майбутньому"), (date(2026, 8, 31), "раніше")):
        with pytest.raises(InvalidRequestError, match=message):
            real.service.set_known_until(HR, real.ids, day)
    assert stored() == {date(2026, 10, 1)}
    real.service.set_known_until(HR, real.ids, None)
    assert not real.service.readiness(HR, ATTRITION, real.ids).ready
    real.service.set_known_until(HR, real.ids, date(2026, 12, 1))
    assert len(journal(real, "settings_change")) == 3


# --------------------------------------------------------------------------- activation and files


def test_only_one_active_model(real):
    other = copy_model(real)
    real.service.activate(HR, real.model_id)
    real.service.activate(HR, other)
    assert view(real).status is ModelStatus.DRAFT
    assert view(real, other).status is ModelStatus.ACTIVE
    assert [e.details["status"] for e in journal(real, "model_status_change")] \
        == ["active", "draft", "active"]
    with pytest.raises(InvalidRequestError, match="уже активна"):
        real.service.activate(HR, other)
    with pytest.raises(NotFoundError):
        real.service.activate(HR, 999)


def test_demo_model_is_never_activated(real):
    """Even if somebody changes the status in the database."""
    for status in (ModelStatus.DEMO, ModelStatus.DRAFT):
        change(real, status=status, parameters={"is_demo": True})
        with pytest.raises(InvalidRequestError, match="синтетичних"):
            real.service.activate(HR, real.model_id)
    change(real, parameters={"is_demo": False})


def test_changed_file_is_not_opened(real, monkeypatch):
    path, = real.settings.models_dir.iterdir()
    path.write_bytes(path.read_bytes() + b"x")
    monkeypatch.setattr(joblib, "load", lambda *_: pytest.fail("the file was opened"))
    with pytest.raises(InvalidRequestError, match=FILE_PROBLEM):
        real.service.activate(HR, real.model_id)
    path.unlink()
    with pytest.raises(InvalidRequestError, match=FILE_PROBLEM):
        real.service.activate(HR, real.model_id)


def test_other_library_version(real, monkeypatch):
    monkeypatch.setattr(model_service, "_libraries", lambda: {"scikit-learn": "0"})
    with pytest.raises(InvalidRequestError, match=LIBRARY_PROBLEM):
        real.service.activate(HR, real.model_id)


# --------------------------------------------------------------------------- forecasts


def test_forecasts_for_people_who_work(real):
    with pytest.raises(InvalidRequestError, match="активна"):
        real.service.predict(HR, real.model_id)
    real.service.activate(HR, real.model_id)
    run = real.service.predict(HR, real.model_id)
    with real.db.session_factory() as s:
        rows = s.scalars(select(Prediction)).all()
        active = set(s.scalars(select(Employee.id).where(Employee.active.is_(True))))
        assert {r.employee_id for r in rows} == active and run.created == len(rows) == len(active)
        assert {r.risk_level for r in rows} <= {"low", "medium", "high"}
        latest = s.scalar(select(func.max(Submission.submitted_at)))
        assert {r.feature_snapshot_date for r in rows} == {latest}
        person = s.get_one(Employee, rows[0].employee_id).pseudonymous_id
    assert real.service.predict(HR, real.model_id) == run  # replaced, not added
    assert count(real, Prediction) == run.created
    forecast, = real.service.employee_predictions(HR, person)
    assert forecast.kind is ATTRITION and 0 <= forecast.probability <= 1
    assert forecast.survey_code == "R4" and forecast.horizon_months == 6
    assert 0 < len(forecast.contributions) <= 5
    text = json.dumps([e.details for e in journal(real, "model_predict")])
    assert person not in text and "probability" not in text


def test_forecast_of_a_replaced_model_is_not_shown(real):
    real.service.activate(HR, real.model_id)
    real.service.predict(HR, real.model_id)
    with real.db.session_factory() as s:
        person = s.scalar(select(Employee.pseudonymous_id).join(
            Prediction, Prediction.employee_id == Employee.id).limit(1))
    assert real.service.employee_predictions(HR, person)
    real.service.activate(HR, copy_model(real, status=ModelStatus.DRAFT))
    assert real.service.employee_predictions(HR, person) == []


@pytest.mark.parametrize("today, outdated", [(date(2027, 2, 28), False), (date(2027, 3, 1), True)])
def test_old_questionnaire_gives_no_forecast(real, monkeypatch, today, outdated):
    real.service.activate(HR, real.model_id)
    monkeypatch.setattr(real.world.service, "today", lambda: today)
    run = real.service.predict(HR, real.model_id)
    assert bool(run.outdated) is outdated and bool(run.created) is not outdated


def test_forecast_disappears_when_it_has_expired_or_the_person_left(real, monkeypatch):
    real.service.activate(HR, real.model_id)
    real.service.predict(HR, real.model_id)
    with real.db.session_factory() as s:
        person = s.scalar(select(Employee.pseudonymous_id).join(
            Prediction, Prediction.employee_id == Employee.id).limit(1))

    def found():
        return len(real.service.employee_predictions(HR, person))

    def set_active(value):
        with session_scope(real.db.session_factory) as s:
            s.scalars(select(Employee).where(
                Employee.pseudonymous_id == person)).one().active = value

    assert found() == 1
    set_active(False)
    left = found()
    set_active(True)
    assert left == 0
    monkeypatch.setattr(real.world.service, "today", lambda: date(2027, 2, 28))
    assert found() == 1
    monkeypatch.setattr(real.world.service, "today", lambda: date(2027, 3, 1))
    assert found() == 0


def test_other_questions_give_no_forecast(real):
    with real.db.session_factory() as s:
        hashes = s.get_one(ModelVersion, real.model_id).parameters["index_hashes"]
    real.service.activate(HR, real.model_id)
    change(real, parameters={"index_hashes": {**hashes, "task": "other"}})
    run = real.service.predict(HR, real.model_id)
    change(real, parameters={"index_hashes": hashes})
    assert run.created == 0 and run.incomparable > 0


# --------------------------------------------------------------------------- DEMO files


def imported(root, plan=None):
    settings = Settings(_env_file=None, data_dir=root / "data")
    db = init_database(settings)
    with session_scope(db.session_factory) as s:
        seed_demo(s, settings, hasher=fast_hash)
    with db.session_factory() as s:
        hr = load_principal(s, "hr_demo")
    path = write_demo(root, plan=plan) if plan else write_demo(root)
    imports = ImportService(db.session_factory, settings, today=lambda: date(2026, 12, 8))
    imports.commit(hr, imports.preview(hr, path), confirm_partial=True)
    service = ModelService(AnalyticsService(
        db.session_factory, settings, today=lambda: date(2030, 1, 1)), CONFIG)
    with db.session_factory() as s:
        ids = s.scalars(select(Survey.id)).all()
    return SimpleNamespace(db=db, hr=hr, service=service, ids=ids)


def test_short_demo_is_refused_with_an_explanation(tmp_path):
    app = imported(tmp_path)
    result = app.service.readiness(app.hr, ATTRITION, app.ids)
    found = {c.code: c.have for c in result.checks}
    assert not result.ready and found["waves"] == 1 and found["events"] < 30
    assert result.missing
    with pytest.raises(InvalidRequestError, match="недостатньо"):
        app.service.train(app.hr, ATTRITION, app.ids)
    app.db.dispose()


def test_long_demo_goes_the_whole_way(tmp_path):
    app = imported(tmp_path, LONG_PLAN)
    for kind in ModelKind:
        model_id = app.service.train(app.hr, kind, app.ids)
        model, = app.service.list_models(app.hr, kind, is_demo=True)
        assert model.status is ModelStatus.DEMO and not model.can_activate
        assert app.service.list_models(app.hr, kind, is_demo=False) == []
        with pytest.raises(InvalidRequestError, match="синтетичних"):
            app.service.activate(app.hr, model_id)
        assert app.service.predict(app.hr, model_id).created > 200  # DEMO never becomes old
    with app.db.session_factory() as s:
        person = s.scalar(select(Employee.pseudonymous_id).join(
            Prediction, Prediction.employee_id == Employee.id).limit(1))
    attrition, burnout = app.service.employee_predictions(app.hr, person)
    assert attrition.status is burnout.status is ModelStatus.DEMO
    assert attrition.value is None and burnout.probability is None
    assert 0 <= burnout.value <= 100
    app.db.dispose()


# --------------------------------------------------------------------------- pages


def test_pages_show_an_attrition_model(real):
    from people_analytics.ui.context import AppContext
    from people_analytics.ui.employee_tab import forecasts
    from people_analytics.ui.models_tab import ModelsPage

    ctx = AppContext(real.db, real.settings)
    ctx.models = real.service
    page = ModelsPage(ctx)
    result = page.render(HR, None, "attrition", "real", real.ids, None)
    details, chart, activate, predict = result[7:]
    for text in ("PR-AUC", "Базовий прогноз", "Матриця помилок", "Критерії активації",
                 "яких модель не бачила", "логістична регресія"):
        assert text in details
    assert chart["visible"] and activate["visible"] and not predict["visible"]
    page.activate(HR, real.model_id)
    page.predict(HR, real.model_id)
    result = page.render(HR, None, "attrition", "real", real.ids, real.model_id)
    assert not result[9]["visible"] and result[10]["visible"]
    with real.db.session_factory() as s:
        person = s.scalar(select(Employee.pseudonymous_id).join(
            Prediction, Prediction.employee_id == Employee.id).limit(1))
    text = forecasts(real.service.employee_predictions(HR, person))
    assert "протягом 6 міс." in text and "у середньому" in text
    assert "синтетичних" not in text and "не гарантує" in text


def test_warning_about_a_small_test(real):
    from people_analytics.ui.models_tab import model_html

    model = view(real)
    for events, warned in ((29, True), (30, False)):
        model.metrics["evaluation"]["events_test"] = events
        assert ("може бути випадковим" in model_html(model)) is warned
