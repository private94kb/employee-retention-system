"""Methodology config: loading, validation, answer encoding, risk levels, fingerprints."""

import copy
import math

import pytest
import yaml

from people_analytics.methodology import (
    EncodingError,
    MethodologyError,
    load_methodology,
    normalize_label,
    parse_methodology,
)
from people_analytics.settings import get_settings


@pytest.fixture(scope="module")
def raw() -> dict:
    with get_settings().methodology_file("v1").open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


@pytest.fixture(scope="module")
def m():
    return load_methodology(get_settings().methodology_file("v1"))


def mutated(raw: dict, change) -> dict:
    data = copy.deepcopy(raw)
    change(data)
    return data


# --------------------------------------------------------------------------- loading


def test_v1_loads_with_all_question_ids(m):
    expected = (
        [f"B2_Q{i}" for i in range(1, 7)]
        + [f"B3_Q{i}" for i in range(1, 7)]
        + [f"B4_Q{i}" for i in range(1, 8)]
        + [f"B5_Q{i}" for i in range(1, 7)]
        + [f"B6_Q{i}" for i in range(1, 6)]
        + [f"B7_Q{i}" for i in range(1, 6)]
        + ["B7_Q5_COMMENT"]
        + [f"OPEN_{i}" for i in range(1, 8)]
    )
    assert list(m.questions) == expected
    assert m.version == "v1"
    assert m.question("B7_Q5_COMMENT").comment_for == "B7_Q5"


def test_v2_only_adds_a_question_and_keeps_every_index_comparable(m):
    v2 = load_methodology(get_settings().methodology_file("v2"))
    assert v2.version == "v2"
    assert set(v2.questions) - set(m.questions) == {"OPEN_8"}
    assert not v2.question("OPEN_8").is_scored
    assert list(v2.indices) == list(m.indices)
    assert all(v2.item_set_hash(code) == m.item_set_hash(code) for code in m.indices)
    assert v2.item_set_hash() != m.item_set_hash()
    assert (v2.risk_levels, v2.problem_threshold, v2.index_factor_map, v2.dynamics) == (
        m.risk_levels, m.problem_threshold, m.index_factor_map, m.dynamics)


def test_v3_only_extends_stay_factors(m):
    v2 = load_methodology(get_settings().methodology_file("v2"))
    v3 = load_methodology(get_settings().methodology_file("v3"))
    assert get_settings().methodology_version == v3.version == "v3"
    assert set(v3.questions) == set(v2.questions)
    assert all(v3.item_set_hash(code) == v2.item_set_hash(code) for code in v2.indices)
    assert v3.item_set_hash() != v2.item_set_hash()
    changed = {q for q in v2.questions
               if v2.question(q).signature() != v3.question(q).signature()}
    assert changed == {"B7_Q4", "B7_Q5"}
    assert v3.encode_choices("B7_Q4", "Краща взаємодія з керівником; перегляд компенсації ") == (
        "manager", "compensation")
    assert v3.encode_choices("B7_Q4", "Краща взаємодія з менеджером") == ("manager",)
    assert v3.encode_choices("B7_Q4", "Усе перелічене") == ("all",)
    assert v3.choice_factors("B7_Q4", ("all", "team")) == ("team",)
    assert v3.encode_choices("B7_Q5", "Усе перелічене") == ("all",)
    with pytest.raises(EncodingError):
        v2.encode_choices("B7_Q4", "Краща взаємодія з керівником")


def test_aliases_do_not_change_fingerprints_of_versions_without_them(m, raw):
    # Hashes of v1 and v2 are stored in the database and must stay the same.
    assert all(not o.aliases for s in m.scales.values() for o in s.options)
    assert m.scales["stay_factors"].signature()["options"][0] == [
        "workload", "Зміна навантаження", None, None, "workload"]


@pytest.mark.parametrize("aliases, error", [
    ("Краща взаємодія з керівником", "списком рядків"),
    (["  "], "списком рядків"),
    (["Перегляд компенсації"], "означає і"),
])
def test_invalid_aliases(raw, aliases, error):
    def change(data):
        data["scales"]["stay_factors"]["options"][3]["aliases"] = aliases
    with pytest.raises(MethodologyError, match=error):
        parse_methodology(mutated(raw, change))


def test_v1_scales_metadata_and_factors(m):
    for scale in ("likert5", "frequency5", "quit_thoughts", "job_search", "yes_no",
                  "yes_no_decline", "stay_factors", "text"):
        assert scale in m.scales
    assert m.scales["stay_factors"].max_choices == 3
    assert {f.id for f in m.metadata} >= {"employee_id", "team", "survey_date", "survey_id"}
    assert len(m.factors) == 15
    for index_code, factors in m.index_factor_map.items():
        assert index_code in m.indices
        assert all(f in m.factors for f in factors)


