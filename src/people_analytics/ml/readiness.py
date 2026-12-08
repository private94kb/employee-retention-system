"""Is there enough data to train (TZ §10.4)? If not, what has to be collected."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from people_analytics.ml.config import MLConfig, ModelKind
from people_analytics.ml.dataset import FEATURES, Dataset, Label
from people_analytics.ml.split import Holdout, holdout

LIMITED = ("Є лише один перехід між опитуваннями, придатний для перевірки. Модель можна перевірити "
           "на інших людях, але не на пізнішому періоді, тому вона залишиться чернеткою.")


@dataclass(frozen=True)
class Check:
    code: str
    title: str
    have: int
    need: int
    hint: str  # what to collect if it is not enough

    @property
    def ok(self) -> bool:
        return self.have >= self.need


@dataclass(frozen=True)
class Readiness:
    kind: ModelKind
    checks: tuple[Check, ...]
    warnings: tuple[str, ...]
    excluded: Mapping[Label, int]
    part: Holdout | None
    limited: bool = False  # burnout with one transition: no later period to test on

    @property
    def ready(self) -> bool:
        return all(c.ok for c in self.checks)

    @property
    def missing(self) -> tuple[str, ...]:
        return tuple(c.hint for c in self.checks if not c.ok)


def check_readiness(data: Dataset, config: MLConfig) -> Readiness:
    rules, part = config.readiness, holdout(data, config)
    attrition = data.kind is ModelKind.ATTRITION
    waves = len(np.unique(data.waves))
    checks = [
        Check("observations",
              "Анкет із відомим результатом" if attrition else "Пар сусідніх анкет",
              len(data), rules.observations,
              "Більше анкет, результат яких уже відомий." if attrition
              else "Більше людей, які пройшли два опитування поспіль."),
        Check("employees", "Унікальних працівників", len(np.unique(data.employees)),
              rules.employees, "Анкети більшої кількості працівників.")]
    limited = False
    if attrition:
        checks += _attrition_checks(data, part, waves, config)
    else:
        limited = part is None or min(len(part.train), len(part.test)) < rules.per_part
        gap = config.burnout_gap_months
        checks.append(Check(
            "waves", "Переходів між опитуваннями", waves, 1,
            f"Ще одне опитування тих самих людей через {gap.min}–{gap.max} міс."))
    warnings = [LIMITED] if limited and len(data) else []
    warnings += [f"Ознака «{FEATURES[code]}» заповнена рідше, ніж потрібно, і може не "
                 "використовуватися."
                 for code, share in data.X.notna().mean().items()
                 if len(data) and share < rules.feature_share]
    return Readiness(data.kind, tuple(checks), tuple(warnings), dict(data.excluded), part,
                     limited)


def _attrition_checks(data: Dataset, part: Holdout | None, waves: int,
                      config: MLConfig) -> list[Check]:
    rules, months = config.readiness, config.horizon_months

    def smaller_class(rows: np.ndarray) -> int:
        events = int(data.y[rows].sum())
        return min(events, len(rows) - events)

    return [
        Check("events", "Звільнень за власним бажанням", int(data.y.sum()), rules.events,
              "Дані про звільнення з датою і типом на аркуші «Звільнення»."),
        Check("waves", "Хвиль із відомим результатом", waves, rules.waves,
              f"Ще одна хвиля, після якої минуло {months} міс. і відомі всі звільнення."),
        Check("train_part", "Для навчання: менша з груп «звільнилися» і «залишилися»",
              smaller_class(part.train) if part else 0, rules.per_part,
              f"Раніша хвиля, {months}-місячний період якої закінчився до початку перевірної."),
        Check("test_part", "Для перевірки: менша з груп «звільнилися» і «залишилися»",
              smaller_class(part.test) if part else 0, rules.per_part,
              "Пізніша хвиля, у якій є і звільнення, і ті, хто залишився.")]
