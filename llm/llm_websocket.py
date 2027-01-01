# -*- coding: utf-8 -*-
"""供遠程和本地 LLM 共用的 WebSocket 工具。"""
from __future__ import annotations

import importlib
import json
import threading
import time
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
        "live_agents": ws.live_agents(),
        "live_agent_snapshot_ready": ws.live_agent_snapshot_ready(),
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


def get_agent_message_echo(uid: str, timeout: int = 6) -> Dict[str, Any]:
    """Fetch one Agent's request/result queues for read-only AI analysis."""
    uid = str(uid or "").strip()
    if not uid:
        return {"ok": False, "error": "uid must be a non-empty string"}
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    if timeout <= 0 or timeout > 60:
        return {"ok": False, "error": "timeout must be between 1 and 60"}

    from webSocket.conn import get_message_queues

    result = get_message_queues(uid, timeout=timeout)
    messages = result.get("messages") if isinstance(result, dict) else []
    echoes = result.get("results") if isinstance(result, dict) else []
    if not isinstance(messages, list):
        messages = []
    if not isinstance(echoes, list):
        echoes = []
    return _redact_sensitive({
        "ok": bool(result.get("ok")) if isinstance(result, dict) else False,
        "source": "teamserver_getMsg_getMsgMap",
        "uid": uid,
        "message_count": len(messages),
        "echo_count": len(echoes),
        "messages": messages,
        "echoes": echoes,
        "error": result.get("error") if isinstance(result, dict) else "invalid queue response",
    })


def local_chat_history(limit: int = 100) -> Dict[str, Any]:
    """TeamServer 离线时读取本地 PostgreSQL 聊天历史。"""
    from pgsql.chats import list_chats
    rows = list_chats(limit=max(1, min(int(limit), 1000)), oldest_first=True)
    return {"ok": True, "source": "postgresql", "messages": _redact_sensitive(rows)}


def local_agents_by_area(area: str, limit: int = 100) -> Dict[str, Any]:
    """Read historical Agent inventory rows whose stored GeoIP area matches."""
    if not isinstance(area, str) or not area.strip():
        return {"ok": False, "error": "area must be a non-empty string"}
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        return {"ok": False, "error": "limit must be an integer"}
    if limit <= 0 or limit > 1000:
        return {"ok": False, "error": "limit must be between 1 and 1000"}

    needles = _area_needles(area)
    from pgsql.clients import list_clients
    from pgsql.windows_clients import list_windows_clients

    regular = list_clients(limit=1000)
    windows = list_windows_clients(limit=1000)
    agents = []
    for source, rows in (("clients", regular), ("windows_clients", windows)):
        for row in rows:
            if not isinstance(row, dict):
                continue
            row_area = str(row.get("area") or "")
            if not any(needle in row_area.casefold() for needle in needles):
                continue
            agents.append({
                "source": source,
                "uid": str(row.get("uid") or ""),
                "username": str(row.get("username") or ""),
                "host": str(row.get("host") or ""),
                "os": str(row.get("os") or ""),
                "area": row_area,
                "external_ip": str(row.get("external_ip") or ""),
                "local_ip": str(row.get("local_ip") or ""),
                "online_time": str(row.get("online_time") or ""),
                "server": str(row.get("server") or ""),
            })
    agents = agents[:limit]
    return _redact_sensitive({
        "ok": True,
        "source": "postgresql",
        "area": area.strip(),
        "count": len(agents),
        "agents": agents,
    })


_AREA_ALIASES = {
    "重庆": "chongqing",
    "重庆市": "chongqing",
    "chongqing": "chongqing",
    "cq": "chongqing",
    "浙江": "zhejiang",
    "浙江省": "zhejiang",
    "zhejiang": "zhejiang",
    "广东": "guangdong",
    "广东省": "guangdong",
    "guangdong": "guangdong",
}


def _area_needles(area: str) -> set[str]:
    """Return Chinese/English aliases for a GeoIP area query."""
    text = str(area or "").strip().casefold()
    if not text:
        return set()
    canonical = _AREA_ALIASES.get(text, text)
    aliases = {text, canonical}
    for key, value in _AREA_ALIASES.items():
        if value == canonical:
            aliases.add(key.casefold())
    return aliases


