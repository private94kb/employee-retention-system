"""Alembic environment for the analytical database (identity.db is not migrated here)."""

from __future__ import annotations

from alembic import context

from people_analytics.db import models  # noqa: F401  (registers tables on Base.metadata)
from people_analytics.db.base import Base
from people_analytics.db.session import create_db_engine, sqlite_url
from people_analytics.settings import get_settings

config = context.config
target_metadata = Base.metadata


def _url() -> str:
    url = config.get_main_option("sqlalchemy.url")
    if url:
        return url
    settings = get_settings()
    settings.database_dir.mkdir(parents=True, exist_ok=True)
    return sqlite_url(settings.database_path)


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_db_engine(_url())
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,  # SQLite needs batch mode for ALTER TABLE
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
