"""TeamServer online teammate query."""

from __future__ import annotations

import json
from typing import Any, Optional

from webSocket.webSocket import message_count, send, wait_for


ONLINE_TEAMMATES_TIMEOUT = 10
ADD_TEAM_MEMBER_TIMEOUT = 10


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


def _usernames(value: Any) -> list[str]:
    value = _decode(value)
    if isinstance(value, dict):
        for key in ("data", "users", "user", "teammates", "onlineTeammates"):
            if key in value:
                return _usernames(value[key])
        return []
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
        elif isinstance(item, dict):
            for key in ("username", "user", "name"):
                username = item.get(key)
                if username not in (None, ""):
                    result.append(str(username).strip())
                    break
    return list(dict.fromkeys(name for name in result if name))


def get_online_teammates(timeout: int = ONLINE_TEAMMATES_TIMEOUT) -> dict:
    """Request and return the currently online TeamServer usernames."""
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    if timeout <= 0 or timeout > 60:
        return {"ok": False, "error": "timeout must be between 1 and 60 seconds"}

    since = message_count()
    send("onlineteamment", {})
    response = wait_for(
        "onlineteamment",
        timeout=timeout,
        since=since,
        predicate=lambda item: (
            isinstance(item, dict)
            and item.get("path") == "onlineteamment"
            and str(item.get("code", "")) == "200"
        ),
    )
    if not isinstance(response, dict):
        return {"ok": False, "error": "online teammates request timed out"}

    users = _usernames(response.get("data", []))
    return {
        "ok": True,
        "count": len(users),
        "users": users,
        "response": response,
    }


def add_team_member(username: str, password: str, timeout: int = ADD_TEAM_MEMBER_TIMEOUT) -> dict:
    """Create a TeamServer user after the caller explicitly supplies credentials."""
    username = str(username or "").strip()
    password = str(password or "")
    if not username or not password:
        return {"ok": False, "error": "username and password are required"}
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    if timeout <= 0 or timeout > 60:
        return {"ok": False, "error": "timeout must be between 1 and 60 seconds"}

    since = message_count()
    send("addteamment", {"username": username, "password": password})
    response = wait_for(
        "addteamment",
        timeout=timeout,
        since=since,
        predicate=lambda item: (
            isinstance(item, dict)
            and item.get("path") == "addteamment"
        ),
    )
    if not isinstance(response, dict):
        return {"ok": False, "error": "add TeamServer user request timed out"}
    return {
        "ok": str(response.get("code", "")) == "200",
        "message": response.get("message", ""),
        "response": response,
    }


# Short alias for terminal callers.
online_teammates = get_online_teammates
