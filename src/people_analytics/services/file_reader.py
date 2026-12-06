"""Safe reading of uploaded files into :class:`RawWorkbook` (TZ §4.1, §16.6).

The extension and the actual format (magic bytes) must agree. Macros are never executed and
workbooks containing them are refused. The content is parsed from memory, so what was hashed
and size-checked is exactly what is imported.
"""

from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path, PureWindowsPath
from typing import Any

from people_analytics import data_schema as ds
from people_analytics.methodology import is_blank
from people_analytics.services.validation_service import (
    Effect,
    ImportIssue,
    RawSheet,
    RawWorkbook,
)

ZIP_MAGIC = b"PK\x03\x04"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
EXTENSIONS = (".xlsx", ".xls", ".csv")
MB = 1024 * 1024
MAX_UNPACK_RATIO = 10  # unpacked workbook may take up to max_upload_mb × 10
DOCTYPE_MARKS = tuple("<!DOCTYPE".encode(e) for e in ("utf-8", "utf-16-le", "utf-16-be"))


class FileRejected(Exception):
    """The file cannot be read; ``issue`` explains why in user terms."""

    def __init__(self, code: str, message: str, hint: str):
        self.issue = ImportIssue(code, Effect.BLOCKS_FILE, message, hint)
        super().__init__(message)


def display_name(name: str) -> str:
    """File name without any directory part (``/`` or ``\\``), as stored in the import log."""
    return PureWindowsPath(name).name[-255:] or "file"


def load_content(path: Path, name: str, max_mb: int) -> bytes:
    """Read the file after checking the extension, the size and the magic bytes."""
    extension = Path(name).suffix.lower()
    if extension not in EXTENSIONS:
        raise FileRejected("unsupported_extension", "Непідтримуваний тип файлу.",
                           "Збережіть дані у форматі .xlsx, .xls або .csv.")
    limit = max_mb * MB
    try:
        with path.open("rb") as fh:
            content = fh.read(limit + 1)
    except OSError:
        raise FileRejected("unreadable_file", "Не вдалося відкрити файл.",
                           "Завантажте файл ще раз.") from None
    if not content:
        raise FileRejected("empty_file", "Файл порожній.", "Перевірте файл і завантажте знову.")
    if len(content) > limit:
        raise FileRejected("file_too_large", f"Файл більший за {max_mb} МБ.",
                           "Розділіть дані на кілька файлів або змініть PA_MAX_UPLOAD_MB.")
    is_zip, is_ole = content.startswith(ZIP_MAGIC), content.startswith(OLE_MAGIC)
    matches = {".xlsx": is_zip, ".xls": is_ole,
               ".csv": not is_zip and not is_ole and b"\x00" not in content}[extension]
    if not matches:
        raise FileRejected("format_mismatch", "Вміст файлу не відповідає його розширенню.",
                           "Відкрийте файл в Excel і збережіть у потрібному форматі "
                           "(файл із паролем спершу розблокуйте).")
    return content


def parse_content(content: bytes, name: str, max_mb: int) -> RawWorkbook:
    reader = {".xlsx": _read_xlsx, ".xls": _read_xls, ".csv": _read_csv}[Path(name).suffix.lower()]
    try:
        if reader is _read_xlsx:
            _check_archive(content, max_mb * MAX_UNPACK_RATIO * MB)
        sheets = reader(content)
    except FileRejected:
        raise
    except Exception:  # the parsers raise many unrelated types on damaged files
        raise FileRejected("unreadable_file", "Файл пошкоджений або має некоректний формат.",
                           "Відкрийте файл в Excel, збережіть заново і повторіть.") from None
    info_sheet = sheets.pop(ds.SHEET_INFO, None)
    info: dict[str, Any] = {}
    if info_sheet is not None:
        for cells in (info_sheet.header, *(c for _, c in info_sheet.rows)):
            if len(cells) >= 2 and not is_blank(cells[0]):
                info[str(cells[0]).strip()] = cells[1]
    return RawWorkbook(sheets, info)


def _check_archive(content: bytes, max_unpacked: int) -> None:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        members = archive.infolist()
        # zipfile never yields more than the declared size, so the declared sum is a hard limit.
        if sum(m.file_size for m in members) > max_unpacked:
            raise FileRejected("unsafe_file", "Розпакований файл завеликий.",
                               "Створіть файл заново на основі шаблону.")
        if any(m.filename.lower().endswith("vbaproject.bin") for m in members):
            raise FileRejected("unsafe_file", "Файл містить макроси.",
                               "Збережіть файл як «Книга Excel (.xlsx)» без макросів.")
        for member in members:
            # Entity-expansion attacks need a DOCTYPE; Excel never writes one.
            if member.filename.lower().endswith((".xml", ".rels")):
                data = archive.read(member)
                if any(mark in data for mark in DOCTYPE_MARKS):
                    raise FileRejected("unsafe_file", "Файл містить заборонені конструкції XML.",
                                       "Створіть файл заново на основі шаблону.")


def _sheet(rows: list[tuple[Any, ...]]) -> RawSheet:
    return RawSheet(rows[0] if rows else (), tuple(enumerate(rows[1:], start=2)))


def _read_xlsx(content: bytes) -> dict[str, RawSheet]:
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
    try:
        sheets = {}
        for ws in book.worksheets:
            ws.reset_dimensions()  # some writers store a wrong range and rows would be lost
            sheets[ws.title.strip()] = _sheet([tuple(r) for r in ws.iter_rows(values_only=True)])
        return sheets
    finally:
        book.close()


def _read_xls(content: bytes) -> dict[str, RawSheet]:
    import xlrd

    book = xlrd.open_workbook(file_contents=content, logfile=io.StringIO())

    def convert(cell: Any) -> Any:
        if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
            return None
        if cell.ctype == xlrd.XL_CELL_DATE:
            try:
                return xlrd.xldate_as_datetime(cell.value, book.datemode)
            except (ValueError, OverflowError):
                return cell.value
        if cell.ctype == xlrd.XL_CELL_BOOLEAN:
            return bool(cell.value)
        if cell.ctype == xlrd.XL_CELL_ERROR:
            return xlrd.error_text_from_code.get(cell.value, "#VALUE!")
        return cell.value

    try:
        return {sheet.name.strip(): _sheet([tuple(convert(c) for c in sheet.row(i))
                                            for i in range(sheet.nrows)])
                for sheet in book.sheets()}
    finally:
        book.release_resources()


def _read_csv(content: bytes) -> dict[str, RawSheet]:
    """A CSV holds only the responses sheet (UTF-8 or Windows-1251; ``;``, ``,`` or tab)."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1251")
    first_line = text.split("\n", 1)[0]
    delimiter = max(";,\t", key=first_line.count)
    rows = [tuple(r) for r in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter,
                                         strict=True)]
    return {ds.SHEET_RESPONSES: _sheet(rows)}
