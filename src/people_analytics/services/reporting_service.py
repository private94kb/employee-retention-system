"""PDF reports (TZ §14, scenario 5): rights, data, layout, final check, journal.

All numbers come from ``AnalyticsService``, so a report cannot show more than the pages do. The
file is returned as bytes and never stored: a forgotten copy would outlive the access rights.
"""

from __future__ import annotations

import enum
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from people_analytics.db.session import session_scope
from people_analytics.reports import content
from people_analytics.reports.document import Document
from people_analytics.security import audit
from people_analytics.security.access_control import (
    Permission,
    Principal,
    SuppressedResult,
    require,
)
from people_analytics.security.pseudonymization import mentions_pseudonym
from people_analytics.services.aggregation import SurveyInfo
from people_analytics.services.analytics_service import (
    NO_FILTERS,
    AnalyticsService,
    GroupFilters,
    InvalidRequestError,
    NotFoundError,
    PeriodResult,
)
from people_analytics.services.initiative_service import InitiativeService
from people_analytics.services.recommendation_service import (
    Advice,
    employee_advice,
    group_advice,
)


class ReportKind(enum.StrEnum):
    TEAM = "team"
    ORGANIZATION = "organization"
    EMPLOYEE = "employee"


class Audience(enum.StrEnum):
    """Who will read a team report. HR may prepare both versions, a manager only the first."""

    MANAGER = "manager"
    HR = "hr"


class ReportUnavailableError(InvalidRequestError):
    """Too few respondents; the message is safe to show."""


@dataclass(frozen=True)
class ReportFile:
    name: str
    content: bytes


