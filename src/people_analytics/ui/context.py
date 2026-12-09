"""What every handler needs: services, the current user, the selected period, error handling.

The browser is never trusted. Each handler reloads the ``Principal`` from the database by
``gr.Request.username``, so a deactivated user or a changed role takes effect at once, and the
services check the rights again. Hidden tabs are only a convenience.
"""

from __future__ import annotations

import functools
import logging
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import gradio as gr

from people_analytics.db.session import Database
from people_analytics.presentation import TENURE_BANDS
from people_analytics.security.access_control import (
    Permission,
    PermissionDenied,
    Principal,
    SuppressedResult,
)
from people_analytics.security.auth import load_principal
from people_analytics.services.admin_service import AdminService
from people_analytics.services.aggregation import GroupReport, SurveyInfo
from people_analytics.services.analytics_service import (
    AnalyticsService,
    GroupFilters,
    InvalidRequestError,
    NotFoundError,
    PeriodResult,
)
from people_analytics.services.backup_service import BackupService
from people_analytics.services.import_service import ImportService
from people_analytics.services.initiative_service import InitiativeService
from people_analytics.services.model_service import ModelService
from people_analytics.services.recommendation_service import RecommendationService
from people_analytics.services.reporting_service import ReportingService
from people_analytics.settings import Settings

logger = logging.getLogger("people_analytics.ui")

ORGANIZATION = 0  # value of a scope selector; real team ids start from 1
AUTO_COMPARE = 0  # «the previous survey»
ANY = ""  # «no filter»
UNEXPECTED_ERROR = "Сталася неочікувана помилка. Дані не змінено. Спробуйте ще раз."


@dataclass(frozen=True)
class Query:
    """The period, comparison and slices selected at the top of the page."""

    survey: SurveyInfo
    compare_to: int | None = None
    filters: GroupFilters = GroupFilters()


class AppContext:
    def __init__(self, db: Database, settings: Settings):
        self.db, self.settings = db, settings
        self.analytics = AnalyticsService(db.session_factory, settings)
        self.imports = ImportService(db.session_factory, settings)
        self.advice = RecommendationService(self.analytics)
        self.initiatives = InitiativeService(self.analytics)
        self.models = ModelService(self.analytics)
        self.reports = ReportingService(self.analytics, self.initiatives)
        self.admin = AdminService(self.analytics)
        self.backups = BackupService(self.analytics)

    # -- current user ----------------------------------------------------------------

    def principal(self, request: gr.Request | None) -> Principal:
        username = getattr(request, "username", None)
        if username:
            with self.db.session_factory() as session:
                principal = load_principal(session, username)
            if principal is not None:
                return principal
        raise PermissionDenied("Сеанс завершено або обліковий запис вимкнено. Увійдіть знову.")

    def handler(self, fn: Callable[..., Any], *, select: bool = False) -> Callable[..., Any]:
        """Gradio handler for ``fn(principal, *inputs)`` (with ``select`` also the event data)."""

        def run(request: gr.Request, *args: Any) -> Any:
            try:
                return fn(self.principal(request), *args)
            except (PermissionDenied, NotFoundError, InvalidRequestError) as exc:
                raise gr.Error(str(exc), title="Дію не виконано", print_exception=False) from None
            except gr.Error:
                raise
            except Exception as exc:
                log_error(exc)
                raise gr.Error(UNEXPECTED_ERROR, title="Помилка",
                               print_exception=False) from None

        if not select:
            functools.update_wrapper(run, fn, assigned=("__name__", "__doc__"), updated=())
            del run.__wrapped__  # Gradio must see the signature of ``run``
            return run

        def run_select(request: gr.Request, event: gr.SelectData, *args: Any) -> Any:
            return run(request, event, *args)

        return run_select

    # -- requests shared by pages ----------------------------------------------------

    def query(self, principal: Principal, survey_id: int | None, compare_to: int | None = None,
              position: str | None = None, job_level: str | None = None,
              tenure: str | None = None) -> Query | None:
        """Selection from the top of the page; ``None`` if there are no surveys yet."""
        if not survey_id:
            return None
        surveys = {s.id: s for s in self.analytics.list_surveys(principal)}
        if survey_id not in surveys:
            raise NotFoundError("Опитування не знайдено. Оновіть сторінку.")
        if tenure and tenure not in TENURE_BANDS:
            raise InvalidRequestError("Невідомий діапазон стажу.")
        _, low, high = TENURE_BANDS[tenure] if tenure else ("", None, None)
        return Query(surveys[survey_id], compare_to or None,
                     GroupFilters(position or None, job_level or None, low, high))

    def report(self, principal: Principal, query: Query,
               scope: int) -> GroupReport | SuppressedResult:
        if scope == ORGANIZATION:
            return self.analytics.organization_report(
                principal, query.survey.id, compare_to=query.compare_to,
                filters=query.filters).summary
        return self.analytics.team_report(principal, scope, query.survey.id,
                                          compare_to=query.compare_to, filters=query.filters)

    def history(self, principal: Principal, query: Query, scope: int) -> list[PeriodResult]:
        if scope == ORGANIZATION:
            return self.analytics.organization_history(
                principal, is_demo=query.survey.is_demo, filters=query.filters)
        return self.analytics.team_history(principal, scope, is_demo=query.survey.is_demo,
                                           filters=query.filters)


def sees_groups(principal: Principal) -> bool:
    return principal.has(Permission.VIEW_TEAM_AGGREGATES)


def sees_organization(principal: Principal) -> bool:
    return principal.has(Permission.VIEW_ORG_AGGREGATES)


def sees_individuals(principal: Principal) -> bool:
    return principal.has(Permission.VIEW_INDIVIDUAL)


def log_error(exc: BaseException) -> None:
    """Type and code location only: the message of an exception may quote answers (TZ §17.2)."""
    frames = traceback.extract_tb(exc.__traceback__)
    logger.error("%s at %s", type(exc).__name__,
                 " > ".join(f"{f.filename}:{f.lineno}:{f.name}" for f in frames[-6:]))
