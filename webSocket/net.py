"""TeamServer getNetdata route used by an interactive agent session."""
from __future__ import annotations

import json
import uuid
from typing import Any, Optional

from . import webSocket as _ws


def _decode(value: Any) -> Any:
    """Unwrap JSON-string payloads used by different TeamServer versions."""
    for _ in range(4):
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


def _data_list(value: Any) -> list:
    """Normalize direct and nested getNetdata data into a list."""
    value = _decode(value)
    for _ in range(4):
        if isinstance(value, dict) and "data" in value:
            value = _decode(value["data"])
        else:
            break
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    return []


def get_net_data(uid: str, timeout: int = 10, *, transport: Optional[Any] = None) -> dict:
    """Request an Agent's internal/network data using the frontend protocol."""
    uid = str(uid or "").strip()
    if not uid:
        raise ValueError("uid is required")
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    active_transport = transport if transport is not None else _ws
    since = active_transport.message_count() if hasattr(active_transport, "message_count") else 0
    if hasattr(active_transport, "send"):
        active_transport.send("getNetdata", {"uid": uid})
    else:
        raise TypeError("transport must provide send()")

    def matches(message: object) -> bool:
        if not isinstance(message, dict) or message.get("path") != "getNetdata":
            return False
        if str(message.get("code", "")) not in {"200", "400", "500"}:
            return False
        response_uid = message.get("uid")
        return response_uid in (None, "") or str(response_uid) == uid

    response = active_transport.wait_for(
        "getNetdata",
        timeout=timeout,
        since=since,
        predicate=matches,
    )
    if response is None:
        raise TimeoutError(f"timeout waiting for getNetdata: uid={uid}")
    if str(response.get("code", "")) != "200":
        raise RuntimeError(response.get("message", "getNetdata failed"))

    return {
        "uid": uid,
        "data": _data_list(response.get("data", [])),
        "response": response,
    }


def delete_shell_innet(
    uid: str,
    target: str,
    taskid: str = "",
    timeout: int = 10,
    *,
    transport: Optional[Any] = None,
) -> dict:
    """Delete one Agent internal-network target using the frontend protocol."""
    uid = str(uid or "").strip()
    target = str(target or "").strip()
    taskid = str(taskid or uuid.uuid4()).strip()
    if not uid:
        raise ValueError("uid is required")
    if not target:
        raise ValueError("target is required")
    if not taskid:
        raise ValueError("taskid is required")
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    active_transport = transport if transport is not None else _ws
    since = active_transport.message_count() if hasattr(active_transport, "message_count") else 0
    body = {"uid": uid, "target": target, "taskid": taskid}
    if not hasattr(active_transport, "send"):
        raise TypeError("transport must provide send()")
    active_transport.send("delShellInnet", body)

    def matches(message: object) -> bool:
        if not isinstance(message, dict) or message.get("path") != "delShellInnet":
            return False
        if str(message.get("uid", "")) != uid:
            return False
        if str(message.get("target", "")) != target:
            return False
        return str(message.get("taskid", "")) == taskid

    response = active_transport.wait_for(
        "delShellInnet",
        timeout=timeout,
        since=since,
        predicate=matches,
    )
    if response is None:
        raise TimeoutError(f"timeout waiting for delShellInnet: uid={uid}, target={target}")
    if str(response.get("code", "")) != "200":
        raise RuntimeError(response.get("message", "delShellInnet failed"))
    return response
