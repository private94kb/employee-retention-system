"""Dictionary-based analysis of open answers in Ukrainian (TZ §9.2).

Transparent rules, no model and no network. A factor is reported only for words that are in the
text, key phrases are quotes, and unsure results are marked for review. «Confidence» tells how
explicitly a factor is named; it is not a probability. The analysis never changes indices.
"""

from __future__ import annotations

import enum
import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import pymorphy3
import yaml
from sqlalchemy import Select, select
from sqlalchemy.orm import Session, sessionmaker

from people_analytics.db.models import (
    Question,
    Submission,
    SurveyResponse,
    TextAnalysis,
    TextClassification,
)
from people_analytics.db.session import session_scope
from people_analytics.methodology import load_methodology
from people_analytics.settings import get_settings

UKRAINIAN, OTHER, NO_CONTENT = "uk", "other", "none"
MAX_GAP = 2  # other words allowed between the words of a phrase
MAX_PHRASES = 5
MAX_PHRASE_WORDS = 10
NEUTRAL_FACTOR = "other"  # personal circumstances say nothing about the attitude to work
KNOWN_WORDS = 0.7  # share of Ukrainian words in a text without distinctive letters

WORD = re.compile(r"[^\W\d_]+(?:['-][^\W\d_]+)*")
SENTENCE_END = re.compile(r"[.!?;\n…]")
APOSTROPHES = str.maketrans("’ʼ`‘", "''''")  # one to one: positions in the text do not move


