"""Language selection + I10 translation policy.

Local-model translation is allowed for general content only. Medical, legal,
and WASH answers stay in the source language on the box — a frontier remote
tier may translate later; the small local model never does.
"""
from __future__ import annotations

from typing import Optional, Protocol

# UI + persistence allowlist. Classifiers stay English in v1 (D3).
SUPPORTED = {
    "en": "English",
    "es": "Español",
    "fr": "Français",
    "pt": "Português",
    "ar": "العربية",
    "sw": "Kiswahili",
    "hi": "हिन्दी",
}

DEFAULT_LANGUAGE = "en"

# I10: never locally machine-translate these.
_BLOCKED_PREFIXES = ("medical.", "wash.", "legal.")
_BLOCKED_KEYS = frozenset({
    "disaster.acute_life_safety",  # first aid — medical
    "disaster.protection",         # rights / persons at risk
})


def normalize_language(code: Optional[str]) -> str:
    c = (code or DEFAULT_LANGUAGE).strip().lower().replace("_", "-")
    c = c.split("-")[0]
    return c if c in SUPPORTED else DEFAULT_LANGUAGE


def local_translation_allowed(policy_key: str) -> bool:
    """False => leave the answer in the archive language. Local model must not translate."""
    key = policy_key or ""
    if key in _BLOCKED_KEYS:
        return False
    return not any(key.startswith(p) for p in _BLOCKED_PREFIXES)


class Translator(Protocol):
    def translate(self, text: str, target: str, source: str = "en") -> str: ...


class NullTranslator:
    def translate(self, text: str, target: str, source: str = "en") -> str:
        return text


class LocalModelTranslator:
    """Uses the local model. Caller must have already checked I10."""

    def __init__(self, model):
        self.model = model

    def translate(self, text: str, target: str, source: str = "en") -> str:
        if not text or target == source or target == DEFAULT_LANGUAGE:
            return text
        name = SUPPORTED.get(target, target)
        messages = [
            {"role": "system", "content":
             "Translate the user text faithfully. Output only the translation."},
            {"role": "user", "content": f"Translate from {source} to {name}:\n\n{text}"},
        ]
        return self.model.generate(messages, max_tokens=2048)
