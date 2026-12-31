
#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""TeamServer listener-server routes and PostgreSQL synchronization."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Optional

from pgsql.servers import delete_server as delete_server_row
from pgsql.servers import find_by_port, replace_servers, save_server, save_servers, update_server
from webSocket.webSocket import message_count, messages, send, wait_for

SERVER_RESPONSE_TIMEOUT = 30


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


def _server_items(message: object) -> list[dict]:
    if not isinstance(message, dict):
        return []
    value = _decode(message.get("data"))
    while isinstance(value, dict) and "data" in value and "port" not in value:
        value = _decode(value["data"])
    if isinstance(value, dict):
        value = [value]
    return [dict(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _message_count() -> int:
    try:
        return message_count()
    except Exception:
        return 0


def _clean_config(config: object) -> dict:
    if not isinstance(config, dict):
        raise ValueError("server config must be a JSON object")
    result = dict(config)
    aliases = {
        "certPath": "cert", "keyPath": "key",
        "cert_path": "cert", "key_path": "key",
        "connPath": "conn_path", "msgPath": "msg_path",
        "switchKey": "switch_path", "downloadPath": "download_path",
        "resultPath": "result_path", "netPath": "net_path", "infoPath": "info_path",
        "uploadPath": "upload_path", "listPath": "list_path", "optionPath": "option_path",
    }
    for source, target in aliases.items():
        if source in result and target not in result:
            result[target] = result[source]
    required = ("port", "path", "protocol", "remark", "uid", "hostname")
    missing = [key for key in required if str(result.get(key, "")).strip() == ""]
    if missing:
        raise ValueError("missing server config fields: " + ", ".join(missing))
    return result


def _wait(path: str, since: int, timeout: int, predicate: Optional[Callable[[object], bool]] = None):
    return wait_for(path, timeout=timeout, predicate=predicate, since=since)


def start_server(config: dict, timeout: int = SERVER_RESPONSE_TIMEOUT):
    body = _clean_config(config)
    since = _message_count()
    send("startServer", body)
    response = _wait("startServer", since, timeout,
                     lambda item: isinstance(item, dict) and item.get("path") == "startServer")
    if isinstance(response, dict) and response.get("code") == 200:
        row = dict(body)
        row.update(response)
        save_server(row)
    return response


def start_server_from_file(file_path: str, timeout: int = SERVER_RESPONSE_TIMEOUT):
    path = Path(file_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"server config not found: {path}")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid server config JSON: {exc}") from exc
    return start_server(config, timeout)


def delete_server(port: str, remark: str = "", taskid: str = "", timeout: int = SERVER_RESPONSE_TIMEOUT):
    port = str(port).strip()
    if not port:
        raise ValueError("port is required")
    since = _message_count()
    send("delserver", {"port": port, "taskid": str(taskid or "")})
    response = _wait("delserver", since, timeout,
                     lambda item: isinstance(item, dict) and item.get("path") == "delserver"
                     and str(item.get("port", port)) == port)
    if isinstance(response, dict) and response.get("code") == 200:
        delete_server_row(port, remark)
    return response


def change_response_head(
    port: str,
    response_head: str,
    timeout: int = SERVER_RESPONSE_TIMEOUT,
):
    """Update one listener's response-header JSON using the frontend route."""
    port = str(port or "").strip()
    if not port:
        raise ValueError("port is required")
    response_head = str(response_head or "").strip()
    if response_head:
        try:
            parsed = json.loads(response_head)
        except json.JSONDecodeError as exc:
            raise ValueError(f"response header is not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("response header must be a JSON object")

    since = _message_count()
    send("changeResponseHead", {"port": port, "response_head": response_head})
    response = _wait(
        "changeResponseHead",
        since,
        timeout,
        lambda item: (
            isinstance(item, dict)
            and item.get("path") == "changeResponseHead"
            and (
                str(item.get("code", "")) != "200"
                or str(item.get("port", "")) == port
            )
        ),
    )
    if response is None:
        raise TimeoutError(f"timeout waiting for changeResponseHead: port={port}")
    if str(response.get("code", "")) != "200" or str(response.get("port", "")) != port:
        raise RuntimeError(response.get("message", "changeResponseHead failed"))

    for row in find_by_port(port):
        update_server(port, row.get("remark", ""), response_head=response_head)
    return response


def persist_server_message(message: object) -> int:
    if not isinstance(message, dict):
        return 0
    path = message.get("path")
    if path == "server":
        return replace_servers(_server_items(message))
    if path == "updateServer":
        rows = _server_items(message)
        return save_servers(rows) if rows else 0
    return 0


def list_server_messages(limit: int = 100) -> list[dict]:
    allowed = {"server", "updateServer", "startServer", "delserver"}
    rows = [item for item in messages() if isinstance(item, dict) and item.get("path") in allowed]
    return rows[-max(1, int(limit)):]
