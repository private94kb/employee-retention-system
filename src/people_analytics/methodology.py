"""Versioned methodology: questions, scales, indices, risk levels, factors.

The YAML file (``config/methodology/<version>.yaml``) is the single source of truth for
coding rules, weights and thresholds (TZ §6.3, §7). This module loads it, validates it and
exposes answer encoding helpers. Index computation itself lives in the analytics services.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

SCALE_TYPES = {"numeric", "single_choice", "multi_choice", "text"}
INDEX_KINDS = {"mean", "weighted", "composite"}
DIRECTIONS = {"higher_is_better", "lower_is_better"}
METADATA_TYPES = {"text", "number", "date", "category"}
REQUIRED_LEVELS = {"required", "desirable", "optional"}
METRIC_STATUSES = {"ok", "insufficient", "unreliable"}
QUESTION_ID_RE = re.compile(r"^(B[2-7]_Q\d+(_COMMENT)?|OPEN_\d+)$")
WEIGHT_TOLERANCE = 1e-6


class MethodologyError(ValueError):
    """The methodology file is inconsistent. ``errors`` lists every problem found."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("Некоректна методика:\n- " + "\n- ".join(errors))


class EncodingError(ValueError):
    """An answer value is not allowed by the question's scale."""

    def __init__(self, question_id: str, value: Any, message: str):
        self.question_id = question_id
        self.value = value
        super().__init__(f"{question_id}: недопустиме значення {value!r}. {message}")


# --------------------------------------------------------------------------- dataclasses


@dataclass(frozen=True)
class ScaleOption:
    code: str
    label: str
    score: float | None = None
    value: int | None = None
    factor: str | None = None
    aliases: tuple[str, ...] = ()  # other wordings of the label accepted on import

    def matches(self, wanted: str) -> bool:
        """Whether a normalized answer (see ``normalize_label``) names this option."""
        return wanted in {normalize_label(t) for t in (self.label, self.code, *self.aliases)}

    def signature(self) -> list[Any]:
        # Aliases are added only when present, so fingerprints of versions without them
        # (stored in the database) stay the same.
        base: list[Any] = [self.code, self.label, self.score, self.value, self.factor]
        return [*base, list(self.aliases)] if self.aliases else base


@dataclass(frozen=True)
class Scale:
    id: str
    type: str
    title: str
    min: int | None = None
    max: int | None = None
    labels: Mapping[int, str] = field(default_factory=dict)
    options: tuple[ScaleOption, ...] = ()
    max_choices: int | None = None

    @property
    def is_scored(self) -> bool:
        if self.type == "numeric":
            return True
        if self.type == "single_choice":
            return bool(self.options) and all(o.score is not None for o in self.options)
        return False

    def option(self, code: str) -> ScaleOption:
        for opt in self.options:
            if opt.code == code:
                return opt
        raise KeyError(code)

    def signature(self) -> dict[str, Any]:
        """Everything that affects how answers are coded (used in fingerprints)."""
        return {
            "type": self.type,
            "min": self.min,
            "max": self.max,
            "labels": {str(k): v for k, v in sorted(self.labels.items())},
            "options": [o.signature() for o in self.options],
            "max_choices": self.max_choices,
        }


@dataclass(frozen=True)
class Question:
    id: str
    block: str
    text: str
    scale: Scale
    reverse: bool = False
    max_choices: int | None = None
    comment_for: str | None = None

    @property
    def is_scored(self) -> bool:
        return self.scale.is_scored

    @property
    def choice_limit(self) -> int | None:
        return self.max_choices if self.max_choices is not None else self.scale.max_choices

    def signature(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "scale": self.scale.signature(),
            "reverse": self.reverse,
            "max_choices": self.choice_limit,
        }


@dataclass(frozen=True)
class MetadataField:
    id: str
    title: str
    type: str
    required: str
    scale: Scale | None = None
    min: float | None = None
    max: float | None = None


@dataclass(frozen=True)
class IndexItem:
    question_id: str
    weight: float | None = None
    # Index-level reversal (e.g. "likely to stay" inside the intent indicator): 100 − score.
    reverse: bool = False


