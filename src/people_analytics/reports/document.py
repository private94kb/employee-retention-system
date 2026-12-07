"""A4 document on top of ReportLab: Cyrillic fonts, tables, page numbers, labels on each page.

ReportLab paragraphs understand markup (even ``<img>`` with a file path), so every text that comes
from outside is escaped here and nowhere else.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Image, LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from people_analytics.settings import PROJECT_ROOT

SYSTEM_NAME = "People Analytics & Risk Prediction System"
FONTS_DIR = PROJECT_ROOT / "assets" / "fonts"
FONT, BOLD = "DejaVuSans", "DejaVuSans-Bold"
MARGIN = 15 * mm
WIDTH = A4[0] - 2 * MARGIN - 12  # the frame of the page has its own padding of 6 pt
INK, MUTED, LINE, HEAD = "#191919", "#5c5c5c", "#d9d9d9", "#f2f4f7"
BANNERS = {"info": "#257de0", "warning": "#fbb315", "demo": "#6a4ce2"}
# Darker than the fills of charts: these signs are small and stand on white.
SIGN_COLORS = {"green": "#0a8a1c", "yellow": "#a86f00", "red": "#c92f30", "darkred": "#8e1b1c"}


@dataclass(frozen=True)
class Status:
    """Table cell «sign + words»; the colour is never the only carrier of meaning."""

    text: str
    sign: str = ""
    color: str = ""
    lead: str = ""  # a line above, e.g. the value the status belongs to


@lru_cache(maxsize=1)
def _register_fonts() -> None:
    for name in (FONT, BOLD):
        pdfmetrics.registerFont(TTFont(name, str(FONTS_DIR / f"{name}.ttf")))
    pdfmetrics.registerFontFamily(FONT, normal=FONT, bold=BOLD, italic=FONT, boldItalic=BOLD)


def _style(name: str, size: float, color: str = INK, **extra: Any) -> ParagraphStyle:
    return ParagraphStyle(name, **{"fontName": FONT, "fontSize": size, "leading": size * 1.35,
                                   "textColor": HexColor(color), **extra})


_register_fonts()  # styles refer to the fonts
TITLE = _style("title", 17, fontName=BOLD, spaceAfter=2 * mm)
HEADING = _style("heading", 12, fontName=BOLD, spaceBefore=5 * mm, spaceAfter=1.5 * mm,
                 keepWithNext=1)
BODY = _style("body", 9, spaceAfter=1.5 * mm)
NOTE = _style("note", 8, MUTED, spaceAfter=1 * mm)
CELL = _style("cell", 8)
CELL_RIGHT = _style("cell_right", 8, alignment=TA_RIGHT)
TH = _style("th", 7.5, MUTED, fontName=BOLD)
TH_RIGHT = _style("th_right", 7.5, MUTED, fontName=BOLD, alignment=TA_RIGHT)


def clean(text: object) -> str:
    """One line of printable text (control characters are not allowed in the markup)."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(text))


