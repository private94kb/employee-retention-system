"""Analytics for employees, teams and the organisation (TZ §3.2, §8, §9.3).

Access rules live here, not in the UI: individual data needs ``VIEW_INDIVIDUAL``, team data goes
through ``require_team``, every aggregate through the anonymity guard. A team slice uses the team
*at the time of the survey*, so transfers do not rewrite history. DEMO and REAL surveys are never
compared with each other.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker

from people_analytics.db.base import EventOutcome, EventSource, FlagSeverity, MetricStatus
from people_analytics.db.models import (
    AttritionEvent,
    ConsistencyFlag,
    Employee,
    EmployeeMetric,
    MethodologyVersion,
    Question,
    Submission,
    Survey,
    SurveyResponse,
    Team,
    TextAnalysis,
    TextClassification,
)
from people_analytics.db.repositories import TeamRepository
from people_analytics.db.session import session_scope
from people_analytics.methodology import Methodology
from people_analytics.methodology import Question as MethodologyQuestion
from people_analytics.security import audit
from people_analytics.security.access_control import (
    Permission,
    PermissionDenied,
    Principal,
    SuppressedResult,
    anonymity_guard,
    require,
    require_team,
)
from people_analytics.services.aggregation import (
    FactorStat,
    Group,
    GroupReport,
    Respondent,
    SurveyInfo,
    build_report,
    factor_stats,
    percent,
    same_formula,
)
from people_analytics.services.conclusion_service import Conclusion, conclude
from people_analytics.services.dynamics_service import Change, Reason, compare
from people_analytics.services.metrics_service import IndexValue, stored_methodology
from people_analytics.services.nlp_service import TextResult, get_analyzer, stored_result
from people_analytics.services.recommendation_config import get_library
from people_analytics.services.risk_service import (
    FactorMap,
    FactorSource,
    is_high_risk,
    is_problem,
    submission_factors,
)
from people_analytics.settings import Settings, get_settings

NO_CAUSALITY_NOTE = ("Частота або збіг факторів не доводять, що саме вони є причиною "
                     "вигорання чи звільнення.")
CENSORING_NOTE = ("«Залишилися» означає, що звільнення не зафіксовано на сьогодні; для "
                  "недавніх опитувань строк спостереження короткий.")
RETRO_NOTE = ("Ретроспективні події описано з пам'яті; це не повноцінні історичні "
              "спостереження.")
ANONYMOUS_FILTERS = ("Версія для керівника формується лише без фільтрів респондентів. Скиньте "
                     "фільтри або оберіть повну версію.")


class NotFoundError(LookupError):
    """The requested survey, team or employee does not exist."""


class InvalidRequestError(ValueError):
    """A wrong combination of parameters; the message is safe to show to the user."""


@dataclass(frozen=True)
class GroupFilters:
    """Slices inside a group. Available only with access to individual data."""

    position: str | None = None
    job_level: str | None = None
    tenure_min: float | None = None  # inclusive
    tenure_max: float | None = None  # exclusive

    @property
    def active(self) -> bool:
        return self != GroupFilters()

    def matches(self, r: Respondent) -> bool:
        if self.position is not None and r.position != self.position:
            return False
        if self.job_level is not None and r.job_level != self.job_level:
            return False
        if self.tenure_min is None and self.tenure_max is None:
            return True
        return (r.tenure_years is not None
                and (self.tenure_min is None or r.tenure_years >= self.tenure_min)
                and (self.tenure_max is None or r.tenure_years < self.tenure_max))


NO_FILTERS = GroupFilters()


@dataclass(frozen=True)
class TeamResult:
    team_id: int
    name: str
    report: GroupReport | SuppressedResult


@dataclass(frozen=True)
class PeriodResult:
    survey: SurveyInfo
    report: GroupReport | SuppressedResult


@dataclass(frozen=True)
class OrganizationReport:
    total_employees: int  # all employees of the data set (DEMO or REAL)
    summary: GroupReport | SuppressedResult
    teams: tuple[TeamResult, ...]


@dataclass(frozen=True)
class EmployeeIndex:
    code: str
    title: str
    direction: str
    value: float | None
    status: MetricStatus
    n_valid: int
    n_total: int
    is_problem: bool
    level: str | None  # risk indices only
    level_label: str | None
    change: Change


@dataclass(frozen=True)
class EmployeePeriod:
    survey: SurveyInfo
    submitted_at: date
    team: str
    position: str | None
    indices: Mapping[str, EmployeeIndex]
    factors: FactorMap
    conclusion: Conclusion


@dataclass(frozen=True)
class EmployeeEvent:
    """Retrospective event or actual termination, without open answers."""

    source: EventSource
    event_date: date | None
    response_date: date | None
    primary_factor: str | None
    additional_factors: tuple[str, ...]
    intention_level: int | None
    outcome: EventOutcome | None
    termination_date: date | None


@dataclass(frozen=True)
class FlagInfo:
    pseudonymous_id: str
    survey_code: str | None  # None for flags of events
    rule_code: str
    severity: FlagSeverity
    message: str
    question_codes: tuple[str, ...]


@dataclass(frozen=True)
class EmployeeProfile:
    pseudonymous_id: str
    team: str | None
    position: str | None
    job_level: str | None
    tenure_years: float | None
    active: bool
    is_demo: bool
    periods: tuple[EmployeePeriod, ...]  # oldest first; each compared with the one before it
    events: tuple[EmployeeEvent, ...]
    flags: tuple[FlagInfo, ...]
    factor_labels: Mapping[str, str]  # titles for the codes in ``periods`` and ``events``


@dataclass(frozen=True)
class AnswerInfo:
    question_code: str
    block: str
    question: str
    answer: str | None  # as the employee gave it, not a score; None if skipped
    is_text: bool
    analysis: TextResult | None = None  # open answers only; contains quotes


@dataclass(frozen=True)
class AnswerPeriod:
    survey: SurveyInfo
    answers: tuple[AnswerInfo, ...]


@dataclass(frozen=True)
class EventText:
    """Open answer about a past event (retrospective sheet)."""

    event_date: date | None
    question: str
    text: str


@dataclass(frozen=True)
class EmployeeAnswers:
    periods: tuple[AnswerPeriod, ...]  # oldest first
    event_texts: tuple[EventText, ...]  # empty without ``include_text``


@dataclass(frozen=True)
class Option:
    code: str
    label: str


@dataclass(frozen=True)
class TeamInfo:
    id: int
    name: str


@dataclass(frozen=True)
class SurveyOptions:
    """What may be chosen in filters for a survey. Slices are empty without VIEW_INDIVIDUAL."""

    teams: tuple[TeamInfo, ...]
    indices: tuple[Option, ...]
    risk_levels: tuple[Option, ...]
    positions: tuple[str, ...] = ()
    job_levels: tuple[Option, ...] = ()


@dataclass(frozen=True)
class EmployeeRow:
    pseudonymous_id: str
    team: str
    position: str | None
    job_level: str | None
    values: Mapping[str, float | None]
    levels: Mapping[str, str | None]  # risk indices only
    has_previous: bool


@dataclass(frozen=True)
class FactorSegment:
    title: str
    base: int | None  # None if suppressed
    factors: tuple[FactorStat, ...] | SuppressedResult


@dataclass(frozen=True)
class SegmentComparison:
    code: str
    segments: tuple[FactorSegment, FactorSegment]
    notes: tuple[str, ...]


class AnalyticsService:
    def __init__(self, session_factory: sessionmaker[Session], settings: Settings | None = None,
                 *, today: Callable[[], date] = date.today):
        self.session_factory = session_factory
        self.settings = settings or get_settings()
        self.today = today

    @contextmanager
    def access(self, principal: Principal | None, operation: str,
               target_id: object = None) -> Iterator[Session]:
        """Session for reading; a denied request is written to the security journal."""
        try:
            with self.session_factory() as session:
                yield session
        except PermissionDenied:
            with session_scope(self.session_factory) as journal:
                audit.record(journal, audit.AuditAction.ACCESS_DENIED, success=False,
                             user_id=principal.user_id if principal else None,
                             username=principal.username if principal else None,
                             target_type="analytics", target_id=target_id,
                             details={"operation": operation})
            raise

    # -- groups ----------------------------------------------------------------------

    def list_surveys(self, principal: Principal) -> list[SurveyInfo]:
        """All surveys, oldest first."""
        with self.access(principal, "list_surveys") as session:
            require(principal, Permission.VIEW_TEAM_AGGREGATES)
            return [_survey_info(s) for s in _ordered_surveys(session)]

    def survey_methodology(self, principal: Principal, survey_id: int) -> Methodology:
        """Rules by which the survey was calculated (formulas and thresholds, no answers)."""
        with self.access(principal, "survey_methodology") as session:
            require(principal, Permission.VIEW_TEAM_AGGREGATES)
            return stored_methodology(_survey(session, survey_id).methodology_version)

    def survey_options(self, principal: Principal, survey_id: int) -> SurveyOptions:
        """Visible teams, indices and, for HR, slices that occur in the survey."""
        with self.access(principal, "survey_options") as session:
            require(principal, Permission.VIEW_TEAM_AGGREGATES)
            survey = _survey(session, survey_id)
            m = stored_methodology(survey.methodology_version)
            positions: tuple[str, ...] = ()
            job_levels: tuple[Option, ...] = ()
            if principal.has(Permission.VIEW_INDIVIDUAL):
                def used(column: Any) -> set[str]:
                    return {v for v in session.scalars(select(column).distinct().where(
                        Submission.survey_id == survey.id)) if v}

                positions = tuple(sorted(used(Submission.position_snapshot)))
                labels = _job_level_labels(m)
                found = used(Submission.job_level_snapshot)
                job_levels = tuple(Option(c, labels.get(c, c))
                                   for c in [*(c for c in labels if c in found),
                                             *sorted(found - labels.keys())])
            return SurveyOptions(
                teams=tuple(TeamInfo(t.id, t.name)
                            for t in TeamRepository(session).list_visible(principal)),
                indices=tuple(Option(code, i.title) for code, i in m.indices.items()),
                risk_levels=tuple(Option(v.code, v.label) for v in m.enabled_risk_levels),
                positions=positions, job_levels=job_levels)

    def team_report(self, principal: Principal, team_id: int, survey_id: int, *,
                    compare_to: int | None = None, filters: GroupFilters = NO_FILTERS,
                    anonymous: bool = False) -> GroupReport | SuppressedResult:
        """Team results; by default compared with the team's previous survey.

        ``anonymous`` gives HR exactly what a manager of the team would get. It can only hide
        more: without access to individual data the restrictions apply anyway.
        """
        with self.access(principal, "team_report", team_id) as session:
            require_team(principal, team_id)
            strict = _strict(principal, filters, anonymous)
            _check_team(session, team_id)
            return self._report(session, _survey(session, survey_id), team_id, compare_to,
                                filters, strict)

    def team_history(self, principal: Principal, team_id: int, *, is_demo: bool,
                     filters: GroupFilters = NO_FILTERS, anonymous: bool = False,
                     ) -> list[PeriodResult]:
        """The team in every survey it took part in, each compared with the one before it."""
        with self.access(principal, "team_history", team_id) as session:
            require_team(principal, team_id)
            strict = _strict(principal, filters, anonymous)
            _check_team(session, team_id)
            return self._history(session, team_id, is_demo, filters, strict)

    def organization_report(self, principal: Principal, survey_id: int, *,
                            compare_to: int | None = None, filters: GroupFilters = NO_FILTERS,
                            ) -> OrganizationReport:
        """The whole organisation and a comparison of the teams visible to the principal."""
        with self.access(principal, "organization_report") as session:
            require(principal, Permission.VIEW_ORG_AGGREGATES)
            strict = _strict(principal, filters)
            survey = _survey(session, survey_id)
            teams = session.execute(
                select(Team.id, Team.name).where(Team.id.in_(
                    select(Submission.team_id_snapshot).where(
                        Submission.survey_id == survey.id))).order_by(Team.name)).all()
            return OrganizationReport(
                total_employees=session.scalar(select(func.count()).select_from(Employee).where(
                    Employee.is_demo == survey.is_demo)) or 0,
                summary=self._report(session, survey, None, compare_to, filters, strict),
                teams=tuple(
                    TeamResult(team_id, name, self._report(
                        session, survey, team_id, compare_to, filters, strict))
                    for team_id, name in teams if principal.can_access_team(team_id)))

    def organization_history(self, principal: Principal, *, is_demo: bool,
                             filters: GroupFilters = NO_FILTERS) -> list[PeriodResult]:
        with self.access(principal, "organization_history") as session:
            require(principal, Permission.VIEW_ORG_AGGREGATES)
            return self._history(session, None, is_demo, filters, _strict(principal, filters))

    def _history(self, session: Session, team_id: int | None, is_demo: bool,
                 filters: GroupFilters, strict: bool) -> list[PeriodResult]:
        return [PeriodResult(_survey_info(s),
                             self._report(session, s, team_id, None, filters, strict))
                for s in _ordered_surveys(session, is_demo=is_demo, team_id=team_id)]

    def _report(self, session: Session, survey: Survey, team_id: int | None,
                compare_to: int | None, filters: GroupFilters, strict: bool,
                ) -> GroupReport | SuppressedResult:
        old = _previous_survey(session, survey, team_id, compare_to)
        current = self._group(session, survey, team_id, filters)

        def build() -> GroupReport:
            previous = self._group(session, old, team_id, filters) if old else None
            if previous and not previous.total:  # the team did not take part in that survey
                previous = None
            whole = not filters.active
            return build_report(
                current, previous, strict=strict,
                coverage=_coverage(session, survey, team_id) if whole else None,
                previous_coverage=_coverage(session, old, team_id) if old and whole else None,
                share_bounds=get_library().share_bounds)

        return anonymity_guard(current.n, build, min_size=current.min_size, total=current.total)

    def _group(self, session: Session, survey: Survey, team_id: int | None,
               filters: GroupFilters) -> Group:
        methodology = stored_methodology(survey.methodology_version)
        where = [Submission.survey_id == survey.id]
        if team_id is not None:
            where.append(Submission.team_id_snapshot == team_id)
        respondents = _respondents(session, *where)
        return Group(
            survey=_survey_info(survey), methodology=methodology,
            respondents=tuple(r for r in respondents if filters.matches(r)),
            total=len(respondents),  # one questionnaire per employee and survey
            min_size=max(self.settings.min_group_size, methodology.dynamics.min_group_size),
            text_questions=get_analyzer().present_questions & methodology.questions.keys())

    # -- factors ---------------------------------------------------------------------

    def factor_segments(self, principal: Principal, survey_id: int) -> list[SegmentComparison]:
        """Factors of people with high vs. other risk, and of those who left vs. stayed."""
        with self.access(principal, "factor_segments") as session:
            require(principal, Permission.VIEW_ORG_AGGREGATES, Permission.VIEW_INDIVIDUAL)
            survey = _survey(session, survey_id)
            group = self._group(session, survey, None, NO_FILTERS)
            m, min_size = group.methodology, group.min_size
            result = []
            for code, index in m.indices.items():
                if not index.risk:
                    continue
                # A factor derived from the same index would match the segment by definition.
                rows = [(is_high_risk(m, r.value(code)), _factors(m, r, exclude=[code]))
                        for r in group.respondents if r.value(code) is not None]
                result.append(_split(
                    code, m, rows, min_size,
                    (f"{index.title}: високий рівень", f"{index.title}: інші рівні"),
                    (NO_CAUSALITY_NOTE,)))
            left = self._left_after(session, group.respondents)
            result.append(_split(
                "termination", m,
                [(r.employee_id in left, _factors(m, r)) for r in group.respondents], min_size,
                ("Звільнилися після опитування", "Залишилися"),
                (NO_CAUSALITY_NOTE, CENSORING_NOTE)))
            result.append(_retrospective(session, survey.is_demo, m, min_size))
            return result

    def _left_after(self, session: Session, respondents: Iterable[Respondent]) -> set[int]:
        dates: dict[int, date] = {}
        for employee_id, left_on in session.execute(
                select(AttritionEvent.employee_id, AttritionEvent.actual_termination_date).where(
                    AttritionEvent.source_type == EventSource.HRIS,
                    AttritionEvent.actual_termination_date <= self.today())):
            dates[employee_id] = max(left_on, dates.get(employee_id, date.min))
        return {r.employee_id for r in respondents
                if dates.get(r.employee_id, date.min) > r.submitted_at}

    # -- individual data -------------------------------------------------------------

    def list_employees(self, principal: Principal, survey_id: int, *, team_id: int | None = None,
                       filters: GroupFilters = NO_FILTERS, risk_index: str | None = None,
                       risk_level: str | None = None, has_previous: bool | None = None,
                       ) -> list[EmployeeRow]:
        """Respondents of a survey. ``risk_index`` + ``risk_level`` keep one risk level."""
        with self.access(principal, "list_employees") as session:
            require(principal, Permission.VIEW_INDIVIDUAL)
            if (risk_index is None) != (risk_level is None):
                raise InvalidRequestError("Рівень ризику задається разом із показником.")
            survey = _survey(session, survey_id)
            group = self._group(session, survey, team_id, filters)
            m = group.methodology
            risks = [code for code, index in m.indices.items() if index.risk]
            if risk_index is not None and risk_index not in risks:
                raise InvalidRequestError("Невідомий ризиковий показник.")
            teams = _team_names(session)
            names = dict(session.execute(
                select(Employee.id, Employee.pseudonymous_id)).all())
            earlier = set(session.scalars(
                select(Submission.employee_id).join(Survey, Submission.survey_id == Survey.id)
                .where(_before(survey))))
            rows = []
            for r in group.respondents:
                levels = {code: level.code if (level := m.risk_level(r.value(code))) else None
                          for code in risks}
                if risk_index is not None and levels[risk_index] != risk_level:
                    continue
                if has_previous is not None and (r.employee_id in earlier) != has_previous:
                    continue
                rows.append(EmployeeRow(
                    names[r.employee_id], teams[r.team_id], r.position, r.job_level,
                    {code: r.value(code) for code in m.indices}, levels,
                    r.employee_id in earlier))
            return sorted(rows, key=lambda row: (row.team, row.pseudonymous_id))

    def employee_profile(self, principal: Principal, pseudonymous_id: str) -> EmployeeProfile:
        with self.access(principal, "employee_profile", pseudonymous_id) as session:
            require(principal, Permission.VIEW_INDIVIDUAL)
            employee = _employee(session, pseudonymous_id)
            events = session.scalars(
                select(AttritionEvent).where(AttritionEvent.employee_id == employee.id)
                .order_by(AttritionEvent.event_date, AttritionEvent.id))
            return EmployeeProfile(
                pseudonymous_id=employee.pseudonymous_id,
                team=employee.team.name if employee.team else None,
                position=employee.position, job_level=employee.job_level,
                tenure_years=employee.tenure_years, active=employee.active,
                is_demo=employee.is_demo,
                periods=_employee_periods(session, employee.id),
                events=tuple(EmployeeEvent(
                    e.source_type, e.event_date, e.response_date, e.primary_factor,
                    tuple(e.additional_factors), e.intention_level, e.outcome,
                    e.actual_termination_date) for e in events),
                flags=tuple(_flags(session, Employee.id == employee.id)),
                factor_labels=_factor_labels(session))

    def employee_answers(self, principal: Principal, pseudonymous_id: str, *,
                         include_text: bool = False) -> EmployeeAnswers:
        """Actual answers of an employee; open ones also need ``VIEW_TEXT_RESPONSES``."""
        with self.access(principal, "employee_answers", pseudonymous_id) as session:
            require(principal, Permission.VIEW_INDIVIDUAL)
            if include_text:
                require(principal, Permission.VIEW_TEXT_RESPONSES)
            employee = _employee(session, pseudonymous_id)
            return EmployeeAnswers(
                _answer_periods(session, employee.id, include_text),
                _event_texts(session, employee.id) if include_text else ())

    def compare_employee(self, principal: Principal, pseudonymous_id: str, survey_id: int,
                         compare_to: int) -> dict[str, Change]:
        """Changes of every index between two chosen surveys of one employee."""
        with self.access(principal, "compare_employee", pseudonymous_id) as session:
            require(principal, Permission.VIEW_INDIVIDUAL)
            employee = _employee(session, pseudonymous_id)
            _previous_survey(session, _survey(session, survey_id), None, compare_to)  # validates
            rows = {survey.id: (r, stored_methodology(survey.methodology_version))
                    for r, survey in _employee_history(session, employee.id)}
            if survey_id not in rows:
                raise NotFoundError("Працівник не проходив це опитування.")
            current, m = rows[survey_id]
            return {code: _employee_change(code, current, m, rows.get(compare_to))
                    for code in m.indices}

    def consistency_flags(self, principal: Principal, *,
                          survey_id: int | None = None) -> list[FlagInfo]:
        """Contradictions found during import (TZ §6.2), for manual review by HR."""
        with self.access(principal, "consistency_flags") as session:
            require(principal, Permission.VIEW_INDIVIDUAL)
            return _flags(session, *([] if survey_id is None else [Survey.id == survey_id]))


# --------------------------------------------------------------------------- access and lookups


def _strict(principal: Principal, filters: GroupFilters, anonymous: bool = False) -> bool:
    """Hide small cells from readers without individual access; they may not slice groups."""
    strict = not principal.has(Permission.VIEW_INDIVIDUAL)
    if anonymous and not strict and filters.active:
        raise InvalidRequestError(ANONYMOUS_FILTERS)
    if strict and filters.active:
        raise PermissionDenied("Фільтри всередині команди доступні лише HR.",
                               permission=Permission.VIEW_INDIVIDUAL)
    return strict or anonymous


def _survey_info(s: Survey) -> SurveyInfo:
    return SurveyInfo(s.id, s.code, s.name, s.survey_date, s.is_demo,
                      s.methodology_version.version)


def _survey(session: Session, survey_id: int) -> Survey:
    survey = session.get(Survey, survey_id)
    if survey is None:
        raise NotFoundError("Опитування не знайдено.")
    return survey


def _check_team(session: Session, team_id: int) -> None:
    if session.get(Team, team_id) is None:
        raise NotFoundError("Команду не знайдено.")


def _employee(session: Session, pseudonymous_id: str) -> Employee:
    employee = session.scalars(select(Employee).options(joinedload(Employee.team)).where(
        Employee.pseudonymous_id == pseudonymous_id)).one_or_none()
    if employee is None:
        raise NotFoundError("Працівника не знайдено.")
    return employee


def _team_names(session: Session) -> dict[int, str]:
    return dict(session.execute(select(Team.id, Team.name)).all())


def _ordered_surveys(session: Session, *, is_demo: bool | None = None,
                     team_id: int | None = None) -> list[Survey]:
    stmt = select(Survey).options(joinedload(Survey.methodology_version)).order_by(
        Survey.survey_date, Survey.id)
    if is_demo is not None:
        stmt = stmt.where(Survey.is_demo == is_demo)
    if team_id is not None:
        stmt = stmt.where(select(Submission.id).where(
            Submission.survey_id == Survey.id, Submission.team_id_snapshot == team_id).exists())
    return list(session.scalars(stmt))


def _before(survey: Survey) -> Any:
    """SQL condition: an earlier survey of the same data set (DEMO or REAL)."""
    return and_(Survey.is_demo == survey.is_demo, or_(
        Survey.survey_date < survey.survey_date,
        and_(Survey.survey_date == survey.survey_date, Survey.id < survey.id)))


def _previous_survey(session: Session, survey: Survey, team_id: int | None,
                     compare_to: int | None) -> Survey | None:
    """The chosen earlier survey, or the latest one the group took part in."""
    stmt = select(Survey).where(_before(survey))
    if compare_to is not None:
        chosen = _survey(session, compare_to)
        if session.scalars(stmt.where(Survey.id == chosen.id)).first() is None:
            raise InvalidRequestError(
                "Порівнювати можна лише з ранішим опитуванням того самого типу даних "
                "(DEMO або REAL).")
        return chosen
    taken = select(Submission.id).where(Submission.survey_id == Survey.id)
    if team_id is not None:
        taken = taken.where(Submission.team_id_snapshot == team_id)
    return session.scalars(stmt.where(taken.exists()).order_by(
        Survey.survey_date.desc(), Survey.id.desc()).limit(1)).first()


def _respondents(session: Session, *where: Any) -> list[Respondent]:
    """Questionnaires with their indices (of the survey's own methodology) and choices."""
    ids = select(Submission.id).where(*where)
    indices: dict[int, dict[str, IndexValue]] = {}
    for metric in session.scalars(
            select(EmployeeMetric).join(Survey, EmployeeMetric.survey_id == Survey.id)
            .join(MethodologyVersion, Survey.methodology_version_id == MethodologyVersion.id)
            .where(EmployeeMetric.submission_id.in_(ids),
                   EmployeeMetric.calculation_version == MethodologyVersion.version)):
        indices.setdefault(metric.submission_id, {})[metric.metric_name] = IndexValue(
            metric.metric_name, metric.value, metric.status, metric.n_valid, metric.n_total)
    choices: dict[int, dict[str, tuple[str, ...]]] = {}
    for submission_id, code, chosen in session.execute(
            select(SurveyResponse.submission_id, Question.code, SurveyResponse.choices)
            .join(Question, SurveyResponse.question_id == Question.id)
            .where(SurveyResponse.submission_id.in_(ids),
                   Question.scale_type == "multi_choice")):
        choices.setdefault(submission_id, {})[code] = tuple(chosen)
    texts: dict[int, set[str]] = {}
    versions: dict[int, set[str]] = {}
    for submission_id, version, factor in session.execute(
            select(SurveyResponse.submission_id, TextAnalysis.algorithm_version,
                   TextClassification.factor)
            .join(TextAnalysis, TextAnalysis.response_id == SurveyResponse.id)
            .join(Question, SurveyResponse.question_id == Question.id)
            .outerjoin(TextClassification, and_(
                TextClassification.analysis_id == TextAnalysis.id,
                TextClassification.needs_review.is_(False)))
            .where(SurveyResponse.submission_id.in_(ids),
                   Question.code.in_(get_analyzer().present_questions))):
        versions.setdefault(submission_id, set()).add(version)
        if factor:
            texts.setdefault(submission_id, set()).add(factor)
    return [Respondent(s.employee_id, s.id, s.submitted_at, s.team_id_snapshot,
                       s.position_snapshot, s.job_level_snapshot, s.tenure_years_snapshot,
                       indices.get(s.id, {}), choices.get(s.id, {}),
                       frozenset(texts.get(s.id, ())), frozenset(versions.get(s.id, ())))
            for s in session.scalars(select(Submission).where(*where).order_by(Submission.id))]


def _coverage(session: Session, survey: Survey, team_id: int | None) -> float | None:
    """Respondents as % of the staff known to the system at the survey date (assumption A12).

    There is no staff list, so it is reconstructed: everybody who answered this or an earlier
    survey (with the team of the latest answer) minus those whose termination is recorded.
    ``None`` for the first survey, where it would always be a meaningless 100 %.
    """
    latest: dict[int, tuple[int, int, date]] = {}
    had_earlier = False
    for employee_id, survey_id, team, submitted_at in session.execute(
            select(Submission.employee_id, Submission.survey_id, Submission.team_id_snapshot,
                   Submission.submitted_at)
            .join(Survey, Submission.survey_id == Survey.id)
            .where(or_(_before(survey), Survey.id == survey.id))
            .order_by(Survey.survey_date, Survey.id)):
        latest[employee_id] = (survey_id, team, submitted_at)
        had_earlier |= survey_id != survey.id and team_id in (None, team)
    if not had_earlier:
        return None
    for employee_id, left_on in session.execute(
            select(AttritionEvent.employee_id, AttritionEvent.actual_termination_date).where(
                AttritionEvent.source_type == EventSource.HRIS,
                AttritionEvent.actual_termination_date <= survey.survey_date)):
        known = latest.get(employee_id)
        if known and known[0] != survey.id and left_on >= known[2]:
            del latest[employee_id]
    staff = [survey_id for survey_id, team, _ in latest.values() if team_id in (None, team)]
    return percent(sum(s == survey.id for s in staff), len(staff)) if staff else None


# --------------------------------------------------------------------------- factor segments


def _factors(m: Methodology, r: Respondent, exclude: Iterable[str] = ()) -> FactorMap:
    return submission_factors(m, r.indices, r.choices, exclude_indices=exclude,
                              text_factors=r.text_factors)


def _segment(title: str, m: Methodology, maps: list[FactorMap], min_size: int,
             total: int | None = None) -> FactorSegment:
    factors = anonymity_guard(len(maps), lambda: factor_stats(m, maps), min_size=min_size,
                              total=total)
    return FactorSegment(title, None if isinstance(factors, SuppressedResult) else len(maps),
                         factors)


def _split(code: str, m: Methodology, rows: list[tuple[bool, FactorMap]], min_size: int,
           titles: tuple[str, str], notes: tuple[str, ...]) -> SegmentComparison:
    yes = [factors for flag, factors in rows if flag]
    no = [factors for flag, factors in rows if not flag]
    return SegmentComparison(code, (_segment(titles[0], m, yes, min_size, len(rows)),
                                    _segment(titles[1], m, no, min_size, len(rows))), notes)


def _retrospective(session: Session, is_demo: bool, m: Methodology,
                   min_size: int) -> SegmentComparison:
    """Factors of past desire-to-leave events; one employee counts once per outcome."""
    people: dict[EventOutcome, dict[int, dict[str, set[FactorSource]]]] = {
        EventOutcome.LEFT: {}, EventOutcome.STAYED: {}}
    for event in session.scalars(
            select(AttritionEvent).join(Employee, AttritionEvent.employee_id == Employee.id)
            .where(AttritionEvent.source_type == EventSource.RETROSPECTIVE,
                   AttritionEvent.outcome.in_(list(people)), Employee.is_demo == is_demo)):
        assert event.outcome is not None
        factors = people[event.outcome].setdefault(event.employee_id, {})
        if event.primary_factor:
            factors.setdefault(event.primary_factor, set()).add(FactorSource.MAIN)
        for code in event.additional_factors:
            factors.setdefault(code, set()).add(FactorSource.MENTION)

    def segment(title: str, outcome: EventOutcome) -> FactorSegment:
        maps = [{c: frozenset(s) for c, s in factors.items()}
                for factors in people[outcome].values()]
        return _segment(title, m, maps, min_size)

    return SegmentComparison(
        "retrospective",
        (segment("Минулі події: звільнилися", EventOutcome.LEFT),
         segment("Минулі події: залишилися", EventOutcome.STAYED)),
        (NO_CAUSALITY_NOTE, RETRO_NOTE))


# --------------------------------------------------------------------------- one employee


def _employee_history(session: Session, employee_id: int) -> list[tuple[Respondent, Survey]]:
    """Questionnaires of an employee, oldest survey first."""
    rows = {r.submission_id: r for r in _respondents(
        session, Submission.employee_id == employee_id)}
    return [(rows[submission_id], survey) for submission_id, survey in session.execute(
        select(Submission.id, Survey).join(Survey, Submission.survey_id == Survey.id)
        .where(Submission.employee_id == employee_id).order_by(Survey.survey_date, Survey.id))]


def _employee_change(code: str, current: Respondent, m: Methodology,
                     previous: tuple[Respondent, Methodology] | None) -> Change:
    direction = m.indices[code].direction
    if previous is None:
        return compare(current.value(code), None, direction, m.dynamics)
    old, old_m = previous
    unreliable = any(r.indices[code].status is MetricStatus.UNRELIABLE
                     for r in (current, old) if code in r.indices)
    return compare(
        current.value(code), old.value(code), direction, m.dynamics,
        blocked=() if same_formula(code, m, old_m) else (Reason.METHODOLOGY_CHANGED,),
        warnings=(Reason.UNRELIABLE,) if unreliable else ())


def _employee_periods(session: Session, employee_id: int) -> tuple[EmployeePeriod, ...]:
    teams = _team_names(session)
    periods: list[EmployeePeriod] = []
    previous: tuple[Respondent, Methodology] | None = None
    texts = _text_results(session, employee_id)
    for r, survey in _employee_history(session, employee_id):
        m = stored_methodology(survey.methodology_version)
        indices = {}
        for code, index in m.indices.items():
            if code not in r.indices:
                continue
            result = r.indices[code]
            level = m.risk_level(result.value) if index.risk else None
            indices[code] = EmployeeIndex(
                code, index.title, index.direction, result.value, result.status, result.n_valid,
                result.n_total, is_problem(m, code, result.value), level.code if level else None,
                level.label if level else None, _employee_change(code, r, m, previous))
        factors = _factors(m, r)
        periods.append(EmployeePeriod(
            _survey_info(survey), r.submitted_at, teams[r.team_id], r.position, indices, factors,
            conclude(m, r.indices, factors, texts.get(r.submission_id, {}))))
        previous = (r, m)
    return tuple(periods)


def _text_results(session: Session, employee_id: int) -> dict[int, dict[str, TextResult | None]]:
    """Submission → question code → stored analysis; the latest one if there are several."""
    results: dict[int, dict[str, TextResult | None]] = {}
    for submission_id, code, analysis in session.execute(
            select(SurveyResponse.submission_id, Question.code, TextAnalysis)
            .join(TextAnalysis, TextAnalysis.response_id == SurveyResponse.id)
            .join(Question, SurveyResponse.question_id == Question.id)
            .join(Submission, SurveyResponse.submission_id == Submission.id)
            .where(Submission.employee_id == employee_id)
            .options(selectinload(TextAnalysis.factors)).order_by(TextAnalysis.id)):
        results.setdefault(submission_id, {})[code] = stored_result(analysis)
    return results


def _job_level_labels(m: Methodology) -> dict[str, str]:
    scale = next((f.scale for f in m.metadata if f.id == "job_level"), None)
    return {o.code: o.label for o in scale.options} if scale else {}


def _factor_labels(session: Session) -> dict[str, str]:
    """Factor titles of all stored methodologies; the latest version wins."""
    labels: dict[str, str] = {}
    for version in session.scalars(select(MethodologyVersion).order_by(MethodologyVersion.id)):
        labels |= {c: f.label for c, f in stored_methodology(version).factors.items()}
    return labels


def _answer_periods(session: Session, employee_id: int,
                    include_text: bool) -> tuple[AnswerPeriod, ...]:
    stmt = select(SurveyResponse).join(Submission).join(
        Question, SurveyResponse.question_id == Question.id).where(
        Submission.employee_id == employee_id).options(joinedload(SurveyResponse.question))
    if not include_text:
        stmt = stmt.where(Question.scale_type != "text")
    given: dict[int, dict[str, SurveyResponse]] = {}
    for response in session.scalars(stmt):
        given.setdefault(response.submission_id, {})[response.question.code] = response
    periods = []
    texts = _text_results(session, employee_id) if include_text else {}
    for r, survey in _employee_history(session, employee_id):
        m = stored_methodology(survey.methodology_version)
        answers = given.get(r.submission_id, {})
        analyses = texts.get(r.submission_id, {})
        periods.append(AnswerPeriod(_survey_info(survey), tuple(
            AnswerInfo(q.id, m.blocks[q.block], q.text,
                       _answer_label(q, answers[q.id]) if q.id in answers else None,
                       q.scale.type == "text", analyses.get(q.id))
            for q in m.questions.values() if include_text or q.scale.type != "text")))
    return tuple(periods)


def _answer_label(question: MethodologyQuestion, response: SurveyResponse) -> str | None:
    scale = question.scale
    if scale.type == "text":
        return response.text_value
    if scale.type == "multi_choice":
        return "; ".join(scale.option(c).label for c in response.choices) or None
    if scale.type == "single_choice":
        return scale.option(response.answer_category).label if response.answer_category else None
    if response.numeric_value is None:
        return None
    number = int(response.numeric_value)
    label = scale.labels.get(number)
    return f"{number} — {label}" if label else f"{number} (шкала {scale.min}–{scale.max})"


def _event_texts(session: Session, employee_id: int) -> tuple[EventText, ...]:
    return tuple(
        EventText(event.event_date, title, text)
        for event in session.scalars(select(AttritionEvent).where(
            AttritionEvent.employee_id == employee_id).order_by(
            AttritionEvent.event_date, AttritionEvent.id))
        for title, text in (("Що вплинуло на остаточне рішення", event.final_decision_factor),
                            ("Чи змінилася ситуація після події", event.situation_changed)) if text)


def _flags(session: Session, *where: Any) -> list[FlagInfo]:
    rows = session.execute(
        select(ConsistencyFlag, Employee.pseudonymous_id, Survey.code)
        .outerjoin(Submission, ConsistencyFlag.submission_id == Submission.id)
        .outerjoin(AttritionEvent, ConsistencyFlag.event_id == AttritionEvent.id)
        .outerjoin(Survey, Submission.survey_id == Survey.id)
        .join(Employee, Employee.id == func.coalesce(Submission.employee_id,
                                                     AttritionEvent.employee_id))
        .where(*where).order_by(ConsistencyFlag.id))
    return [FlagInfo(pseudonym, survey, flag.rule_code, flag.severity, flag.message,
                     tuple(flag.question_codes)) for flag, pseudonym, survey in rows]
