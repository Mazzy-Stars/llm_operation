# -*- coding: utf-8 -*-
import json
import re
import time
import uuid

from pgsql.clients import get_client
from pgsql.windows_clients import get_windows_client
from webSocket.webSocket import message_count, send, wait_for


def _port_from_value(value):
    """從資料庫保存的 server / proto 值取端口。"""
    value = str(value or "").strip()
    if not value:
        return ""
    if value.isdigit():
        return value
    match = re.search(r":(\d+)(?:/.*)?$", value)
    return match.group(1) if match else ""


def get_port_by_uid(uid):
    """依序從 windows_clients、clients 的 server / proto 欄位查端口。"""
    uid = str(uid)
    for get_row in (get_windows_client, get_client):
        row = get_row(uid)
        if not row:
            continue
        for field in ("server", "proto"):
            port = _port_from_value(row.get(field))
            if port:
                return port
    return ""

def generate_agent_code(system, server_port, timeout=30):
    """Request agent source from agentcode and return the source text."""
    system = str(system or "").strip().lower()
    if not system:
        raise ValueError("system is required")
    server_port = str(server_port or "").strip()
    if not server_port:
        raise ValueError("server port is required")

    from pgsql.servers import find_by_port
    rows = find_by_port(server_port)
    if not rows:
        raise ValueError(f"server not found in PostgreSQL: {server_port}")
    server = dict(rows[0])

    def value(*names, default=""):
        for name in names:
            item = server.get(name)
            if item is not None and str(item).strip():
                return str(item)
        return default

    taskid = str(uuid.uuid4())
    body = {
        "protocol": value("protocol"),
        "os": system,
        "server": f"{value('protocol')}://{value('hostname')}:{server_port}",
        "Path": value("path"),
        "ConnPath": value("conn_path", "connPath"),
        "MsgPath": value("msg_path", "msgPath"),
        "switch_key": value("switch_path", "switch_key"),
        "download": value("download_path", "download"),
        "result": value("result_path", "result"),
        "net": value("net_path", "net"),
        "info": value("info_path", "info"),
        "upload": value("upload_path", "upload"),
        "list": value("list_path", "list"),
        "option": value("option_path", "option"),
        "username": value("username"),
        "uid": value("uid"),
        "hostname": value("hostname"),
        "keyPart": value("key_part", "keyPart"),
        "filekey": value("filekey"),
        "code": "/*code*/",
        "group_pro": value("windows_pro", "Group_pro"),
        "taskid": taskid,
    }
    required = ("protocol", "server", "Path", "ConnPath", "MsgPath", "switch_key",
                "download", "result", "net", "info", "upload", "list", "option",
                "uid", "hostname", "keyPart", "filekey")
    missing = [key for key in required if not str(body.get(key, "")).strip()]
    if missing:
        raise ValueError("server configuration fields are empty: " + ", ".join(missing))

    since = message_count()
    send("agentcode", body)
    response = wait_for(
        "agentcode", timeout=timeout, since=since,
        predicate=lambda item: (
            isinstance(item, dict)
            and item.get("path") == "agentcode"
            and str(item.get("taskid", taskid)) == taskid
        ),
    )
    if response is None:
        raise TimeoutError(f"timeout waiting for agentcode: taskid={taskid}")
    if str(response.get("code", "")) != "200":
        raise RuntimeError(response.get("message", "agentcode failed"))
    source = response.get("data", "")
    if not isinstance(source, str) or not source:
        raise RuntimeError("agentcode response did not contain source text")
    return {"taskid": taskid, "source": source, "response": response, "request": body}


DEFAULT_AGENT_RESULT_TIMEOUT = 600
MAX_AGENT_RESULT_TIMEOUT = 3600
DEFAULT_AGENT_POLL_INTERVAL = 2.0


