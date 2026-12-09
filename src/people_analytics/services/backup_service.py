"""Encrypted backups of both databases and the model files (TZ §16.6, §17.2).

A backup is one Fernet-encrypted ZIP. It is put together in memory, so no readable copy of the
data is left on the disk. The secrets from ``.env`` are not inside: whoever finds the file must
not find the key next to it.

Restoring replaces whole folders, which also removes the journal files of SQLite. The replaced
folders are moved to ``data/backups/before_restore_*`` and never deleted by the program.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import re
import shutil
import sqlite3
import uuid
import zipfile
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from alembic.script import ScriptDirectory
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import sessionmaker

from people_analytics.app_lock import data_lock
from people_analytics.db.session import (
    alembic_config,
    create_db_engine,
    session_scope,
    sqlite_url,
    upgrade_database,
)
from people_analytics.security import audit
from people_analytics.security.access_control import Permission, Principal, require
from people_analytics.services.analytics_service import AnalyticsService, InvalidRequestError
from people_analytics.settings import Settings

FORMAT = 1
SUFFIX = ".pabackup"
MANIFEST = "manifest.json"
MAIN_DB, IDENTITY_DB = "database/people_analytics.db", "database/identity.db"
DATABASES = {MAIN_DB, IDENTITY_DB}
_MODEL_NAME = re.compile(r"models/[\w-]+\.joblib", re.ASCII)
COUNTED = {"employees": "працівників", "surveys": "опитувань", "submissions": "анкет",
           "users": "користувачів"}

NO_KEY = ("Не задано PA_BACKUP_KEY, або ключ має неправильний формат. Створіть ключ командою "
          "«uv run python -m people_analytics.backup new-key», додайте його в .env і "
          "перезапустіть застосунок.")
DAMAGED = "Вміст копії пошкоджено."


class BackupError(InvalidRequestError):
    """The message is safe to show: it never quotes data or keys."""


@dataclass(frozen=True)
class BackupContent:
    manifest: Mapping[str, Any]
    files: Mapping[str, bytes]


@dataclass(frozen=True)
class RestoreResult:
    previous: Path | None  # where the replaced data are now
    other_secret: bool  # the pseudonymisation secret differs from the one of the backup


@dataclass(frozen=True)
class BackupFile:
    name: str
    size: int
    created_at: datetime  # local time


@dataclass(frozen=True)
class BackupState:
    backups: tuple[BackupFile, ...]
    key_ready: bool
    unencrypted: tuple[str, ...]  # anything else in the folder


# --------------------------------------------------------------------------- creating


def create_backup(settings: Settings) -> Path:
    fernet = _fernet(settings)
    try:
        # The databases first: a model file is written before the row that refers to it.
        files = {MAIN_DB: _snapshot(settings.database_path),
                 IDENTITY_DB: _snapshot(settings.identity_database_path)}
        files |= {f"models/{p.name}": p.read_bytes()
                  for p in sorted(settings.models_dir.glob("*.joblib"))}
        manifest = {
            "format": FORMAT, "created_at": datetime.now().astimezone().isoformat("T", "seconds"),
            "revision": _revision(files[MAIN_DB]), "counts": _counts(files[MAIN_DB]),
            "secret_mark": _secret_mark(settings),
            "files": {n: hashlib.sha256(c).hexdigest() for n, c in files.items()}}
    except (sqlite3.Error, OSError):
        raise BackupError("Не вдалося прочитати базу даних або файли моделей. Копію не "
                          "створено.") from None
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False))
        for name, content in files.items():
            archive.writestr(name, content)
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
    path = settings.backups_dir / f"backup_{stamp}{SUFFIX}"
    part = path.with_suffix(".part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(fernet.encrypt(buffer.getvalue()))
        read_backup(settings, part)  # what is on the disk can really be used
        part.replace(path)
    except OSError:
        raise BackupError("Не вдалося записати файл копії. Перевірте вільне місце на "
                          "диску.") from None
    finally:
        part.unlink(missing_ok=True)
    return path


def _snapshot(path: Path) -> bytes:
    """Committed state of a database that may be in use."""
    with (closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as source,
          closing(sqlite3.connect(":memory:")) as copy):
        source.backup(copy)
        return copy.serialize()


# --------------------------------------------------------------------------- reading


def read_backup(settings: Settings, path: Path) -> BackupContent:
    """Decrypt and check everything; raises ``BackupError`` if the backup cannot be used."""
    fernet = _fernet(settings)
    try:
        with zipfile.ZipFile(io.BytesIO(fernet.decrypt(path.read_bytes()))) as archive:
            files = {n: archive.read(n) for n in archive.namelist()}
        manifest = json.loads(files.pop(MANIFEST))
        if manifest["format"] != FORMAT:
            raise BackupError("Копію створено іншою версією системи.")
        hashes = {n: hashlib.sha256(c).hexdigest() for n, c in files.items()}
        if (hashes != manifest["files"] or not files.keys() >= DATABASES
                or not all(map(_MODEL_NAME.fullmatch, files.keys() - DATABASES))):
            raise BackupError(DAMAGED)
        for name in DATABASES:
            _check_database(files[name])
        if _revision(files[MAIN_DB]) not in _known_revisions():
            raise BackupError("Копію створено новішою версією системи. Спершу оновіть код.")
    except BackupError:
        raise
    except InvalidToken:
        raise BackupError("Копію не вдалося розшифрувати: файл пошкоджено або PA_BACKUP_KEY не "
                          "той, яким її створено.") from None
    except OSError:
        raise BackupError("Файл копії не знайдено або не вдалося прочитати.") from None
    except (sqlite3.Error, zipfile.BadZipFile, ValueError, KeyError, TypeError):
        raise BackupError(DAMAGED) from None
    return BackupContent(manifest, files)


def _open(content: bytes) -> closing[sqlite3.Connection]:
    connection = sqlite3.connect(":memory:")
    connection.deserialize(content)
    return closing(connection)


def _check_database(content: bytes) -> None:
    with _open(content) as db:
        if (db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchone()):
            raise BackupError("База даних у копії пошкоджена.")


def _revision(content: bytes) -> str:
    with _open(content) as db:
        return db.execute("SELECT version_num FROM alembic_version").fetchone()[0]


def _counts(content: bytes) -> dict[str, int]:
    with _open(content) as db:
        return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for table in COUNTED}


def _known_revisions() -> set[str]:
    scripts = ScriptDirectory.from_config(alembic_config("sqlite://"))
    return {s.revision for s in scripts.walk_revisions()}


# --------------------------------------------------------------------------- restoring


def restore_backup(settings: Settings, path: Path) -> RestoreResult:
    """Replace the data with the backup. The app must not be running."""
    content = read_backup(settings, path)
    with data_lock(settings):
        stamp = f"{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
        staged = settings.backups_dir / f"restoring_{stamp}"
        previous = settings.backups_dir / f"before_restore_{stamp}"
        try:
            _stage(content, staged, path.name)
            replaced = _swap(settings, staged, previous)
        finally:
            shutil.rmtree(staged, ignore_errors=True)
    return RestoreResult(previous if replaced else None,
                         content.manifest.get("secret_mark") != _secret_mark(settings))


def _stage(content: BackupContent, folder: Path, source: str) -> None:
    """Unpack, bring the schema up to date and make the journal entry before anything is moved."""
    try:
        for name in ("database", "models"):
            (folder / name).mkdir(parents=True)
        for name, data in content.files.items():
            (folder / name).write_bytes(data)
    except OSError:
        raise BackupError("Не вдалося розпакувати копію. Перевірте вільне місце на диску. Дані "
                          "не змінено.") from None
    url = sqlite_url(folder / MAIN_DB)
    upgrade_database(url)
    engine = create_db_engine(url)
    try:
        with session_scope(sessionmaker(engine)) as session:
            audit.record(session, audit.AuditAction.BACKUP, target_type="backup",
                         target_id=source, details={"operation": "restore", "source": "cli"})
    finally:
        engine.dispose()


def move(source: Path, target: Path) -> None:
    source.rename(target)


def _swap(settings: Settings, staged: Path, previous: Path) -> bool:
    """Whether there was something to replace. On failure the old folders are put back."""
    current = {"database": settings.database_dir, "models": settings.models_dir}
    old = [(folder, previous / name) for name, folder in current.items() if folder.exists()]
    new = [(staged / name, folder) for name, folder in current.items()]
    done: list[tuple[Path, Path]] = []
    try:
        previous.mkdir(parents=True)
        for source, target in [*old, *new]:
            move(source, target)
            done.append((source, target))
    except OSError:
        try:
            for source, target in reversed(done):
                target.rename(source)
            previous.rmdir()
        except OSError:
            raise BackupError(f"Відновлення перервано. Попередні дані лежать у {previous}: "
                              "поверніть теки database і models вручну.") from None
        raise BackupError("Не вдалося замінити файли: можливо, їх використовує інша програма. "
                          "Попередні дані на місці.") from None
    if not old:
        previous.rmdir()
    return bool(old)


# --------------------------------------------------------------------------- keys and files


def _fernet(settings: Settings) -> Fernet:
    key = settings.backup_key.get_secret_value().strip() if settings.backup_key else ""
    try:
        return Fernet(key)
    except ValueError:
        raise BackupError(NO_KEY) from None


def _secret_mark(settings: Settings) -> str:
    """Tells whether two secrets are the same without storing the secret."""
    secret = settings.pseudonym_secret.get_secret_value().encode()
    return hmac.new(secret, b"people-analytics backup", hashlib.sha256).hexdigest()[:16]


def list_backups(settings: Settings) -> list[BackupFile]:
    """Newest first."""
    found = [(p.name, p.stat()) for p in settings.backups_dir.glob(f"*{SUFFIX}")]
    return sorted((BackupFile(name, s.st_size, datetime.fromtimestamp(s.st_mtime))
                   for name, s in found), key=lambda b: (b.created_at, b.name), reverse=True)


# --------------------------------------------------------------------------- for the interface


class BackupService:
    """Creating backups from the app. Restoring is only possible from the command line."""

    def __init__(self, analytics: AnalyticsService):
        self.analytics = analytics
        self.settings = analytics.settings

    def state(self, principal: Principal) -> BackupState:
        self._authorize(principal, "backups")
        try:
            _fernet(self.settings)
            ready = True
        except BackupError:
            ready = False
        folder = self.settings.backups_dir
        others = [p.name for p in folder.iterdir() if p.suffix not in (SUFFIX, ".part")
                  ] if folder.exists() else []
        return BackupState(tuple(list_backups(self.settings)), ready, tuple(sorted(others)))

    def create(self, principal: Principal) -> str:
        """Name of the new file."""
        self._authorize(principal, "backup_create")
        try:
            name = create_backup(self.settings).name
        except BackupError:
            self._journal(principal, None)
            raise
        self._journal(principal, name)
        return name

    def _authorize(self, principal: Principal, operation: str) -> None:
        with self.analytics.access(principal, operation):
            require(principal, Permission.MANAGE_BACKUPS)

    def _journal(self, principal: Principal, name: str | None) -> None:
        with session_scope(self.analytics.session_factory) as session:
            audit.record_for(session, principal, audit.AuditAction.BACKUP,
                             success=name is not None, target_type="backup", target_id=name,
                             details={"operation": "create"})
