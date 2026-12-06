"""Declarative bases, naming conventions and shared enumerations of the data model.

Two separate metadata objects exist on purpose (TZ §16.2):

* :class:`Base` — the analytical database (``people_analytics.db``), pseudonymised data only;
* :class:`IdentityBase` — the pseudonym ↔ person mapping (``identity.db``), a different file.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import JSON, MetaData
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import DeclarativeBase

# Deterministic constraint names: required for Alembic batch migrations on SQLite.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    """Naive UTC timestamp (SQLite has no time zones; all stored times are UTC)."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {dict: JSON, list: JSON}


class IdentityBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def str_enum(enum_cls: type[enum.Enum], name: str) -> SAEnum:
    """Enum stored as its *values* in a VARCHAR with a CHECK constraint (portable, readable)."""
    return SAEnum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        values_callable=lambda cls: [m.value for m in cls],
        length=32,
    )


# --------------------------------------------------------------------------- enumerations


class Role(enum.StrEnum):
    HR = "hr"
    MANAGER = "manager"
    ADMIN = "admin"


class MetricStatus(enum.StrEnum):
    OK = "ok"
    INSUFFICIENT = "insufficient"  # not enough valid answers → value is NULL
    UNRELIABLE = "unreliable"  # computed from partial data (e.g. engagement with 4–5 domains)


class DatePrecision(enum.StrEnum):
    EXACT = "exact"
    MONTH = "month"
    QUARTER = "quarter"
    APPROX = "approx"


class EventSource(enum.StrEnum):
    RETROSPECTIVE = "retrospective"  # «Ретроспективні події» sheet (TZ §5.10)
    SURVEY = "survey"  # derived from a regular survey answer
    HRIS = "hris"  # actual termination from the HR system («Звільнення» sheet)


class EventOutcome(enum.StrEnum):
    STAYED = "stayed"
    LEFT = "left"
    UNKNOWN = "unknown"


class TerminationType(enum.StrEnum):
    VOLUNTARY = "voluntary"
    INVOLUNTARY = "involuntary"
    OTHER = "other"


class ModelStatus(enum.StrEnum):
    DRAFT = "draft"
    DEMO = "demo"  # trained on synthetic data, always shown with a DEMO banner
    ACTIVE = "active"
    REJECTED = "rejected"


class ImportStatus(enum.StrEnum):
    PENDING = "pending"
    COMMITTED = "committed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DatasetType(enum.StrEnum):
    DEMO = "DEMO"
    REAL = "REAL"


class InitiativeStatus(enum.StrEnum):
    PLANNED = "planned"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class RecommendationScope(enum.StrEnum):
    INDIVIDUAL = "individual"
    TEAM = "team"
    ORGANIZATION = "organization"


class RecommendationSource(enum.StrEnum):
    RULE = "rule"
    TEMPLATE = "template"
    LLM = "llm"  # shown as «Згенеровано AI, потребує перевірки»


class FlagSeverity(enum.StrEnum):
    INFO = "info"
    WARNING = "warning"
