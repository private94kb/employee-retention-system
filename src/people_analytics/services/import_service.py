"""Import of survey files: preview → duplicate policy → transactional commit (TZ §4.1).

``ImportService.preview`` reads and validates a file without writing any data.
``ImportService.commit`` stores the previewed data in one transaction: either everything the
user confirmed is saved, or the database stays as it was. Both require ``IMPORT_DATA``.

Source employee ids never reach the database: only HMAC pseudonyms are stored. By default no
copy of the uploaded file is kept (``PA_IMPORT_RETENTION_DAYS``). Journals hold counters, field
codes and pseudonyms, never answers.
"""

from __future__ import annotations

import csv
import enum
import hashlib
import re
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker

from people_analytics import data_schema as ds
from people_analytics.db.base import DatasetType, EventSource, ImportStatus
from people_analytics.db.models import (
    AttritionEvent,
    ConsistencyFlag,
    Employee,
    ImportLog,
    MethodologyVersion,
    Prediction,
    Submission,
    Survey,
    SurveyResponse,
    Team,
)
from people_analytics.db.repositories import MethodologyRepository
from people_analytics.db.session import session_scope
from people_analytics.methodology import (
    Methodology,
    is_blank,
    load_methodology,
    normalize_label,
)
from people_analytics.security import audit
from people_analytics.security.access_control import (
    Permission,
    PermissionDenied,
    Principal,
    require,
)
from people_analytics.security.pseudonymization import InsecureSecretError, get_pseudonymizer
from people_analytics.services.file_reader import (
    FileRejected,
    display_name,
    load_content,
    parse_content,
)
from people_analytics.services.metrics_service import store_metrics
from people_analytics.services.nlp_service import store_text_analyses, unanalyzed
from people_analytics.services.validation_service import (
    LOSSY_EFFECTS,
    Effect,
    ImportIssue,
    ParsedEvent,
    ParsedFlag,
    ParsedSubmission,
    Severity,
    ValidationResult,
    WorkbookValidator,
    count_codes,
    event_key,
)
from people_analytics.settings import Settings, get_settings

ALREADY_IMPORTED = "already_imported"
STORED_FILE_RE = re.compile(r"^import_[0-9a-f]{32}\.(xlsx|xls|csv)$")
VERSION_RE = re.compile(r"v[0-9]{1,4}")
REPORT_HEADER = ("Рівень", "Аркуш", "Рядок", "Колонка", "Значення", "Опис", "Як виправити")
SEVERITY_LABELS = {Severity.CRITICAL: "Критична", Severity.WARNING: "Некритична"}
MAX_REPORT_VALUE = 200


class DuplicatePolicy(enum.StrEnum):
    CANCEL = "cancel"  # any duplicate cancels the whole import
    SKIP = "skip"  # keep stored records, import only new ones
    REPLACE = "replace"  # replace stored records; needs confirm_replace


class ImportBlockedError(RuntimeError):
    """The import may not proceed: critical errors or a missing confirmation."""


class ImportFailedError(RuntimeError):
    """An unexpected error during commit. Everything was rolled back."""


@dataclass(frozen=True)
class Conflict:
    """A record of the file that already exists in the database."""

    sheet: str
    row: int
    employee: str  # pseudonym
    survey: str | None
    existing_id: int
    existing_import_id: int | None
    existing_date: date | None
    existing_team: str | None
    new_team: str | None
    changed: tuple[str, ...]  # codes of fields that differ, without values


@dataclass(frozen=True)
class _DatabaseCheck:
    issues: list[ImportIssue]
    conflicts: list[Conflict]
    new_teams: list[str]
    new_surveys: list[str]


