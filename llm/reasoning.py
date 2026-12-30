"""Provider-neutral reasoning strength settings."""

from __future__ import annotations

LEVELS = ("off", "low", "medium", "high")

# Anthropic extended thinking requires a token budget below max_tokens.
ANTHROPIC_BUDGETS = {
    "low": 2048,
    "medium": 4096,
    "high": 8192,
}


def normalize_reasoning_level(value: object) -> str:
    level = "off" if value in (None, "") else str(value).strip().lower()
    if level not in LEVELS:
        raise ValueError(
            f"invalid reasoning_level {value!r}; expected one of: {', '.join(LEVELS)}"
        )
    return level


def reasoning_settings(provider: object, level: object) -> dict:
    """Map one config level to the selected provider's request fields."""
    provider_name = str(provider or "openai").strip().lower()
    normalized = normalize_reasoning_level(level)
    if normalized == "off":
        return {
            "reasoning_effort": None,
            "thinking": False,
            "thinking_budget": 0,
        }

    if provider_name in {"anthropic", "claude"}:
        return {
            "reasoning_effort": None,
            "thinking": True,
            "thinking_budget": ANTHROPIC_BUDGETS[normalized],
        }

    # OpenAI and other OpenAI-compatible gateways commonly accept this field.
    return {
        "reasoning_effort": normalized,
        "thinking": False,
        "thinking_budget": 0,
    }
