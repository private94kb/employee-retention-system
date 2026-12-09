"""Stage 9: encrypted backups and restoring them (TZ §16.6, §17.2, §23)."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import select, text

from people_analytics import backup as cli
from people_analytics.app_lock import DataInUseError, data_lock
from people_analytics.db.base import Role
from people_analytics.db.models import AuditLog, IdentityMap, Team
from people_analytics.db.repositories import UserRepository
from people_analytics.db.session import init_database, session_scope
from people_analytics.security.access_control import PermissionDenied, Principal
from people_analytics.services import backup_service as backups
from people_analytics.services.analytics_service import AnalyticsService
from people_analytics.services.backup_service import BackupError, BackupService


@pytest.fixture
def settings(settings):
    settings.backup_key = SecretStr(Fernet.generate_key().decode())
    settings.pseudonym_secret = SecretStr("p" * 40)
    return settings


@pytest.fixture
def filled(db, settings):
    """A database with one team, one identity and one model file."""
    with session_scope(db.session_factory) as session:
        session.add(Team(name="Стара команда"))
    with session_scope(db.identity_session_factory) as session:
        session.add(IdentityMap(pseudonymous_id="E-1", full_name="Тестова Особа"))
    settings.models_dir.mkdir(parents=True)
    (settings.models_dir / "attrition-1.joblib").write_bytes(b"model")
    return db


def team_names(settings):
    db = init_database(settings)
    try:
        with db.session_factory() as session:
            return set(session.scalars(select(Team.name)))
    finally:
        db.dispose()


def change_everything(db, settings):
    with session_scope(db.session_factory) as session:
        session.add(Team(name="Нова команда"))
    (settings.models_dir / "attrition-1.joblib").write_bytes(b"changed")
    (settings.models_dir / "later.joblib").write_bytes(b"later")


def repack(path, key, change):
    """The same backup with changed content, encrypted with the right key."""
    fernet = Fernet(key.get_secret_value())
    with zipfile.ZipFile(io.BytesIO(fernet.decrypt(path.read_bytes()))) as archive:
        files = {n: archive.read(n) for n in archive.namelist()}
    change(files)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    path.write_bytes(fernet.encrypt(buffer.getvalue()))


def test_round_trip(filled, settings):
    path = backups.create_backup(settings)
    change_everything(filled, settings)
    filled.dispose()
    result = backups.restore_backup(settings, path)

    assert team_names(settings) == {"Стара команда"}
    assert [p.name for p in settings.models_dir.iterdir()] == ["attrition-1.joblib"]
    assert (settings.models_dir / "attrition-1.joblib").read_bytes() == b"model"
    db = init_database(settings)
    with db.identity_session_factory() as session:
        assert session.scalars(select(IdentityMap.full_name)).one() == "Тестова Особа"
    with db.session_factory() as session:
        entry = session.scalars(select(AuditLog).where(AuditLog.action == "backup")).one()
        assert entry.details["operation"] == "restore"
    db.dispose()
    # The replaced state is kept, not deleted.
    assert (result.previous / "models" / "later.joblib").exists()
    assert (result.previous / "database" / "people_analytics.db").exists()
    assert not result.other_secret


def test_backup_is_encrypted_and_leaves_no_plain_copies(filled, settings):
    path = backups.create_backup(settings)
    content = path.read_bytes()
    assert b"SQLite format" not in content and b"PK\x03\x04" not in content
    assert [p.name for p in settings.backups_dir.iterdir()] == [path.name]


def test_backup_during_an_open_transaction_has_only_committed_data(filled, settings):
    with filled.session_factory() as session:
        session.add(Team(name="Незбережена"))
        session.flush()
        path = backups.create_backup(settings)
        session.rollback()
    filled.dispose()
    backups.restore_backup(settings, path)
    assert team_names(settings) == {"Стара команда"}


@pytest.mark.parametrize("key", [None, "", "not-a-key"])
def test_key_is_required(filled, settings, key):
    settings.backup_key = None if key is None else SecretStr(key)
    with pytest.raises(BackupError, match="PA_BACKUP_KEY"):
        backups.create_backup(settings)
    assert not settings.backups_dir.exists() or not list(settings.backups_dir.iterdir())


def test_wrong_key_and_damaged_file(filled, settings, tmp_path):
    path = backups.create_backup(settings)
    broken = tmp_path / "broken.pabackup"
    broken.write_bytes(path.read_bytes()[:-50])
    missing = tmp_path / "missing.pabackup"
    good = settings.backup_key
    for target, key in ((broken, good), (missing, good),
                        (path, SecretStr(Fernet.generate_key().decode()))):
        settings.backup_key = key
        with pytest.raises(BackupError):
            backups.restore_backup(settings, target)
    filled.dispose()
    assert team_names(settings) == {"Стара команда"}


def outside(files):
    files["../evil.joblib"] = b"x"


def damaged_database(files):
    files["database/people_analytics.db"] = files["database/people_analytics.db"][:4096] + b"x"


def no_database(files):
    del files["database/identity.db"]


def newer_schema(files):
    import hashlib
    import sqlite3

    name = "database/people_analytics.db"
    connection = sqlite3.connect(":memory:")
    connection.deserialize(files[name])
    connection.execute("UPDATE alembic_version SET version_num = '9999'")
    connection.commit()
    files[name] = connection.serialize()
    manifest = json.loads(files["manifest.json"])
    manifest["files"][name] = hashlib.sha256(files[name]).hexdigest()
    files["manifest.json"] = json.dumps(manifest)


def newer_format(files):
    manifest = json.loads(files["manifest.json"])
    files["manifest.json"] = json.dumps({**manifest, "format": 99})


@pytest.mark.parametrize("change", [outside, damaged_database, no_database, newer_schema,
                                    newer_format])
def test_unusable_content_changes_nothing(filled, settings, change):
    path = backups.create_backup(settings)
    repack(path, settings.backup_key, change)
    filled.dispose()
    with pytest.raises(BackupError):
        backups.restore_backup(settings, path)
    assert team_names(settings) == {"Стара команда"}
    assert (settings.models_dir / "attrition-1.joblib").read_bytes() == b"model"


def test_failed_swap_brings_the_old_data_back(filled, settings, monkeypatch):
    path = backups.create_backup(settings)
    change_everything(filled, settings)
    filled.dispose()
    move, calls = backups.move, []

    def failing(source, target):
        calls.append(source)
        if len(calls) == 4:  # the old folders are away, one new folder is in place
            raise PermissionError("in use")
        move(source, target)

    monkeypatch.setattr(backups, "move", failing)
    with pytest.raises(BackupError, match="Попередні дані"):
        backups.restore_backup(settings, path)
    assert team_names(settings) == {"Стара команда", "Нова команда"}
    assert (settings.models_dir / "later.joblib").exists()


def test_restore_on_an_empty_computer(filled, settings, tmp_path):
    path = backups.create_backup(settings)
    other = settings.model_copy(update={"data_dir": tmp_path / "other",
                                        "pseudonym_secret": SecretStr("q" * 40)})
    result = backups.restore_backup(other, path)
    assert result.previous is None and result.other_secret  # new files would not match old ones
    assert team_names(other) == {"Стара команда"}


def test_damaged_current_database_can_be_replaced(filled, settings):
    path = backups.create_backup(settings)
    filled.dispose()
    settings.database_path.write_bytes(b"damaged")
    with pytest.raises(BackupError):
        backups.create_backup(settings)
    backups.restore_backup(settings, path)
    assert team_names(settings) == {"Стара команда"}


def test_old_schema_is_upgraded(filled, settings):
    path = backups.create_backup(settings)
    info = backups.read_backup(settings, path)
    assert info.manifest["revision"] == "0004"
    filled.dispose()
    backups.restore_backup(settings, path)
    db = init_database(settings)
    with db.session_factory() as session:
        assert session.scalar(text("SELECT version_num FROM alembic_version")) == "0004"
    db.dispose()


# --------------------------------------------------------------------------- one process


def test_restore_is_refused_while_the_app_is_running(filled, settings):
    path = backups.create_backup(settings)
    with data_lock(settings), pytest.raises(DataInUseError):
        backups.restore_backup(settings, path)
    with data_lock(settings):  # released
        pass


# --------------------------------------------------------------------------- service and rights


def test_service_rights_and_journal(filled, settings):
    with session_scope(filled.session_factory) as session:
        users = {r: UserRepository(session).create(r.value, "x", r).id for r in Role}
    service = BackupService(AnalyticsService(filled.session_factory, settings))
    admin = Principal.build(users[Role.ADMIN], "admin", Role.ADMIN)
    name = service.create(admin)
    (settings.backups_dir / "plain.db").write_bytes(b"x")
    state = service.state(admin)
    assert [b.name for b in state.backups] == [name] and state.key_ready
    assert state.unencrypted == ("plain.db",)
    for role in (Role.HR, Role.MANAGER):
        principal = Principal.build(users[role], role.value, role)
        for call in (service.create, service.state):
            with pytest.raises(PermissionDenied):
                call(principal)
    settings.backup_key = None
    assert not service.state(admin).key_ready
    with pytest.raises(BackupError):
        service.create(admin)
    with filled.session_factory() as session:
        done = session.execute(select(AuditLog.success, AuditLog.target_id).where(
            AuditLog.action == "backup").order_by(AuditLog.id)).all()
    assert [tuple(r) for r in done] == [(True, name), (False, None)]


# --------------------------------------------------------------------------- command line


def test_command_line(filled, settings, monkeypatch, capsys):
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    filled.dispose()
    assert cli.main(["create"]) == 0
    path = next(settings.backups_dir.glob("*.pabackup"))
    assert cli.main(["list"]) == 0 and path.name in capsys.readouterr().out
    assert cli.main(["verify", path.name]) == 0  # a bare name is looked up in data/backups
    monkeypatch.setattr("builtins.input", lambda _: "ні")
    assert cli.main(["restore", str(path)]) == 1
    assert not list(settings.backups_dir.glob("before_restore*"))
    assert cli.main(["restore", str(path), "--yes"]) == 0
    assert len(list(settings.backups_dir.glob("before_restore*"))) == 1
    assert cli.main(["verify", "missing.pabackup"]) == 1
    assert cli.main(["new-key"]) == 0
    Fernet(capsys.readouterr().out.split("PA_BACKUP_KEY=")[1].split()[0])
