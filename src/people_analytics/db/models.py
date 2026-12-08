"""SQLAlchemy 2.0 ORM models (TZ §15, PLAN §3).

History is never overwritten (TZ §15.3): every survey creates its own ``Submission`` with
long-format ``SurveyResponse`` rows; metrics and predictions keep the methodology / model
version that produced them. Personal identity lives only in :class:`IdentityMap`, which uses
a separate metadata and database file.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from people_analytics.db.base import (
    Base,
    DatasetType,
    DatePrecision,
    EventOutcome,
    EventSource,
    FlagSeverity,
    IdentityBase,
    ImportStatus,
    InitiativeStatus,
    MetricStatus,
    ModelStatus,
    RecommendationScope,
    RecommendationSource,
    Role,
    TerminationType,
    str_enum,
    utcnow,
)

JSONDict = dict[str, Any]

user_teams = Table(
    "user_teams",
    Base.metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("team_id", ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True),
)


# --------------------------------------------------------------------------- org structure


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(128))
    role: Mapped[Role] = mapped_column(str_enum(Role, "role"))
    # Extra permissions on top of the role (e.g. VIEW_IDENTITY, never implied by a role).
    extra_permissions: Mapped[list[str]] = mapped_column(JSON, default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)

    teams: Mapped[list[Team]] = relationship(
        secondary=user_teams, back_populates="users", order_by="Team.name"
    )

    def __repr__(self) -> str:  # never include password_hash
        return f"User(id={self.id!r}, username={self.username!r}, role={self.role!r})"


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    department: Mapped[str | None] = mapped_column(String(128))
    manager_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    users: Mapped[list[User]] = relationship(secondary=user_teams, back_populates="teams")


class Employee(Base):
    """A pseudonymised employee. No names or contacts here (TZ §16.1–16.2)."""

    __tablename__ = "employees"
    __table_args__ = (
        CheckConstraint("tenure_years IS NULL OR (tenure_years >= 0 AND tenure_years <= 60)",
                        name="tenure_range"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    pseudonymous_id: Mapped[str] = mapped_column(String(64), unique=True)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id", ondelete="SET NULL"))
    position: Mapped[str | None] = mapped_column(String(128))
    job_level: Mapped[str | None] = mapped_column(String(32))
    tenure_years: Mapped[float | None] = mapped_column(Float)
    hire_date: Mapped[date | None] = mapped_column(Date)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    team: Mapped[Team | None] = relationship()
    submissions: Mapped[list[Submission]] = relationship(back_populates="employee")


# --------------------------------------------------------------------------- methodology


class MethodologyVersion(Base):
    __tablename__ = "methodology_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(String(32), unique=True)
    title: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32))
    yaml_snapshot: Mapped[str] = mapped_column(Text)
    # Fingerprint of the whole questionnaire + one per index (TZ §8.5 comparability check).
    item_set_hash: Mapped[str] = mapped_column(String(64))
    index_hashes: Mapped[JSONDict] = mapped_column(JSON, default=dict)
    loaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    questions: Mapped[list[Question]] = relationship(
        back_populates="methodology_version", cascade="all, delete-orphan"
    )


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (UniqueConstraint("methodology_version_id", "code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    methodology_version_id: Mapped[int] = mapped_column(
        ForeignKey("methodology_versions.id", ondelete="CASCADE")
    )
    code: Mapped[str] = mapped_column(String(32))  # stable question id, e.g. B2_Q1
    block: Mapped[str] = mapped_column(String(16))
    text: Mapped[str] = mapped_column(Text)
    scale_id: Mapped[str] = mapped_column(String(64))
    scale_type: Mapped[str] = mapped_column(String(32))
    reverse: Mapped[bool] = mapped_column(Boolean, default=False)
    # Indices (domains) the question belongs to, e.g. ["task"]; empty for unscored questions.
    domains: Mapped[list[str]] = mapped_column(JSON, default=list)

    methodology_version: Mapped[MethodologyVersion] = relationship(back_populates="questions")


class Survey(Base):
    __tablename__ = "surveys"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)  # survey_id from Excel
    name: Mapped[str] = mapped_column(String(255))
    period: Mapped[str | None] = mapped_column(String(64))
    survey_date: Mapped[date] = mapped_column(Date)
    methodology_version_id: Mapped[int] = mapped_column(ForeignKey("methodology_versions.id"))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    # All terminations of the respondents are recorded up to this day. Without it nobody can be
    # said to have stayed, so the survey is not used for the attrition model.
    terminations_known_until: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    methodology_version: Mapped[MethodologyVersion] = relationship()


# --------------------------------------------------------------------------- imports


class ImportLog(Base):
    __tablename__ = "import_logs"
    __table_args__ = (
        CheckConstraint("total_rows >= 0 AND successful_rows >= 0 AND failed_rows >= 0",
                        name="row_counts"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    file_name: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str | None] = mapped_column(String(512))
    file_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    dataset_type: Mapped[DatasetType] = mapped_column(str_enum(DatasetType, "dataset_type"))
    imported_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    successful_rows: Mapped[int] = mapped_column(Integer, default=0)
    failed_rows: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[ImportStatus] = mapped_column(
        str_enum(ImportStatus, "import_status"), default=ImportStatus.PENDING
    )
    duplicate_policy: Mapped[str | None] = mapped_column(String(16))  # cancel | skip | replace
    details: Mapped[JSONDict] = mapped_column(JSON, default=dict)


# --------------------------------------------------------------------------- responses


class Submission(Base):
    """One questionnaire of one employee in one survey.

    ``team_id_snapshot`` and the other ``*_snapshot`` fields fix the context at survey time so
    that transfers between teams do not distort team dynamics.
    """

    __tablename__ = "submissions"
    __table_args__ = (
        UniqueConstraint("employee_id", "survey_id"),
        CheckConstraint(
            "tenure_years_snapshot IS NULL OR "
            "(tenure_years_snapshot >= 0 AND tenure_years_snapshot <= 60)",
            name="tenure_snapshot_range",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"))
    survey_id: Mapped[int] = mapped_column(ForeignKey("surveys.id", ondelete="CASCADE"))
    team_id_snapshot: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    position_snapshot: Mapped[str | None] = mapped_column(String(128))
    job_level_snapshot: Mapped[str | None] = mapped_column(String(32))
    tenure_years_snapshot: Mapped[float | None] = mapped_column(Float)
    # Other block-1 metadata (role_changed_3m, comp_changed_6_12m …) as coded values.
    context: Mapped[JSONDict] = mapped_column(JSON, default=dict)
    submitted_at: Mapped[date] = mapped_column(Date)
    import_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_logs.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    employee: Mapped[Employee] = relationship(back_populates="submissions")
    survey: Mapped[Survey] = relationship()
    team: Mapped[Team] = relationship()
    responses: Mapped[list[SurveyResponse]] = relationship(
        back_populates="submission", cascade="all, delete-orphan"
    )


class SurveyResponse(Base):
    """One answer in long format. A missing answer has no row (never coded as 0)."""

    __tablename__ = "survey_responses"
    __table_args__ = (
        UniqueConstraint("submission_id", "question_id"),
        CheckConstraint("score IS NULL OR (score >= 0 AND score <= 100)", name="score_range"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("submissions.id", ondelete="CASCADE"))
    question_id: Mapped[int] = mapped_column(ForeignKey("questions.id"))
    numeric_value: Mapped[float | None] = mapped_column(Float)  # raw scale value, e.g. 1–5
    score: Mapped[float | None] = mapped_column(Float)  # normalised 0–100 (TZ §6.3)
    answer_category: Mapped[str | None] = mapped_column(String(64))  # single-choice code
    choices: Mapped[list[str]] = mapped_column(JSON, default=list)  # multi-choice codes
    text_value: Mapped[str | None] = mapped_column(Text)  # open answers; never logged

    submission: Mapped[Submission] = relationship(back_populates="responses")
    question: Mapped[Question] = relationship()


class AttritionEvent(Base):
    """Desire-to-leave events and actual terminations.

    The event date, the date it was reported (``response_date``) and the actual termination
    date are separate columns (TZ §5.10): retrospective events are not full historical
    observations.
    """

    __tablename__ = "attrition_events"
    __table_args__ = (
        CheckConstraint("intention_level IS NULL OR (intention_level BETWEEN 1 AND 5)",
                        name="intention_range"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"), index=True
    )
    source_type: Mapped[EventSource] = mapped_column(str_enum(EventSource, "event_source"))
    event_type: Mapped[str | None] = mapped_column(String(32))
    event_date: Mapped[date | None] = mapped_column(Date)
    event_date_precision: Mapped[DatePrecision | None] = mapped_column(
        str_enum(DatePrecision, "date_precision")
    )
    response_date: Mapped[date | None] = mapped_column(Date)
    intention_level: Mapped[int | None] = mapped_column(Integer)
    decided_to_leave: Mapped[str | None] = mapped_column(String(16))
    primary_factor: Mapped[str | None] = mapped_column(String(64))
    additional_factors: Mapped[list[str]] = mapped_column(JSON, default=list)
    outcome: Mapped[EventOutcome | None] = mapped_column(str_enum(EventOutcome, "event_outcome"))
    actual_termination_date: Mapped[date | None] = mapped_column(Date)
    termination_type: Mapped[TerminationType | None] = mapped_column(
        str_enum(TerminationType, "termination_type")
    )
    # Open answers of the retrospective sheet; never logged.
    final_decision_factor: Mapped[str | None] = mapped_column(Text)
    situation_changed: Mapped[str | None] = mapped_column(Text)
    survey_id: Mapped[int | None] = mapped_column(ForeignKey("surveys.id", ondelete="SET NULL"))
    import_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_logs.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ConsistencyFlag(Base):
    """Logical contradiction in a submission or an event (TZ §6.2). Data is never changed."""

    __tablename__ = "consistency_flags"
    __table_args__ = (
        CheckConstraint("submission_id IS NOT NULL OR event_id IS NOT NULL", name="subject"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int | None] = mapped_column(
        ForeignKey("submissions.id", ondelete="CASCADE")
    )
    event_id: Mapped[int | None] = mapped_column(
        ForeignKey("attrition_events.id", ondelete="CASCADE")
    )
    rule_code: Mapped[str] = mapped_column(String(64))
    severity: Mapped[FlagSeverity] = mapped_column(
        str_enum(FlagSeverity, "flag_severity"), default=FlagSeverity.WARNING
    )
    message: Mapped[str] = mapped_column(Text)
    question_codes: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --------------------------------------------------------------------------- analytics


class EmployeeMetric(Base):
    """An index value for one submission. ``value`` is NULL iff status is ``insufficient``."""

    __tablename__ = "employee_metrics"
    __table_args__ = (
        UniqueConstraint("submission_id", "metric_name", "calculation_version"),
        CheckConstraint("value IS NULL OR (value >= 0 AND value <= 100)", name="value_range"),
        CheckConstraint(
            "(status = 'insufficient' AND value IS NULL) OR "
            "(status != 'insufficient' AND value IS NOT NULL)",
            name="value_status",
        ),
        CheckConstraint("n_valid >= 0 AND n_total >= n_valid", name="counts"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("submissions.id", ondelete="CASCADE"))
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"), index=True
    )
    survey_id: Mapped[int] = mapped_column(ForeignKey("surveys.id", ondelete="CASCADE"))
    metric_name: Mapped[str] = mapped_column(String(64))
    value: Mapped[float | None] = mapped_column(Float)
    status: Mapped[MetricStatus] = mapped_column(str_enum(MetricStatus, "metric_status"))
    n_valid: Mapped[int] = mapped_column(Integer)
    n_total: Mapped[int] = mapped_column(Integer)
    calculation_version: Mapped[str] = mapped_column(String(32))  # methodology version
    item_set_hash: Mapped[str | None] = mapped_column(String(64))
    calculated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    @property
    def data_completeness(self) -> float:
        return self.n_valid / self.n_total if self.n_total else 0.0


class ModelVersion(Base):
    __tablename__ = "model_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    model_type: Mapped[str] = mapped_column(String(32))  # attrition | burnout
    algorithm: Mapped[str] = mapped_column(String(64))
    status: Mapped[ModelStatus] = mapped_column(
        str_enum(ModelStatus, "model_status"), default=ModelStatus.DRAFT
    )
    training_date: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    training_dataset_version: Mapped[str | None] = mapped_column(String(64))
    dataset_hash: Mapped[str | None] = mapped_column(String(64))
    metrics: Mapped[JSONDict] = mapped_column(JSON, default=dict)
    parameters: Mapped[JSONDict] = mapped_column(JSON, default=dict)
    artifact_path: Mapped[str | None] = mapped_column(String(512))
    artifact_sha256: Mapped[str | None] = mapped_column(String(64))  # checked before loading
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class Prediction(Base):
    __tablename__ = "predictions"
    __table_args__ = (
        CheckConstraint("employee_id IS NOT NULL OR team_id IS NOT NULL", name="subject"),
        CheckConstraint("probability IS NULL OR (probability >= 0 AND probability <= 1)",
                        name="probability_range"),
        CheckConstraint(
            "predicted_value IS NULL OR (predicted_value >= 0 AND predicted_value <= 100)",
            name="value_range"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"), index=True
    )
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    survey_id: Mapped[int | None] = mapped_column(ForeignKey("surveys.id", ondelete="SET NULL"))
    prediction_type: Mapped[str] = mapped_column(String(32))
    probability: Mapped[float | None] = mapped_column(Float)
    predicted_value: Mapped[float | None] = mapped_column(Float)  # expected index, 0–100
    risk_level: Mapped[str | None] = mapped_column(String(16))
    horizon_months: Mapped[int | None] = mapped_column(Integer)
    model_version_id: Mapped[int] = mapped_column(ForeignKey("model_versions.id"))
    feature_snapshot_date: Mapped[date | None] = mapped_column(Date)
    reliability_status: Mapped[str | None] = mapped_column(String(32))
    explanation: Mapped[JSONDict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    model_version: Mapped[ModelVersion] = relationship()


class TextAnalysis(Base):
    """Result of one algorithm version for one open answer. Deleted together with the answer."""

    __tablename__ = "text_analyses"
    __table_args__ = (UniqueConstraint("response_id", "algorithm_version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    response_id: Mapped[int] = mapped_column(ForeignKey("survey_responses.id", ondelete="CASCADE"))
    algorithm_version: Mapped[str] = mapped_column(String(64))
    language: Mapped[str] = mapped_column(String(8))  # uk | other | none (no content: «-»)
    sentiment: Mapped[str | None] = mapped_column(String(16))
    key_phrases: Mapped[list[str]] = mapped_column(JSON, default=list)  # quotes; never logged
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    factors: Mapped[list[TextClassification]] = relationship(
        cascade="all, delete-orphan", order_by="TextClassification.id"
    )


class TextClassification(Base):
    """A factor found in an open answer."""

    __tablename__ = "text_classifications"
    __table_args__ = (
        UniqueConstraint("analysis_id", "factor"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey("text_analyses.id", ondelete="CASCADE"))
    factor: Mapped[str] = mapped_column(String(64))
    confidence: Mapped[float] = mapped_column(Float)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)


class HRInitiative(Base):
    """An action of HR (TZ §12). Values before and after are read from the surveys, not copied."""

    __tablename__ = "hr_initiatives"
    __table_args__ = (
        CheckConstraint("end_date IS NULL OR start_date IS NULL OR end_date >= start_date",
                        name="dates_order"),
        CheckConstraint("planned_end_date IS NULL OR start_date IS NULL OR "
                        "planned_end_date >= start_date", name="planned_dates_order"),
        CheckConstraint("status != 'completed' OR end_date IS NOT NULL", name="completed_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    # NULL: the whole organisation. A team with initiatives cannot be deleted, otherwise its
    # initiative would silently become an organisation-wide one.
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"))
    owner_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    start_date: Mapped[date | None] = mapped_column(Date)
    planned_end_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)  # actual
    status: Mapped[InitiativeStatus] = mapped_column(
        str_enum(InitiativeStatus, "initiative_status"), default=InitiativeStatus.PLANNED
    )
    metrics: Mapped[list[str]] = mapped_column(JSON, default=list)  # index codes
    result_comment: Mapped[str | None] = mapped_column(Text)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    # Chosen by HR instead of the surveys nearest to the dates.
    baseline_survey_id: Mapped[int | None] = mapped_column(
        ForeignKey("surveys.id", ondelete="SET NULL")
    )
    follow_up_survey_id: Mapped[int | None] = mapped_column(
        ForeignKey("surveys.id", ondelete="SET NULL")
    )
    recommendation_id: Mapped[int | None] = mapped_column(
        ForeignKey("recommendations.id", ondelete="SET NULL")
    )
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Recommendation(Base):
    """A recommendation with all fields required by TZ §11.4."""

    __tablename__ = "recommendations"

    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[RecommendationScope] = mapped_column(
        str_enum(RecommendationScope, "recommendation_scope")
    )
    employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE")
    )
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    survey_id: Mapped[int | None] = mapped_column(ForeignKey("surveys.id", ondelete="SET NULL"))
    factor: Mapped[str | None] = mapped_column(String(64))
    problem: Mapped[str] = mapped_column(Text)
    data_basis: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    expected_result: Mapped[str | None] = mapped_column(Text)
    responsible_role: Mapped[str | None] = mapped_column(String(64))
    timeframe: Mapped[str | None] = mapped_column(String(64))
    verification: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[float | None] = mapped_column(Float)
    source: Mapped[RecommendationSource] = mapped_column(
        str_enum(RecommendationSource, "recommendation_source"),
        default=RecommendationSource.RULE,
    )
    generator_version: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --------------------------------------------------------------------------- audit


class AuditLog(Base):
    """Security journal (TZ §16.7). Never contains passwords or answer texts."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    username: Mapped[str | None] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), index=True)
    success: Mapped[bool] = mapped_column(Boolean, default=True)
    target_type: Mapped[str | None] = mapped_column(String(64))
    target_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[JSONDict] = mapped_column(JSON, default=dict)


# --------------------------------------------------------------------------- identity.db


class IdentityMap(IdentityBase):
    """Pseudonym ↔ person mapping. Lives in ``identity.db``; requires VIEW_IDENTITY."""

    __tablename__ = "identity_map"

    id: Mapped[int] = mapped_column(primary_key=True)
    pseudonymous_id: Mapped[str] = mapped_column(String(64), unique=True)
    full_name: Mapped[str] = mapped_column(String(255))
    external_ref: Mapped[str | None] = mapped_column(String(128))  # e.g. HRIS personnel number
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