@dataclass
class ImportPreview:
    file_name: str
    file_sha256: str | None = None
    data: ValidationResult = field(default_factory=ValidationResult)
    database_issues: list[ImportIssue] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    new_teams: list[str] = field(default_factory=list)
    new_surveys: list[str] = field(default_factory=list)
    content: bytes | None = field(default=None, repr=False)  # only if a copy is to be kept
    methodology: Methodology | None = field(default=None, repr=False)  # stated by the file

    @property
    def issues(self) -> list[ImportIssue]:
        return [*self.data.issues, *self.database_issues]

    @property
    def dataset_type(self) -> DatasetType | None:
        return self.data.dataset_type

    @property
    def rows_total(self) -> int:
        return self.data.rows_total

    @property
    def can_commit(self) -> bool:
        return all(i.effect is not Effect.BLOCKS_FILE for i in self.issues)

    @property
    def can_commit_with_reimport(self) -> bool:
        """Nothing blocks the import except that this very file was imported before."""
        return not _blockers(self.issues, confirm_reimport=True)

    @property
    def needs_partial_confirmation(self) -> bool:
        return any(i.effect in LOSSY_EFFECTS for i in self.issues)

    def sample(self, limit: int = 20) -> list[dict[str, Any]]:
        """First submissions as they will be stored (pseudonyms, no answers)."""
        return [{"row": s.row, "employee": s.employee, "survey": s.survey,
                 "date": s.submitted_at, "team": s.team, "answers": len(s.answers),
                 "flags": len(s.flags)}
                for s in self.data.submissions[:limit]]


@dataclass(frozen=True)
class ImportResult:
    import_id: int
    status: ImportStatus
    total_rows: int
    successful_rows: int = 0
    failed_rows: int = 0
    skipped_rows: int = 0
    replaced_rows: int = 0


def _blockers(issues: Iterable[ImportIssue], *, confirm_reimport: bool) -> list[ImportIssue]:
    return [i for i in issues if i.effect is Effect.BLOCKS_FILE
            and not (confirm_reimport and i.code == ALREADY_IMPORTED)]


