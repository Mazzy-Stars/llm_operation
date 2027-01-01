"""Frontend-parity routes used by the interactive ``sessions <uid>`` menu."""
from __future__ import annotations

import json
import uuid
from typing import Any, Optional

from webSocket.index import send_task_and_get_result
from webSocket import webSocket as _ws


SUCCESS_CODES = {"200", 200}


def _value_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _decode(value: Any) -> Any:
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


def _items(value: Any) -> list:
    value = _decode(value)
    if isinstance(value, dict) and "data" in value:
        value = _decode(value["data"])
    if isinstance(value, list):
        return value
    return []


def _transport(transport: Optional[Any]):
    return transport if transport is not None else _ws


def _request(
    path: str,
    body: dict,
    *,
    uid: str,
    taskid: str = "",
    timeout: int = 10,
    expected: Optional[dict] = None,
    taskid_optional: bool = False,
    transport: Optional[Any] = None,
) -> dict:
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    active = _transport(transport)
    since = active.message_count() if hasattr(active, "message_count") else 0
    active.send(path, body)

    def matches(message: object) -> bool:
        if not isinstance(message, dict) or message.get("path") != path:
            return False
        if str(message.get("uid", "")) != uid:
            return False
        if taskid and not (
            taskid_optional and message.get("taskid") in (None, "")
        ) and str(message.get("taskid", "")) != taskid:
            return False
        for key, value in (expected or {}).items():
            if str(message.get(key, "")) != str(value):
                return False
        return True

    response = active.wait_for(path, timeout=timeout, since=since, predicate=matches)
    if not isinstance(response, dict):
        raise TimeoutError(f"timeout waiting for {path}")
    if response.get("code") not in SUCCESS_CODES:
        raise RuntimeError(response.get("message", f"{path} failed"))
    return response


def _send_without_wait(path: str, body: dict, *, transport: Optional[Any] = None) -> None:
    """Send a frontend fire-and-forget route without inventing a response wait."""
    _transport(transport).send(path, body)


def cleanup_memory(*, transport: Optional[Any] = None) -> None:
    """Request the frontend's global TeamServer memory cleanup route."""
    _send_without_wait("cleanup", {}, transport=transport)


def _cached_file_response(uid: str, *, since: int, transport: Optional[Any]) -> dict:
    """Read a cache push that arrived during the paired file-list request."""
    active = _transport(transport)
    messages = getattr(active, "messages", None)
    if callable(messages):
        messages = messages()
    if not isinstance(messages, (list, tuple)):
        return {}
    total = int(active.message_count()) if hasattr(active, "message_count") else len(messages)
    oldest = max(0, total - len(messages))
    start = max(0, since - oldest)
    for message in reversed(list(messages)[start:]):
        if (
            isinstance(message, dict)
            and message.get("path") == "getFileCache"
            and str(message.get("uid", "")) == uid
        ):
            return message
    return {}


def get_file_history(
    uid: str,
    taskid: str = "",
    timeout: int = 10,
    *,
    transport: Optional[Any] = None,
) -> dict:
    """Fetch ``getFileCache`` and then ``getFileList`` for one Agent."""
    uid = _value_text(uid)
    taskid = _value_text(taskid) or uuid.uuid4().hex
    if not uid:
        raise ValueError("uid is required")
    active = _transport(transport)
    cache_since = int(active.message_count()) if hasattr(active, "message_count") else 0
    _send_without_wait("getFileCache", {"uid": uid}, transport=active)
    file_list = _request(
        "getFileList",
        {"uid": uid, "taskid": taskid},
        uid=uid,
        taskid=taskid,
        timeout=timeout,
        taskid_optional=True,
        transport=active,
    )
    cache_response = _cached_file_response(uid, since=cache_since, transport=active)
    return {
        "uid": uid,
        "taskid": taskid,
        "cache": _items(cache_response.get("data", [])),
        "file_list": file_list.get("data", file_list.get("content", "")),
        "cache_response": cache_response,
        "file_list_response": file_list,
    }