class Sentiment(enum.StrEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    MIXED = "mixed"
    NEUTRAL = "neutral"


SENTIMENT_LABELS = {
    Sentiment.POSITIVE: "Позитивна оцінка", Sentiment.NEGATIVE: "Негативна оцінка",
    Sentiment.MIXED: "Змішана оцінка", Sentiment.NEUTRAL: "Без явної оцінки"}


@dataclass(frozen=True)
class FactorMatch:
    factor: str
    confidence: float
    needs_review: bool
    is_primary: bool


@dataclass(frozen=True)
class TextResult:
    language: str
    sentiment: Sentiment | None  # None for wishes and unsupported languages
    factors: tuple[FactorMatch, ...]  # the primary one first
    key_phrases: tuple[str, ...]  # fragments of the answer: as sensitive as the answer itself
    needs_review: bool

    @property
    def confident_factors(self) -> tuple[str, ...]:
        return tuple(f.factor for f in self.factors if not f.needs_review)


def summary(result: TextResult, labels: Mapping[str, str]) -> str:
    """Short retelling made only of what was found."""
    if result.language != UKRAINIAN:
        return "Текст не українською, автоматичний аналіз не виконано. Потребує перевірки."
    parts = [SENTIMENT_LABELS[result.sentiment]] if result.sentiment else []
    if result.factors:
        names = [labels.get(f.factor, f.factor).lower()
                 + (" (потребує перевірки)" if f.needs_review else "") for f in result.factors]
        parts.append(f"Фактори: {', '.join(names)}")
    if result.key_phrases:
        parts.append("Ключові фрази: " + ", ".join(f"«{p}»" for p in result.key_phrases))
    return ". ".join(parts or ["Факторів не виявлено"]) + "."


def stored_result(row: TextAnalysis) -> TextResult | None:
    if row.language == NO_CONTENT:
        return None
    return TextResult(
        row.language, Sentiment(row.sentiment) if row.sentiment else None,
        tuple(FactorMatch(f.factor, f.confidence, f.needs_review, f.is_primary)
              for f in row.factors), tuple(row.key_phrases), row.needs_review)


# --------------------------------------------------------------------------- words

Lemmas = frozenset[str]


@lru_cache(maxsize=1)
def _morph() -> pymorphy3.MorphAnalyzer:
    return pymorphy3.MorphAnalyzer(lang="uk")


@lru_cache(maxsize=50_000)
def _lemmas(word: str) -> Lemmas:
    """Normal forms of all readings: the first one is often wrong («роботу» → «робот»)."""
    return frozenset({word, *(p.normal_form for p in _morph().parse(word))})


def _entry(text: str) -> tuple[Lemmas, ...]:
    """Dictionary entry. A word that is its own normal form is not read as another word."""
    entry = []
    for word in WORD.findall(text.lower().translate(APOSTROPHES)):
        forms = frozenset(p.normal_form for p in _morph().parse(word))
        entry.append(frozenset({word}) if word in forms else forms | {word})
    return tuple(entry)


@dataclass(frozen=True)
class _Token:
    start: int
    end: int
    word: str
    lemmas: Lemmas


@dataclass(frozen=True)
class _Cue:
    position: int
    positive: bool
    negation: bool = False  # «не» without a judgement next to it
    start: int | None = None  # the negation that turned the judgement; a quote must include it

    @property
    def edges(self) -> tuple[int, int]:
        other = self.position if self.start is None else self.start
        return min(self.position, other), max(self.position, other)


@dataclass(frozen=True)
class _Match:
    factor: str
    entry: int  # the same entry repeated in a text counts once
    is_phrase: bool
    first: int
    last: int
    size: int

    def overlaps(self, other: _Match) -> bool:
        return self.first <= other.last and other.first <= self.last


def _find(tokens: Sequence[_Token], entry: Sequence[Lemmas]) -> Iterable[tuple[int, int]]:
    """Places where the words of the entry follow each other with small gaps."""
    for start, token in enumerate(tokens):
        if not token.lemmas & entry[0]:
            continue
        last = start
        for part in entry[1:]:
            window = range(last + 1, min(last + 2 + MAX_GAP, len(tokens)))
            found = next((i for i in window if tokens[i].lemmas & part), None)
            if found is None:
                break
            last = found
        else:
            yield start, last


# --------------------------------------------------------------------------- analyser


@dataclass(frozen=True)
class _FactorWords:
    phrases: tuple[tuple[Lemmas, ...], ...]
    topics: tuple[tuple[Lemmas, ...], ...]
    relief: Lemmas


class TextAnalyzer:
    def __init__(self, data: Mapping[str, Any], *, factor_codes: Collection[str]):
        _check(data, factor_codes)
        self.version: str = data["version"]
        self.threshold: float = data["review_threshold"]
        self.weights: dict[str, float] = data["weights"]
        kinds = {k: frozenset(v) for k, v in data["questions"].items()}
        self.cause_questions, self.wish_questions = kinds["cause"], kinds["wish"]
        self.present_questions = kinds["present"]
        self.questions = frozenset().union(*kinds.values())
        self.empty = {_plain(x) for x in data["empty_answers"]}
        self.contrast = frozenset(data["contrast"])
        self.negation = _union(data["negation"])
        self.positive = _union(data["sentiment"]["positive"])
        self.negative = _union(data["sentiment"]["negative"])
        self.factors = {
            code: _FactorWords(tuple(map(_entry, words["phrases"])),
                               tuple(map(_entry, words["topics"])), _union(words["relief"]))
            for code, words in data["factors"].items()}

    def analyze(self, text: str, question_code: str) -> TextResult | None:
        """``None`` if the answer has no content («немає», «-»)."""
        clean = text.translate(APOSTROPHES)
        if not WORD.search(clean) or _plain(clean) in self.empty:
            return None
        if not _is_ukrainian(clean):
            return TextResult(OTHER, None, (), (), True)
        wish = question_code in self.wish_questions
        weights: dict[str, dict[tuple[int, bool], float]] = {}
        spans: list[tuple[int, int]] = []
        judgements: set[bool] = set()
        for tokens in self._clauses(clean):
            matches = self._matches(tokens)
            denials = {self._denial(m, tokens) for m in matches if m.is_phrase}
            cues = [c for c in self._cues(tokens)
                    if not (c.negation and c.position in denials)]
            judgements |= {c.positive for c in cues if not c.negation}
            for match in matches:
                weight, cue = self._weigh(match, tokens, cues, question_code)
                if weight is None:
                    continue
                if (match.is_phrase or cue) and match.factor != NEUTRAL_FACTOR:
                    judgements.add(False)
                entries = weights.setdefault(match.factor, {})
                key = (match.entry, match.is_phrase)
                entries[key] = max(weight, entries.get(key, 0.0))
                edges = cue.edges if cue else (match.first, match.last)
                first, last = min(match.first, edges[0]), max(match.last, edges[1])
                if last - first < MAX_PHRASE_WORDS:
                    spans.append((tokens[first].start, tokens[last].end))
        sentiment = None if wish else _sentiment(judgements)
        ranked = self._ranked(weights)
        return TextResult(
            UKRAINIAN, sentiment, ranked,
            tuple(text[a:b] for a, b in _distinct(spans)[:MAX_PHRASES]),
            bool(ranked) and all(f.needs_review for f in ranked))

    # -- parts of a text -------------------------------------------------------------

    def _clauses(self, text: str) -> Iterable[list[_Token]]:
        """A judgement does not cross the end of a sentence or «але»."""
        clause: list[_Token] = []
        end = 0
        for found in WORD.finditer(text):
            word = found[0].lower()
            contrast = word in self.contrast and "," in text[end:found.start()]
            if clause and (contrast or word == "але"
                           or SENTENCE_END.search(text, end, found.start())):
                yield clause
                clause = []
            clause.append(_Token(found.start(), found.end(), word, _lemmas(word)))
            end = found.end()
        if clause:
            yield clause

    def _negated(self, tokens: Sequence[_Token], position: int) -> int | None:
        """Position of the negation that refers to the word, e.g. «не дуже добре»."""
        for i in range(position - 1, max(-1, position - 2 - MAX_GAP), -1):
            if tokens[i].lemmas & self.negation:
                return i
        after = position + 1  # «конфліктів немає»
        if after < len(tokens) and tokens[after].word in ("немає", "нема"):
            return after
        return None

    def _cues(self, tokens: Sequence[_Token]) -> list[_Cue]:
        cues, used = [], set()
        for i, token in enumerate(tokens):
            positive = bool(token.lemmas & self.positive)
            if not positive and not token.lemmas & self.negative:
                continue
            negation = self._negated(tokens, i)
            if negation in used:  # «не підтримує в складних ситуаціях» denies only the support
                negation = None
            if negation is not None:
                used.add(negation)
            cues.append(_Cue(i, positive != (negation is not None), start=negation))
        cues += [_Cue(i, False, negation=True) for i, t in enumerate(tokens)
                 if i not in used and t.lemmas & self.negation]
        return cues

    def _matches(self, tokens: Sequence[_Token]) -> list[_Match]:
        """Phrases and topics; a topic inside a longer expression is a part of it."""
        found = [_Match(code, n, is_phrase, first, last, len(entry))
                 for code, words in self.factors.items()
                 for is_phrase, entries in ((True, words.phrases), (False, words.topics))
                 for n, entry in enumerate(entries)
                 for first, last in _find(tokens, entry)]
        kept: list[_Match] = []
        for match in sorted(found, key=lambda m: (not m.is_phrase, -m.size, m.first)):
            if match.is_phrase or not any(match.overlaps(k) for k in kept):
                kept.append(match)
        return kept

    def _denial(self, match: _Match, tokens: Sequence[_Token]) -> int | None:
        """«Немає конфліктів» is good news, «немає розвитку» is the phrase itself."""
        if any(t.lemmas & self.negation for t in tokens[match.first:match.last + 1]):
            return None
        return next((n for i in (match.first, match.last)
                     if (n := self._negated(tokens, i)) is not None), None)

    def _weigh(self, match: _Match, tokens: Sequence[_Token], cues: Sequence[_Cue],
               question: str) -> tuple[float | None, _Cue | None]:
        """Weight of a match (``None``: not a problem) and the word that decided it."""
        if match.is_phrase:
            denied = self._denial(match, tokens) is not None
            return (None if denied else self.weights["phrase"]), None
        if question in self.wish_questions:
            return self.weights["topic_cause"], None
        relief = [_Cue(i, self._negated(tokens, i) is None) for i, t in enumerate(tokens)
                  if t.lemmas & self.factors[match.factor].relief]

        def distance(cue: _Cue) -> tuple[int, bool]:
            gap = max(match.first - cue.position, cue.position - match.last, 0)
            return gap, cue.positive  # a tie is read as a complaint

        near = [c for c in cues if not c.negation or distance(c)[0] <= MAX_GAP + 1]
        nearest = min(relief or near, key=distance, default=None)
        if nearest is not None:
            if nearest.positive:
                return None, None
            return self.weights["topic_negative"], nearest
        return self.weights["topic_cause" if question in self.cause_questions else "topic"], None

    def _ranked(self, weights: Mapping[str, Mapping[Any, float]]) -> tuple[FactorMatch, ...]:
        confidence = {
            code: round(min(1 - math.prod(1 - w for w in entries.values()),
                            self.weights["maximum"]), 4)
            for code, entries in weights.items()}
        order = list(weights)
        ranked = sorted(order, key=lambda c: (-confidence[c], order.index(c)))
        return tuple(FactorMatch(c, confidence[c], confidence[c] < self.threshold, i == 0)
                     for i, c in enumerate(ranked))


def _union(words: Iterable[str]) -> Lemmas:
    return frozenset().union(*(lemmas for w in words for lemmas in _entry(w)))


def _plain(text: str) -> str:
    return text.strip(" \t\r\n.,!?-—…").lower()


def _sentiment(judgements: Collection[bool]) -> Sentiment:
    if len(judgements) == 2:
        return Sentiment.MIXED
    if not judgements:
        return Sentiment.NEUTRAL
    return Sentiment.POSITIVE if True in judgements else Sentiment.NEGATIVE


def _distinct(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """In the order of the text, without fragments that lie inside other ones."""
    unique = sorted(set(spans), key=lambda s: (s[0], -s[1]))
    result: list[tuple[int, int]] = []
    for start, end in unique:
        if not result or end > result[-1][1]:
            result.append((start, end))
    return result


def _is_ukrainian(text: str) -> bool:
    lower = text.lower()
    own = sum(lower.count(c) for c in "іїєґ")
    foreign = sum(lower.count(c) for c in "ыэъё")
    if own or foreign:
        return own > foreign
    words = [w.lower() for w in WORD.findall(lower)]
    return sum(_morph().word_is_known(w) for w in words) / len(words) >= KNOWN_WORDS


def _check(data: Mapping[str, Any], factor_codes: Collection[str]) -> None:
    errors = [f"невідомий фактор {code}" for code in data["factors"] if code not in factor_codes]
    errors += [f"вага {name} має бути між 0 і 1" for name, w in data["weights"].items()
               if not 0 < w < 1]
    errors += [f"{code}: порожній вислів" for code, words in data["factors"].items()
               for text in (*words["phrases"], *words["topics"], *words["relief"])
               if not WORD.search(str(text))]
    if errors:
        raise ValueError("Помилки словника факторів: " + "; ".join(errors))


@lru_cache(maxsize=1)
def get_analyzer() -> TextAnalyzer:
    settings = get_settings()
    text = (settings.config_dir / "nlp_factors_uk.yaml").read_text(encoding="utf-8")
    return TextAnalyzer(yaml.safe_load(text), factor_codes=set(load_methodology().factors))


# --------------------------------------------------------------------------- storage


def unanalyzed(*, import_id: int | None = None) -> Select[tuple[int, str, str]]:
    """Open answers without any analysis.

    A result of an older dictionary counts too: stored results are never recalculated silently.
    """
    stmt = (select(SurveyResponse.id, Question.code, SurveyResponse.text_value)
            .join(Question, SurveyResponse.question_id == Question.id)
            .join(Submission, SurveyResponse.submission_id == Submission.id)
            .where(Question.scale_type == "text", SurveyResponse.text_value.is_not(None),
                   ~select(TextAnalysis.id).where(
                       TextAnalysis.response_id == SurveyResponse.id).exists())
            .order_by(SurveyResponse.id))
    return stmt if import_id is None else stmt.where(Submission.import_id == import_id)


def store_text_analyses(session: Session, answers: Select[tuple[int, str, str]]) -> int:
    """Analyse the selected answers in the transaction of the caller; returns their number."""
    analyzer = get_analyzer()
    rows = session.execute(answers).all()
    for response_id, question, text in rows:
        result = analyzer.analyze(text, question)
        session.add(TextAnalysis(
            response_id=response_id, algorithm_version=analyzer.version,
            language=result.language if result else NO_CONTENT,
            sentiment=result.sentiment.value if result and result.sentiment else None,
            key_phrases=list(result.key_phrases) if result else [],
            needs_review=bool(result and result.needs_review),
            factors=[TextClassification(factor=f.factor, confidence=f.confidence,
                                        is_primary=f.is_primary, needs_review=f.needs_review)
                     for f in result.factors] if result else []))
    session.flush()
    return len(rows)


def analyze_missing(session_factory: sessionmaker[Session]) -> int:
    """One-time processing of texts imported before this module existed. Run at start-up."""
    with session_scope(session_factory) as session:
        return store_text_analyses(session, unanalyzed())
