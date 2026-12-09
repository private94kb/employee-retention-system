"""Excel template and DEMO data generator."""

import hashlib
from collections import Counter

import pytest
from openpyxl import Workbook, load_workbook

from people_analytics import data_schema as ds
from people_analytics.demo import synthetic
from people_analytics.demo.synthetic import (
    LONG_PLAN,
    WAVES,
    DemoGenerator,
    write_demo,
    write_template,
)
from people_analytics.methodology import load_methodology
from people_analytics.settings import get_settings


@pytest.fixture(scope="module")
def m():
    return load_methodology()


@pytest.fixture(scope="module")
def demo_path(tmp_path_factory, m):
    return write_demo(tmp_path_factory.mktemp("demo"), seed=7, methodology=m)


@pytest.fixture(scope="module")
def demo_wb(demo_path):
    return load_workbook(demo_path)


@pytest.fixture(scope="module")
def dataset(m):
    return DemoGenerator(m, seed=7).generate()


def sheet_rows(ws) -> list[dict]:
    rows = list(ws.iter_rows(values_only=True))
    header = rows[0]
    return [dict(zip(header, r, strict=True)) for r in rows[1:]]


def test_response_columns_generated_from_methodology(m):
    codes = [c.code for c in ds.response_columns(m)]
    assert codes[: len(m.metadata)] == [f.id for f in m.metadata]
    assert codes[len(m.metadata):] == list(m.questions)


def test_demo_file_has_all_sheets_and_columns(demo_wb, m):
    assert demo_wb.sheetnames == list(ds.SHEET_NAMES)
    for spec in ds.workbook_sheets(m):
        header = [c.value for c in demo_wb[spec.name][1]]
        assert header == list(spec.codes), spec.name


def test_demo_marking(demo_path, demo_wb):
    assert "DEMO" in demo_path.name
    info = {r["key"]: r["value"] for r in sheet_rows(demo_wb[ds.SHEET_INFO])}
    assert info[ds.INFO_DATASET_TYPE] == ds.DATASET_DEMO
    assert "DEMO" in info["warning"]
    assert info[ds.INFO_METHODOLOGY_VERSION] == "v3"
    assert "DEMO" in demo_wb.properties.title
    assert "DEMO" in demo_wb.properties.keywords
    custom = {p.name: p.value for p in demo_wb.custom_doc_props}
    assert custom["DEMO"] == "true"


def test_demo_values_encode_with_methodology(demo_wb, m):
    rows = sheet_rows(demo_wb[ds.SHEET_RESPONSES])
    for row in rows:
        for qid in m.questions:
            m.encode(qid, row[qid])  # raises EncodingError on any value outside the scale


def test_demo_population_shape(dataset):
    first = [r for r in dataset.responses if r["survey_id"] == WAVES[0][0]]
    assert {r["survey_id"] for r in dataset.responses} == {sid for sid, _ in WAVES}
    assert 120 <= len({r["employee_id"] for r in first}) <= 160
    teams = Counter(r["team"] for r in first)
    assert len(teams) == 6
    assert min(teams.values()) < 5  # one team below the anonymity threshold
    assert dataset.terminations, "there must be leavers between waves"
    assert dataset.info["hires_after_first_wave"] > 0
    assert dataset.info["transfers"] > 0


def test_demo_missing_and_contradictions(dataset, m):
    assert 0.015 <= dataset.info["missing_ratio_scored"] <= 0.05
    assert dataset.info["anomaly_quit_no_but_job_search"] == 3
    keys = Counter((r["employee_id"], r["survey_id"]) for r in dataset.responses)
    assert sum(1 for n in keys.values() if n > 1) == 1
    flagged = [r for r in dataset.responses
               if m.encode("B7_Q1", r["B7_Q1"]).code == "no"
               and m.encode("B7_Q3", r["B7_Q3"]).code in {"active", "interviewing"}]
    assert len(flagged) >= 3


def test_leavers_do_not_answer_after_leaving(dataset):
    left_on = {t["employee_id"]: t["termination_date"] for t in dataset.terminations}
    for row in dataset.responses:
        if row["employee_id"] in left_on:
            assert row["survey_date"] < left_on[row["employee_id"]]