class Document:
    def __init__(self, title: str, *, created: datetime, label: str, is_demo: bool):
        self.title, self.created, self.label = clean(title), created, clean(label)
        self.is_demo = is_demo
        self.texts: list[str] = [self.label]  # everything printed, for checks
        self.story: list[Any] = [self._paragraph(title, TITLE)]

    def _paragraph(self, text: object, style: ParagraphStyle) -> Paragraph:
        value = clean(text)
        self.texts.append(value)
        return Paragraph(escape(value), style)

    def _status(self, cell: Status) -> Paragraph:
        self.texts += [clean(cell.lead), clean(cell.text)]
        color = SIGN_COLORS.get(cell.color, MUTED)
        lead = f"{escape(clean(cell.lead))}<br/>" if cell.lead else ""
        sign = f'<font color="{color}">{escape(cell.sign)}</font> ' if cell.sign else ""
        return Paragraph(f"{lead}{sign}{escape(clean(cell.text))}", CELL)

    # -- content ---------------------------------------------------------------------

    def heading(self, text: str) -> None:
        self.story.append(self._paragraph(text, HEADING))

    def text(self, text: str) -> None:
        self.story.append(self._paragraph(text, BODY))

    def notes(self, *texts: str) -> None:
        self.story += [self._paragraph(t, NOTE) for t in texts]

    def banner(self, text: str, kind: str = "info") -> None:
        self.story += [Spacer(0, 1 * mm), LongTable([[self._paragraph(text, BODY)]], style=[
            ("LINEBEFORE", (0, 0), (0, -1), 3, HexColor(BANNERS[kind])),
            ("BACKGROUND", (0, 0), (-1, -1), HexColor(HEAD)),
            ("LEFTPADDING", (0, 0), (-1, -1), 8), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")],
            colWidths=[WIDTH]),
            Spacer(0, 2 * mm)]

    def facts(self, rows: Iterable[tuple[str, str]]) -> None:
        """Two columns «name — value»."""
        self.story += [LongTable(
            [[self._paragraph(k, TH), self._paragraph(v, CELL)] for k, v in rows],
            colWidths=[WIDTH * 0.27, WIDTH * 0.73], style=_table_style(header=False)),
            Spacer(0, 2 * mm)]

    def table(self, headers: Sequence[str], rows: Iterable[Sequence[str | Status]],
              widths: Sequence[float], *, numeric: Iterable[int] = ()) -> None:
        """``widths`` are proportions. The header is repeated on every page."""
        right = set(numeric)
        data = [[self._paragraph(h, TH_RIGHT if i in right else TH)
                 for i, h in enumerate(headers)]]
        data += [[self._status(cell) if isinstance(cell, Status)
                  else self._paragraph(cell, CELL_RIGHT if i in right else CELL)
                  for i, cell in enumerate(row)] for row in rows]
        unit = WIDTH / sum(widths)
        self.story += [LongTable(data, colWidths=[w * unit for w in widths], repeatRows=1,
                                 style=_table_style(header=True)), Spacer(0, 2 * mm)]

    def image(self, png: bytes) -> None:
        """Full-width picture; the height follows from its proportions."""
        picture = Image(io.BytesIO(png))
        picture.drawHeight *= WIDTH / picture.drawWidth
        picture.drawWidth = WIDTH
        self.story += [picture, Spacer(0, 2 * mm)]

    # -- output ----------------------------------------------------------------------

    def build(self) -> bytes:
        buffer = io.BytesIO()
        SimpleDocTemplate(
            buffer, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=18 * mm,
            bottomMargin=16 * mm, title=self.title, author=SYSTEM_NAME, creator=SYSTEM_NAME,
            subject=self.label, lang="uk",
        ).build(self.story, canvasmaker=self._canvas)
        return buffer.getvalue()

    def _canvas(self, *args: Any, **kwargs: Any) -> Canvas:
        return _NumberedCanvas(self, *args, **kwargs)

    def decorate(self, canvas: Canvas, page: int, pages: int) -> None:
        """Header and footer: a single printed sheet must still say what it is."""
        top, bottom, right = A4[1] - 11 * mm, 10 * mm, A4[0] - MARGIN
        canvas.setFont(FONT, 7.5)
        canvas.setFillColor(HexColor(MUTED))
        canvas.drawString(MARGIN, top, self.label)
        canvas.drawString(MARGIN, bottom,
                          f"{SYSTEM_NAME} · створено {self.created:%d.%m.%Y %H:%M}")
        canvas.drawRightString(right, bottom, f"Сторінка {page} з {pages}")
        if self.is_demo:
            canvas.setFont(BOLD, 8)
            canvas.setFillColor(HexColor(BANNERS["demo"]))
            canvas.drawRightString(right, top, "DEMO · синтетичні дані")
        canvas.setStrokeColor(HexColor(LINE))
        canvas.line(MARGIN, top - 2 * mm, right, top - 2 * mm)
        canvas.line(MARGIN, bottom + 4 * mm, right, bottom + 4 * mm)


def _table_style(*, header: bool) -> TableStyle:
    commands: list[tuple[Any, ...]] = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, HexColor(LINE)),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
    if header:
        commands.append(("BACKGROUND", (0, 0), (-1, 0), HexColor(HEAD)))
    return TableStyle(commands)


class _NumberedCanvas(Canvas):
    """Postpones the pages until their total number is known («page 2 of 5»)."""

    def __init__(self, document: Document, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._document = document
        self._pages: list[dict[str, Any]] = []

    def showPage(self) -> None:  # ReportLab's name
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        pages = self._pages
        for number, state in enumerate(pages, start=1):
            self.__dict__.update(state)
            self._document.decorate(self, number, len(pages))
            super().showPage()
        super().save()