def online_agents_by_area(area: str, limit: int = 100) -> Dict[str, Any]:
    """Find current connection records by Chinese or English GeoIP area name.

    The connection table is the online/listen snapshot source. Results include
    both connection count and host count so repeated UIDs are not mistaken for
    distinct machines.
    """
    if not isinstance(area, str) or not area.strip():
        return {"ok": False, "error": "area must be a non-empty string"}
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        return {"ok": False, "error": "limit must be an integer"}
    if limit <= 0 or limit > 1000:
        return {"ok": False, "error": "limit must be between 1 and 1000"}

    from pgsql.conns import list_conns

    needles = _area_needles(area)
    rows = list_conns(limit=1000)
    matched = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_area = str(row.get("area") or "")
        normalized = row_area.casefold()
        if not any(needle in normalized for needle in needles):
            continue
        matched.append({
            "uid": str(row.get("uid") or ""),
            "host": str(row.get("host") or ""),
            "shell_ip": str(row.get("shell_ip") or ""),
            "online_time": str(row.get("online_time") or ""),
            "area": row_area,
        })
        if len(matched) >= limit:
            break

    grouped: dict[str, dict] = {}
    for row in matched:
        host = row["host"] or row["uid"] or "(unknown)"
        group = grouped.setdefault(host, {"host": host, "connections": []})
        group["connections"].append(row)
    hosts = list(grouped.values())
    for host in hosts:
        host["connection_count"] = len(host["connections"])

    return _redact_sensitive({
        "ok": True,
        "source": "postgresql_conns_online_snapshot",
        "area": area.strip(),
        "matched_aliases": sorted(needles),
        "count": len(matched),
        "connection_count": len(matched),
        "host_count": len(hosts),
        "hosts": hosts,
        "connections": matched,
    })


def online_area_distribution(limit: int = 1000) -> Dict[str, Any]:
    """Group the current online/listen snapshot by stored GeoIP area."""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        return {"ok": False, "error": "limit must be an integer"}
    if limit <= 0 or limit > 5000:
        return {"ok": False, "error": "limit must be between 1 and 5000"}

    from pgsql.conns import list_conns

    rows = list_conns(limit=limit + 1)
    truncated = len(rows) > limit
    rows = rows[:limit]
    area_groups: dict[str, dict] = {}
    all_hosts: set[str] = set()
    connections = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        area = str(row.get("area") or "").strip() or "(unknown)"
        uid = str(row.get("uid") or "")
        host = str(row.get("host") or "").strip() or uid or "(unknown)"
        connection = {
            "uid": uid,
            "host": host,
            "shell_ip": str(row.get("shell_ip") or ""),
            "online_time": str(row.get("online_time") or ""),
            "area": area,
        }
        connections.append(connection)
        all_hosts.add(host)
        group = area_groups.setdefault(area, {"area": area, "connections": [], "hosts": {}})
        group["connections"].append(connection)
        host_group = group["hosts"].setdefault(host, {"host": host, "connections": []})
        host_group["connections"].append(connection)

    areas = []
    for group in area_groups.values():
        hosts = list(group["hosts"].values())
        for host_group in hosts:
            host_group["connection_count"] = len(host_group["connections"])
        areas.append({
            "area": group["area"],
            "connection_count": len(group["connections"]),
            "host_count": len(hosts),
            "hosts": hosts,
        })
    areas.sort(key=lambda item: (-item["connection_count"], item["area"]))

    return _redact_sensitive({
        "ok": True,
        "source": "postgresql_conns_online_snapshot",
        "truncated": truncated,
        "connection_count": len(connections),
        "host_count": len(all_hosts),
        "area_count": len(areas),
        "areas": areas,
        "connections": connections,
    })


