"""Stage 9: the documents keep up with the code (TZ §25.4)."""

from __future__ import annotations

import re

import pytest

from people_analytics.data_schema import workbook_sheets
from people_analytics.db import models
from people_analytics.db.base import Base, IdentityBase
from people_analytics.methodology import load_methodology
from people_analytics.settings import PROJECT_ROOT, Settings

DOCS = PROJECT_ROOT / "docs"
GUIDES = [PROJECT_ROOT / "README.md", *sorted(DOCS.glob("*.md"))]
DICTIONARY = (DOCS / "data_dictionary.md").read_text(encoding="utf-8")


def table_section(name: str) -> str:
    found = re.search(rf"^\*\*`{name}`\*\*.*$", DICTIONARY, re.MULTILINE)
    assert found, f"{name} is not described"
    return found.group()


@pytest.mark.parametrize("table", [
    *Base.metadata.sorted_tables, *IdentityBase.metadata.sorted_tables], ids=lambda t: t.name)
def test_every_column_is_described(table):
    assert models  # registers the tables
    section = table_section(table.name)
    assert [c.name for c in table.columns if c.name != "id" and f"`{c.name}`" not in section] == []


def test_every_workbook_column_is_described():
    sheets = workbook_sheets(load_methodology())
    assert [c for s in sheets for c in s.codes if f"`{c}`" not in DICTIONARY] == []


def test_every_parameter_is_described():
    names = [f"PA_{name.upper()}" for name in Settings.model_fields]
    assert [n for n in names if f"`{n}`" not in DICTIONARY] == []


@pytest.mark.parametrize("path", GUIDES, ids=lambda p: p.name)
def test_links_lead_to_files(path):
    links = re.findall(r"\]\((?!https?://|#)([^)#]+)", path.read_text(encoding="utf-8"))
    assert [link for link in links if not (path.parent / link).exists()] == []
