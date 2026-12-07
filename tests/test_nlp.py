"""Stage 7: analysis of open answers (TZ §9.2)."""

from __future__ import annotations

import copy
import time

import pytest
import yaml
from sqlalchemy import func, select

from people_analytics.db.models import (
    Submission,
    TextAnalysis,
    TextClassification,
)
from people_analytics.demo.synthetic import FACTOR_TEXTS
from people_analytics.methodology import load_methodology
from people_analytics.services.nlp_service import (
    Sentiment,
    TextAnalyzer,
    analyze_missing,
    get_analyzer,
    stored_result,
    summary,
)
from people_analytics.settings import get_settings
from tests.test_analytics import World

M = load_methodology()


@pytest.fixture(scope="module")
def nlp():
    return get_analyzer()


def factors(result):
    return {f.factor: f.confidence for f in result.factors}


# --------------------------------------------------------------------------- confidence


@pytest.mark.parametrize(("text", "question", "factor", "confidence"), [
    ("Бракує ресурсів.", "OPEN_8", "lack_resources", 0.8),          # a problem phrase
    ("Зарплата низька.", "OPEN_8", "compensation", 0.7),            # topic + negative word
    ("Зарплата.", "OPEN_2", "compensation", 0.7),                   # answer to «what was the cause»
    ("Краща атмосфера.", "OPEN_5", "team", 0.7),                    # a wish
    ("Була розмова про зарплату.", "OPEN_8", "compensation", 0.5),  # only a topic
    ("Зарплата низька. Мало платять.", "OPEN_8", "compensation", 0.94),
    ("Переробки. Перевантаження. Забагато роботи.", "OPEN_8", "workload", 0.95),
])
def test_confidence_follows_the_published_weights(nlp, text, question, factor, confidence):
    match = next(f for f in nlp.analyze(text, question).factors if f.factor == factor)
    assert match.confidence == pytest.approx(confidence)
    assert match.needs_review == (confidence < 0.6)


@pytest.mark.parametrize("text", [
    "З колегами комфортно.", "Навантаження зменшилося, стало краще.",
    "Так, навантаження трохи зменшилося.", "Керівник підтримує мене.",
    "Конфліктів немає.", "Немає конфліктів у команді.", "Не відчуваю вигорання.",
    "Мені комфортно, маю підтримку й цікаві завдання.", "Зарплату підвищили.",
    "Дуже люблю свою команду.",
])
def test_good_news_is_not_a_problem(nlp, text):
    assert factors(nlp.analyze(text, "OPEN_8")) == {}


def test_negation_turns_praise_into_a_complaint(nlp):
    result = nlp.analyze("Мені не комфортно в команді.", "OPEN_8")
    assert factors(result) == {"team": pytest.approx(0.7)}
    assert result.sentiment is Sentiment.NEGATIVE


def test_judgement_belongs_to_the_nearest_topic(nlp):
    result = nlp.analyze("Команда чудова, але зарплата низька.", "OPEN_8")
    assert set(factors(result)) == {"compensation"}
    assert result.sentiment is Sentiment.MIXED
    assert set(factors(nlp.analyze("Керівник хороший, зарплата низька.", "OPEN_8"))) == {
        "compensation"}


def test_several_factors_have_one_primary(nlp):
    result = nlp.analyze("Немає балансу і часті переробки. Зарплата низька.", "OPEN_8")
    assert set(factors(result)) == {"work_life_balance", "workload", "compensation"}
    assert [f.factor for f in result.factors if f.is_primary] == ["work_life_balance"]
    assert result.factors[0].is_primary


# --------------------------------------------------------------------------- whole text


@pytest.mark.parametrize("text", ["немає", "-", "Нічого", "  ", "...", "Важко сказати.", "123"])
def test_no_content_no_analysis(nlp, text):
    assert nlp.analyze(text, "OPEN_2") is None


@pytest.mark.parametrize(("text", "sentiment"), [
    ("Почуваюся добре, робота подобається.", Sentiment.POSITIVE),
    ("Почуваюся погано.", Sentiment.NEGATIVE),
    ("Не погано.", Sentiment.POSITIVE),
    ("Робота цікава, але інколи важко.", Sentiment.MIXED),
    ("Працюю над проєктом.", Sentiment.NEUTRAL),
    ("Не думаю про звільнення, усе нормально.", Sentiment.POSITIVE),
    ("Ситуація не змінилася.", Sentiment.NEUTRAL),
    ("Колеги не відповідають на листи.", Sentiment.NEGATIVE),
    ("Немає мотивації.", Sentiment.NEGATIVE),
    ("Керівник не підтримує в складних ситуаціях.", Sentiment.NEGATIVE),
    ("Особисті обставини.", Sentiment.NEUTRAL),
])
def test_sentiment(nlp, text, sentiment):
    assert nlp.analyze(text, "OPEN_8").sentiment is sentiment


def test_wishes_have_no_sentiment(nlp):
    assert nlp.analyze("Краща атмосфера.", "OPEN_5").sentiment is None