def send_task_and_get_result(
    uid,
    cmd,
    taskid="",
    port="",
    timeout=DEFAULT_AGENT_RESULT_TIMEOUT,
    poll_interval=DEFAULT_AGENT_POLL_INTERVAL,
):
    """Send one msg, then poll getResults until a sleeping Agent replies."""
    uid = str(uid or "").strip()
    if not uid:
        raise ValueError("uid is required")
    if not isinstance(cmd, str) or not cmd.strip():
        raise ValueError("cmd must be a non-empty string")
    if timeout <= 0 or timeout > MAX_AGENT_RESULT_TIMEOUT:
        raise ValueError(
            f"timeout must be between 1 and {MAX_AGENT_RESULT_TIMEOUT} seconds"
        )
    if poll_interval < 0:
        raise ValueError("poll_interval cannot be negative")
    port = str(port or get_port_by_uid(uid)).strip()
    if not port:
        raise ValueError(f"cannot find listening port for uid: {uid}")
    taskid = str(taskid or uuid.uuid4()).strip()
    if not taskid:
        raise ValueError("taskid is required")

    send_since = message_count()
    send("msg", {"uid": uid, "msg": cmd, "taskid": taskid, "port": port})

    def matches_task(message, path):
        if not isinstance(message, dict) or message.get("path") != path:
            return False
        # Some TeamServer versions omit identity fields from the acceptance
        # response, but never accept a response that contains a different ID.
        for field, expected in (("uid", uid), ("taskid", taskid)):
            value = message.get(field)
            if value not in (None, "") and str(value) != expected:
                return False
        return True

    def matches_result(message):
        if not isinstance(message, dict) or message.get("path") != "getResults":
            return False
        return (
            str(message.get("uid", "")) == uid
            and str(message.get("taskid", "")) == taskid
        )

    accepted = wait_for(
        "msg", timeout=timeout, since=send_since,
        predicate=lambda item: (
            matches_task(item, "msg")
            and isinstance(item, dict)
            and str(item.get("code", "")) == "200"
        ),
    )
    if not isinstance(accepted, dict):
        raise TimeoutError(f"timeout waiting for msg response: taskid={taskid}")
    if str(accepted.get("code", "")) != "200":
        raise RuntimeError(f"msg failed: {accepted}")

    # Never resend msg: a sleeping Agent may execute every duplicate later.
    # Only getResults is repeated while waiting for the queued result.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result_since = message_count()
        send("getResults", {"uid": uid, "taskid": taskid})
        response = wait_for(
            "getResults",
            timeout=min(2, max(0.1, deadline - time.monotonic())),
            since=result_since,
            predicate=matches_result,
        )
        if not isinstance(response, dict):
            continue
        code = str(response.get("code", ""))
        if code not in ("", "200", "404"):
            raise RuntimeError(f"getResults failed: {response}")
        result = response.get("data", "")
        if result is not None and str(result).strip():
            return {
                "uid": uid, "taskid": taskid, "port": port,
                "msg_response": accepted, "result_response": response,
                "result": result,
            }
        if poll_interval:
            time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
    raise TimeoutError(f"timeout waiting for getResults: uid={uid}, taskid={taskid}")


def send_task(uid, cmd, taskid="", port=""):
    """給某台 agent 發命令。"""
    uid = str(uid)
    port = str(port or get_port_by_uid(uid))
    if not port:
        raise ValueError(f"cannot find listening port for uid: {uid}")
    return send("msg", {
        "uid": uid,
        "msg": cmd,
        "taskid": str(taskid),
        "port": port,
    })


def send_delay(uid, username, delay, jitter, windows=False, taskid="", port=""):
    """改延遲（Windows agent 走 change_pro）。"""
    uid = str(uid)
    body = {
        "uid": uid,
        "username": str(username),
        "delay": str(delay),
        "jitter": str(jitter),
        "taskid": str(taskid),
        "port": str(port or get_port_by_uid(uid)),
    }
    return send("change_pro" if windows else "change", body)

def delete_agent(uid):
    """刪除 agent 記錄；這會呼叫服務端的 delInfo，並非清理本地快取。"""
    return send("delInfo", {"uid": str(uid)})
