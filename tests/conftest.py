"""Shared fixtures: isolated settings and freshly migrated databases in a temp directory."""

from __future__ import annotations

from functools import partial

import pytest

from people_analytics.db.session import init_database
from people_analytics.security.auth import hash_password
from people_analytics.settings import Settings

# Minimal bcrypt cost in tests: same algorithm, ~100× faster than the production cost.
fast_hash = partial(hash_password, rounds=4)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data")


@pytest.fixture
def db(settings):
    database = init_database(settings)
    yield database
    database.dispose()


def _test_session(factory):
    # Not committed at teardown: tests that provoke IntegrityError leave the session failed.
    s = factory()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


@pytest.fixture
def session(db):
    yield from _test_session(db.session_factory)


@pytest.fixture
def identity_session(db):
    yield from _test_session(db.identity_session_factory)