class ImportService:
    def __init__(self, session_factory: sessionmaker[Session], settings: Settings | None = None,
                 methodology: Methodology | None = None, *,
                 today: Callable[[], date] = date.today):
        self.session_factory = session_factory
        self.settings = settings or get_settings()
        self.methodology = methodology or load_methodology(self.settings.methodology_path)
        self.today = today

    def _methodology_for(self, stated: Any) -> Methodology:
        """The version stated by the file, so that old questionnaires can still be imported.

        Anything but the name of an existing version gives the active one; the validator then
        reports the mismatch.
        """
        version = "" if is_blank(stated) else str(stated).strip()
        if version != self.methodology.version and VERSION_RE.fullmatch(version):
            path = self.settings.methodology_file(version)
            if path.is_file():
                return load_methodology(path)
        return self.methodology

    def _authorize(self, principal: Principal | None, operation: str) -> None:
        try:
            require(principal, Permission.IMPORT_DATA)
        except PermissionDenied:
            with session_scope(self.session_factory) as session:
                audit.record(session, audit.AuditAction.ACCESS_DENIED, success=False,
                             user_id=principal.user_id if principal else None,
                             username=principal.username if principal else None,
                             target_type="import", details={"operation": operation})
            raise

    # -- preview ---------------------------------------------------------------------

    def preview(self, principal: Principal, path: str | Path, *, file_name: str | None = None,
                dataset_type: DatasetType | None = None) -> ImportPreview:
        """Read and check a file. Nothing is written; file problems are returned as issues.

        ``dataset_type`` is used only if the file itself does not state it (e.g. CSV).
        """
        self._authorize(principal, "preview")
        path = Path(path)
        name = display_name(file_name or path.name)
        preview = ImportPreview(name)
        max_mb = self.settings.max_upload_mb
        try:
            content = load_content(path, name, max_mb)
            preview.file_sha256 = hashlib.sha256(content).hexdigest()
            raw = parse_content(content, name, max_mb)
        except FileRejected as rejected:
            preview.data.issues.append(rejected.issue)
            return preview

        issues: list[ImportIssue] = []
        preview.methodology = self._methodology_for(raw.info.get(ds.INFO_METHODOLOGY_VERSION))
        validator = WorkbookValidator(preview.methodology, self.today())
        kind = validator.dataset_type(raw, dataset_type, issues)
        try:
            pseudonymizer = get_pseudonymizer(self.settings, demo=kind is not DatasetType.REAL)
        except InsecureSecretError:
            issues.append(ImportIssue(
                "insecure_secret", Effect.BLOCKS_FILE,
                "Для реальних даних потрібен надійний секрет псевдонімізації.",
                "Задайте PA_PSEUDONYM_SECRET у .env (від 32 символів, див. .env.example) "
                "і збережіть його: після зміни секрету нові анкети не зв'яжуться зі старими."))
            # Lets the user see the other problems too; the issue above blocks the commit.
            pseudonymizer = get_pseudonymizer(self.settings, demo=True)
        preview.data = validator.validate(raw, pseudonymizer, kind)
        preview.data.issues[:0] = issues

        with self.session_factory() as session:
            check = self._check_database(session, preview)
        preview.database_issues = check.issues
        preview.conflicts = check.conflicts
        preview.new_teams, preview.new_surveys = check.new_teams, check.new_surveys
        if self.settings.import_retention_days > 0:
            preview.content = content
        return preview

    # -- comparison with the database ------------------------------------------------

    def _check_database(self, session: Session, preview: ImportPreview) -> _DatabaseCheck:
        data = preview.data
        issues: list[ImportIssue] = []
        is_demo = data.dataset_type is DatasetType.DEMO

        previous = session.scalars(
            select(ImportLog).where(
                ImportLog.file_sha256 == preview.file_sha256,
                ImportLog.status.in_([ImportStatus.COMMITTED, ImportStatus.PARTIAL]),
            ).order_by(ImportLog.id.desc())).first()
        if previous is not None:
            issues.append(ImportIssue(
                ALREADY_IMPORTED, Effect.BLOCKS_FILE,
                f"Цей файл уже імпортовано {previous.imported_at:%Y-%m-%d} "
                f"(імпорт № {previous.id}).",
                "Якщо повторний імпорт справді потрібен, підтвердьте його окремо."))

        methodology = preview.methodology or self.methodology
        version = MethodologyRepository(session).get(methodology.version)
        if version is not None and version.item_set_hash != methodology.item_set_hash():
            issues.append(ImportIssue(
                "methodology_mismatch", Effect.BLOCKS_FILE,
                f"Методика {version.version} у базі відрізняється від файлу конфігурації.",
                "Змінена методика має отримати новий номер версії."))

        surveys = {s.code: s for s in session.scalars(select(Survey))}
        codes = list(dict.fromkeys(s.survey for s in data.submissions))
        for code in codes:
            survey = surveys.get(code)
            if survey is None:
                continue
            if data.dataset_type is not None and survey.is_demo != is_demo:
                issues.append(self._mix_issue(f"Опитування {code}", code))
            if version is None or survey.methodology_version_id != version.id:
                issues.append(ImportIssue(
                    "methodology_mismatch", Effect.BLOCKS_FILE,
                    f"Опитування {code} збережено за іншою версією методики.",
                    "Використайте новий survey_id.", ds.SHEET_RESPONSES, column="survey_id",
                    value=code))

        pseudonyms = {x.employee for x in (*data.submissions, *data.events)}
        if data.dataset_type is not None and any(p in pseudonyms for p in session.scalars(
                select(Employee.pseudonymous_id).where(Employee.is_demo != is_demo))):
            issues.append(self._mix_issue("Частина працівників", None))

        known_teams = {normalize_label(n) for n in session.scalars(select(Team.name))}
        new_teams: dict[str, str] = {}
        for item in (*data.submissions, *data.events):
            if item.team and normalize_label(item.team) not in known_teams:
                new_teams.setdefault(normalize_label(item.team), item.team)

        conflicts = [*self._submission_conflicts(session, data.submissions, codes),
                     *self._event_conflicts(session, data.events)]
        issues += [ImportIssue(
            "duplicate_in_database", Effect.CONFLICT,
            "Такий запис уже є в базі" + (", дані відрізняються." if c.changed
                                          else ", дані однакові."),
            "Оберіть дію: скасувати імпорт, пропустити дублікати або замінити дані.",
            c.sheet, c.row, ", ".join(c.changed) or None, c.survey) for c in conflicts]
        return _DatabaseCheck(issues, conflicts, list(new_teams.values()),
                              [c for c in codes if c not in surveys])

    @staticmethod
    def _mix_issue(subject: str, value: str | None) -> ImportIssue:
        return ImportIssue(
            "dataset_mix", Effect.BLOCKS_FILE,
            f"{subject}: у базі інший тип даних (DEMO чи реальні). Змішувати їх не можна.",
            "Перевірте dataset_type і survey_id або використайте окрему базу (PA_DATA_DIR).",
            value=value)

    @staticmethod
    def _submission_conflicts(session: Session, items: list[ParsedSubmission],
                              survey_codes: list[str]) -> list[Conflict]:
        stored = {
            (s.employee.pseudonymous_id, s.survey.code): s
            for s in session.scalars(
                select(Submission).join(Submission.survey).where(Survey.code.in_(survey_codes))
                .options(joinedload(Submission.employee), joinedload(Submission.survey),
                         joinedload(Submission.team),
                         selectinload(Submission.responses).joinedload(SurveyResponse.question)))
        }
        conflicts = []
        for item in items:
            old = stored.get(item.key)
            if old is None:
                continue
            before: dict[str, Any] = {
                "survey_date": old.submitted_at, "team": normalize_label(old.team.name),
                "position": old.position_snapshot, "job_level": old.job_level_snapshot,
                "tenure_years": old.tenure_years_snapshot, **old.context,
            }
            after: dict[str, Any] = {
                "survey_date": item.submitted_at, "team": normalize_label(item.team),
                "position": item.position, "job_level": item.job_level,
                "tenure_years": item.tenure_years, **item.context,
            }
            before |= {r.question.code: (r.numeric_value, r.answer_category, tuple(r.choices),
                                         r.text_value) for r in old.responses}
            after |= {q: (a.value, a.code, a.choices, a.text) for q, a in item.answers.items()}
            conflicts.append(Conflict(
                ds.SHEET_RESPONSES, item.row, item.employee, item.survey, old.id, old.import_id,
                old.submitted_at, old.team.name, item.team, _changed(before, after)))
        return conflicts

    @staticmethod
    def _event_conflicts(session: Session, items: list[ParsedEvent]) -> list[Conflict]:
        if not items:
            return []
        stored = {
            event_key(pseudonym, event.source_type, lambda name, e=event: getattr(e, name)): event
            for pseudonym, event in session.execute(
                select(Employee.pseudonymous_id, AttritionEvent)
                .join(Employee, Employee.id == AttritionEvent.employee_id))
        }
        conflicts = []
        for item in items:
            old = stored.get(item.key)
            if old is not None:
                before = {name: getattr(old, name) for name in item.values}
                conflicts.append(Conflict(
                    item.sheet, item.row, item.employee, None, old.id, old.import_id,
                    old.event_date or old.actual_termination_date, None, item.team,
                    _changed(before, item.values)))
        return conflicts

    # -- commit ----------------------------------------------------------------------

    def commit(self, principal: Principal, preview: ImportPreview, *,
               policy: DuplicatePolicy | str = DuplicatePolicy.CANCEL,
               confirm_partial: bool = False, confirm_replace: bool = False,
               confirm_reimport: bool = False) -> ImportResult:
        """Store the previewed data in one transaction.

        ``confirm_partial`` — some rows or values will not be imported; ``confirm_replace`` —
        stored answers will be replaced; ``confirm_reimport`` — the same file once again.
        Raises :class:`ImportBlockedError` if a confirmation is missing or the file has blocking
        errors, :class:`ImportFailedError` if saving failed (the database is unchanged).
        """
        self._authorize(principal, "commit")
        policy = DuplicatePolicy(policy)
        _raise_if_blocked(preview.data.issues, confirm_reimport)
        if preview.needs_partial_confirmation and not confirm_partial:
            raise ImportBlockedError(
                "Частину рядків або значень не буде імпортовано. Перегляньте звіт про помилки "
                "і підтвердьте частковий імпорт.")
        stored: Path | None = None
        try:
            stored = self._store_copy(preview)
            with session_scope(self.session_factory) as session:
                result = self._save(session, principal, preview, policy, stored,
                                    confirm_replace, confirm_reimport)
        except ImportBlockedError:
            _remove(stored)
            raise
        except Exception as exc:
            _remove(stored)
            self._log_failure(principal, preview, policy, exc)
            raise ImportFailedError(
                "Не вдалося зберегти дані. Усі зміни скасовано, база не змінилася.") from exc
        if result.status is ImportStatus.CANCELLED:
            _remove(stored)
        self.purge_expired_files()
        return result

    def _save(self, session: Session, principal: Principal, preview: ImportPreview,
              policy: DuplicatePolicy, stored: Path | None, confirm_replace: bool,
              confirm_reimport: bool) -> ImportResult:
        data = preview.data
        assert data.dataset_type is not None
        # The database may have changed since the preview, so it is compared again here.
        check = self._check_database(session, preview)
        _raise_if_blocked(check.issues, confirm_reimport)
        log = self._new_log(principal, preview, policy)
        session.add(log)

        if check.conflicts and policy is DuplicatePolicy.CANCEL:
            log.status = ImportStatus.CANCELLED
            log.details = {"reason": "duplicates", "duplicates": len(check.conflicts)}
            session.flush()
            self._audit(session, principal, log, {"duplicates": len(check.conflicts)})
            return ImportResult(log.id, log.status, data.rows_total)
        if check.conflicts and policy is DuplicatePolicy.REPLACE:
            if not confirm_replace:
                raise ImportBlockedError("Заміну наявних даних потрібно підтвердити окремо.")
            if set(check.conflicts) - set(preview.conflicts):
                raise ImportBlockedError(
                    "Після перегляду в базі з'явилися або змінилися записи, що збігаються з "
                    "файлом. Відкрийте попередній перегляд ще раз.")

        conflict_rows = {(c.sheet, c.row) for c in check.conflicts}
        replaced: list[dict[str, Any]] = []
        submissions, events = data.submissions, data.events
        if policy is DuplicatePolicy.REPLACE:
            replaced = self._delete_replaced(session, check.conflicts)
        else:
            submissions = [s for s in submissions
                           if (ds.SHEET_RESPONSES, s.row) not in conflict_rows]
            events = [e for e in events if (e.sheet, e.row) not in conflict_rows]
        skipped_duplicates = (len(data.submissions) + len(data.events)
                              - len(submissions) - len(events))

        log.stored_path = stored.name if stored else None
        session.flush()
        self._insert(session, log, submissions, events, preview.methodology or self.methodology,
                     is_demo=data.dataset_type is DatasetType.DEMO)
        self._extend_known_terminations(session, data)
        # Same transaction: a stored questionnaire always has its indices (TZ §19, scenario 1).
        calculated = store_metrics(session, session.scalars(
            select(Submission.id).where(Submission.import_id == log.id)).all())
        analyzed = store_text_analyses(session, unanalyzed(import_id=log.id))

        successful = len(submissions) + len(events)
        failed = data.rows_with(Effect.REJECTS_ROW)
        skipped = skipped_duplicates + data.rows_with(Effect.SKIPS_ROW)
        partial = skipped_duplicates or any(i.effect in LOSSY_EFFECTS for i in data.issues)
        log.successful_rows, log.failed_rows = successful, failed
        log.status = ImportStatus.PARTIAL if partial else ImportStatus.COMMITTED
        log.details = {
            "skipped_rows": skipped, "replaced_rows": len(replaced), "replaced": replaced,
            "sheets": data.sheet_rows, "issues": count_codes(data.issues),
            "new_teams": check.new_teams, "new_surveys": check.new_surveys,
            "calculated_submissions": calculated, "analyzed_texts": analyzed,
            "reimport": any(i.code == ALREADY_IMPORTED for i in check.issues),
        }
        self._audit(session, principal, log,
                    {"skipped_rows": skipped, "replaced_rows": len(replaced)})
        return ImportResult(log.id, log.status, data.rows_total, successful, failed, skipped,
                            len(replaced))

    @staticmethod
    def _delete_replaced(session: Session, conflicts: list[Conflict]) -> list[dict[str, Any]]:
        """Delete the records to be replaced and describe them for the journal (no answers)."""
        journal = []
        for c in conflicts:
            model = Submission if c.sheet == ds.SHEET_RESPONSES else AttritionEvent
            record = session.get_one(model, c.existing_id)
            if isinstance(record, Submission):
                # They were made from the old answers (or from a change since them).
                session.execute(delete(Prediction).where(
                    Prediction.employee_id == record.employee_id))
            session.delete(record)
            journal.append({
                "sheet": c.sheet, "row": c.row, "employee": c.employee, "survey": c.survey,
                "previous_id": c.existing_id, "previous_import_id": c.existing_import_id,
                "previous_date": c.existing_date.isoformat() if c.existing_date else None,
                "changed": list(c.changed),
            })
        session.flush()  # before inserting rows with the same unique key
        return journal

    @staticmethod
    def _extend_known_terminations(session: Session, data: ValidationResult) -> None:
        """Also for skipped duplicates: the same survey often comes again with new leavers."""
        if data.known_until is None:
            return
        for survey in session.scalars(select(Survey).where(
                Survey.code.in_({s.survey for s in data.submissions}))):
            survey.terminations_known_until = max(
                data.known_until, survey.terminations_known_until or data.known_until)

    def _insert(self, session: Session, log: ImportLog, submissions: list[ParsedSubmission],
                events: list[ParsedEvent], methodology: Methodology, *, is_demo: bool) -> None:
        version = MethodologyRepository(session).register(
            methodology, self.settings.methodology_file(methodology.version).read_text(
                encoding="utf-8"))
        questions = {q.code: q.id for q in version.questions}
        teams = {normalize_label(t.name): t for t in session.scalars(select(Team))}
        employees = {e.pseudonymous_id: e for e in session.scalars(select(Employee))}

        def team_for(name: str) -> Team:
            key = normalize_label(name)
            if key not in teams:
                teams[key] = Team(name=name)
                session.add(teams[key])
            return teams[key]

        def employee_for(item: ParsedSubmission | ParsedEvent) -> Employee:
            if item.employee not in employees:
                employee = Employee(pseudonymous_id=item.employee, is_demo=is_demo,
                                    team=team_for(item.team) if item.team else None)
                session.add(employee)
                employees[item.employee] = employee
            return employees[item.employee]

        surveys = self._surveys(session, submissions, version, is_demo)
        for item in submissions:
            submission = Submission(
                employee=employee_for(item), survey=surveys[item.survey],
                team=team_for(item.team), position_snapshot=item.position,
                job_level_snapshot=item.job_level, tenure_years_snapshot=item.tenure_years,
                context=item.context, submitted_at=item.submitted_at, import_id=log.id,
                responses=[SurveyResponse(
                    question_id=questions[code], numeric_value=a.value, score=a.score,
                    answer_category=a.code, choices=list(a.choices), text_value=a.text,
                ) for code, a in item.answers.items()])
            session.add(submission)
            if item.flags:
                session.flush()
                session.add_all(_flag(f, submission_id=submission.id) for f in item.flags)
        session.flush()
        for item in events:
            employee = employee_for(item)
            session.flush()
            event = AttritionEvent(employee_id=employee.id, source_type=item.source,
                                   import_id=log.id, **item.values)
            session.add(event)
            if item.flags:
                session.flush()
                session.add_all(_flag(f, event_id=event.id) for f in item.flags)
        session.flush()
        self._refresh_employees(
            session, [employees[p] for p in {x.employee for x in (*submissions, *events)}])

    @staticmethod
    def _surveys(session: Session, submissions: list[ParsedSubmission],
                 version: MethodologyVersion, is_demo: bool) -> dict[str, Survey]:
        """Existing or new surveys; the survey date is the date of its first submission."""
        starts: dict[str, date] = {}
        for item in submissions:
            starts[item.survey] = min(item.submitted_at, starts.get(item.survey, date.max))
        surveys = {s.code: s for s in session.scalars(
            select(Survey).where(Survey.code.in_(starts)))}
        for code, start in starts.items():
            if code in surveys:
                surveys[code].survey_date = min(surveys[code].survey_date, start)
            else:
                surveys[code] = Survey(code=code, name=code, survey_date=start,
                                       methodology_version=version, is_demo=is_demo)
                session.add(surveys[code])
        return surveys

    def _refresh_employees(self, session: Session, employees: list[Employee]) -> None:
        """Current team, position and activity follow the latest data, not the import order."""
        for employee in employees:
            latest = session.scalars(
                select(Submission).where(Submission.employee_id == employee.id)
                .order_by(Submission.submitted_at.desc(), Submission.id.desc()).limit(1)).first()
            if latest is not None:
                employee.team_id = latest.team_id_snapshot
                employee.position = latest.position_snapshot or employee.position
                employee.job_level = latest.job_level_snapshot or employee.job_level
                if latest.tenure_years_snapshot is not None:
                    employee.tenure_years = latest.tenure_years_snapshot
            left_on = session.scalar(
                select(func.max(AttritionEvent.actual_termination_date)).where(
                    AttritionEvent.employee_id == employee.id,
                    AttritionEvent.source_type == EventSource.HRIS,
                    AttritionEvent.actual_termination_date <= self.today()))
            employee.active = left_on is None or (
                latest is not None and latest.submitted_at > left_on)
        session.flush()

    # -- journal ---------------------------------------------------------------------

    @staticmethod
    def _new_log(principal: Principal, preview: ImportPreview,
                 policy: DuplicatePolicy) -> ImportLog:
        return ImportLog(file_name=preview.file_name, file_sha256=preview.file_sha256,
                         dataset_type=preview.dataset_type, imported_by=principal.user_id,
                         total_rows=preview.rows_total, successful_rows=0, failed_rows=0,
                         duplicate_policy=policy.value)

    @staticmethod
    def _audit(session: Session, principal: Principal, log: ImportLog,
               details: dict[str, Any]) -> None:
        audit.record_for(
            session, principal, audit.AuditAction.IMPORT, target_type="import", target_id=log.id,
            success=log.status in (ImportStatus.COMMITTED, ImportStatus.PARTIAL),
            details={"file": log.file_name, "dataset_type": log.dataset_type,
                     "status": log.status, "policy": log.duplicate_policy,
                     "total_rows": log.total_rows, "successful_rows": log.successful_rows,
                     "failed_rows": log.failed_rows, **details})

    def _log_failure(self, principal: Principal, preview: ImportPreview,
                     policy: DuplicatePolicy, exc: Exception) -> None:
        with session_scope(self.session_factory) as session:
            log = self._new_log(principal, preview, policy)
            log.status = ImportStatus.FAILED
            # Only the type: the message of a database error may quote the data.
            log.details = {"error": type(exc).__name__}
            session.add(log)
            session.flush()
            self._audit(session, principal, log, log.details)

    # -- stored copies ---------------------------------------------------------------

    def _store_copy(self, preview: ImportPreview) -> Path | None:
        if preview.content is None or self.settings.import_retention_days == 0:
            return None
        folder = self.settings.imports_dir
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"import_{uuid.uuid4().hex}{Path(preview.file_name).suffix.lower()}"
        path.write_bytes(preview.content)
        return path

    def purge_expired_files(self) -> int:
        """Delete kept copies older than ``import_retention_days``. Other files are not touched."""
        folder = self.settings.imports_dir
        if not folder.is_dir():
            return 0
        cutoff = time.time() - self.settings.import_retention_days * 86400
        removed = []
        for path in folder.iterdir():
            if STORED_FILE_RE.match(path.name) and path.stat().st_mtime <= cutoff:
                try:
                    path.unlink()
                except OSError:  # e.g. opened in Excel; the next purge will retry
                    continue
                removed.append(path.name)
        if removed:
            with session_scope(self.session_factory) as session:
                for log in session.scalars(
                        select(ImportLog).where(ImportLog.stored_path.in_(removed))):
                    log.stored_path = None
        return len(removed)

    # -- error report ----------------------------------------------------------------

    def export_issues(self, principal: Principal, preview: ImportPreview,
                      fmt: str = "xlsx") -> Path:
        """Save the list of issues to ``exports_dir`` as ``xlsx`` or ``csv``."""
        self._authorize(principal, "export_issues")
        if fmt not in ("xlsx", "csv"):
            raise ValueError(f"Непідтримуваний формат звіту: {fmt}")
        folder = self.settings.exports_dir
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (f"import_issues_{datetime.now():%Y%m%d_%H%M%S}_"
                         f"{uuid.uuid4().hex[:8]}.{fmt}")
        rows = [(SEVERITY_LABELS[i.severity], i.sheet, i.row, i.column, _report_value(i.value),
                 i.message, i.hint)
                for i in sorted(preview.issues, key=lambda i: i.severity is Severity.WARNING)]
        if fmt == "csv":
            with path.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh, delimiter=";")
                writer.writerow(REPORT_HEADER)
                writer.writerows([_csv_safe(v) for v in row] for row in rows)
        else:
            _write_report(path, rows)
        with session_scope(self.session_factory) as session:
            audit.record_for(session, principal, audit.AuditAction.EXPORT,
                             target_type="import_issues", target_id=path.name,
                             details={"file": preview.file_name, "issues": len(rows)})
        return path