def find_live_agents(host: str, timeout: int = 10) -> Dict[str, Any]:
    """Find exact host matches in the current WebSocket agent snapshots."""
    if not isinstance(host, str) or not host.strip():
        return {"ok": False, "error": "host must be a non-empty string"}
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    if timeout <= 0 or timeout > 60:
        return {"ok": False, "error": "timeout must be between 1 and 60 seconds"}

    ws = _transport()
    if not ws.is_connected() and not ws.start_teamserver_listener():
        return {"ok": False, "source": "websocket_live_agent_list",
                "error": "teamserver listener is not connected"}

    wanted = host.strip().casefold()
    if not ws.live_agent_snapshot_ready():
        return {
            "ok": False,
            "source": "websocket_live_agent_list",
            "host": host.strip(),
            "error": "live agentList/winAgentList snapshot has not been received",
        }
    rows = []
    for row in ws.live_agents():
        if not isinstance(row, dict):
            continue
        row_host = str(row.get("host") or row.get("Host") or "").strip()
        if row_host.casefold() != wanted:
            continue
        rows.append({
            "source": row.get("source", "websocket_live_agent_list"),
            "uid": str(row.get("uid") or row.get("Uid") or ""),
            "username": str(row.get("username") or row.get("Username") or ""),
            "host": row_host,
            "os": str(row.get("os") or row.get("OS") or ""),
            "external_ip": str(row.get("external_ip") or row.get("externalIp") or ""),
            "local_ip": str(row.get("local_ip") or row.get("localIp") or ""),
            "server": str(row.get("server") or row.get("Server") or ""),
            "online_time": str(row.get("online_time") or row.get("onlineTime") or ""),
        })
    return {
        "ok": True,
        "source": "websocket_live_agent_list",
        "host": host.strip(),
        "count": len(rows),
        "agents": rows,
    }


def _port_from_server(value: object) -> str:
    import re

    text = str(value or "").strip()
    if text.isdigit():
        return text
    match = re.search(r":(\d+)(?:/.*)?$", text)
    return match.group(1) if match else ""


def inspect_live_agent_by_host(
    host: str,
    timeout: int = 30,
) -> Dict[str, Any]:
    """Find one live host and collect one bounded read-only inventory."""
    found = find_live_agents(host, timeout=min(timeout, 60))
    if not found.get("ok"):
        return found
    agents = found.get("agents") or []
    if not agents:
        return {
            "ok": False,
            "source": "websocket_live_agent_list",
            "host": host,
            "error": "no online agent with the exact host was found",
        }
    if len(agents) > 1:
        return {
            "ok": False,
            "source": "websocket_live_agent_list",
            "host": host,
            "error": "multiple online agents have this host; use uid to disambiguate",
            "agents": agents,
        }
    agent = agents[0]
    inventory = collect_agent_inventory(
        uid=agent["uid"],
        os_hint=agent.get("os", ""),
        port=_port_from_server(agent.get("server")),
        timeout=timeout,
    )
    return {"ok": bool(inventory.get("ok")), "agent": agent, "inventory": inventory}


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


def online_teammates(timeout: int = 10) -> Dict[str, Any]:
    """Return the count and usernames of currently online TeamServer users."""
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    if timeout <= 0 or timeout > 60:
        return {"ok": False, "error": "timeout must be between 1 and 60 seconds"}
    if _ensure_listener() is None:
        return {"ok": False, "error": "teamserver listener is not connected"}
    from webSocket.team import get_online_teammates
    return _redact_sensitive(get_online_teammates(timeout=timeout))


def get_whitelist(timeout: int = 10) -> Dict[str, Any]:
    """Return the current TeamServer whitelist."""
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    if timeout <= 0 or timeout > 60:
        return {"ok": False, "error": "timeout must be between 1 and 60 seconds"}
    if _ensure_listener() is None:
        return {"ok": False, "error": "teamserver listener is not connected"}
    from webSocket.whitelist import get_whitelist as route_get_whitelist
    return _redact_sensitive(route_get_whitelist(timeout=timeout))


def save_whitelist(text: str, timeout: int = 10) -> Dict[str, Any]:
    """Replace the TeamServer whitelist after explicit user intent."""
    if not isinstance(text, str):
        return {"ok": False, "error": "text must be a string"}
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    if timeout <= 0 or timeout > 60:
        return {"ok": False, "error": "timeout must be between 1 and 60 seconds"}
    if _ensure_listener() is None:
        return {"ok": False, "error": "teamserver listener is not connected"}
    from webSocket.whitelist import save_whitelist as route_save_whitelist
    return _redact_sensitive(route_save_whitelist(text, timeout=timeout))


