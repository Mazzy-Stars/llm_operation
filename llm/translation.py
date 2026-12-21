"""Helpers for translating non-English user input before LLM requests."""

from __future__ import annotations

import re


_TRANSLATION_SYSTEM = (
    "Translate the user's request into natural, concise English. "
    "Preserve code, file paths, URLs, API names, identifiers, command flags, "
    "numbers, quoted strings, and exact confirmation tokens unchanged. "
    "Return only the translated request, with no explanation."
)


def needs_translation(text: str) -> bool:
    """Return true when text contains characters likely to be non-English."""
    if not isinstance(text, str) or not text.strip():
        return False
    # Chinese/Japanese/Korean text is the primary supported case. Also catch
    # other non-ASCII scripts without translating ordinary English commands.
    return bool(re.search(r"[^\x00-\x7f]", text))


def translation_messages(text: str) -> list[dict]:
    """Build a provider-neutral, tool-free translation request."""
    return [
        {"role": "system", "content": _TRANSLATION_SYSTEM},
        {"role": "user", "content": text},
    ]