class ReportingService:
    def __init__(self, analytics: AnalyticsService, initiatives: InitiativeService | None = None,
                 *, now: Callable[[], datetime] = datetime.now):
        self.analytics, self.now = analytics, now
        self.initiatives = initiatives or InitiativeService(analytics)

    def team_report(self, principal: Principal, team_id: int, survey_id: int, *,
                    audience: Audience = Audience.MANAGER, compare_to: int | None = None,
                    filters: GroupFilters = NO_FILTERS) -> ReportFile:
        with self.analytics.access(principal, "team_pdf", team_id):
            require(principal, Permission.GENERATE_REPORTS)
            if audience is not Audience.MANAGER:
                require(principal, Permission.VIEW_INDIVIDUAL)
        anonymous = audience is Audience.MANAGER
        report = self.analytics.team_report(principal, team_id, survey_id, compare_to=compare_to,
                                            filters=filters, anonymous=anonymous)
        if isinstance(report, SuppressedResult):
            raise ReportUnavailableError(report.message)
        history = self.analytics.team_history(principal, team_id, is_demo=report.survey.is_demo,
                                              filters=filters, anonymous=anonymous)
        teams = self.analytics.survey_options(principal, survey_id).teams
        name = next((t.name for t in teams if t.id == team_id), f"№ {team_id}")
        document = content.team_document(
            self._context(principal, report.survey, filters), name, report,
            _until(history, survey_id), anonymous=anonymous,
            advice=_advice(principal, lambda: group_advice(report)),
            initiatives=self.initiatives.list_initiatives(
                principal, is_demo=report.survey.is_demo, team_id=team_id, until=report.survey,
                anonymous=anonymous) if principal.has(Permission.VIEW_INITIATIVES) else None)
        if anonymous:
            check_anonymous(document)
        return self._finish(principal, document, ReportKind.TEAM, report.survey, team_id,
                            ("команда", name, "для_керівника" if anonymous else "для_HR"),
                            audience=audience, compare_to=compare_to, filtered=filters.active)

    def organization_report(self, principal: Principal, survey_id: int, *,
                            compare_to: int | None = None, filters: GroupFilters = NO_FILTERS,
                            ) -> ReportFile:
        with self.analytics.access(principal, "organization_pdf"):
            # The numbers are as detailed as on the pages of HR, hence the third right.
            require(principal, Permission.GENERATE_REPORTS, Permission.VIEW_ORG_AGGREGATES,
                    Permission.VIEW_INDIVIDUAL)
        result = self.analytics.organization_report(principal, survey_id, compare_to=compare_to,
                                                    filters=filters)
        summary = result.summary
        if isinstance(summary, SuppressedResult):
            raise ReportUnavailableError(summary.message)
        history = self.analytics.organization_history(
            principal, is_demo=summary.survey.is_demo, filters=filters)
        document = content.organization_document(
            self._context(principal, summary.survey, filters), result, summary,
            _until(history, survey_id),
            len(self.analytics.consistency_flags(principal, survey_id=survey_id)),
            _advice(principal, lambda: group_advice(summary)))
        return self._finish(principal, document, ReportKind.ORGANIZATION, summary.survey, None,
                            ("організація",), compare_to=compare_to, filtered=filters.active)

    def employee_report(self, principal: Principal, pseudonymous_id: str, survey_id: int, *,
                        compare_to: int | None = None) -> ReportFile:
        """Assessments of one employee. Answers and open texts are not included."""
        with self.analytics.access(principal, "employee_pdf", pseudonymous_id):
            require(principal, Permission.GENERATE_REPORTS, Permission.VIEW_INDIVIDUAL)
        profile = self.analytics.employee_profile(principal, pseudonymous_id)
        i = next((n for n, p in enumerate(profile.periods) if p.survey.id == survey_id), None)
        if i is None:
            raise NotFoundError("Працівник не проходив вибране опитування.")
        period, history = profile.periods[i], profile.periods[:i + 1]
        changes = {code: index.change for code, index in period.indices.items()}
        compared = history[-2].survey if len(history) > 1 else None
        if compare_to is not None:
            changes = self.analytics.compare_employee(principal, pseudonymous_id, survey_id,
                                                      compare_to)
            compared = next((p.survey for p in history if p.survey.id == compare_to), None)
        document = content.employee_document(self._context(principal, period.survey), profile,
                                             period, history, changes, compared,
                                             _advice(principal, lambda: employee_advice(period)))
        return self._finish(principal, document, ReportKind.EMPLOYEE, period.survey,
                            pseudonymous_id, ("працівник", pseudonymous_id),
                            compare_to=compare_to)

    # -- steps -----------------------------------------------------------------------

    def _context(self, principal: Principal, survey: SurveyInfo,
                 filters: GroupFilters = NO_FILTERS) -> content.Context:
        m = self.analytics.survey_methodology(principal, survey.id)
        return content.Context(
            survey, m, self.now(),
            max(self.analytics.settings.min_group_size, m.dynamics.min_group_size), filters)

    def _finish(self, principal: Principal, document: Document, kind: ReportKind,
                survey: SurveyInfo, target_id: object, name: Sequence[str],
                **details: object) -> ReportFile:
        """Build the file and write the journal; without the record there is no report."""
        data = document.build()
        with session_scope(self.analytics.session_factory) as session:
            audit.record_for(session, principal, audit.AuditAction.REPORT, target_type=kind.value,
                             target_id=target_id, details={"survey": survey.code, **details})
        return ReportFile(_file_name("DEMO" if survey.is_demo else "", *name, survey.code), data)


def _advice(principal: Principal, choose: Callable[[], tuple[Advice, ...]],
            ) -> tuple[Advice, ...] | None:
    """Advice for exactly the numbers of the report, if the reader may see advice at all."""
    return choose() if principal.has(Permission.VIEW_RECOMMENDATIONS) else None


def _until(history: Sequence[PeriodResult], survey_id: int) -> Sequence[PeriodResult]:
    """A report about a period does not mention later ones."""
    i = next(n for n, p in enumerate(history) if p.survey.id == survey_id)
    return history[:i + 1]


def check_anonymous(document: Document) -> None:
    """Last barrier before the file is created (TZ, scenario 5, step 5)."""
    if any(map(mentions_pseudonym, document.texts)):
        raise RuntimeError("An employee id in an anonymous report")


def _file_name(*parts: str) -> str:
    """Safe on every system: letters, digits, «-» and «_» only."""
    words = (re.sub(r"[^\w-]+", "_", part).strip("_")[:60] for part in parts)
    return "_".join(w for w in words if w) + ".pdf"