def run_agent_command(
    uid: str,
    cmd: str,
    port: str = "",
    timeout: int = 600,
    poll_interval: float = 2.0,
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
    if timeout <= 0 or timeout > 3600:
        return {"ok": False, "error": "timeout must be between 1 and 3600 seconds"}
    try:
        poll_interval = float(poll_interval)
    except (TypeError, ValueError):
        return {"ok": False, "error": "poll_interval must be a number"}
    if poll_interval < 0:
        return {"ok": False, "error": "poll_interval cannot be negative"}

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
            poll_interval=poll_interval,
        )
    except Exception as exc:
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "uid": uid.strip(),
        }
    return _redact_sensitive({"ok": True, "command": command_text, **result})


def run_agent_command_for_host(
    host: str,
    uid: str,
    cmd: str,
    port: str = "",
    timeout: int = 600,
    poll_interval: float = 2.0,
) -> Dict[str, Any]:
    """Validate an exact live host/UID pair before sending one command."""
    if not isinstance(host, str) or not host.strip():
        return {"ok": False, "error": "host must be a non-empty string"}
    if not isinstance(uid, str) or not uid.strip():
        return {"ok": False, "error": "uid must be a non-empty string"}
    try:
        timeout = int(timeout)
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout must be an integer"}
    found = find_live_agents(host.strip(), timeout=min(timeout, 60))
    if not found.get("ok"):
        return found
    matches = [item for item in found.get("agents", [])
               if str(item.get("uid") or "") == uid.strip()]
    if not matches:
        return {
            "ok": False,
            "host": host.strip(),
            "uid": uid.strip(),
            "error": "the exact host and uid pair was not found in the live Agent snapshot",
            "matched_agents": found.get("agents", []),
        }
    resolved_port = str(port or "").strip() or _port_from_server(matches[0].get("server"))
    return run_agent_command(
        uid=uid.strip(), cmd=cmd, port=resolved_port,
        timeout=timeout, poll_interval=poll_interval,
    )


_SECURITY_TASK_MANAGER = None
_SECURITY_TASK_MANAGER_LOCK = threading.RLock()


def _security_task_manager():
    """Return the process-local persistent security-task manager."""
    global _SECURITY_TASK_MANAGER
    with _SECURITY_TASK_MANAGER_LOCK:
        if _SECURITY_TASK_MANAGER is None:
            from llm.security_task import SecurityTaskManager

            _SECURITY_TASK_MANAGER = SecurityTaskManager()
        return _SECURITY_TASK_MANAGER


def _security_task_failure(exc: Exception) -> Dict[str, Any]:
    return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def create_security_task(
    target: str,
    host: str,
    uid: str,
    authorization_scope: str,
    steps: list[dict],
    confirm: str = "",
) -> Dict[str, Any]:
    """Create a persisted, ordered Agent workflow after exact confirmation."""
    try:
        task = _security_task_manager().create_task(
            target=target,
            host=host,
            uid=uid,
            authorization_scope=authorization_scope,
            steps=steps,
            confirm=confirm,
        )
        return {"ok": True, **task}
    except (KeyError, PermissionError, TypeError, ValueError) as exc:
        return _security_task_failure(exc)


def list_security_tasks() -> Dict[str, Any]:
    """Read-only summaries of persisted security workflows."""
    try:
        return {"ok": True, "tasks": _security_task_manager().list_tasks()}
    except (KeyError, TypeError, ValueError) as exc:
        return _security_task_failure(exc)


def start_security_task(task_id: str, confirm: str = "") -> Dict[str, Any]:
    """Start a queued/paused workflow; execution remains checkpointed."""
    try:
        return {"ok": True, **_security_task_manager().start_task(task_id, confirm=confirm)}
    except (KeyError, PermissionError, TypeError, ValueError) as exc:
        return _security_task_failure(exc)


def get_security_task_status(task_id: str) -> Dict[str, Any]:
    """Read one workflow status without executing another Agent command."""
    try:
        return {"ok": True, **_security_task_manager().get_status(task_id)}
    except (KeyError, TypeError, ValueError) as exc:
        return _security_task_failure(exc)


