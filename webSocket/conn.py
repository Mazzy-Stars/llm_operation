#!/usr/bin/env python
# -*- coding: utf-8 -*-
import re
import sys
import uuid
import json
from pathlib import Path

_BASE_DIR = Path(__file__).resolve().parent.parent
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

# 直接复用项目根目录 main.py 的配置读取实现；main.py 有入口保护，不会触发菜单。
from main import load_config
from pgsql.conns import get_conn_index

try:                                            # 作為 webSocket.conn 被導入時
    from webSocket import webSocket as ws
except ImportError:                             # 直接 python webSocket/conn.py 時
    import webSocket as ws


# =========================
# 連接（cookie / 登錄都交給 webSocket.py）
# =========================
def ensure_connected(cfg=None, force_login: bool = False) -> dict:
    """
    連上面板：
        - 沒有 cookies.txt 或 cookie 失效（404）-> 自動調 main.Login 重登
        - 握手 404（路徑/cookie 問題）-> 強制重登再試一次
    """
    cfg = cfg or load_config()

    try:
        st = ws.connect(cfg, force_login=force_login, timeout=20)
    except Exception as e:
        print(f"[!]  ws connect failed ({type(e).__name__}: {e}), force re-login")
        st = ws.connect(cfg, force_login=True, timeout=20)

    print(f"[+]  websocket connected: {st['url']}")
    return st


# =========================
# 發送 / 接收
# =========================
def send(path: str, body=None):
    ws.send(path, body or {})


def send_insert_key(uid, timeout=10):
    """發送 insertKey，等待與 UID 對應的服務端回包。"""
    uid = str(uid)
    ws.clear_messages()
    try:
        send("insertKey", {"uid": uid})
    except Exception as e:
        print(f"[!]  insert key failed: {type(e).__name__}: {e}")
        return False

    result = ws.wait_for(
        "insertKey",
        timeout=timeout,
        predicate=lambda msg: (
            isinstance(msg, dict)
            and msg.get("path") == "insertKey"
            and str(msg.get("uid")) == uid
            and msg.get("code") in (200, "200", 400, "400", 409, "409")
        ),
    )
    if result and result.get("code") in (200, "200"):
        print("[+]  Key inserted successfully")
        return True
    if result and result.get("code") in (409, "409"):
        print("[!]  Key already exists")
        return False
    if result is None:
        print("[!]  Insert key timeout")
    else:
        print(f"[!]  Insert key failed: {result}")
    return False


def send_delete_info(uid, timeout=10):
    """按 UID 發送 delInfo，等待帶 taskid 的成功回包。"""
    uid = str(uid)
    taskid = uuid.uuid4().hex
    body = {"uid": uid, "taskid": taskid}

    ws.clear_messages()
    try:
        send("delInfo", body)
    except Exception as e:
        print(f"[!]  delete info failed: {type(e).__name__}: {e}")
        return False

    result = ws.wait_for(
        "delInfo",
        timeout=timeout,
        predicate=lambda msg: (
            isinstance(msg, dict)
            and msg.get("path") == "delInfo"
            and str(msg.get("uid")) == uid
            and str(msg.get("taskid")) == taskid
        ),
    )
    if result and result.get("code") in (200, "200"):
        print("[+]  Agent info removed")
        return True
    if result is None:
        print("[!]  Delete info timeout")
    else:
        print(f"[!]  Delete info failed: {result}")
    return False

def send_delete_key(uid, timeout=10):
    """按 agent uid 查連接下標，發送 delIndex 並等待成功回包。"""
    uid = str(uid)
    try:
        index = get_conn_index(uid)
    except Exception as e:
        print(f"[!]  query connection index failed: {type(e).__name__}: {e}")
        return False

    if index is None:
        print(f"[!]  connection not found for uid: {uid}")
        return False

    index = str(index)
    taskid = uuid.uuid4().hex
    body = {"uid": index, "taskid": taskid}

    ws.clear_messages()
    try:
        send("delIndex", body)
    except Exception as e:
        print(f"[!]  delete agent failed: {type(e).__name__}: {e}")
        return False
    result = ws.wait_for(
        "delIndex",
        timeout=timeout,
        predicate=lambda msg: (
            isinstance(msg, dict)
            and msg.get("path") == "delIndex"
            and str(msg.get("uid")) == index
            and str(msg.get("taskid")) == taskid
        ),
    )
    if result and result.get("code") == 200:
        print("[+]  Delete success")
        return True

    if result is None:
        print("[!]  Delete timeout")
    else:
        print(f"[!]  Delete failed: {result}")
    return False

def get_msgs(uid, timeout=6):
    """拉某台 agent 的消息，返回 {'ok', 'messages', 'error'}。"""
    ws.clear_messages()
    send("getMsg", {"uid": uid})
    msg = ws.wait_for("getMsg", timeout=timeout,
                      predicate=lambda m: isinstance(m, dict) and m.get("path") == "getMsg")

    if not msg:
        return {"ok": False, "messages": [], "error": "timeout"}

    if "data" in msg:
        data = msg["data"]
        rows = data.get("data") if isinstance(data, dict) else data
        return {"ok": True, "messages": rows or [], "raw": msg}

    # 服務端回的是 {"code": 404, "message": "no messages found"}
    return {"ok": False, "messages": [],
            "code": msg.get("code"), "error": msg.get("message", "unknown")}


def _decode_queue_data(value):
    """Unwrap JSON strings and nested data objects returned by TeamServer."""
    while isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            break
        if decoded == value:
            break
        value = decoded
    while isinstance(value, dict) and "data" in value:
        value = value["data"]
        while isinstance(value, str):
            try:
                decoded = json.loads(value)
            except (TypeError, json.JSONDecodeError):
                break
            if decoded == value:
                break
            value = decoded
    return value


def _get_queue(uid, path, timeout):
    """Fetch one agent queue and require its matching successful response."""
    from webSocket.webSocket import message_count, wait_for

    uid = str(uid)
    since = message_count()
    send(path, {"uid": uid})
    response = wait_for(
        path,
        timeout=timeout,
        since=since,
        predicate=lambda msg: (
            isinstance(msg, dict)
            and msg.get("path") == path
            and str(msg.get("uid", "")) == uid
        ),
    )
    if not isinstance(response, dict):
        return {"ok": False, "path": path, "items": [], "error": "timeout"}
    if response.get("code") not in (200, "200"):
        return {
            "ok": False,
            "path": path,
            "items": [],
            "code": response.get("code"),
            "error": response.get("message", "request failed"),
            "raw": response,
        }
    data = _decode_queue_data(response.get("data", []))
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        data = []
    return {"ok": True, "path": path, "items": data, "raw": response}


def get_message_queues(uid, timeout=6):
    """Fetch the frontend-equivalent request and result queues for an agent."""
    uid = str(uid)
    msg_queue = _get_queue(uid, "getMsg", timeout)
    result_queue = _get_queue(uid, "getMsgMap", timeout)
    return {
        "ok": bool(msg_queue["ok"] and result_queue["ok"]),
        "uid": uid,
        "messages": msg_queue["items"],
        "results": result_queue["items"],
        "message_queue": msg_queue,
        "result_queue": result_queue,
    }
