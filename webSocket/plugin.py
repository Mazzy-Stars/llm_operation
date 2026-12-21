"""TeamServer plugin snapshot/update/delete synchronization."""

from __future__ import annotations

import json
from typing import Any

from pgsql.plugins import delete_plugin_record, replace_plugins, upsert_plugin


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