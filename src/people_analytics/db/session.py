"""Engines, sessions and database initialisation.

The analytical database schema is managed by Alembic (``db/migrations``). The identity database
holds a single table and is created with ``create_all``; it is a separate file so that the
analytical data can be shared or backed up without the pseudonym ↔ person mapping.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from people_analytics.db.base import IdentityBase
from people_analytics.settings import Settings, get_settings

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def sqlite_url(path: Path | str) -> str:
    return f"sqlite:///{Path(path).as_posix()}"


def _enable_sqlite_pragmas(dbapi_connection, _record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def create_db_engine(url: str) -> Engine:
    """SQLAlchemy engine; for SQLite foreign keys are enforced on every connection."""
    # hide_parameters: SQL errors must not carry answers into tracebacks and logs (TZ §17.2).
    engine = create_engine(url, hide_parameters=True)
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _enable_sqlite_pragmas)
    return engine


def alembic_config(url: str):
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def upgrade_database(url: str, revision: str = "head") -> None:
    from alembic import command

    command.upgrade(alembic_config(url), revision)


@dataclass
class Database:
    engine: Engine
    session_factory: sessionmaker[Session]
    identity_engine: Engine
    identity_session_factory: sessionmaker[Session]

    def dispose(self) -> None:
        self.engine.dispose()
        self.identity_engine.dispose()


def init_database(
    settings: Settings | None = None,
    *,
    url: str | None = None,
    identity_url: str | None = None,
) -> Database:
    """Create/upgrade both databases and return their session factories.

    By default the files live in ``settings.database_dir`` (``people_analytics.db`` and
    ``identity.db``). Explicit URLs are used by tests.
    """
    settings = settings or get_settings()
    if url is None or identity_url is None:
        settings.database_dir.mkdir(parents=True, exist_ok=True)
    url = url or sqlite_url(settings.database_path)
    identity_url = identity_url or sqlite_url(settings.identity_database_path)

    upgrade_database(url)
    engine = create_db_engine(url)
    identity_engine = create_db_engine(identity_url)
    IdentityBase.metadata.create_all(identity_engine)
    return Database(
        engine=engine,
        session_factory=sessionmaker(engine, expire_on_commit=False),
        identity_engine=identity_engine,
        identity_session_factory=sessionmaker(identity_engine, expire_on_commit=False),
    )


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Transactional scope: commit on success, rollback on any exception."""
    session = factory()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
