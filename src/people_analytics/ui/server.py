"""Start-up of the local web server: databases, log, private cache, security headers."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
from logging.handlers import RotatingFileHandler
from typing import Any

import gradio as gr
from starlette.middleware import Middleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from people_analytics.app_lock import DataInUseError, data_lock
from people_analytics.db.repositories import UserRepository
from people_analytics.db.session import Database, init_database
from people_analytics.security.auth import make_gradio_auth
from people_analytics.services.nlp_service import analyze_missing
from people_analytics.settings import Settings, get_settings
from people_analytics.ui.context import AppContext
from people_analytics.ui.layout import TITLE, build_app

HOST = "127.0.0.1"  # this computer only
# Gradio's page refers to a public CDN; the policy keeps the browser from contacting any other
# server (TZ §16.5). Inline scripts and eval are required by Gradio and Plotly themselves.
CONTENT_POLICY = ("default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:; "
                  "frame-ancestors 'none'; object-src 'none'; base-uri 'self'")
# Gradio takes the language of its own labels and the colour theme from the browser. The interface
# is Ukrainian (TZ §17.3) and the status colours are chosen for a light background. This has to run
# before Gradio's scripts and on the login page too, hence not ``gr.Blocks(head=...)``.
PAGE_SETUP = b"""<head><script>
Object.defineProperty(navigator, "language", {get: () => "uk"});
Object.defineProperty(navigator, "languages", {get: () => ["uk"]});
{ const url = new URL(location.href);
  if (url.searchParams.get("__theme") !== "light") {
    url.searchParams.set("__theme", "light"); history.replaceState(null, "", url); } }
</script><style>body { background: #fff !important; color-scheme: light; }</style>"""
HEADERS = [(b"content-security-policy", CONTENT_POLICY.encode()),
           (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"same-origin")]


class PageMiddleware:
    """Security headers for every response and ``PAGE_SETUP`` for the HTML page."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start: Message | None = None  # held back until the length of the page is known
        body = b""

        async def send_changed(message: Message) -> None:
            nonlocal start, body
            if message["type"] == "http.response.start":
                headers = [*message.get("headers", []), *HEADERS]
                message = {**message, "headers": headers}
                if scope["path"] == "/" and scope["method"] == "GET" and any(
                        k.lower() == b"content-type" and v.startswith(b"text/html")
                        for k, v in headers):
                    start = message
                    return
            elif start is not None:
                body += message.get("body", b"")
                if message.get("more_body"):
                    return
                body = body.replace(b"<head>", PAGE_SETUP, 1)
                await send({**start, "headers": [
                    *((k, v) for k, v in start["headers"] if k.lower() != b"content-length"),
                    (b"content-length", str(len(body)).encode())]})
                message = {"type": "http.response.body", "body": body}
            await send(message)

        await self.app(scope, receive, send_changed)


def prepare_cache(settings: Settings) -> None:
    """Private folder for uploads instead of the shared system one, emptied at every start.

    A crash could leave an uploaded file with source employee ids there.
    """
    folder = settings.upload_cache_dir
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    os.environ["GRADIO_TEMP_DIR"] = str(folder)
    os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"


def configure_log(settings: Settings) -> None:
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(settings.logs_dir / "app.log", maxBytes=1_000_000,
                                  backupCount=3, encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger("people_analytics").addHandler(handler)


def create_app(settings: Settings) -> tuple[gr.Blocks, Database]:
    prepare_cache(settings)
    db = init_database(settings)
    analyze_missing(db.session_factory)  # texts imported before this module existed
    ctx = AppContext(db, settings)
    ctx.imports.purge_expired_files()
    return build_app(ctx), db


def launch_options(settings: Settings, db: Database) -> dict[str, Any]:
    return {
        "auth": make_gradio_auth(db.session_factory), "auth_message": TITLE,
        "server_name": HOST, "share": False, "show_api": False, "ssr_mode": False,
        "max_file_size": settings.max_upload_mb * 1024 * 1024,
        "blocked_paths": [str(p) for p in (
            settings.database_dir, settings.imports_dir, settings.exports_dir,
            settings.backups_dir, settings.models_dir, settings.logs_dir)],
        "app_kwargs": {"middleware": [Middleware(PageMiddleware)]},
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--open", action="store_true", help="відкрити браузер")
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_log(settings)
    try:
        with data_lock(settings):  # before the cache of a running app is emptied
            _serve(settings, args.port, args.open)
    except DataInUseError as exc:
        raise SystemExit(str(exc)) from None


def _serve(settings: Settings, port: int, open_browser: bool) -> None:
    demo, db = create_app(settings)
    try:
        with db.session_factory() as session:
            if not UserRepository(session).list_all():
                print("Користувачів ще немає. Створіть їх: "
                      "uv run python -m people_analytics.db.seed")
        demo.launch(server_port=port, inbrowser=open_browser, **launch_options(settings, db))
    finally:
        db.dispose()
