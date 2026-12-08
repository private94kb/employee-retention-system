"""Assembles the pages into one Gradio app and connects the events."""

from __future__ import annotations

from typing import Any

import gradio as gr

from people_analytics.db.base import Role
from people_analytics.presentation import ROLE_LABELS
from people_analytics.security.access_control import Principal
from people_analytics.services.analytics_service import InvalidRequestError, SurveyOptions
from people_analytics.ui import components as c
from people_analytics.ui.base import Page, select
from people_analytics.ui.company_tab import CompanyPage
from people_analytics.ui.context import (
    ANY,
    AUTO_COMPARE,
    TENURE_BANDS,
    AppContext,
    sees_groups,
    sees_individuals,
)
from people_analytics.ui.dashboard import DashboardPage
from people_analytics.ui.dynamics_tab import DynamicsPage
from people_analytics.ui.employee_tab import EmployeePage
from people_analytics.ui.factors_tab import FactorsPage
from people_analytics.ui.import_tab import ImportPage
from people_analytics.ui.initiatives_tab import ALL_TEAMS, InitiativesPage
from people_analytics.ui.models_tab import ModelsPage
from people_analytics.ui.recommendations_tab import RecommendationsPage
from people_analytics.ui.reports_tab import ReportsPage
from people_analytics.ui.risks_tab import RiskPage
from people_analytics.ui.settings_tab import SettingsPage
from people_analytics.ui.team_tab import TeamPage

TITLE = "People Analytics & Risk Prediction System"
CACHE_CLEANUP = (600, 3600)  # every 10 minutes delete cached files older than an hour


