# -*- coding: utf-8 -*-
"""供遠程和本地 LLM 共用的 WebSocket 工具。"""
from __future__ import annotations

import importlib
import json
from typing import Any, Callable, Dict, Optional


_SENSITIVE_FIELDS = {
    "api_key", "apikey", "access_key", "secret", "secret_key",
    "private_key", "token", "access_token", "password", "passwd",
    "cookie", "authorization", "key",
}


def _redact_sensitive(value: Any) -> Any:
    """遞歸移除 WebSocket 返回中的敏感字段。"""
    if isinstance(value, dict):
        result: Dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).lower().replace("-", "_")
            result[str(key)] = (
                "[REDACTED]"
                if normalized in _SENSITIVE_FIELDS
                else _redact_sensitive(item)
            )
        return result
    if isinstance(value, list):
        return [_redact_sensitive(item) for item in value]
    return value


def _transport():
    """延遲導入共享 WebSocket 傳輸模組，避免導入 LLM 時建立連接。"""
    return importlib.import_module("webSocket.webSocket")


def websocket_listen() -> Dict[str, Any]:
    """啟動共享 WebSocket 監聽並返回最近消息。"""
    ws = _transport()
    connected = bool(ws.is_connected() or ws.start_teamserver_listener())
    return _redact_sensitive({
        "connected": connected,
        "state": ws.state(),
        "messages": ws.messages(limit=20),
    })


def websocket_send(path: str, body: Optional[dict] = None) -> Dict[str, Any]:
    """通過共享 WebSocket 發送一條 path/body 消息。"""
    ws = _transport()
    if not ws.is_connected() and not ws.start_teamserver_listener():
        return {"sent": False, "error": "teamserver listener is not connected"}

    ws.send(str(path), body or {})
    return _redact_sensitive({
        "sent": True,
        "path": str(path),
        "state": ws.state(),
        "messages": ws.messages(limit=20),
    })


def local_chat_history(limit: int = 100) -> Dict[str, Any]:
    """TeamServer 离线时读取本地 PostgreSQL 聊天历史。"""
    from pgsql.chats import list_chats
    rows = list_chats(limit=max(1, min(int(limit), 1000)), oldest_first=True)
    return {"ok": True, "source": "postgresql", "messages": _redact_sensitive(rows)}


def _ensure_listener():
    ws = _transport()
    if not ws.is_connected() and not ws.start_teamserver_listener():
        return None
    return ws


def send_chat(message: str) -> Dict[str, Any]:
    """发送聊天并等待 sendChat 响应；成功后由 chat.py 同步数据库。"""
    if not isinstance(message, str) or not message.strip():
        return {"ok": False, "error": "message must be a non-empty string"}
    if _ensure_listener() is None:
        return {"ok": False, "error": "teamserver listener is not connected"}
    from webSocket.chat import send_chat as route_send_chat
    response = route_send_chat(message)
    return _redact_sensitive({
        "ok": isinstance(response, dict) and response.get("code") in (200, "200"),
        "response": response,
    })


def run_agent_command(
    uid: str,
    cmd: str,
    port: str = "",
    timeout: int = 30,
) -> Dict[str, Any]:
    """Send one command to an agent and wait for its getResults output."""
    if not isinstance(uid, str) or not uid.strip():
        return {"ok": False, "error": "uid must be a non-empty string"}
    if not isinstance(cmd, str) or not cmd.strip():
        return {"ok": False, "error": "cmd must be a non-empty string"}
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    if timeout <= 0 or timeout > 300:
        return {"ok": False, "error": "timeout must be between 1 and 300 seconds"}

    if _ensure_listener() is None:
        return {"ok": False, "error": "teamserver listener is not connected"}

    from webSocket.index import send_task_and_get_result

    command_text = cmd.strip()
    try:
        decoded_command = json.loads(command_text)
    except (TypeError, json.JSONDecodeError):
        decoded_command = None
    if isinstance(decoded_command, dict) and decoded_command.get("command"):
        agent_message = command_text
    else:
        agent_message = json.dumps(
            {"command": "shell", "args": [command_text]},
            ensure_ascii=False,
        )

    try:
        result = send_task_and_get_result(
            uid=uid.strip(),
            cmd=agent_message,
            port=str(port or "").strip(),
            timeout=timeout,
            poll_interval=1.0,
        )
    except Exception as exc:
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "uid": uid.strip(),
        }
    return _redact_sensitive({"ok": True, "command": command_text, **result})


