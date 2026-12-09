"""Backups from the command line: ``uv run python -m people_analytics.backup <command>``.

``new-key`` · ``create`` · ``list`` · ``verify FILE`` · ``restore FILE``
"""

from __future__ import annotations

import argparse
from pathlib import Path

from cryptography.fernet import Fernet

from people_analytics.app_lock import DataInUseError
from people_analytics.services.backup_service import (
    COUNTED,
    DATABASES,
    BackupError,
    create_backup,
    list_backups,
    read_backup,
    restore_backup,
)
from people_analytics.settings import Settings, get_settings

OTHER_SECRET = ("УВАГА: PA_PSEUDONYM_SECRET не той, що був під час створення копії. Поверніть "
                "старий секрет у .env до наступного імпорту, інакше нові анкети не зв'яжуться з "
                "наявними працівниками.")


def _path(settings: Settings, name: str) -> Path:
    """A bare file name means a file in ``data/backups``."""
    path = Path(name)
    return settings.backups_dir / path if not path.exists() and path.name == name else path


def _verify(settings: Settings, path: Path) -> None:
    manifest = read_backup(settings, path).manifest
    counts = ", ".join(f"{COUNTED[k]}: {v}" for k, v in manifest["counts"].items())
    print(f"Копія придатна. Створено {manifest['created_at']}; {counts}; "
          f"моделей: {len(manifest['files']) - len(DATABASES)}.")


def _restore(settings: Settings, path: Path, confirmed: bool) -> bool:
    _verify(settings, path)
    print("Відновлення замінить усі поточні дані, зокрема користувачів і паролі.")
    if not confirmed and input("Продовжити? Введіть «так»: ").strip().casefold() != "так":
        print("Скасовано, дані не змінено.")
        return False
    result = restore_backup(settings, path)
    print("Дані відновлено.")
    if result.previous:
        print(f"Попередні дані (незашифровані): {result.previous}\n"
              "Видаліть цю теку, коли переконаєтеся, що все гаразд.")
    if result.other_secret:
        print(OTHER_SECRET)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="people_analytics.backup",
                                     description="Резервні копії баз даних і моделей.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("new-key", help="створити ключ шифрування для .env")
    commands.add_parser("create", help="створити копію")
    commands.add_parser("list", help="показати наявні копії")
    commands.add_parser("verify", help="перевірити копію").add_argument("file")
    restore = commands.add_parser("restore", help="відновити дані (застосунок має бути зупинено)")
    restore.add_argument("file")
    restore.add_argument("--yes", action="store_true", help="не питати підтвердження")
    args = parser.parse_args(argv)

    if args.command == "new-key":
        print(f"PA_BACKUP_KEY={Fernet.generate_key().decode()}\n"
              "Додайте цей рядок у .env і збережіть ключ окремо від копій: без нього їх не "
              "відкрити.")
        return 0
    settings = get_settings()
    try:
        if args.command == "create":
            print(f"Створено: {create_backup(settings)}")
        elif args.command == "list":
            found = list_backups(settings)
            for item in found:
                print(f"{item.created_at:%d.%m.%Y %H:%M}  {item.size / 1e6:.1f} МБ  {item.name}")
            if not found:
                print(f"Копій немає: {settings.backups_dir}")
        elif args.command == "verify":
            _verify(settings, _path(settings, args.file))
        elif not _restore(settings, _path(settings, args.file), args.yes):
            return 1
    except (BackupError, DataInUseError) as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