def wait_security_task(
    task_id: str,
    timeout: int = 3600,
    poll_interval: float = 2.0,
) -> Dict[str, Any]:
    """Wait for a checkpoint or terminal state without sending another command."""
    try:
        status = _security_task_manager().wait_task(
            task_id, timeout=timeout, poll_interval=poll_interval
        )
        return {"ok": status.get("status") == "completed", **status}
    except (KeyError, TypeError, ValueError) as exc:
        return _security_task_failure(exc)


def pause_security_task(task_id: str) -> Dict[str, Any]:
    """Pause a workflow at the next step boundary."""
    try:
        return {"ok": True, **_security_task_manager().pause_task(task_id)}
    except (KeyError, TypeError, ValueError) as exc:
        return _security_task_failure(exc)


def resume_security_task(
    task_id: str,
    confirm: str = "",
    retry_interrupted: bool = False,
) -> Dict[str, Any]:
    """Resume a paused workflow after exact confirmation."""
    try:
        return {
            "ok": True,
            **_security_task_manager().resume_task(
                task_id, confirm=confirm, retry_interrupted=retry_interrupted
            ),
        }
    except (KeyError, PermissionError, TypeError, ValueError) as exc:
        return _security_task_failure(exc)


def cancel_security_task(task_id: str) -> Dict[str, Any]:
    """Cancel a workflow; an already-running Agent command is not killed."""
    try:
        return {"ok": True, **_security_task_manager().cancel_task(task_id)}
    except (KeyError, TypeError, ValueError) as exc:
        return _security_task_failure(exc)