class AppLayout:
    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self.dashboard = DashboardPage(ctx)
        self.imports = ImportPage(ctx)
        self.employee = EmployeePage(ctx)
        self.reports = ReportsPage(ctx)
        self.recommendations = RecommendationsPage(ctx)
        self.initiatives = InitiativesPage(ctx)
        self.models = ModelsPage(ctx)
        self.settings = SettingsPage(ctx)
        self.risks = (
            RiskPage(ctx, "attrition", "Ризик відтоку", "attrition_intent", c.INTENT_NOTE),
            RiskPage(ctx, "burnout", "Ризик вигорання", "burnout", c.BURNOUT_NOTE))
        # The order of TZ §13.2.
        self.pages: tuple[Page, ...] = (
            self.dashboard, self.imports, CompanyPage(ctx), TeamPage(ctx), self.employee,
            *self.risks, FactorsPage(ctx), DynamicsPage(ctx), self.recommendations,
            self.initiatives, self.models, self.reports, self.settings)

    # -- handlers --------------------------------------------------------------------

    def refresh(self, principal: Principal) -> list[Any]:
        """Everything that depends on the user and on the stored surveys."""
        groups = sees_groups(principal)
        surveys = self.ctx.analytics.list_surveys(principal) if groups else []
        latest = surveys[-1].id if surveys else None
        options = self.ctx.analytics.survey_options(principal, latest) if latest else None
        user = c.page(f"Користувач: <b>{c.esc(principal.username)}</b> "
                      f"({ROLE_LABELS[principal.role]})")
        return [
            user, gr.update(visible=bool(surveys)),
            gr.update(visible=bool(surveys) and sees_individuals(principal)),
            gr.update(choices=[(c.survey_label(s), s.id) for s in reversed(surveys)],
                      value=latest),
            *self._selectors(principal, latest, options, None, None), gr.update(value=ANY),
            *(gr.update(visible=p.allowed(principal)) for p in self.pages),
            *(u for p in self.pages for u in p.options(principal, options))]

    def survey_changed(self, principal: Principal, survey_id: int | None,
                       position: str | None, job_level: str | None) -> list[Any]:
        options = (self.ctx.analytics.survey_options(principal, survey_id)
                   if survey_id else None)
        return self._selectors(principal, survey_id, options, position, job_level)

    def _selectors(self, principal: Principal, survey_id: int | None,
                   options: SurveyOptions | None, position: str | None, job_level: str | None
                   ) -> list[Any]:
        """Updates of «compare with», position and job level for the chosen survey."""
        earlier = []
        if survey_id:
            surveys = self.ctx.analytics.list_surveys(principal)
            i = next((n for n, s in enumerate(surveys) if s.id == survey_id), 0)
            earlier = [s for s in surveys[:i] if s.is_demo == surveys[i].is_demo]
        return [
            select([("Попереднє опитування", AUTO_COMPARE),
                    *((c.survey_label(s), s.id) for s in reversed(earlier))]),
            select([("Усі", ANY), *((p, p) for p in (options.positions if options else ()))],
                   position),
            select([("Усі", ANY), *((v.label, v.code) for v in
                                    (options.job_levels if options else ()))], job_level)]

    def render(self, page: Page, principal: Principal, active: str, *values: Any) -> list[Any]:
        """Fill a page, but only while its tab is open."""
        if active != page.key:
            return [gr.skip()] * len(page.outputs)
        selection, inputs = values[:5], values[5:]
        query = self.ctx.query(principal, *selection) if sees_groups(principal) else None
        return page.render_or_empty(principal, query, *inputs)

    def open_profile(self, principal: Principal, event: gr.SelectData, *selection: Any
                     ) -> list[Any]:
        """Click on a row of a risk page: open the profile tab with this employee."""
        employee = self.employee.selected(event)
        query = self.ctx.query(principal, *selection)
        if query is None:
            raise InvalidRequestError(c.NO_DATA)
        # Own filters of the profile page are reset, otherwise the employee might be missing.
        own = (0, ANY, ANY, employee)
        return [gr.update(selected=self.employee.key), self.employee.key, *own,
                *self.employee.render(principal, query, *own)]

    def show_profile(self, principal: Principal, event: gr.SelectData, *selection: Any
                     ) -> list[Any]:
        employee = self.employee.selected(event)
        return [employee, *self.employee.profile(
            principal, self.ctx.query(principal, *selection), employee)]

    def create_initiative(self, principal: Principal, scope: int | None, theme: str | None,
                          *selection: Any) -> list[Any]:
        """Make an initiative from the chosen advice and open it for editing."""
        query = self.ctx.query(principal, *selection)
        created = self.recommendations.create(principal, query, scope, theme)
        assert query is not None  # checked by ``create``
        page = self.initiatives
        gr.Info("Ініціативу створено з поради. Доповніть її дані та збережіть.", title="Готово")
        return [gr.update(selected=page.key), page.key, ALL_TEAMS,
                *page.render(principal, query, ALL_TEAMS, created)]

    def save_initiative(self, principal: Principal, *values: Any) -> list[Any]:
        selection, form = values[:5], values[5:]
        return self.initiatives.save(principal, self.ctx.query(principal, *selection), *form)

    # -- construction ----------------------------------------------------------------

    def build(self) -> gr.Blocks:
        fonts = ["system-ui", "Segoe UI", "sans-serif"]  # local: nothing is loaded from the web
        theme = gr.themes.Default(primary_hue="blue", font=fonts,
                                  font_mono=["Consolas", "monospace"])
        handler = self.ctx.handler
        # api_name=False: handlers are not published as a separate API.
        quiet: dict[str, Any] = {"api_name": False, "show_progress": "minimal"}
        with gr.Blocks(title=TITLE, theme=theme, css=c.CSS, fill_width=True,
                       analytics_enabled=False, delete_cache=CACHE_CLEANUP) as demo:
            with gr.Row(equal_height=True):
                gr.Markdown(f"## {TITLE}")
                user = gr.HTML()
                gr.Button("Вийти", link="/logout", size="sm", scale=0, min_width=100)
            active = gr.State(self.dashboard.key)
            with gr.Row(visible=False) as period_row:
                survey = gr.Dropdown([], label="Період (опитування)", interactive=True)
                compare = gr.Dropdown([], label="Порівняти з", interactive=True)
            with (gr.Accordion("Фільтри респондентів", open=False, visible=False) as slices,
                  gr.Row()):
                position = gr.Dropdown([], label="Посада", interactive=True)
                job_level = gr.Dropdown([], label="Рівень посади", interactive=True)
                tenure = gr.Dropdown(
                    [("Будь-який", ANY), *((v[0], k) for k, v in TENURE_BANDS.items())],
                    value=ANY, label="Стаж", interactive=True)
            selection = [survey, compare, position, job_level, tenure]

            with gr.Tabs(selected=self.dashboard.key) as tabs:
                for page in self.pages:
                    with gr.Tab(page.title, id=page.key,
                                visible=page is self.dashboard) as page.tab:
                        page.build()

            refresh = {"fn": handler(self.refresh), "inputs": None, "outputs": [
                user, period_row, slices, *selection, *(p.tab for p in self.pages),
                *(o for p in self.pages for o in p.option_outputs)], **quiet}
            renders = {p.key: {
                "fn": handler(lambda *args, p=p: self.render(p, *args)),
                "inputs": [active, *selection, *p.inputs], "outputs": p.outputs, **quiet}
                for p in self.pages}

            demo.load(**refresh).success(**renders[self.dashboard.key])
            survey_changed = survey.input(
                handler(self.survey_changed), [survey, position, job_level],
                [compare, position, job_level], **quiet)
            for page in self.pages:
                render = renders[page.key]
                page.tab.select(lambda key=page.key: key, None, active, **quiet).then(**render)
                survey_changed.success(**render)
                own = [x.submit if isinstance(x, gr.Textbox) else x.input for x in page.inputs]
                gr.on([*(x.input for x in (compare, position, job_level, tenure)), *own],
                      **render)

            self._connect_people(tabs, active, selection, quiet)
            self._connect_initiatives(tabs, active, selection, renders[self.initiatives.key],
                                      quiet)
            self._connect_models(renders[self.models.key], quiet)
            self._connect_settings(renders[self.settings.key], quiet)
            self._connect_import(refresh, renders[self.imports.key], quiet)
            self.reports.button.click(
                handler(self.reports.generate), [*self.reports.inputs, *selection],
                self.reports.file, **{**quiet, "show_progress": "full"})
        return demo

    def _connect_people(self, tabs: gr.Tabs, active: gr.State, selection: list[Any],
                        quiet: dict[str, Any]) -> None:
        page = self.employee
        page.people.select(self.ctx.handler(self.show_profile, select=True), selection,
                           [page.employee, *page.profile_outputs], **quiet)
        for risk in self.risks:
            risk.people.select(self.ctx.handler(self.open_profile, select=True), selection,
                               [tabs, active, *page.inputs, *page.outputs], **quiet)

    def _connect_initiatives(self, tabs: gr.Tabs, active: gr.State, selection: list[Any],
                             render: dict[str, Any], quiet: dict[str, Any]) -> None:
        advice, page = self.recommendations, self.initiatives
        advice.button.click(
            self.ctx.handler(self.create_initiative), [advice.scope, advice.theme, *selection],
            [tabs, active, page.team_filter, *page.outputs], **quiet)
        page.save_button.click(self.ctx.handler(self.save_initiative),
                               [*selection, *page.inputs, *page.fields], page.saved_outputs,
                               **quiet).success(**render)

    def _connect_models(self, render: dict[str, Any], quiet: dict[str, Any]) -> None:
        page, handler = self.models, self.ctx.handler
        busy = {**quiet, "show_progress": "full"}
        page.known_button.click(handler(page.save_known), [page.surveys, page.known], None,
                                **quiet).success(**render)
        page.train_button.click(handler(page.train), [page.inputs[0], page.surveys], page.model,
                                **busy).success(**render)
        page.activate_button.click(handler(page.activate), page.model, None,
                                   **quiet).success(**render)
        page.predict_button.click(handler(page.predict), page.model, None,
                                  **busy).success(**render)

    def _connect_settings(self, render: dict[str, Any], quiet: dict[str, Any]) -> None:
        page, handler = self.settings, self.ctx.handler
        page.role.input(lambda role: gr.update(visible=role == Role.MANAGER), page.role,
                        page.teams, **quiet)
        page.save_button.click(handler(page.save), [page.selected, *page.fields], page.selected,
                               **quiet).success(**render)
        page.backup_button.click(handler(page.create_backup), None,
                                 [page.backups, page.backup_button],
                                 **{**quiet, "show_progress": "full"})
        gr.on([page.journal_tab.select, *(x.input for x in page.journal_inputs)],
              handler(page.show_journal), page.journal_inputs, page.journal, **quiet)

    def _connect_import(self, refresh: dict[str, Any], render: dict[str, Any],
                        quiet: dict[str, Any]) -> None:
        page, handler = self.imports, self.ctx.handler
        busy = {**quiet, "show_progress": "full"}
        page.file.upload(handler(page.preview), [page.file, page.kind], page.preview_outputs,
                         **busy)
        page.policy.change(
            lambda policy: gr.update(visible=policy == "replace", value=False), page.policy,
            page.confirm_replace, **quiet)
        page.report_button.click(handler(page.export), [page.preview_state, page.report_format],
                                 page.report_file, **busy)
        page.commit_button.click(
            handler(page.commit), [page.preview_state, *page.confirmations], page.commit_outputs,
            **busy).success(**refresh).success(**render)


def build_app(ctx: AppContext) -> gr.Blocks:
    return AppLayout(ctx).build()
