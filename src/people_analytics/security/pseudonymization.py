"""Keyed pseudonymisation of employee identifiers (TZ §16.2).

A plain hash of a name or personnel number can be reversed by brute force over a small set of
candidates, so the pseudonym is ``HMAC-SHA256(secret, id)``. Without the secret the mapping
cannot be recomputed. The secret comes from ``PA_PSEUDONYM_SECRET``.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata

from people_analytics.settings import Settings, get_settings

DEFAULT_SECRET = "change-me"
MIN_SECRET_LENGTH = 32
PSEUDONYM_PREFIX = "E-"
PSEUDONYM_HEX_LENGTH = 20  # 80 bits: collisions are negligible for any realistic headcount
# Also as a person may retype it: any case, a Cyrillic «Е», spaces or another dash.
_MENTION = re.compile(rf"[EЕ]\s*[-–—‑]\s*[0-9a-f]{{{PSEUDONYM_HEX_LENGTH}}}", re.IGNORECASE)


class InsecureSecretError(RuntimeError):
    """The pseudonymisation secret is the default, empty or too short for real data."""


def mentions_pseudonym(text: str) -> bool:
    return _MENTION.search(text) is not None


def hide_pseudonyms(text: str) -> str:
    return _MENTION.sub("[код приховано]", text)


def is_insecure_secret(secret: str) -> bool:
    return not secret or secret == DEFAULT_SECRET or len(secret) < MIN_SECRET_LENGTH


def normalize_identifier(raw_id: object) -> str:
    """Canonical text form of an identifier: NFC, trimmed, integral floats without ``.0``."""
    if isinstance(raw_id, float) and raw_id.is_integer():
        raw_id = int(raw_id)
    text = unicodedata.normalize("NFC", str(raw_id)).strip()
    if not text:
        raise ValueError("Порожній ідентифікатор працівника не можна псевдонімізувати.")
    return text


class Pseudonymizer:
    """Stable keyed pseudonyms: the same secret and id always give the same pseudonym."""

    def __init__(self, secret: str, *, allow_insecure: bool = False):
        if is_insecure_secret(secret) and not allow_insecure:
            raise InsecureSecretError(
                "PA_PSEUDONYM_SECRET не задано або він ненадійний (типове значення «change-me» "
                f"чи коротше {MIN_SECRET_LENGTH} символів). Для реальних даних згенеруйте "
                'секрет: python -c "import secrets; print(secrets.token_hex(32))" і запишіть '
                "його в .env. Типовий секрет дозволено лише для DEMO-даних і тестів."
            )
        self._key = secret.encode("utf-8")

    def pseudonymize(self, raw_id: object) -> str:
        message = normalize_identifier(raw_id).encode("utf-8")
        digest = hmac.new(self._key, message, hashlib.sha256).hexdigest()
        return PSEUDONYM_PREFIX + digest[:PSEUDONYM_HEX_LENGTH]

    def __repr__(self) -> str:  # never expose the key
        return "Pseudonymizer(<secret hidden>)"


def get_pseudonymizer(settings: Settings | None = None, *, demo: bool = False) -> Pseudonymizer:
    """Pseudonymizer from settings. ``demo=True`` (DEMO data / tests) tolerates a weak secret."""
    settings = settings or get_settings()
    return Pseudonymizer(settings.pseudonym_secret.get_secret_value(), allow_insecure=demo)
