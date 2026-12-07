"""HR initiatives (TZ §12): rights, changes, comparison before and after.

Values are never copied. Each view asks ``AnalyticsService`` again, so the anonymity threshold,
the comparability of methodologies and the colours of the dynamics apply as on every other page.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from people_analytics.db.base import InitiativeStatus, RecommendationScope
from people_analytics.db.models import (
    HRInitiative,
    Recommendation,
    Submission,
    Survey,
    Team,
    User,
)
from people_analytics.db.session import session_scope
from people_analytics.methodology import load_methodology
from people_analytics.security import audit
from people_analytics.security.access_control import (
    Permission,
    PermissionDenied,
    Principal,
    SuppressedResult,
    require,
    require_team,
)
from people_analytics.security.pseudonymization import mentions_pseudonym
from people_analytics.services.aggregation import GroupReport, SurveyInfo
from people_analytics.services.analytics_service import (
    AnalyticsService,
    InvalidRequestError,
    NotFoundError,
)
from people_analytics.services.dynamics_service import Change
from people_analytics.services.recommendation_config import get_library
from people_analytics.services.recommendation_service import Advice

NO_BASELINE = "Немає опитування до початку ініціативи."
NO_FOLLOW_UP = "Ще немає опитування після завершення."
WRONG_ORDER = "Опитування «до» має бути раніше за опитування «після»."
NOT_CALCULATED = "Показник у цьому опитуванні не розраховано."
EMPLOYEE_CODE = "Не вказуйте код працівника: текст ініціативи бачить керівник команди."
MAX_TITLE, MAX_TEXT = 255, 4000
FINISHED = (InitiativeStatus.COMPLETED, InitiativeStatus.CANCELLED)


@dataclass(frozen=True)
class InitiativeData:
    """What HR fills in. Surveys are set only if HR chose them instead of the nearest ones."""

    title: str
    description: str = ""
    team_id: int | None = None  # None: the whole organisation
    owner_user_id: int | None = None
    start_date: date | None = None
    planned_end_date: date | None = None
    end_date: date | None = None
    status: InitiativeStatus = InitiativeStatus.PLANNED
    metrics: tuple[str, ...] = ()
    result_comment: str = ""
    baseline_survey_id: int | None = None
    follow_up_survey_id: int | None = None


@dataclass(frozen=True)
class MetricOutcome:
    code: str
    title: str
    before: float | None
    after: float | None
    change: Change | None  # None if there is nothing to compare yet
    message: str = ""


@dataclass(frozen=True)
class InitiativeView:
    id: int
    data: InitiativeData
    team: str | None  # None: the whole organisation
    owner: str | None
    created_at: datetime
    is_demo: bool
    baseline: SurveyInfo | None
    follow_up: SurveyInfo | None
    outcomes: tuple[MetricOutcome, ...]
    message: str  # why the comparison is missing; empty if there is one


@dataclass(frozen=True)
class OwnerOption:
    id: int
    username: str


class InitiativeService:
    def __init__(self, analytics: AnalyticsService):
        self.analytics = analytics

    # -- reading ---------------------------------------------------------------------

    def list_initiatives(self, principal: Principal, *, is_demo: bool, team_id: int | None = None,
                         until: SurveyInfo | None = None, anonymous: bool = False,
                         ) -> list[InitiativeView]:
        """Initiatives visible to the principal, the newest start first.

        ``until`` is for a report about a period: initiatives that had started by then, without
        any later survey. ``anonymous`` gives HR the numbers that a manager would see.
        """
        with self.analytics.access(principal, "initiatives", team_id) as session:
            require(principal, Permission.VIEW_INITIATIVES)
            if team_id is not None:
                require_team(principal, team_id)
            rows = [i for i in session.scalars(
                select(HRInitiative).where(HRInitiative.is_demo == is_demo)
                .order_by(HRInitiative.start_date.desc(), HRInitiative.id.desc()))
                if _visible(principal, i) and team_id in (None, i.team_id)
                and (until is None or _started(i, until.survey_date))]
            return [self._view(principal, session, i, until, anonymous) for i in rows]

    def get(self, principal: Principal, initiative_id: int) -> InitiativeView:
        with self.analytics.access(principal, "initiative", initiative_id) as session:
            require(principal, Permission.VIEW_INITIATIVES)
            row = _initiative(session, initiative_id)
            if not _visible(principal, row):
                raise PermissionDenied("Немає доступу до цієї ініціативи.")
            return self._view(principal, session, row, None, False)

    def owners(self, principal: Principal) -> list[OwnerOption]:
        """Active users who may be responsible."""
        with self.analytics.access(principal, "initiative_owners") as session:
            require(principal, Permission.MANAGE_INITIATIVES)
            return [OwnerOption(u.id, u.username) for u in session.scalars(
                select(User).where(User.active.is_(True)).order_by(User.username))]

    # -- changes ---------------------------------------------------------------------

    def create(self, principal: Principal, data: InitiativeData, *, is_demo: bool,
               advice: Advice | None = None, survey_id: int | None = None) -> int:
        """``advice`` and its survey are stored with the initiative; only HR can read them."""
        self._authorize(principal, None)
        with session_scope(self.analytics.session_factory) as session:
            data = self._checked(session, data, is_demo)
            row = HRInitiative(is_demo=is_demo, created_by=principal.user_id)
            if advice is not None:
                survey = session.get(Survey, survey_id) if survey_id else None
                if survey is None or survey.is_demo != is_demo:
                    raise InvalidRequestError("Не знайдено опитування, за яким надано пораду.")
                stored = _recommendation(advice, data.team_id, survey.id)
                session.add(stored)
                session.flush()
                row.recommendation_id = stored.id
            _fill(row, data)
            session.add(row)
            session.flush()
            _journal(session, principal, row, "create")
            return row.id

    def update(self, principal: Principal, initiative_id: int, data: InitiativeData) -> None:
        self._authorize(principal, initiative_id)
        with session_scope(self.analytics.session_factory) as session:
            row = _initiative(session, initiative_id)
            _fill(row, self._checked(session, data, row.is_demo, row))
            session.flush()
            _journal(session, principal, row, "update")

    def _authorize(self, principal: Principal, target_id: object) -> None:
        with self.analytics.access(principal, "manage_initiatives", target_id):
            require(principal, Permission.MANAGE_INITIATIVES)

    def _checked(self, session: Session, data: InitiativeData, is_demo: bool,
                 stored: HRInitiative | None = None) -> InitiativeData:
        """Cleaned data, or an error with a message for the form."""
        data = replace(data, title=data.title.strip(), description=data.description.strip(),
                       result_comment=data.result_comment.strip(),
                       metrics=tuple(dict.fromkeys(data.metrics)))
        texts = (data.title, data.description, data.result_comment)
        problems = [
            (not data.title, "Вкажіть назву ініціативи."),
            (len(data.title) > MAX_TITLE, f"Назва має бути до {MAX_TITLE} символів."),
            (max(map(len, texts)) > MAX_TEXT, f"Текст має бути до {MAX_TEXT} символів."),
            (any(map(mentions_pseudonym, texts)), EMPLOYEE_CODE),
            (data.start_date is None, "Вкажіть дату початку."),
            (_before(data.planned_end_date, data.start_date),
             "Планове завершення не може бути раніше за початок."),
            (_before(data.end_date, data.start_date),
             "Фактичне завершення не може бути раніше за початок."),
            (data.status is InitiativeStatus.COMPLETED and data.end_date is None,
             "Для завершеної ініціативи вкажіть фактичну дату завершення."),
            (data.end_date is not None and data.status not in FINISHED,
             "Фактична дата завершення потребує статусу «завершено» або «скасовано»."),
            (_before(self.analytics.today(), data.end_date),
             "Фактична дата завершення не може бути в майбутньому."),
            (not data.metrics, "Оберіть хоча б один пов'язаний показник."),
            (bool(set(data.metrics) - load_methodology().indices.keys()
                  - set(stored.metrics if stored else ())), "Невідомий показник."),
            (data.team_id is not None and session.get(Team, data.team_id) is None,
             "Команду не знайдено."),
            (not _valid_owner(session, data.owner_user_id, stored),
             "Відповідального не знайдено."),
        ]
        for failed, message in problems:
            if failed:
                raise InvalidRequestError(message)
        chosen = [session.get(Survey, i) if i else None
                  for i in (data.baseline_survey_id, data.follow_up_survey_id)]
        for survey_id, survey in zip((data.baseline_survey_id, data.follow_up_survey_id), chosen,
                                     strict=True):
            if survey_id and (survey is None or survey.is_demo != is_demo):
                raise InvalidRequestError(
                    "Опитування не знайдено або воно іншого типу даних (DEMO чи REAL).")
        before, after = chosen
        if before and after and _order(before) >= _order(after):
            raise InvalidRequestError(WRONG_ORDER)
        return data

    # -- comparison ------------------------------------------------------------------

    def _view(self, principal: Principal, session: Session, row: HRInitiative,
              until: SurveyInfo | None, anonymous: bool) -> InitiativeView:
        data = _data(row)
        baseline, follow_up = self._periods(principal, session, row, until)
        outcomes, message = self._outcomes(principal, data, baseline, follow_up, anonymous)
        team = session.get(Team, row.team_id) if row.team_id is not None else None
        owner = session.get(User, row.owner_user_id) if row.owner_user_id is not None else None
        return InitiativeView(row.id, data, team.name if team else None,
                              owner.username if owner else None, row.created_at, row.is_demo,
                              baseline, follow_up, outcomes, message)

    def _periods(self, principal: Principal, session: Session, row: HRInitiative,
                 until: SurveyInfo | None) -> tuple[SurveyInfo | None, SurveyInfo | None]:
        """Surveys «before» and «after»: the chosen ones, otherwise the nearest to the dates."""
        surveys = [s for s in self.analytics.list_surveys(principal)
                   if s.is_demo == row.is_demo and (until is None or _order(s) <= _order(until))]
        answered = select(Submission.survey_id).distinct()
        if row.team_id is not None:
            answered = answered.where(Submission.team_id_snapshot == row.team_id)
        taken = set(session.scalars(answered))
        known = {s.id: s for s in surveys}
        start, end = row.start_date, row.end_date
        before = [s for s in surveys if s.id in taken and start and s.survey_date <= start]
        after = [s for s in surveys if s.id in taken and end and s.survey_date > end]
        return (
            known.get(row.baseline_survey_id) if row.baseline_survey_id
            else before[-1] if before else None,
            known.get(row.follow_up_survey_id) if row.follow_up_survey_id
            else after[0] if after else None)

    def _outcomes(self, principal: Principal, data: InitiativeData, baseline: SurveyInfo | None,
                  follow_up: SurveyInfo | None, anonymous: bool,
                  ) -> tuple[tuple[MetricOutcome, ...], str]:
        if baseline is None:
            return (), NO_BASELINE
        if follow_up is not None and _order(baseline) >= _order(follow_up):
            return (), WRONG_ORDER
        report = self._report(principal, data.team_id, follow_up or baseline,
                              baseline if follow_up else None, anonymous)
        if isinstance(report, SuppressedResult):
            return (), report.message
        outcomes = []
        for code in data.metrics:
            summary = report.indices.get(code)
            if summary is None:
                index = load_methodology().indices.get(code)
                outcomes.append(MetricOutcome(code, index.title if index else code, None, None,
                                              None, NOT_CALCULATED))
            elif follow_up is None:
                outcomes.append(MetricOutcome(code, summary.title, summary.value, None, None))
            else:
                change = summary.change
                outcomes.append(MetricOutcome(
                    code, summary.title, change.previous if change else None, summary.value,
                    change))
        return tuple(outcomes), "" if follow_up else NO_FOLLOW_UP

    def _report(self, principal: Principal, team_id: int | None, survey: SurveyInfo,
                compare_to: SurveyInfo | None, anonymous: bool) -> GroupReport | SuppressedResult:
        other = compare_to.id if compare_to else None
        if team_id is None:
            return self.analytics.organization_report(principal, survey.id,
                                                      compare_to=other).summary
        return self.analytics.team_report(principal, team_id, survey.id, compare_to=other,
                                          anonymous=anonymous)


# --------------------------------------------------------------------------- helpers


def _visible(principal: Principal, row: HRInitiative) -> bool:
    """Organisation-wide initiatives need organisation-wide rights."""
    if row.team_id is None:
        return principal.has(Permission.VIEW_ORG_AGGREGATES)
    return principal.can_access_team(row.team_id)


def _started(row: HRInitiative, day: date) -> bool:
    return (row.status is not InitiativeStatus.PLANNED and row.start_date is not None
            and row.start_date <= day)


def _initiative(session: Session, initiative_id: int) -> HRInitiative:
    row = session.get(HRInitiative, initiative_id)
    if row is None:
        raise NotFoundError("Ініціативу не знайдено.")
    return row


def _valid_owner(session: Session, user_id: int | None, stored: HRInitiative | None) -> bool:
    """A user who was deactivated later may stay the owner of an existing initiative."""
    if user_id is None or (stored is not None and stored.owner_user_id == user_id):
        return True
    user = session.get(User, user_id)
    return user is not None and user.active


def _before(first: date | None, second: date | None) -> bool:
    return first is not None and second is not None and first < second


def _order(survey: Survey | SurveyInfo) -> tuple[date, int]:
    return survey.survey_date, survey.id


def _data(row: HRInitiative) -> InitiativeData:
    return InitiativeData(
        row.title, row.description or "", row.team_id, row.owner_user_id, row.start_date,
        row.planned_end_date, row.end_date, row.status, tuple(row.metrics),
        row.result_comment or "", row.baseline_survey_id, row.follow_up_survey_id)


def _fill(row: HRInitiative, data: InitiativeData) -> None:
    row.title, row.description = data.title, data.description or None
    row.team_id, row.owner_user_id = data.team_id, data.owner_user_id
    row.start_date, row.planned_end_date = data.start_date, data.planned_end_date
    row.end_date, row.status = data.end_date, data.status
    row.metrics, row.result_comment = list(data.metrics), data.result_comment or None
    row.baseline_survey_id = data.baseline_survey_id
    row.follow_up_survey_id = data.follow_up_survey_id


def _recommendation(advice: Advice, team_id: int | None, survey_id: int) -> Recommendation:
    return Recommendation(
        scope=RecommendationScope.TEAM if team_id else RecommendationScope.ORGANIZATION,
        team_id=team_id, survey_id=survey_id, factor=advice.factor, problem=advice.problem,
        data_basis=advice.data_basis, action=advice.action,
        expected_result=advice.expected_result, responsible_role=advice.responsible_role,
        timeframe=advice.timeframe, verification=advice.verification, priority=advice.score,
        generator_version=get_library().version)


def _journal(session: Session, principal: Principal, row: HRInitiative, operation: str) -> None:
    """Ids and status only: the texts stay out of the journal."""
    audit.record_for(session, principal, audit.AuditAction.INITIATIVE, target_type="initiative",
                     target_id=row.id, details={
                         "operation": operation, "team_id": row.team_id, "status": row.status,
                         "metrics": row.metrics, "recommendation_id": row.recommendation_id})