@dataclass(frozen=True)
class IndexDef:
    code: str
    title: str
    kind: str
    direction: str
    items: tuple[IndexItem, ...] = ()
    components: Mapping[str, float] = field(default_factory=dict)
    risk: bool = False
    preliminary: bool = False
    min_valid_ratio: float = 0.66
    min_components: int | None = None
    partial_status: str = "unreliable"
    note: str = ""

    @property
    def question_ids(self) -> tuple[str, ...]:
        return tuple(i.question_id for i in self.items)


@dataclass(frozen=True)
class RiskLevel:
    code: str
    label: str
    min: float
    max: float
    color: str
    enabled: bool = True


@dataclass(frozen=True)
class DynamicsConfig:
    threshold_pp: float
    colors: Mapping[str, str]
    no_previous_label: str
    min_group_size: int
    max_composition_change: float


@dataclass(frozen=True)
class Factor:
    code: str
    label: str


@dataclass(frozen=True)
class EncodedAnswer:
    """Result of coding one raw answer.

    ``score`` is 0–100 for scored scales and ``None`` when the answer is missing or the scale
    has no score. A missing answer is never coded as 0 (TZ §6.1).
    """

    question_id: str
    score: float | None = None
    value: int | None = None
    code: str | None = None
    choices: tuple[str, ...] = ()
    text: str | None = None

    @property
    def is_missing(self) -> bool:
        return self.value is None and self.code is None and not self.choices and not self.text


# --------------------------------------------------------------------------- helpers


def is_blank(value: Any) -> bool:
    """True for None, empty/whitespace strings, NaN and pandas NA/NaT."""
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, float):
        return math.isnan(value)
    return type(value).__name__ in {"NAType", "NaTType"}


_APOSTROPHES = str.maketrans({"’": "'", "ʼ": "'", "`": "'", "‘": "'", "′": "'"})


def normalize_label(text: str) -> str:
    """Case/whitespace/apostrophe-insensitive form used to match answer labels."""
    return " ".join(str(text).translate(_APOSTROPHES).casefold().split())