def test_v1_indices(m):
    assert abs(sum(m.indices["engagement"].components.values()) - 1) < 1e-9
    assert m.indices["burnout"].direction == "lower_is_better"
    assert m.indices["attrition_intent"].direction == "lower_is_better"
    assert m.indices["task"].direction == "higher_is_better"
    intent = {i.question_id: i for i in m.indices["attrition_intent"].items}
    assert intent["B7_Q2"].reverse and intent["B7_Q2"].weight == 0.3
    assert "B2_Q6" in m.indices["development"].question_ids
    assert m.indices["recovery"].question_ids == ("B3_Q5", "B3_Q6")


# --------------------------------------------------------------------------- validation


def test_engagement_weights_must_sum_to_one(raw):
    data = mutated(raw, lambda d: d["indices"]["engagement"]["components"].update(task=0.5))
    with pytest.raises(MethodologyError, match="сума ваг"):
        parse_methodology(data)


def test_weighted_index_weights_must_sum_to_one(raw):
    def change(d):
        d["indices"]["attrition_intent"]["items"][0]["weight"] = 0.9

    with pytest.raises(MethodologyError, match="сума ваг"):
        parse_methodology(mutated(raw, change))


def test_negative_weight_rejected(raw):
    def change(d):
        comps = d["indices"]["engagement"]["components"]
        comps["task"], comps["workload"] = -0.1667, 0.5001

    with pytest.raises(MethodologyError, match="додатними"):
        parse_methodology(mutated(raw, change))


def test_unknown_scale_rejected(raw):
    data = mutated(raw, lambda d: d["questions"][0].update(scale="no_such_scale"))
    with pytest.raises(MethodologyError, match="no_such_scale"):
        parse_methodology(data)


def test_unknown_question_in_index_rejected(raw):
    data = mutated(raw, lambda d: d["indices"]["task"]["items"].append("B2_Q99"))
    with pytest.raises(MethodologyError, match="B2_Q99"):
        parse_methodology(data)


def test_unknown_factor_rejected(raw):
    data = mutated(raw, lambda d: d["index_factor_map"].update(task=["boredom"]))
    with pytest.raises(MethodologyError, match="boredom"):
        parse_methodology(data)


def test_risk_level_gap_rejected(raw):
    data = mutated(raw, lambda d: d["risk_levels"]["levels"][1].update(min=40))
    with pytest.raises(MethodologyError, match="Розрив"):
        parse_methodology(data)


def test_risk_level_overlap_rejected(raw):
    # Enabling «critical» without narrowing «high» makes the levels overlap.
    data = mutated(raw, lambda d: d["risk_levels"]["levels"][3].update(enabled=True))
    with pytest.raises(MethodologyError, match="перетинаються"):
        parse_methodology(data)


def test_critical_level_can_be_enabled(raw):
    def change(d):
        d["risk_levels"]["levels"][2]["max"] = 85
        d["risk_levels"]["levels"][3]["enabled"] = True

    m = parse_methodology(mutated(raw, change))
    assert m.risk_level(90).code == "critical"
    assert m.risk_level(84.9).code == "high"


def test_risk_levels_must_cover_0_to_100(raw):
    data = mutated(raw, lambda d: d["risk_levels"]["levels"][2].update(max=90))
    with pytest.raises(MethodologyError, match="100"):
        parse_methodology(data)


def test_unquoted_yaml_no_is_rejected(raw):
    # YAML parses a bare `no` as False; a boolean option code must not slip through.
    data = mutated(raw, lambda d: d["scales"]["yes_no"]["options"][1].update(code=False))
    with pytest.raises(MethodologyError, match="рядком"):
        parse_methodology(data)


def test_all_errors_reported_together(raw):
    def change(d):
        d["indices"]["engagement"]["components"]["task"] = 0.9
        d["index_factor_map"]["task"] = ["boredom"]

    with pytest.raises(MethodologyError) as exc:
        parse_methodology(mutated(raw, change))
    assert len(exc.value.errors) >= 2


# --------------------------------------------------------------------------- encoding


@pytest.mark.parametrize(("raw_value", "score"), [(1, 0), (2, 25), (3, 50), (4, 75), (5, 100)])
def test_likert_normalization(m, raw_value, score):
    assert m.encode("B2_Q1", raw_value).score == score


@pytest.mark.parametrize("raw_value", [4, 4.0, "4", " 4 ", "4,0", "Скоріше погоджуюся"])
def test_likert_accepts_number_forms_and_label(m, raw_value):
    answer = m.encode("B2_Q1", raw_value)
    assert answer.value == 4 and answer.score == 75


def test_reverse_coding(raw):
    m = parse_methodology(mutated(raw, lambda d: d["questions"][0].update(reverse=True)))
    assert m.encode("B2_Q1", 1).score == 100  # 6 − 1 = 5 → 100
    assert m.encode("B2_Q1", 2).score == 75
    assert m.encode("B2_Q1", 5).score == 0
    assert m.encode("B2_Q1", 2).value == 2  # the raw answer is kept unchanged


@pytest.mark.parametrize("blank", [None, "", "   ", float("nan")])
def test_missing_is_none_not_zero(m, blank):
    for qid in ("B2_Q1", "B6_Q1", "B7_Q1", "OPEN_1"):
        answer = m.encode(qid, blank)
        assert answer.score is None
        assert answer.is_missing
    assert m.encode_choices("B7_Q4", blank) == ()


