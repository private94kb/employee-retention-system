"""The library of recommendations (``config/recommendations.yaml``), parsed and checked."""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from people_analytics.methodology import Methodology, load_methodology
from people_analytics.settings import get_settings


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_min_length=1)


class Theme(_Model):
    title: str
    problem: str  # without numbers: also the first description of an initiative
    factors: tuple[str, ...] = ()
    risk_index: str | None = None  # instead of factors: the share of people with a high level
    index: str | None = None  # how serious the problem is
    metrics: tuple[str, ...] = Field(min_length=1)  # what to check afterwards
    hr_only: bool = False
    actions: tuple[str, str, str]
    employee: str
    note: str | None = None

    @model_validator(mode="after")
    def _one_trigger(self) -> Theme:
        if bool(self.factors) == bool(self.risk_index):
            raise ValueError("потрібні або factors, або risk_index")
        return self


class Bounds(_Model):
    high: float = Field(gt=0, le=1)
    medium: float = Field(gt=0, le=1)


class PriorityRules(_Model):
    no_index_severity: float = Field(gt=0, le=1)
    text_only_confidence: float = Field(gt=0, le=1)
    employee_frequency: Mapping[Literal["main", "several", "single"], float]
    bounds: Mapping[Literal["group", "employee"], Bounds]


class Roles(_Model):
    levels: tuple[str, str, str]
    hr: str


class Timeframes(_Model):
    levels: tuple[str, str, str]
    employee: str


class Library(_Model):
    version: str
    share_bounds: tuple[float, float, float]
    limits: Mapping[Literal["group", "employee"], int]
    priority: PriorityRules
    roles: Roles
    timeframes: Timeframes
    themes: Mapping[str, Theme]

    @model_validator(mode="after")
    def _ordered(self) -> Library:
        if not 0 < self.share_bounds[0] < self.share_bounds[1] < self.share_bounds[2] <= 100:
            raise ValueError("share_bounds мають зростати від 0 до 100")
        return self


def parse_library(data: object, methodology: Methodology) -> Library:
    library = Library.model_validate(data)
    errors: list[str] = []
    used: set[str] = set()
    for code, theme in library.themes.items():
        errors += [f"{code}: невідомий фактор {f}" for f in theme.factors
                   if f not in methodology.factors]
        errors += [f"{code}: фактор {f} уже має іншу тему" for f in theme.factors if f in used]
        used |= set(theme.factors)
        errors += [f"{code}: невідомий індекс {i}"
                   for i in {theme.index, theme.risk_index, *theme.metrics} - {None}
                   if i not in methodology.indices]
    if errors:
        raise ValueError("Помилки бібліотеки рекомендацій: " + "; ".join(errors))
    return library


@lru_cache(maxsize=1)
def get_library() -> Library:
    path = get_settings().config_dir / "recommendations.yaml"
    return parse_library(yaml.safe_load(path.read_text(encoding="utf-8")), load_methodology())