def delete_file_history(
    uid: str,
    index: str,
    taskid: str = "",
    timeout: int = 10,
    *,
    transport: Optional[Any] = None,
) -> dict:
    uid, index = _value_text(uid), _value_text(index)
    taskid = _value_text(taskid) or uuid.uuid4().hex
    if not uid or not index:
        raise ValueError("uid and index are required")
    return _request(
        "delFileList",
        {"uid": uid, "index": index, "taskid": taskid},
        uid=uid,
        taskid=taskid,
        timeout=timeout,
        expected={"index": index},
        transport=transport,
    )


def delete_message_result(
    uid: str,
    index: str,
    taskid: str = "",
    timeout: int = 10,
    *,
    transport: Optional[Any] = None,
) -> dict:
    uid, index = _value_text(uid), _value_text(index)
    taskid = _value_text(taskid) or uuid.uuid4().hex
    if not uid or not index:
        raise ValueError("uid and index are required")
    return _request(
        "delMsgMap",
        {"uid": uid, "index": index, "taskid": taskid},
        uid=uid,
        taskid=taskid,
        timeout=timeout,
        expected={"index": index},
        transport=transport,
    )


def reorder_message(
    uid: str,
    source_index: str,
    position: str,
    taskid: str = "",
    timeout: int = 10,
    *,
    transport: Optional[Any] = None,
) -> dict:
    uid = _value_text(uid)
    source_index = _value_text(source_index)
    position = _value_text(position)
    taskid = _value_text(taskid) or uuid.uuid4().hex
    if not uid or not source_index or not position:
        raise ValueError("uid, source_index, and position are required")
    for name, value in (("source_index", source_index), ("position", position)):
        try:
            if int(value) < 0:
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"{name} must be a non-negative integer") from exc
    return _request(
        "changeMsh",
        {"uid": uid, "s_id": source_index, "pos": position, "taskid": taskid},
        uid=uid,
        taskid=taskid,
        timeout=timeout,
        transport=transport,
    )


def delete_message_request(
    uid: str,
    index: str,
    taskid: str = "",
    timeout: int = 10,
    *,
    transport: Optional[Any] = None,
) -> dict:
    """Delete one request-queue entry through the frontend ``delMsgGet`` route."""
    uid, index = _value_text(uid), _value_text(index)
    taskid = _value_text(taskid) or uuid.uuid4().hex
    if not uid or not index:
        raise ValueError("uid and index are required")
    return _request(
        "delMsgGet",
        {"uid": uid, "index": index, "taskid": taskid},
        uid=uid,
        taskid=taskid,
        timeout=timeout,
        expected={"index": index},
        transport=transport,
    )


def run_agent_feature(
    uid: str,
    command: str,
    args: list[Any],
    *,
    timeout: int = 600,
    transport: Optional[Any] = None,
) -> dict:
    """Run a documented nested Agent command through the normal msg flow."""
    uid = _value_text(uid)
    command = _value_text(command).upper()
    if not uid or not command:
        raise ValueError("uid and command are required")
    if not isinstance(args, list):
        raise TypeError("args must be a list")
    normalized = [_value_text(value) for value in args]
    required = {
        "GET_PORTS": 3,
        "GET_U_FRIENDS": 3,
        "GET_U_FILE": 2,
        "LOAD_U_FILE": 2,
        "CHANG_FILE_NAME": 2,
        "CHANG_FILE_TIME": 2,
        "GET_DELAY": 1,
        "GET_JITTER": 1,
        "SWITCH_VERSION": 1,
    }
    if command not in required:
        raise ValueError(f"unsupported Agent feature: {command}")
    if len(normalized) != required[command] or any(value == "" for value in normalized):
        raise ValueError(f"{command} requires {required[command]} argument(s)")
    payload_args = [uid, *normalized] if command == "LOAD_U_FILE" else normalized
    payload = json.dumps({"command": command, "args": payload_args}, ensure_ascii=False)
    result = send_task_and_get_result(
        uid=uid,
        cmd=payload,
        timeout=timeout,
        poll_interval=1.0,
    )
    return {"uid": uid, "command": command, "args": payload_args, "result": result}
