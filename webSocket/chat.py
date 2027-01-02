#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""TeamServer chat WebSocket route helpers."""

from __future__ import annotations

import sys
import uuid
import json
import time
from pathlib import Path
from typing import Callable, Optional

_BASE_DIR = Path(__file__).resolve().parent.parent
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

from pgsql.chats import delete_chat as delete_chat_row
from pgsql.chats import save_chat
from webSocket.webSocket import message_count, send, send_binary, wait_for


# Match the frontend's one task ID reused for message deletion requests.
_TASK_ID = uuid.uuid4().hex
CHAT_RESPONSE_TIMEOUT = 10
CHAT_SEND_RETRIES = 1


def _message_count() -> int:
    """取得發送前的消息數，避免命中緩衝區裡的舊響應。"""
    try:
        return message_count()
    except Exception:
        return 0


def _wait_response(
    path: str,
    *,
    since: int = 0,
    timeout: int = CHAT_RESPONSE_TIMEOUT,
    predicate: Optional[Callable[[object], bool]] = None,
):
    return wait_for(path, timeout=timeout, predicate=predicate, since=since)


def _sync_chat_row(chat: object) -> None:
    if not isinstance(chat, dict) or not chat.get("chatid"):
        return
    try:
        save_chat(chat)
    except Exception as exc:
        print(f"[database sync error] {type(exc).__name__}: {exc}")


def _sync_deleted_chat(chatid: str) -> None:
    try:
        delete_chat_row(chatid)
    except Exception as exc:
        print(f"[database sync error] {type(exc).__name__}: {exc}")


def _response_chatid(message: object) -> str:
    if not isinstance(message, dict):
        return ""
    chatid = message.get("chatid")
    if chatid in (None, "") and isinstance(message.get("data"), dict):
        chatid = message["data"].get("chatid")
    return "" if chatid in (None, "") else str(chatid)


def _decode_json_value(value):
    while isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            break
        if decoded == value:
            break
        value = decoded
    return value


def _chat_items(message: object) -> list[dict]:
    """按前端 unwrapMessageData/normalizeIncomingList 規則解包聊天資料。"""
    if not isinstance(message, dict):
        return []

    value = _decode_json_value(message.get("data"))
    while isinstance(value, dict) and "data" in value:
        value = _decode_json_value(value["data"])
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []
    return [
        dict(item)
        for item in value
        if isinstance(item, dict) and item.get("chatid") not in (None, "")
    ]


def persist_server_message(message: object) -> None:
    """將 teamserver 的 chat/updateChat/send_deleteChat 同步到 PostgreSQL。"""
    if not isinstance(message, dict):
        return

    path = message.get("path")
    if path in {"chat", "updateChat", "updatechat"}:
        rows = _chat_items(message)
        if rows:
            try:
                from pgsql.chats import save_chats
                save_chats(rows)
            except Exception as exc:
                print(f"[database sync error] {type(exc).__name__}: {exc}")
        return

    if path != "send_deleteChat":
        return

    payload = _decode_json_value(message.get("data"))
    if not isinstance(payload, dict):
        payload = message
    chatid = payload.get("chatid")
    if chatid in (None, ""):
        return
    try:
        delete_chat_row(str(chatid))
    except Exception as exc:
        print(f"[database sync error] {type(exc).__name__}: {exc}")


def delete_msg(uid, index, taskid=None):
    taskid = str(taskid or _TASK_ID)
    send("delMsgGet", {"uid": uid, "index": str(index), "taskid": taskid})


def send_chat(message, timeout: int = CHAT_RESPONSE_TIMEOUT,
              retries: int = CHAT_SEND_RETRIES):
    """Send one chat message and wait for its acknowledgement.

    The route is not idempotent.  Never resend after an acknowledgement
    timeout: the server may have accepted the message while the response was
    lost, and an automatic retry would duplicate it.
    """
    from webSocket import webSocket

    if not webSocket.is_connected():
        if not webSocket.wait_until_connected(timeout=min(timeout, 10)):
            raise RuntimeError("TeamServer WebSocket unavailable")

    since = _message_count()
    send("sendChat", {"message": message})
    response = _wait_response("sendChat", since=since, timeout=timeout)
    if isinstance(response, dict) and str(response.get("code")) == "200":
        _sync_chat_row(response.get("data"))
        return response
    raise RuntimeError("TeamServer did not confirm sendChat")


def send_chat_file(file_path, chunk_size: int = 1024 * 1024, timeout: int = 65):
    """通過 chatFile/upload_end 上傳本地文件並同步聊天記錄。"""
    file_path = Path(file_path).expanduser()
    if not file_path.is_file():
        raise FileNotFoundError(f"file not found: {file_path}")
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    since = _message_count()
    send("chatFile", {"filename": file_path.name})
    ready = _wait_response(
        "chatFile",
        since=since,
        timeout=timeout,
        predicate=lambda item: isinstance(item, dict)
        and item.get("path") == "chatFile"
        and (item.get("type") == "ready" or item.get("code", 200) >= 400),
    )
    if not isinstance(ready, dict) or ready.get("code", 200) != 200:
        message = ready.get("message", "chat file is not ready") if isinstance(ready, dict) else "chat file is not ready"
        raise RuntimeError(message)

    with file_path.open("rb") as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            send_binary(chunk)

    result_since = _message_count()
    send("upload_end", {"type": "upload_end"})
    response = _wait_response(
        "chatFile",
        since=result_since,
        timeout=timeout,
        predicate=lambda item: (
            isinstance(item, dict)
            and item.get("path") == "chatFile"
            and item.get("type") != "ready"
        ),
    )
    if not isinstance(response, dict) or response.get("code") != 200:
        message = response.get("message", "chat file upload failed") if isinstance(response, dict) else "chat file upload failed"
        raise RuntimeError(message)

    _sync_chat_row(response.get("data"))
    return response

def delete_chat(chatid, message, timeout: int = CHAT_RESPONSE_TIMEOUT):
    """刪除聊天，只有服務端確認成功後才刪除本地 chats 記錄。"""
    chatid = str(chatid)
    since = _message_count()
    send("deleteChat", {"chatid": chatid, "message": message})
    response = _wait_response(
        "deleteChat",
        since=since,
        timeout=timeout,
        predicate=lambda item: (
            isinstance(item, dict)
            and item.get("path") == "deleteChat"
            and _response_chatid(item) == chatid
        ),
    )

    if (
        isinstance(response, dict)
        and response.get("code") == 200
        and _response_chatid(response) == chatid
    ):
        _sync_deleted_chat(chatid)
    return response