def test_pandas_na_is_missing(m):
    pd = pytest.importorskip("pandas")
    assert m.encode("B2_Q1", pd.NA).is_missing
    assert m.encode("B2_Q1", pd.NaT).is_missing


@pytest.mark.parametrize("bad", [0, 6, -1, 3.5, "abc", "так", True])
def test_out_of_scale_rejected(m, bad):
    with pytest.raises(EncodingError):
        m.encode("B2_Q1", bad)


def test_frequency_scale(m):
    expected = {"Ніколи": 0, "Рідко": 25, "Іноді": 50, "Часто": 75, "Майже завжди": 100}
    for label, score in expected.items():
        assert m.encode("B6_Q1", label).score == score
    assert m.encode("B6_Q1", "  майже   ЗАВЖДИ ").score == 100
    assert m.encode("B6_Q1", 4).code == "often"
    with pytest.raises(EncodingError):
        m.encode("B6_Q1", "Завжди")


def test_category_scales(m):
    assert m.encode("B7_Q1", "Так, досить часто").score == 50
    assert m.encode("B7_Q1", "Уже прийняв(-ла) рішення звільнитися").score == 100
    assert m.encode("B7_Q3", "Маю пропозицію від іншого роботодавця").score == 100
    assert m.encode("B7_Q1", "Ні, взагалі не замислювався(-лася)").code == "no"
    # Typographic apostrophes are matched with the plain one.
    assert normalize_label("Кар’єра ") == normalize_label("кар'єра")
    assert m.encode("B7_Q5", "Можливості розвитку").choices == ("development",)


def test_text_is_kept(m):
    assert m.encode("OPEN_2", "  Навантаження ").text == "Навантаження"


def test_multi_choice_with_limit(m):
    codes = m.encode_choices("B7_Q4", "Зміна навантаження; Перегляд компенсації")
    assert codes == ("workload", "compensation")
    assert m.encode_choices("B7_Q4", ["Інше", "Інше"]) == ("other",)
    assert m.encode_choices("B7_Q4", "Зміна навантаження, Інше") == ("workload", "other")
    assert m.choice_factors("B7_Q4", codes) == ("workload", "compensation")
    with pytest.raises(EncodingError, match="не більше 3"):
        m.encode_choices(
            "B7_Q4",
            "Зміна навантаження; Перегляд компенсації; Інше; Можливості розвитку",
        )
    with pytest.raises(EncodingError):
        m.encode_choices("B7_Q4", "Зміна навантаження; Щось нове")


def test_single_choice_override_on_multi_scale(m):
    with pytest.raises(EncodingError, match="не більше 1"):
        m.encode_choices("B7_Q5", "Інше; Можливості розвитку")


# --------------------------------------------------------------------------- risk levels


@pytest.mark.parametrize(
    ("value", "level"),
    [(0, "low"), (33, "low"), (33.9, "low"), (34, "medium"), (66, "medium"),
     (66.99, "medium"), (67, "high"), (100, "high")],
)
def test_risk_level_boundaries(m, value, level):
    assert m.risk_level(value).code == level


def test_risk_level_missing_and_invalid(m):
    assert m.risk_level(None) is None
    assert m.risk_level(math.nan) is None
    with pytest.raises(ValueError):
        m.risk_level(101)
    with pytest.raises(ValueError):
        m.risk_level(-1)


def test_critical_disabled_by_default(m):
    assert [lvl.code for lvl in m.enabled_risk_levels] == ["low", "medium", "high"]


# --------------------------------------------------------------------------- fingerprints


def test_item_set_hash_is_stable(raw, m):
    assert m.item_set_hash() == parse_methodology(copy.deepcopy(raw)).item_set_hash()
    assert m.item_set_hash("task") == parse_methodology(copy.deepcopy(raw)).item_set_hash("task")


def test_item_set_hash_changes_with_item_set(raw, m):
    changed = parse_methodology(
        mutated(raw, lambda d: d["indices"]["task"]["items"].remove("B2_Q5"))
    )
    assert changed.item_set_hash("task") != m.item_set_hash("task")
    assert changed.item_set_hash() != m.item_set_hash()
    # Engagement depends on task, so it is no longer comparable either; burnout still is.
    assert changed.item_set_hash("engagement") != m.item_set_hash("engagement")
    assert changed.item_set_hash("burnout") == m.item_set_hash("burnout")


def test_item_set_hash_changes_with_wording_and_scale(raw, m):
    reworded = parse_methodology(
        mutated(raw, lambda d: d["questions"][0].update(text="Інше формулювання."))
    )
    assert reworded.item_set_hash("task") != m.item_set_hash("task")

    def rescore(d):
        d["scales"]["frequency5"]["options"][1]["score"] = 20

    assert parse_methodology(mutated(raw, rescore)).item_set_hash("burnout") != m.item_set_hash(
        "burnout"
    )
