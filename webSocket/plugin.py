"""TeamServer plugin snapshot/update/delete synchronization."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from pgsql.plugins import delete_plugin_record, replace_plugins, upsert_plugin
from webSocket.webSocket import message_count, send, wait_for

PLUGIN_RESPONSE_TIMEOUT = 30


def _decode(value: Any) -> Any:
    while isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            break
        if decoded == value:
            break
        value = decoded
    return value


def _payload(message: object) -> Any:
    if not isinstance(message, dict):
        return None
    value = _decode(message.get("data"))
    while isinstance(value, dict) and "data" in value:
        value = _decode(value["data"])
    return value


def _items(message: object) -> list[dict]:
    value = _payload(message)
    if isinstance(value, dict):
        value = [value]
    return [dict(item) for item in (value or []) if isinstance(item, dict)]


def _response_value(message: object, key: str, default: Any = "") -> Any:
    if not isinstance(message, dict):
        return default
    value = message.get(key, default)
    if value in (None, "") and isinstance(message.get("data"), dict):
        value = message["data"].get(key, default)
    return value


def _response_ok(message: object) -> bool:
    return str(_response_value(message, "code", "")).strip() == "200"


def _split_values(value: object) -> list[str]:
    if isinstance(value, (list, tuple)):
        raw = []
        for item in value:
            raw.extend(re.split(r"[,，、;；]", str(item or "")))
    else:
        raw = re.split(r"[,，、;；]", str(value or ""))
    return [str(item).strip() for item in raw if str(item).strip()]


def _normalize_os(os_name: object) -> str:
    value = str(os_name or "win").strip().lower()
    aliases = {"windows": "win", "darwin": "macos", "osx": "macos"}
    value = aliases.get(value, value)
    if value not in {"win", "linux", "macos", "android"}:
        raise ValueError("os must be one of: win, linux, macos, android")
    return value


def build_plugin_code(code_word: str, raw_code: str, parameter_count: int) -> str:
    """Build the Go case body in the same form as the frontend dialog."""
    code_word = str(code_word or "").strip()
    raw_code = str(raw_code or "").strip()
    if not code_word or not raw_code:
        raise ValueError("codeword and code are required")
    try:
        count = int(parameter_count)
    except (TypeError, ValueError) as exc:
        raise ValueError("parameter count must be an integer") from exc
    if count < 1 or count > 16:
        raise ValueError("parameter count must be between 1 and 16")

    names = [f"msg{index}" for index in range(1, count + 1)]
    body = raw_code
    for index, name in enumerate(names, 1):
        body = body.replace(f"msg-{index}", name)
    params = ", ".join(f"{name} string" for name in names)
    call_params = ", ".join(f"args[{index}]" for index in range(count))
    return (
        f"case {json.dumps(code_word, ensure_ascii=False)}:\n"
        f"go func({params}) {{{body}}}({call_params})"
    )


def insert_plugin(
    remark: str,
    code_word: str,
    code: str,
    parameter_desc: object,
    *,
    os_name: str = "win",
    taskid: str = "",
    timeout: int = PLUGIN_RESPONSE_TIMEOUT,
):
    """Insert a TeamServer plugin and wait for its matching response."""
    remark = str(remark or "").strip()
    code_word = str(code_word or "").strip()
    descriptions = _split_values(parameter_desc)
    if not remark:
        raise ValueError("server remark is required")
    if not code_word:
        raise ValueError("codeword is required")
    if not descriptions:
        raise ValueError("at least one parameter description is required")
    os_name = _normalize_os(os_name)
    taskid = str(taskid or uuid.uuid4().hex)
    final_code = build_plugin_code(code_word, code, len(descriptions))
    body = {
        "remark": remark,
        "code": final_code,
        "codeWords": code_word,
        "os": os_name,
        "parameter": ",".join(f"msg{index}" for index in range(1, len(descriptions) + 1)),
        "parameterDesc": ",".join(descriptions),
        "taskid": taskid,
    }
    since = message_count()
    send("insertPlugin", body)
    response = wait_for(
        "insertPlugin",
        timeout=max(1, int(timeout)),
        since=since,
        predicate=lambda item: isinstance(item, dict)
        and str(item.get("taskid", "")) == taskid,
    )
    if not _response_ok(response):
        return response
    return response


def delete_plugin(
    code_word: str,
    remark: str,
    *,
    os_name: str = "win",
    timeout: int = PLUGIN_RESPONSE_TIMEOUT,
):
    """Delete one TeamServer plugin by remark, OS, and codeword."""
    code_word = str(code_word or "").strip()
    remark = str(remark or "").strip()
    if not code_word or not remark:
        raise ValueError("codeword and server remark are required")
    os_name = _normalize_os(os_name)
    body = {"remark": remark, "os": os_name, "codeWords": code_word}
    since = message_count()
    send("delPlugin", body)
    response = wait_for(
        "delPlugin",
        timeout=max(1, int(timeout)),
        since=since,
        predicate=lambda item: isinstance(item, dict)
        and str(_response_value(item, "remark", "")).strip() == remark,
    )
    if _response_ok(response):
        try:
            delete_plugin_record({"remark": remark, "os": os_name, "codeWords": code_word})
        except Exception as exc:
            print(f"[database sync error] {type(exc).__name__}: {exc}")
    return response


def _clean(item: dict) -> dict:
    aliases = {
        "CodeWord": "code_word", "codeWord": "code_word", "codeWords": "code_word", "OS": "os",
        "Parameter": "parameter", "ParameterDesc": "parameter_desc",
        "parameterDesc": "parameter_desc",
    }
    result = {aliases.get(key, key): value for key, value in item.items()}
    for field in ("parameter", "parameter_desc"):
        if isinstance(result.get(field), str):
            result[field] = [part.strip() for part in result[field].split(",") if part.strip()]
    return result


def persist_server_message(message: object) -> int:
    """Persist PluginList, updatePlugin, and send_delPlugin broadcasts."""
    if not isinstance(message, dict):
        return 0
    path = message.get("path")
    if path == "PluginList":
        return replace_plugins([_clean(item) for item in _items(message)])
    if path == "updatePlugin":
        return sum(bool(upsert_plugin(_clean(item))) for item in _items(message))
    if path == "send_delPlugin":
        payload = _payload(message)
        if not isinstance(payload, dict):
            payload = message
        return delete_plugin_record(_clean(payload))
    return 0