# --------------------------------------------------------------------------- helpers


def _changed(before: dict[str, Any], after: dict[str, Any]) -> tuple[str, ...]:
    return tuple(sorted(k for k in before.keys() | after.keys()
                        if before.get(k) != after.get(k)))


def _raise_if_blocked(issues: Iterable[ImportIssue], confirm_reimport: bool) -> None:
    blockers = _blockers(issues, confirm_reimport=confirm_reimport)
    if blockers:
        raise ImportBlockedError("Імпорт неможливий: " + " ".join(
            dict.fromkeys(i.message for i in blockers)))


def _flag(flag: ParsedFlag, *, submission_id: int | None = None,
          event_id: int | None = None) -> ConsistencyFlag:
    return ConsistencyFlag(submission_id=submission_id, event_id=event_id,
                           rule_code=flag.rule_code, message=flag.message,
                           question_codes=list(flag.columns))


def _remove(path: Path | None) -> None:
    if path is not None:
        path.unlink(missing_ok=True)


def _report_value(value: Any) -> str | int | float | None:
    if value is None or (isinstance(value, int | float) and not isinstance(value, bool)):
        return value
    text = str(value)
    if len(text) > MAX_REPORT_VALUE:
        text = text[:MAX_REPORT_VALUE] + "…"
    # Excel cannot store control characters; show a visible mark instead.
    return "".join(c if c.isprintable() or c == "\n" else "�" for c in text)


def _csv_safe(value: Any) -> Any:
    """Text that a spreadsheet would run as a formula gets a leading apostrophe."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def _write_report(path: Path, rows: list[tuple[Any, ...]]) -> None:
    book = Workbook()
    sheet = book.active
    sheet.title = "Помилки імпорту"
    sheet.append(REPORT_HEADER)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for number, row in enumerate(rows, start=2):
        for column, value in enumerate(row, start=1):
            cell = sheet.cell(number, column, value)
            if isinstance(value, str):
                cell.data_type = "s"  # never a formula, even if it starts with «=»
    for letter, width in zip("ABCDEFG", (12, 22, 8, 22, 30, 60, 60), strict=True):
        sheet.column_dimensions[letter].width = width
    sheet.freeze_panes = "A2"
    book.save(path)
