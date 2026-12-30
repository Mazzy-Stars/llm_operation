"""TeamServer whitelist query and update routes."""

from __future__ import annotations

import json
from typing import Any, Union

from webSocket.webSocket import message_count, send, wait_for

WHITELIST_TIMEOUT = 10


def _decode(value: Any) -> Any:
    for _ in range(5):
        if not isinstance(value, str):
            break
        try:
            decoded = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            break
        if decoded == value:
            break
        value = decoded
    return value


def _entries(value: Any) -> list[str]:
    value = _decode(value)
    if isinstance(value, dict):
        for key in ("data", "entries", "whitelist", "text"):
            if key in value:
                return _entries(value[key])
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if value in (None, ""):
        return []
    return [line.strip() for line in str(value).replace("\r\n", "\n").split("\n") if line.strip()]


def get_whitelist(timeout: int = WHITELIST_TIMEOUT) -> dict:
    """Fetch the current TeamServer whitelist."""
    validated_timeout = _validate_timeout(timeout)
    if isinstance(validated_timeout, dict):
        return validated_timeout
    since = message_count()
    send("getWhitelist", {})
    response = wait_for(
        "getWhitelist",
        timeout=validated_timeout,
        since=since,
        predicate=lambda item: (
            isinstance(item, dict) and item.get("path") == "getWhitelist"
        ),
    )
    if not isinstance(response, dict):
        return {"ok": False, "error": "getWhitelist request timed out"}
    if str(response.get("code", "")) != "200":
        return {"ok": False, "error": response.get("message", "getWhitelist failed"), "response": response}
    entries = _entries(response.get("data", []))
    return {"ok": True, "entries": entries, "text": "\n".join(entries), "response": response}


def save_whitelist(text: str, timeout: int = WHITELIST_TIMEOUT) -> dict:
    """Replace the TeamServer whitelist with normalized newline text."""
    if not isinstance(text, str):
        return {"ok": False, "error": "text must be a string"}
    validated_timeout = _validate_timeout(timeout)
    if isinstance(validated_timeout, dict):
        return validated_timeout
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    since = message_count()
    send("saveWhitelist", {"text": normalized})
    response = wait_for(
        "saveWhitelist",
        timeout=validated_timeout,
        since=since,
        predicate=lambda item: (
            isinstance(item, dict) and item.get("path") == "saveWhitelist"
        ),
    )
    if not isinstance(response, dict):
        return {"ok": False, "error": "saveWhitelist request timed out"}
    return {
        "ok": str(response.get("code", "")) == "200",
        "text": normalized,
        "response": response,
        **({} if str(response.get("code", "")) == "200" else {
            "error": response.get("message", "saveWhitelist failed")
        }),
    }


def _validate_timeout(timeout: int) -> Union[int, dict]:
    try:
        value = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    if value <= 0 or value > 60:
        return {"ok": False, "error": "timeout must be between 1 and 60 seconds"}
    return value
