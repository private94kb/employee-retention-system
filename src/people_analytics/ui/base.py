"""A page = one tab. ``render`` takes a ``Principal`` and plain values, not a web request."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import gradio as gr

from people_analytics.security.access_control import Principal
from people_analytics.services.analytics_service import SurveyOptions
from people_analytics.ui.components import NO_DATA, banner, page
from people_analytics.ui.context import ORGANIZATION, AppContext, Query, sees_organization

NO_TEAMS = "Вам ще не призначено жодної команди. Зверніться до адміністратора."


class Page:
    key: str
    title: str

    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self.tab: gr.Tab
        self.inputs: list[Any] = []  # own controls; a change renders the page again
        self.outputs: list[Any] = []
        self.option_outputs: list[Any] = []  # selectors filled from ``SurveyOptions``

    def allowed(self, principal: Principal) -> bool:
        """Whether the tab is shown. Not a protection: services check the rights themselves."""
        raise NotImplementedError

    def build(self) -> None:
        """Create the components inside the tab."""
        raise NotImplementedError

    def render(self, principal: Principal, query: Query, *inputs: Any) -> list[Any]:
        """Values of ``outputs``."""
        raise NotImplementedError

    def options(self, principal: Principal, options: SurveyOptions | None) -> list[Any]:
        """Updates of ``option_outputs``."""
        return []

    def render_or_empty(self, principal: Principal, query: Query | None, *inputs: Any
                        ) -> list[Any]:
        return self.empty(NO_DATA) if query is None else self.render(principal, query, *inputs)

    def empty(self, message: str) -> list[Any]:
        """A message in the first output; the others are hidden."""
        return [page(banner(message)), *[hidden()] * (len(self.outputs) - 1)]


def hidden() -> Any:
    return gr.update(visible=False, value=None)


def shown(value: Any) -> Any:
    return gr.update(visible=True, value=value)


def publish(name: str, content: bytes) -> Path:
    """File for download: in the cache, under an unguessable folder, deleted in about an hour.

    ``data/exports`` itself is never served.
    """
    folder = Path(gr.utils.get_upload_folder()) / uuid.uuid4().hex
    folder.mkdir(parents=True)
    path = folder / name
    path.write_bytes(content)
    return path


def select(choices: list[tuple[str, Any]], value: Any = None) -> Any:
    """Dropdown update that keeps ``value`` if it is still offered, otherwise takes the first."""
    values = [v for _, v in choices]
    return gr.update(choices=choices,
                     value=value if value in values else values[0] if values else None)


class ScopePage(Page):
    """A page about the organisation or one team."""

    with_organization = True

    def build_scope(self) -> None:
        self.scope = gr.Dropdown([], label="Команда", interactive=True)
        self.inputs.append(self.scope)
        self.option_outputs.append(self.scope)

    def options(self, principal: Principal, options: SurveyOptions | None) -> list[Any]:
        choices = [(t.name, t.id) for t in options.teams] if options else []
        if self.with_organization and sees_organization(principal):
            choices.insert(0, ("Уся організація", ORGANIZATION))
        return [select(choices)]

    def scope_title(self, principal: Principal, query: Query, scope: int) -> str:
        if scope == ORGANIZATION:
            return "Уся організація"
        teams = self.ctx.analytics.survey_options(principal, query.survey.id).teams
        return next((f"Команда «{t.name}»" for t in teams if t.id == scope), "Команда")

    def render_or_empty(self, principal: Principal, query: Query | None, *inputs: Any
                        ) -> list[Any]:
        if query is not None and inputs[0] is None:
            return self.empty(NO_TEAMS)
        return super().render_or_empty(principal, query, *inputs)