def test_retro_events_have_imprecise_dates(dataset):
    precisions = {e["event_date_precision"] for e in dataset.retro}
    assert len(precisions) >= 3
    assert all(e["response_date"] for e in dataset.retro)
    assert dataset.info["anomaly_termination_before_event"] == 1


def test_open_answers_present(dataset):
    texts = [r["OPEN_2"] for r in dataset.responses if r["OPEN_2"]]
    assert len(texts) > 20
    assert any("і" in t or "ї" in t for t in texts)  # Ukrainian text


def test_current_state_question_does_not_change_other_demo_data(m):
    old = load_methodology(get_settings().methodology_file("v1"))
    before, after = DemoGenerator(old, seed=42).generate(), DemoGenerator(m, seed=42).generate()
    assert not any("OPEN_8" in r for r in before.responses)
    assert [{k: v for k, v in r.items() if k != "OPEN_8"} for r in after.responses] == (
        before.responses)
    assert (after.retro, after.terminations) == (before.retro, before.terminations)
    answered = sum(bool(r["OPEN_8"]) for r in after.responses)
    assert 0.5 < answered / len(after.responses) < 0.7
    assert after.info["anomaly_text_scale_mismatch"] == 6


def test_generation_is_reproducible(m):
    a = DemoGenerator(m, seed=3).generate()
    b = DemoGenerator(m, seed=3).generate()
    assert a.responses == b.responses
    assert a.retro == b.retro and a.terminations == b.terminations


def test_template_is_empty_with_dropdowns(tmp_path, m):
    path = write_template(tmp_path, m)
    wb = load_workbook(path)
    assert wb.sheetnames == list(ds.SHEET_NAMES)
    responses = wb[ds.SHEET_RESPONSES]
    assert responses.max_row == 1
    info = {r["key"]: r["value"] for r in sheet_rows(wb[ds.SHEET_INFO])}
    assert info[ds.INFO_DATASET_TYPE] == ds.DATASET_TEMPLATE
    validated = {str(dv.sqref).split(":")[0] for dv in responses.data_validations.dataValidation}
    header = {c.value: c.column_letter for c in responses[1]}
    assert f"{header['B2_Q1']}2" in validated
    assert f"{header['B6_Q1']}2" in validated
    reference = wb[ds.SHEET_REFERENCE]
    assert [c.value for c in reference[1]][:6] == [
        "code", "block", "text", "scale", "required", "notes",
    ]


# --------------------------------------------------------------------------- stage 8: long file


@pytest.fixture(scope="module")
def long_dataset(m):
    return DemoGenerator(m, seed=42, plan=LONG_PLAN).generate()


def test_short_demo_is_unchanged(m):
    """Screens and figures of the earlier stages were checked on exactly this data."""
    data = DemoGenerator(m, seed=42).generate()
    digest = hashlib.sha256(repr((data.responses, data.retro, data.terminations)).encode())
    assert digest.hexdigest() == ("efc376d1e6c28a76e917047b7b347468"
                                  "254a21f78dbf40232badd5506de846e4")
    assert data.info[ds.INFO_KNOWN_UNTIL] == "2026-11-30"


def test_long_demo_size(long_dataset):
    waves = Counter(r["survey_id"] for r in long_dataset.responses)
    assert len(waves) == 8 and min(waves.values()) >= 270
    assert long_dataset.info[ds.INFO_KNOWN_UNTIL] == "2026-11-30"
    assert long_dataset.info[ds.INFO_DATASET_TYPE] == ds.DATASET_DEMO


def test_long_and_short_demo_do_not_overlap(m, dataset, long_dataset):
    for column in ("employee_id", "survey_id"):
        assert not ({r[column] for r in dataset.responses}
                    & {r[column] for r in long_dataset.responses})


def test_long_demo_file_name(tmp_path, m, monkeypatch):
    monkeypatch.setattr(synthetic, "build_workbook", lambda *_: Workbook())
    assert write_demo(tmp_path, 42, m, LONG_PLAN).name == "DEMO_long_survey_v3_seed42.xlsx"


def test_template_has_a_place_for_the_date(tmp_path, m):
    wb = load_workbook(write_template(tmp_path, m))
    assert ds.INFO_KNOWN_UNTIL in {r["key"] for r in sheet_rows(wb[ds.SHEET_INFO])}