@pytest.mark.parametrize("text", [
    "Мне плохо, зарплата маленькая и начальник кричит.", "Мы очень устали.",
    "The salary is too low."])
def test_other_languages_are_left_for_review(nlp, text):
    result = nlp.analyze(text, "OPEN_8")
    assert (result.language, result.factors, result.sentiment) == ("other", (), None)
    assert result.needs_review


def test_key_phrases_are_quotes(nlp):
    text = "Останнім часом важко.\nДоводиться  працювати ввечері, а зарплата низька!"
    result = nlp.analyze(text, "OPEN_8")
    assert result.key_phrases and all(p in text for p in result.key_phrases)
    assert "працювати ввечері" in result.key_phrases


def test_a_quote_keeps_its_negation(nlp):
    assert nlp.analyze("Не подобається атмосфера.", "OPEN_8").key_phrases == (
        "Не подобається атмосфера",)


def test_denied_phrase_does_not_spoil_the_next_topic(nlp):
    result = nlp.analyze("Я не вигоріла, просто відпустка була давно.", "OPEN_8")
    assert [(f.factor, f.needs_review) for f in result.factors] == [("work_life_balance", True)]


def test_kinds_of_apostrophe_are_equal(nlp):
    expected = factors(nlp.analyze("Немає зворотного зв'язку.", "OPEN_8"))
    assert "manager" in expected
    for sign in "’ʼ`":
        assert factors(nlp.analyze(f"Немає зворотного зв{sign}язку.", "OPEN_8")) == expected


def test_summary_only_retells_what_was_found(nlp):
    labels = {code: f.label for code, f in M.factors.items()}
    assert summary(nlp.analyze("Зарплата низька.", "OPEN_8"), labels) == (
        "Негативна оцінка. Фактори: компенсація. Ключові фрази: «Зарплата низька».")
    unsure = summary(nlp.analyze("Була розмова про зарплату.", "OPEN_8"), labels)
    assert "компенсація (потребує перевірки)" in unsure
    assert "не українською" in summary(nlp.analyze("Мы очень устали.", "OPEN_8"), labels)


def test_long_text_is_fast(nlp):
    started = time.perf_counter()
    nlp.analyze("Зарплата низька, керівник не підтримує. " * 500, "OPEN_8")
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("factor", [f for f in FACTOR_TEXTS if f != "other"])
def test_demo_causes_are_recognised(nlp, factor):
    """A regression check only: these texts and the dictionary have the same author."""
    for text in FACTOR_TEXTS[factor]["cause"]:
        found = {f.factor for f in nlp.analyze(text, "OPEN_2").factors if not f.needs_review}
        assert factor in found, (text, found)


# --------------------------------------------------------------------------- storage


@pytest.fixture
def world(db, settings):
    w = World(db, settings)
    yield w
    w.session.close()


def test_missing_texts_are_analysed_once(world, db):
    world.answer("S1", "А", "1")
    world.text("S1", "1", OPEN_8="Зарплата низька. Бракує ресурсів.", OPEN_2="-")
    world.session.commit()
    assert analyze_missing(db.session_factory) == 2
    assert analyze_missing(db.session_factory) == 0
    with db.session_factory() as s:
        empty, state = sorted(s.scalars(select(TextAnalysis)), key=lambda a: a.language)
        assert (empty.language, stored_result(empty)) == ("none", None)
        assert state.algorithm_version == get_analyzer().version
        assert stored_result(state) == get_analyzer().analyze(
            "Зарплата низька. Бракує ресурсів.", "OPEN_8")
        state.algorithm_version = "dict-uk-0"  # an older result is kept, not replaced
        s.commit()
    assert analyze_missing(db.session_factory) == 0


def test_analysis_is_deleted_with_the_answer(world, db):
    world.answer("S1", "А", "1")
    world.text("S1", "1", OPEN_8="Зарплата низька.")
    world.save()
    with db.session_factory() as s:
        s.delete(s.scalars(select(Submission)).one())
        s.commit()
        assert s.scalar(select(func.count(TextAnalysis.id))) == 0
        assert s.scalar(select(func.count(TextClassification.id))) == 0


# --------------------------------------------------------------------------- configuration


def test_dictionary_covers_the_catalogue(nlp):
    assert set(nlp.factors) == set(M.factors)
    assert nlp.present_questions == {"OPEN_8", "B7_Q5_COMMENT"}
    assert nlp.questions <= set(M.questions)


def test_broken_dictionary_lists_all_problems():
    path = get_settings().config_dir / "nlp_factors_uk.yaml"
    data = copy.deepcopy(yaml.safe_load(path.read_text(encoding="utf-8")))
    data["factors"]["salary"] = {"phrases": ["мало"], "topics": [], "relief": []}
    data["weights"]["phrase"] = 1.5
    with pytest.raises(ValueError) as error:
        TextAnalyzer(data, factor_codes=set(M.factors))
    assert "salary" in str(error.value) and "phrase" in str(error.value)
