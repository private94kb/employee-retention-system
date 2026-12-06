"""Initialise the databases and create demo users: ``uv run python -m people_analytics.db.seed``.

Creates (if missing) the methodology version from settings, the DEMO teams and three users:

* ``hr_demo`` — HR, all teams;
* ``manager_demo`` — Manager of «Маркетинг» and the small «Юридичний відділ» (4 people, to
  check that small groups are suppressed);
* ``admin_demo`` — Admin, no access to answers and no ``VIEW_IDENTITY``.

Passwords come from ``PA_DEMO_*_PASSWORD``; if empty, a random password is generated and
printed once. Passwords are never written to files or to the audit log. Existing users are
left untouched unless ``--reset-passwords`` is given.
"""

from __future__ import annotations

import argparse
import secrets
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import SecretStr
from sqlalchemy.orm import Session

from people_analytics.db.base import Role
from people_analytics.db.repositories import MethodologyRepository, TeamRepository, UserRepository
from people_analytics.db.session import init_database, session_scope
from people_analytics.methodology import load_methodology
from people_analytics.security import audit
from people_analytics.security.auth import hash_password
from people_analytics.settings import Settings, get_settings

MANAGER_DEMO_TEAMS = ("Маркетинг", "Юридичний відділ")


@dataclass(frozen=True)
class DemoUserSpec:
    username: str
    role: Role
    teams: tuple[str, ...] = ()


DEMO_USERS = (
    DemoUserSpec("hr_demo", Role.HR),
    DemoUserSpec("manager_demo", Role.MANAGER, MANAGER_DEMO_TEAMS),
    DemoUserSpec("admin_demo", Role.ADMIN),
)


@dataclass(frozen=True)
class SeedResult:
    created: tuple[str, ...]
    reset: tuple[str, ...]
    skipped: tuple[str, ...]
    generated_passwords: dict[str, str]  # only for passwords generated in this run


def _configured_password(settings: Settings, role: Role) -> str | None:
    value: SecretStr | None = getattr(settings, f"demo_{role.value}_password")
    if value is None:
        return None
    text = value.get_secret_value().strip()
    return text or None


def demo_team_names() -> tuple[str, ...]:
    from people_analytics.demo.synthetic import TEAMS

    return tuple(t.name for t in TEAMS)


def seed_demo(
    session: Session,
    settings: Settings,
    *,
    reset_passwords: bool = False,
    hasher: Callable[[str], str] = hash_password,
) -> SeedResult:
    methodology = load_methodology(settings.methodology_path)
    MethodologyRepository(session).register(
        methodology, settings.methodology_path.read_text(encoding="utf-8")
    )
    teams_repo = TeamRepository(session)
    teams = {name: teams_repo.get_or_create(name) for name in demo_team_names()}

    users = UserRepository(session)
    created, reset, skipped = [], [], []
    generated: dict[str, str] = {}
    for spec in DEMO_USERS:
        existing = users.get_by_username(spec.username)
        if existing is not None and not reset_passwords:
            skipped.append(spec.username)
            continue
        password = _configured_password(settings, spec.role)
        if password is None:
            password = secrets.token_urlsafe(12)
            generated[spec.username] = password
        password_hash = hasher(password)
        if existing is None:
            user = users.create(spec.username, password_hash, spec.role,
                                teams=[teams[name] for name in spec.teams])
            created.append(spec.username)
            action = audit.AuditAction.USER_CREATE
        else:
            user = existing
            user.password_hash = password_hash
            reset.append(spec.username)
            action = audit.AuditAction.USER_UPDATE
        audit.record(session, action, target_type="user", target_id=user.id,
                     details={"username": user.username, "role": spec.role,
                              "teams": list(spec.teams), "source": "seed"})
    return SeedResult(tuple(created), tuple(reset), tuple(skipped), generated)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Створити БД і демо-користувачів.")
    parser.add_argument("--reset-passwords", action="store_true",
                        help="задати нові паролі наявним демо-користувачам")
    args = parser.parse_args(argv)

    settings = get_settings()
    db = init_database(settings)
    with session_scope(db.session_factory) as session:
        result = seed_demo(session, settings, reset_passwords=args.reset_passwords)
    db.dispose()

    print(f"База даних: {settings.database_path}")
    print(f"Таблиця відповідності (окремо): {settings.identity_database_path}")
    for name in result.created:
        print(f"Створено користувача: {name}")
    for name in result.reset:
        print(f"Оновлено пароль: {name}")
    for name in result.skipped:
        print(f"Уже існує (пароль не змінено): {name}")
    if result.generated_passwords:
        print("\nЗгенеровані паролі показуються ОДИН раз — збережіть їх:")
        for name, password in result.generated_passwords.items():
            print(f"  {name}: {password}")


if __name__ == "__main__":
    main()