def get_security_task_report(task_id: str) -> Dict[str, Any]:
    """Return persisted step results and evidence for a workflow."""
    try:
        return _security_task_manager().get_report(task_id)
    except (KeyError, TypeError, ValueError) as exc:
        return _security_task_failure(exc)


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
        except Exception:
            os_name = ""

    if not port:
        try:
            from webSocket.index import get_port_by_uid
            port = get_port_by_uid(uid)
        except Exception:
            port = ""

    if os_name in {"win", "windows", "win32"} or os_name.startswith("windows"):
        commands = [
            "systeminfo",
            "ipconfig /all",
            "where python python3 py node npm java javac dotnet go rustc cargo gcc g++ ruby php",
            'powershell -NoProfile -Command "Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer,Model,TotalPhysicalMemory; Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors; Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM,DriverVersion"',
        ]
        detected_os = "windows"
    elif os_name in {"linux", "unix"} or os_name.startswith("linux"):
        commands = [
            "uname -a; cat /etc/os-release 2>/dev/null; nproc 2>/dev/null; free -h 2>/dev/null; df -h 2>/dev/null",
            "ip addr 2>/dev/null || ifconfig 2>/dev/null",
            "command -v python python3 node npm java javac dotnet go rustc cargo gcc g++ ruby php 2>/dev/null",
            "lspci 2>/dev/null | grep -Ei 'vga|3d|display' || true",
        ]
        detected_os = "linux"
    elif os_name in {"darwin", "mac", "macos"} or os_name.startswith("macos"):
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
    deadline = time.monotonic() + timeout
    for command in commands:
        remaining = max(1, min(timeout, int(deadline - time.monotonic())))
        result = run_agent_command(uid=uid, cmd=command, port=port, timeout=remaining)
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
        "local_agents_by_area",
        "Read-only historical PostgreSQL inventory query. Use only when the user asks about stored Agent history, not which hosts are online now. For online regional hosts, use online_agents_by_area.",
        local_agents_by_area,
        {"type": "object", "properties": {
            "area": {"type": "string", "description": "Place text to match in the stored area field"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}},
         "required": ["area"], "additionalProperties": False},
    )
    register(
        "online_agents_by_area",
        "Read-only query of the current online/listen connection snapshot. Use this for questions such as which online hosts are in 重庆 or Chongqing. It accepts Chinese and English GeoIP names, returns connection_count, deduplicated host_count, hosts, and exact connection records. Do not use historical Agent inventory for an online question.",
        online_agents_by_area,
        {"type": "object", "properties": {
            "area": {"type": "string", "description": "Chinese or English region name, for example 重庆 or Chongqing"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}},
         "required": ["area"], "additionalProperties": False},
    )
    register(
        "online_area_distribution",
        "Read-only query of all current online/listen connections grouped by stored GeoIP area. Use this for all online hosts by region or complete regional distribution. It returns every area, connection_count, deduplicated host_count, and grouped host details. Do not call online_agents_by_area repeatedly or use historical Agent inventory.",
        online_area_distribution,
        {"type": "object", "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 1000}},
         "required": [], "additionalProperties": False},
    )
    register(
        "find_live_agents",
        "Query only the current WebSocket agentList/winAgentList snapshot and find online agents whose host exactly matches the requested hostname. Do not query PostgreSQL history.",
        find_live_agents,
        {"type": "object", "properties": {
            "host": {"type": "string", "description": "Exact live Agent hostname"},
            "timeout": {"type": "integer", "minimum": 1, "maximum": 60, "default": 10}},
         "required": ["host"], "additionalProperties": False},
    )
    register(
        "inspect_live_agent_by_host",
        "When the user asks to inspect a named online Agent, use this single read-only workflow: find the exact hostname in the live WebSocket agentList/winAgentList, collect one bounded inventory, then stop and summarize in the user's language. Do not send arbitrary extra commands or inspect PostgreSQL history.",
        inspect_live_agent_by_host,
        {"type": "object", "properties": {
            "host": {"type": "string", "description": "Exact live Agent hostname"},
            "timeout": {"type": "integer", "minimum": 1, "maximum": 120, "default": 30}},
         "required": ["host"], "additionalProperties": False},
    )
    register(
        "get_agent_message_echo",
        "Read-only Agent queue analysis. Fetch the exact getMsg and getMsgMap queues for the supplied Agent UID, then analyze the returned command messages and Agent echo results. Do not invent a UID or send a command.",
        get_agent_message_echo,
        {"type": "object", "properties": {
            "uid": {"type": "string", "description": "Exact Agent UID"},
            "timeout": {"type": "integer", "minimum": 1, "maximum": 60, "default": 6}},
         "required": ["uid"], "additionalProperties": False},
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
        "online_teammates",
        "When the user asks how many TeamServer users are currently online, query the live TeamServer and return the exact count and usernames. Do not infer this from Agent counts or chat history.",
        online_teammates,
        {"type": "object", "properties": {
            "timeout": {"type": "integer", "minimum": 1, "maximum": 60, "default": 10}},
         "required": [], "additionalProperties": False},
    )
    register(
        "get_whitelist",
        "When the user asks to view the TeamServer whitelist, query the live TeamServer and return its entries.",
        get_whitelist,
        {"type": "object", "properties": {
            "timeout": {"type": "integer", "minimum": 1, "maximum": 60, "default": 10}},
         "required": [], "additionalProperties": False},
    )
    register(
        "save_whitelist",
        "Only when the user explicitly asks to replace the TeamServer whitelist. Send the exact text supplied by the user; do not invent entries.",
        save_whitelist,
        {"type": "object", "properties": {
            "text": {"type": "string"},
            "timeout": {"type": "integer", "minimum": 1, "maximum": 60, "default": 10}},
         "required": ["text"], "additionalProperties": False},
    )
    register(
        "run_agent_command",
        "Only when the user explicitly asks: send one command to the specified TeamServer agent once, then keep polling getResults for the same UID/taskid until the sleeping Agent returns non-empty output. Never resend msg and never invent uid, cmd, or port.",
        run_agent_command,
        {
            "type": "object",
            "properties": {
                "uid": {"type": "string", "description": "Exact agent UID"},
                "cmd": {"type": "string", "description": "Exact agent command requested by the user"},
                "port": {"type": "string", "description": "Optional TeamServer listener port"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 3600, "default": 600},
                "poll_interval": {"type": "number", "minimum": 0, "default": 2},
            },
            "required": ["uid", "cmd"],
            "additionalProperties": False,
        },
    )
    register(
        "run_agent_command_for_host",
        "Only when the user explicitly asks: find the exact live hostname and exact UID pair, verify they refer to the same current Agent, send the requested msg once, then keep polling getResults for the same UID/taskid until non-empty output. Never resend msg, guess, or substitute a UID, host, command, or port.",
        run_agent_command_for_host,
        {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "Exact live Agent hostname"},
                "uid": {"type": "string", "description": "Exact Agent UID"},
                "cmd": {"type": "string", "description": "Exact command requested by the user"},
                "port": {"type": "string", "description": "Optional listener port"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 3600, "default": 600},
                "poll_interval": {"type": "number", "minimum": 0, "default": 2},
            },
            "required": ["host", "uid", "cmd"],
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
        "create_security_task",
        "Create a persisted, ordered Agent workflow for an explicitly authorized target. Every step must be supplied by the user or an approved plan; do not invent targets, hostnames, UIDs, commands, or confirmation. This only queues the task.",
        create_security_task,
        {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Exact authorized target or scope"},
                "host": {"type": "string", "description": "Exact live Agent hostname"},
                "uid": {"type": "string", "description": "Exact live Agent UID"},
                "authorization_scope": {"type": "string", "description": "User-provided written authorization scope"},
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 32,
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "cmd": {"type": "string"},
                            "port": {"type": "string"},
                            "timeout": {"type": "integer", "minimum": 1, "maximum": 3600},
                            "poll_interval": {"type": "number", "minimum": 0, "maximum": 60},
                            "active": {"type": "boolean"},
                        },
                        "required": ["name", "cmd"],
                        "additionalProperties": False,
                    },
                },
                "confirm": {"type": "string", "description": "Exact user-provided CONFIRM token"},
            },
            "required": ["target", "host", "uid", "authorization_scope", "steps", "confirm"],
            "additionalProperties": False,
        },
    )
    register(
        "start_security_task",
        "Start a queued or paused authorized Agent workflow. Requires the exact user-provided confirm=CONFIRM. Returns immediately; poll status instead of resending steps.",
        start_security_task,
        {"type": "object", "properties": {
            "task_id": {"type": "string"}, "confirm": {"type": "string"}},
         "required": ["task_id", "confirm"], "additionalProperties": False},
    )
    register(
        "list_security_tasks",
        "Read-only summaries of persisted security workflows. It never sends an Agent command and does not expose step results.",
        list_security_tasks,
        {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    )
    register(
        "get_security_task_status",
        "Read-only status for a persisted security workflow, including current step and step states. It never sends an Agent command.",
        get_security_task_status,
        {"type": "object", "properties": {"task_id": {"type": "string"}},
         "required": ["task_id"], "additionalProperties": False},
    )
    register(
        "wait_security_task",
        "Wait for a queued Agent workflow to reach completed, failed, cancelled, or paused without sending a new command. A timeout returns the current status with wait_timed_out=true.",
        wait_security_task,
        {"type": "object", "properties": {
            "task_id": {"type": "string"},
            "timeout": {"type": "integer", "minimum": 1, "maximum": 3600, "default": 3600},
            "poll_interval": {"type": "number", "minimum": 0, "maximum": 60, "default": 2},
        }, "required": ["task_id"], "additionalProperties": False},
    )
    register(
        "pause_security_task",
        "Pause a workflow at the next step boundary. The current Agent command may finish; no new step is started after the pause request.",
        pause_security_task,
        {"type": "object", "properties": {"task_id": {"type": "string"}},
         "required": ["task_id"], "additionalProperties": False},
    )
    register(
        "resume_security_task",
        "Resume a paused workflow from its persisted current step. Requires the exact user-provided confirm=CONFIRM. If a process restart interrupted a command, also require explicit retry_interrupted=true after human review; never assume the command is safe to resend.",
        resume_security_task,
        {"type": "object", "properties": {
            "task_id": {"type": "string"},
            "confirm": {"type": "string"},
            "retry_interrupted": {"type": "boolean", "default": False}},
         "required": ["task_id", "confirm"], "additionalProperties": False},
    )
    register(
        "cancel_security_task",
        "Cancel a queued, paused, or running workflow. A command already waiting on a sleeping Agent is not forcibly killed; its result is ignored by the task after cancellation.",
        cancel_security_task,
        {"type": "object", "properties": {"task_id": {"type": "string"}},
         "required": ["task_id"], "additionalProperties": False},
    )
    register(
        "get_security_task_report",
        "Read-only final or partial report for a persisted security workflow, including real step results and incomplete/failed status.",
        get_security_task_report,
        {"type": "object", "properties": {"task_id": {"type": "string"}},
         "required": ["task_id"], "additionalProperties": False},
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