def collect_agent_inventory(
    uid: str,
    os_hint: str = "",
    port: str = "",
    timeout: int = 30,
) -> Dict[str, Any]:
    """Collect a bounded, read-only inventory from a known Agent."""
    if not isinstance(uid, str) or not uid.strip():
        return {"ok": False, "error": "uid must be a non-empty string"}
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    if timeout <= 0 or timeout > 120:
        return {"ok": False, "error": "timeout must be between 1 and 120 seconds"}

    uid = uid.strip()
    os_name = str(os_hint or "").strip().lower()
    if not os_name:
        try:
            from pgsql.clients import get_client
            from pgsql.windows_clients import get_windows_client
            row = get_windows_client(uid) or get_client(uid) or {}
            os_name = str(row.get("os") or "").strip().lower()
            if not port:
                from webSocket.index import get_port_by_uid
                port = get_port_by_uid(uid)
        except Exception:
            os_name = ""

    if os_name in {"win", "windows", "win32"}:
        commands = [
            "systeminfo",
            "ipconfig /all",
            "where python python3 py node npm java javac dotnet go rustc cargo gcc g++ ruby php",
            'powershell -NoProfile -Command "Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer,Model,TotalPhysicalMemory; Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors; Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM,DriverVersion"',
        ]
        detected_os = "windows"
    elif os_name in {"linux", "unix"}:
        commands = [
            "uname -a; cat /etc/os-release 2>/dev/null; nproc 2>/dev/null; free -h 2>/dev/null; df -h 2>/dev/null",
            "ip addr 2>/dev/null || ifconfig 2>/dev/null",
            "command -v python python3 node npm java javac dotnet go rustc cargo gcc g++ ruby php 2>/dev/null",
            "lspci 2>/dev/null | grep -Ei 'vga|3d|display' || true",
        ]
        detected_os = "linux"
    elif os_name in {"darwin", "mac", "macos"}:
        commands = [
            "sw_vers; sysctl -n hw.model hw.ncpu hw.memsize",
            "ifconfig",
            "command -v python python3 node npm java javac dotnet go rustc cargo gcc g++ ruby php",
            "system_profiler SPDisplaysDataType",
        ]
        detected_os = "macos"
    else:
        return {"ok": False, "error": "os_hint is required when the Agent OS is unknown"}

    results = []
    for command in commands:
        result = run_agent_command(uid=uid, cmd=command, port=port, timeout=timeout)
        results.append({"cmd": command, **result})
        if not result.get("ok"):
            break
    return {
        "ok": all(item.get("ok") for item in results) and len(results) == len(commands),
        "uid": uid,
        "os": detected_os,
        "results": results,
    }


def start_server(config_path: str) -> Dict[str, Any]:
    """按用户提供的 JSON 配置启动 TeamServer 监听器。"""
    if not isinstance(config_path, str) or not config_path.strip():
        return {"ok": False, "error": "config_path must be a non-empty string"}
    if _ensure_listener() is None:
        return {"ok": False, "error": "teamserver listener is not connected"}
    from webSocket.server import start_server_from_file
    response = start_server_from_file(config_path)
    return _redact_sensitive({
        "ok": isinstance(response, dict) and response.get("code") in (200, "200"),
        "response": response,
    })


def delete_server(port: str, remark: str = "") -> Dict[str, Any]:
    """停止 TeamServer 监听器；服务端成功后才删除本地服务器记录。"""
    if not str(port or "").strip():
        return {"ok": False, "error": "port is required"}
    if _ensure_listener() is None:
        return {"ok": False, "error": "teamserver listener is not connected"}
    from webSocket.server import delete_server as route_delete_server
    response = route_delete_server(str(port), remark=str(remark or ""))
    return _redact_sensitive({
        "ok": isinstance(response, dict) and response.get("code") in (200, "200"),
        "response": response,
    })


def register_websocket_tools(register: Callable[..., Any]) -> None:
    """把共享 WebSocket 工具註冊到任意 LLM 的工具表。"""
    register(
        "websocket_listen",
        "啟動 teamserver WebSocket 監聽，返回連接狀態和最近收到的消息",
        websocket_listen,
        {"type": "object", "properties": {}, "required": []},
    )
    register(
        "local_chat_history",
        "TeamServer 不在线时读取本地 PostgreSQL 中保存的聊天历史",
        local_chat_history,
        {"type": "object", "properties": {"limit": {"type": "integer"}},
         "required": [], "additionalProperties": False},
    )
    register(
        "websocket_send",
        "通過 teamserver WebSocket 發送 path/body 消息。只按用戶要求發送，不要自行猜測 path 或 body",
        websocket_send,
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "WebSocket message path"},
                "body": {"type": "object", "description": "WebSocket message body"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    )
    register(
        "send_chat",
        "仅在用户明确要求时发送聊天消息，并等待 TeamServer 成功响应",
        send_chat,
        {"type": "object", "properties": {"message": {"type": "string"}},
         "required": ["message"], "additionalProperties": False},
    )
    register(
        "run_agent_command",
        "Only when the user explicitly asks: send one command to the specified TeamServer agent, then wait for and return its getResults output. Do not invent uid, cmd, or port.",
        run_agent_command,
        {
            "type": "object",
            "properties": {
                "uid": {"type": "string", "description": "Exact agent UID"},
                "cmd": {"type": "string", "description": "Exact agent command requested by the user"},
                "port": {"type": "string", "description": "Optional TeamServer listener port"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 300, "default": 30},
            },
            "required": ["uid", "cmd"],
            "additionalProperties": False,
        },
    )
    register(
        "collect_agent_inventory",
        "Only when the user asks to inspect a known Agent or says to send commands and check the output: collect a bounded read-only inventory of OS, hardware, network, GPU, and programming runtimes, then return the real command results. Do not use this for changes or destructive actions.",
        collect_agent_inventory,
        {
            "type": "object",
            "properties": {
                "uid": {"type": "string", "description": "Exact Agent UID"},
                "os_hint": {"type": "string", "description": "Known OS: windows, linux, or macos; omit only when PostgreSQL identifies it"},
                "port": {"type": "string", "description": "Optional listener port"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 120, "default": 30},
            },
            "required": ["uid"],
            "additionalProperties": False,
        },
    )
    register(
        "start_server",
        "仅在用户明确要求时，读取用户指定的 JSON 配置启动 TeamServer 监听器",
        start_server,
        {"type": "object", "properties": {"config_path": {"type": "string"}},
         "required": ["config_path"], "additionalProperties": False},
    )
    register(
        "delete_server",
        "仅在用户明确要求时停止指定 TeamServer 监听器；必须提供端口",
        delete_server,
        {"type": "object", "properties": {
            "port": {"type": "string"}, "remark": {"type": "string"}},
         "required": ["port"], "additionalProperties": False},
    )
