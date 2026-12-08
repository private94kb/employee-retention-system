"""Rules of training and evaluation (``config/ml.yaml``), parsed and checked."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from people_analytics.settings import get_settings


class ModelKind(enum.StrEnum):
    ATTRITION = "attrition"
    BURNOUT = "burnout"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Gap(_Model):
    min: int = Field(ge=1)
    max: int = Field(ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> Gap:
        if self.min >= self.max:
            raise ValueError("min має бути меншим за max")
        return self


class ReadinessRules(_Model):
    observations: int = Field(ge=1)
    events: int = Field(ge=1)
    employees: int = Field(ge=1)
    waves: int = Field(ge=2)
    per_part: int = Field(ge=2)
    feature_share: float = Field(gt=0, le=1)
    closed_share: float = Field(gt=0, le=1)


class Bootstrap(_Model):
    samples: int = Field(ge=100)
    level: float = Field(gt=0, lt=1)


class Activation(_Model):
    pr_auc_ratio: float = Field(gt=1)
    mae_reduction: float = Field(gt=0, lt=1)


class AttritionLevels(_Model):
    medium: float = Field(gt=0)
    high: float = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> AttritionLevels:
        if self.medium >= self.high:
            raise ValueError("medium має бути меншим за high")
        return self


class MLConfig(_Model):
    version: str = Field(min_length=1)
    seed: int
    horizon_months: int = Field(ge=1)
    burnout_gap_months: Gap
    readiness: ReadinessRules
    folds: int = Field(ge=2)
    bootstrap: Bootstrap
    algorithms: Mapping[str, Mapping[str, Any]]
    activation: Activation
    attrition_levels: AttritionLevels
    max_missing_features: float = Field(gt=0, lt=1)


@lru_cache(maxsize=1)
def get_ml_config() -> MLConfig:
    path = get_settings().config_dir / "ml.yaml"
    return MLConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