def _as_int(value: Any) -> int | None:
    """Integer value of ``value`` if it is an integral number (or numeric string), else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            number = float(value.strip().replace(",", "."))
        except ValueError:
            return None
        return int(number) if number.is_integer() else None
    return None


def _looks_numeric(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int | float):
        return True
    if isinstance(value, str):
        try:
            float(value.strip().replace(",", "."))
        except ValueError:
            return False
        return True
    return False


# --------------------------------------------------------------------------- methodology


@dataclass(frozen=True)
class Methodology:
    version: str
    title: str
    status: str
    scales: Mapping[str, Scale]
    metadata: tuple[MetadataField, ...]
    blocks: Mapping[str, str]
    questions: Mapping[str, Question]
    indices: Mapping[str, IndexDef]
    min_valid_ratio: float
    risk_levels: tuple[RiskLevel, ...]
    problem_threshold: float
    dynamics: DynamicsConfig
    factors: Mapping[str, Factor]
    index_factor_map: Mapping[str, tuple[str, ...]]
    assumptions: tuple[dict[str, str], ...] = ()

    # -- lookups ---------------------------------------------------------------------

    def question(self, question_id: str) -> Question:
        try:
            return self.questions[question_id]
        except KeyError:
            raise KeyError(f"Невідоме питання: {question_id}") from None

    @property
    def enabled_risk_levels(self) -> tuple[RiskLevel, ...]:
        return tuple(lvl for lvl in self.risk_levels if lvl.enabled)

    # -- encoding --------------------------------------------------------------------

    def encode(self, question_id: str, raw: Any) -> EncodedAnswer:
        """Code one raw answer according to the question's scale.

        Blank → empty ``EncodedAnswer`` (score ``None``, not 0). Value outside the scale →
        ``EncodingError``. Questionnaire-level reverse coding (``reverse: true``) is applied.
        """
        question = self.question(question_id)
        scale = question.scale
        if scale.type == "multi_choice":
            return EncodedAnswer(question_id, choices=self.encode_choices(question_id, raw))
        if is_blank(raw):
            return EncodedAnswer(question_id)
        if scale.type == "text":
            return EncodedAnswer(question_id, text=str(raw).strip())
        if scale.type == "numeric":
            return self._encode_numeric(question, raw)
        option = self._match_option(question, raw)
        score = option.score
        if score is not None and question.reverse:
            score = 100.0 - score
        return EncodedAnswer(question_id, score=score, value=option.value, code=option.code)

    def _encode_numeric(self, question: Question, raw: Any) -> EncodedAnswer:
        scale = question.scale
        assert scale.min is not None and scale.max is not None
        number = _as_int(raw)
        if number is None and not _looks_numeric(raw):
            wanted = normalize_label(raw)
            number = next(
                (k for k, label in scale.labels.items() if normalize_label(label) == wanted),
                None,
            )
        if number is None or not scale.min <= number <= scale.max:
            raise EncodingError(
                question.id, raw, f"Очікується ціле число від {scale.min} до {scale.max}."
            )
        coded = scale.min + scale.max - number if question.reverse else number
        score = (coded - scale.min) / (scale.max - scale.min) * 100.0
        return EncodedAnswer(question.id, score=score, value=number)

    def _match_option(self, question: Question, raw: Any) -> ScaleOption:
        options = question.scale.options
        number = _as_int(raw)
        if number is not None:
            for opt in options:
                if opt.value == number:
                    return opt
        elif isinstance(raw, str):
            wanted = normalize_label(raw)
            for opt in options:
                if opt.matches(wanted):
                    return opt
        allowed = "; ".join(o.label for o in options)
        raise EncodingError(question.id, raw, f"Допустимі варіанти: {allowed}.")

    def encode_choices(self, question_id: str, raw: Any) -> tuple[str, ...]:
        """Code a multi-choice answer into option codes (order kept, duplicates dropped).

        Accepts a list/tuple or a string separated by ``;`` (or ``,`` if there is no ``;``).
        More options than the question allows → ``EncodingError``.
        """
        question = self.question(question_id)
        if question.scale.type != "multi_choice":
            raise TypeError(f"{question_id} не є питанням з множинним вибором")
        if is_blank(raw):
            return ()
        if isinstance(raw, str):
            separator = ";" if ";" in raw else ","
            parts: Iterable[Any] = raw.split(separator)
        elif isinstance(raw, list | tuple | set | frozenset):
            parts = raw
        else:
            parts = [raw]
        codes: list[str] = []
        for part in parts:
            if is_blank(part):
                continue
            code = self._match_option(question, part).code
            if code not in codes:
                codes.append(code)
        limit = question.choice_limit
        if limit is not None and len(codes) > limit:
            raise EncodingError(question_id, raw, f"Можна обрати не більше {limit} варіант(ів).")
        return tuple(codes)

    def choice_factors(self, question_id: str, codes: Iterable[str]) -> tuple[str, ...]:
        """Map chosen option codes to factor codes from the factor catalog."""
        scale = self.question(question_id).scale
        factors: list[str] = []
        for code in codes:
            factor = scale.option(code).factor
            if factor and factor not in factors:
                factors.append(factor)
        return tuple(factors)

    # -- risk ------------------------------------------------------------------------

    def risk_level(self, value: float | None) -> RiskLevel | None:
        """Risk level for a 0–100 value; ``None`` for a missing value."""
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return None
        if not 0 <= value <= 100:
            raise ValueError(f"Значення ризику має бути в межах 0–100, отримано {value}")
        levels = self.enabled_risk_levels
        for level in levels:
            if level.min <= value < level.max:
                return level
        return levels[-1]  # value == 100 falls into the last (closed) interval

    # -- fingerprints ----------------------------------------------------------------

    def item_set_hash(self, index_code: str | None = None) -> str:
        """SHA-256 fingerprint of the item set and coding rules.

        Two periods are comparable for an index only if its fingerprint is equal (TZ §8.5).
        Without ``index_code`` the fingerprint covers the whole questionnaire and all indices.
        """
        if index_code is None:
            payload: dict[str, Any] = {
                "questions": [q.signature() for q in self.questions.values()],
                "indices": {c: self._index_payload(c) for c in sorted(self.indices)},
            }
        else:
            payload = self._index_payload(index_code)
        blob = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def _index_payload(self, index_code: str) -> dict[str, Any]:
        index = self.indices[index_code]
        payload: dict[str, Any] = {
            "code": index.code,
            "kind": index.kind,
            "direction": index.direction,
            "min_valid_ratio": index.min_valid_ratio,
            "items": [
                [i.question_id, i.weight, i.reverse, self.questions[i.question_id].signature()]
                for i in index.items
            ],
        }
        if index.components:
            payload["min_components"] = index.min_components
            payload["components"] = {
                c: [w, self._index_payload(c)] for c, w in sorted(index.components.items())
            }
        return payload


# --------------------------------------------------------------------------- parsing


class _Parser:
    def __init__(self, data: Mapping[str, Any]):
        self.data = data
        self.errors: list[str] = []

    def err(self, message: str) -> None:
        self.errors.append(message)

    def parse(self) -> Methodology:
        data = self.data
        if not isinstance(data, Mapping):
            raise MethodologyError(["Кореневий елемент YAML має бути словником"])
        version = data.get("version")
        if not isinstance(version, str) or not version:
            self.err("Не задано version")
        scales = self._scales(data.get("scales") or {})
        factors = self._factors(data.get("factors") or [])
        self._check_option_factors(scales, factors)
        metadata = self._metadata(data.get("metadata") or [], scales)
        blocks = dict(data.get("blocks") or {})
        questions = self._questions(data.get("questions") or [], scales, blocks)
        min_valid_ratio = data.get("min_valid_ratio")
        if not isinstance(min_valid_ratio, int | float) or not 0 < min_valid_ratio <= 1:
            self.err(f"min_valid_ratio має бути в (0, 1], отримано {min_valid_ratio!r}")
            min_valid_ratio = 1.0
        indices = self._indices(data.get("indices") or {}, questions, float(min_valid_ratio))
        risk_levels = self._risk_levels(data.get("risk_levels") or {})
        problem_threshold = data.get("problem_threshold")
        if not isinstance(problem_threshold, int | float) or not 0 <= problem_threshold <= 100:
            self.err("problem_threshold має бути числом 0–100")
            problem_threshold = 50
        dynamics = self._dynamics(data.get("dynamics") or {})
        index_factor_map = self._index_factor_map(
            data.get("index_factor_map") or {}, indices, factors
        )
        if self.errors:
            raise MethodologyError(self.errors)
        return Methodology(
            version=str(version),
            title=str(data.get("title", version)),
            status=str(data.get("status", "preliminary")),
            scales=scales,
            metadata=tuple(metadata),
            blocks=blocks,
            questions=questions,
            indices=indices,
            min_valid_ratio=float(min_valid_ratio),
            risk_levels=tuple(risk_levels),
            problem_threshold=float(problem_threshold),
            dynamics=dynamics,
            factors=factors,
            index_factor_map=index_factor_map,
            assumptions=tuple(dict(a) for a in data.get("assumptions") or []),
        )

    # -- sections --------------------------------------------------------------------

    def _scales(self, raw: Mapping[str, Any]) -> dict[str, Scale]:
        scales: dict[str, Scale] = {}
        for scale_id, spec in raw.items():
            stype = spec.get("type")
            if stype not in SCALE_TYPES:
                self.err(f"Шкала {scale_id}: невідомий тип {stype!r}")
                continue
            options: list[ScaleOption] = []
            seen: set[str] = set()
            for opt in spec.get("options") or []:
                code = opt.get("code")
                if not isinstance(code, str) or not code:
                    self.err(f"Шкала {scale_id}: код варіанта має бути рядком, отримано {code!r}")
                    continue
                if code in seen:
                    self.err(f"Шкала {scale_id}: повторюваний код варіанта {code}")
                seen.add(code)
                score = opt.get("score")
                if score is not None and not 0 <= score <= 100:
                    self.err(f"Шкала {scale_id}: score варіанта {code} поза межами 0–100")
                aliases = opt.get("aliases") or []
                if not isinstance(aliases, list) or not all(
                        isinstance(a, str) and a.strip() for a in aliases):
                    self.err(f"Шкала {scale_id}: aliases варіанта {code} має бути списком рядків")
                    aliases = []
                options.append(
                    ScaleOption(
                        code=code,
                        label=str(opt.get("label", code)),
                        score=None if score is None else float(score),
                        value=opt.get("value"),
                        factor=opt.get("factor"),
                        aliases=tuple(aliases),
                    )
                )
            names: dict[str, str] = {}
            for option in options:
                for text in {normalize_label(t)
                             for t in (option.label, option.code, *option.aliases)}:
                    other = names.setdefault(text, option.code)
                    if other != option.code:
                        self.err(f"Шкала {scale_id}: «{text}» означає і {other}, і {option.code}")
            smin, smax = spec.get("min"), spec.get("max")
            if stype == "numeric" and not (
                isinstance(smin, int) and isinstance(smax, int) and smin < smax
            ):
                self.err(f"Шкала {scale_id}: для numeric потрібні цілі min < max")
            if stype in {"single_choice", "multi_choice"} and not options:
                self.err(f"Шкала {scale_id}: немає варіантів відповіді")
            if stype == "single_choice":
                scored = [o.score is not None for o in options]
                if any(scored) and not all(scored):
                    self.err(f"Шкала {scale_id}: score задано не для всіх варіантів")
            max_choices = spec.get("max_choices")
            if stype == "multi_choice" and not (isinstance(max_choices, int) and max_choices >= 1):
                self.err(f"Шкала {scale_id}: max_choices має бути цілим ≥ 1")
            scales[scale_id] = Scale(
                id=scale_id,
                type=stype,
                title=str(spec.get("title", scale_id)),
                min=smin,
                max=smax,
                labels={int(k): str(v) for k, v in (spec.get("labels") or {}).items()},
                options=tuple(options),
                max_choices=max_choices,
            )
        return scales

    def _factors(self, raw: list[Any]) -> dict[str, Factor]:
        factors: dict[str, Factor] = {}
        for item in raw:
            code = item.get("code")
            if code in factors:
                self.err(f"Повторюваний фактор {code}")
            factors[code] = Factor(code=code, label=str(item.get("label", code)))
        if not factors:
            self.err("Довідник факторів порожній")
        elif "other" not in factors:
            self.err("Довідник факторів має містити 'other' (інші причини)")
        return factors

    def _check_option_factors(self, scales: dict[str, Scale], factors: dict[str, Factor]) -> None:
        for scale in scales.values():
            for opt in scale.options:
                if opt.factor is not None and opt.factor not in factors:
                    self.err(f"Шкала {scale.id}: фактор {opt.factor!r} відсутній у довіднику")

    def _metadata(self, raw: list[Any], scales: dict[str, Scale]) -> list[MetadataField]:
        fields: list[MetadataField] = []
        seen: set[str] = set()
        for item in raw:
            fid = item.get("id")
            if fid in seen:
                self.err(f"Повторюване поле метаданих {fid}")
            seen.add(fid)
            ftype, required = item.get("type"), item.get("required")
            if ftype not in METADATA_TYPES:
                self.err(f"Поле {fid}: невідомий тип {ftype!r}")
            if required not in REQUIRED_LEVELS:
                self.err(f"Поле {fid}: required має бути одним із {sorted(REQUIRED_LEVELS)}")
            scale = None
            if ftype == "category":
                scale = scales.get(item.get("scale"))
                if scale is None:
                    self.err(f"Поле {fid}: шкала {item.get('scale')!r} не існує")
            fields.append(
                MetadataField(
                    id=fid,
                    title=str(item.get("title", fid)),
                    type=ftype,
                    required=required,
                    scale=scale,
                    min=item.get("min"),
                    max=item.get("max"),
                )
            )
        for must in ("employee_id", "team", "survey_date", "survey_id"):
            if must not in seen:
                self.err(f"Відсутнє обов'язкове поле метаданих {must}")
        return fields

    def _questions(
        self, raw: list[Any], scales: dict[str, Scale], blocks: dict[str, str]
    ) -> dict[str, Question]:
        questions: dict[str, Question] = {}
        for item in raw:
            qid = item.get("id")
            if not isinstance(qid, str) or not QUESTION_ID_RE.match(qid):
                self.err(f"Некоректний ID питання {qid!r}")
                continue
            if qid in questions:
                self.err(f"Повторюваний ID питання {qid}")
                continue
            scale = scales.get(item.get("scale"))
            if scale is None:
                self.err(f"Питання {qid}: шкала {item.get('scale')!r} не існує")
                continue
            if item.get("block") not in blocks:
                self.err(f"Питання {qid}: блок {item.get('block')!r} не описано в blocks")
            max_choices = item.get("max_choices")
            if max_choices is not None and (
                scale.type != "multi_choice" or not isinstance(max_choices, int) or max_choices < 1
            ):
                self.err(f"Питання {qid}: max_choices допустимий лише для multi_choice (≥ 1)")
            reverse = bool(item.get("reverse", False))
            if reverse and not scale.is_scored:
                self.err(f"Питання {qid}: зворотне кодування можливе лише для шкал із балами")
            questions[qid] = Question(
                id=qid,
                block=str(item.get("block")),
                text=str(item.get("text", "")),
                scale=scale,
                reverse=reverse,
                max_choices=max_choices,
                comment_for=item.get("comment_for"),
            )
        for q in questions.values():
            if q.comment_for is not None and q.comment_for not in questions:
                self.err(f"Питання {q.id}: comment_for посилається на невідоме {q.comment_for}")
        return questions

    def _indices(
        self, raw: Mapping[str, Any], questions: dict[str, Question], default_ratio: float
    ) -> dict[str, IndexDef]:
        indices: dict[str, IndexDef] = {}
        for code, spec in raw.items():
            kind, direction = spec.get("kind"), spec.get("direction")
            if kind not in INDEX_KINDS:
                self.err(f"Індекс {code}: невідомий kind {kind!r}")
                continue
            if direction not in DIRECTIONS:
                self.err(f"Індекс {code}: direction має бути одним із {sorted(DIRECTIONS)}")
            items: list[IndexItem] = []
            for item in spec.get("items") or []:
                if isinstance(item, str):
                    item = {"question": item}
                qid = item.get("question")
                question = questions.get(qid)
                if question is None:
                    self.err(f"Індекс {code}: питання {qid!r} не існує")
                    continue
                if not question.is_scored:
                    self.err(f"Індекс {code}: питання {qid} не має числової шкали")
                items.append(
                    IndexItem(qid, weight=item.get("weight"), reverse=bool(item.get("reverse")))
                )
            components = dict(spec.get("components") or {})
            if kind in {"mean", "weighted"} and not items:
                self.err(f"Індекс {code}: немає пунктів")
            if kind == "weighted":
                self._check_weights(f"Індекс {code}", [i.weight for i in items])
            if kind == "composite":
                if not components:
                    self.err(f"Індекс {code}: composite потребує components")
                self._check_weights(f"Індекс {code}", list(components.values()))
                min_components = spec.get("min_components", len(components))
                if not isinstance(min_components, int) or not 1 <= min_components <= len(
                    components
                ):
                    self.err(f"Індекс {code}: min_components має бути від 1 до {len(components)}")
            ratio = spec.get("min_valid_ratio", default_ratio)
            partial_status = spec.get("partial_status", "unreliable")
            if partial_status not in METRIC_STATUSES:
                self.err(f"Індекс {code}: невідомий partial_status {partial_status!r}")
            indices[code] = IndexDef(
                code=code,
                title=str(spec.get("title", code)),
                kind=kind,
                direction=direction,
                items=tuple(items),
                components=components,
                risk=bool(spec.get("risk", False)),
                preliminary=bool(spec.get("preliminary", False)),
                min_valid_ratio=float(ratio),
                min_components=spec.get("min_components") if kind == "composite" else None,
                partial_status=partial_status,
                note=str(spec.get("note", "")),
            )
        for index in indices.values():
            for comp in index.components:
                target = indices.get(comp)
                if target is None:
                    self.err(f"Індекс {index.code}: компонент {comp!r} не існує")
                elif target.kind == "composite":
                    self.err(f"Індекс {index.code}: компонент {comp} не може бути composite")
        return indices

    def _check_weights(self, where: str, weights: list[Any]) -> None:
        if any(not isinstance(w, int | float) or w <= 0 for w in weights):
            self.err(f"{where}: усі ваги мають бути додатними числами")
            return
        total = sum(weights)
        if abs(total - 1.0) > WEIGHT_TOLERANCE:
            self.err(f"{where}: сума ваг має дорівнювати 1, отримано {total:.6g}")

    def _risk_levels(self, raw: Mapping[str, Any]) -> list[RiskLevel]:
        levels: list[RiskLevel] = []
        for item in raw.get("levels") or []:
            if not isinstance(item.get("min"), int | float) or not isinstance(
                item.get("max"), int | float
            ):
                self.err(f"Рівень ризику {item.get('code')!r}: min і max мають бути числами")
                continue
            levels.append(
                RiskLevel(
                    code=item.get("code"),
                    label=str(item.get("label", item.get("code"))),
                    min=float(item.get("min")),
                    max=float(item.get("max")),
                    color=str(item.get("color", "")),
                    enabled=bool(item.get("enabled", True)),
                )
            )
        enabled = sorted((lvl for lvl in levels if lvl.enabled), key=lambda lvl: lvl.min)
        if len(enabled) < 2:
            self.err("Потрібно щонайменше два увімкнені рівні ризику")
            return levels
        if enabled[0].min != 0:
            self.err("Рівні ризику мають починатися з 0")
        if enabled[-1].max != 100:
            self.err("Рівні ризику мають закінчуватися на 100")
        for level in enabled:
            if level.min >= level.max:
                self.err(f"Рівень ризику {level.code}: min має бути менше max")
        for prev, nxt in zip(enabled, enabled[1:], strict=False):
            if nxt.min > prev.max:
                self.err(f"Розрив між рівнями ризику {prev.code} і {nxt.code}")
            elif nxt.min < prev.max:
                self.err(f"Рівні ризику {prev.code} і {nxt.code} перетинаються")
        return levels

    def _dynamics(self, raw: Mapping[str, Any]) -> DynamicsConfig:
        try:
            config = DynamicsConfig(
                threshold_pp=float(raw["threshold_pp"]),
                colors=dict(raw["colors"]),
                no_previous_label=str(raw["no_previous_label"]),
                min_group_size=int(raw["min_group_size"]),
                max_composition_change=float(raw["max_composition_change"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            self.err(f"Розділ dynamics неповний або некоректний: {exc}")
            return DynamicsConfig(5.0, {}, "", 5, 0.5)
        if set(config.colors) != {"improved", "worsened", "stable"}:
            self.err("dynamics.colors має містити improved, worsened, stable")
        if config.threshold_pp < 0:
            self.err("dynamics.threshold_pp не може бути від'ємним")
        if not 0 < config.max_composition_change <= 1:
            self.err("dynamics.max_composition_change має бути в (0, 1]")
        return config

    def _index_factor_map(
        self,
        raw: Mapping[str, Any],
        indices: dict[str, IndexDef],
        factors: dict[str, Factor],
    ) -> dict[str, tuple[str, ...]]:
        mapping: dict[str, tuple[str, ...]] = {}
        for index_code, codes in raw.items():
            if index_code not in indices:
                self.err(f"index_factor_map: індекс {index_code!r} не існує")
            codes = [codes] if isinstance(codes, str) else list(codes)
            for code in codes:
                if code not in factors:
                    self.err(f"index_factor_map: фактор {code!r} відсутній у довіднику")
            mapping[index_code] = tuple(codes)
        return mapping


def parse_methodology(data: Mapping[str, Any]) -> Methodology:
    """Build and validate a methodology from an already-loaded YAML mapping."""
    return _Parser(data).parse()


def load_methodology(path: str | Path | None = None) -> Methodology:
    """Load and validate a methodology YAML (default: the version from settings)."""
    if path is None:
        from people_analytics.settings import get_settings

        path = get_settings().methodology_path
    with Path(path).open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return parse_methodology(data)


@lru_cache(maxsize=4)
def get_methodology(version: str | None = None) -> Methodology:
    """Cached methodology for ``version`` (default: ``PA_METHODOLOGY_VERSION``)."""
    from people_analytics.settings import get_settings

    settings = get_settings()
    if version is None:
        return load_methodology(settings.methodology_path)
    return load_methodology(settings.config_dir / "methodology" / f"{version}.yaml")
