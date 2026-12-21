"""TeamServer loot inventory and file-transfer helpers."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pgsql.loot import delete_loot_file, merge_loot, replace_loots
from webSocket.webSocket import (
    binary_frame_count,
    message_count,
    send,
    wait_for,
    wait_for_binary,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOOT_ROOT = PROJECT_ROOT / "loot"
_SAFE_PART = re.compile(r'^[^\\/\x00<>:"|?*]+$')


def _safe_part(value: Any, field: str) -> str:
    value = str(value or "").strip()
    if not value or value in {".", ".."} or not _SAFE_PART.fullmatch(value):
        raise ValueError(f"invalid loot {field}")
    return value


def _decode(value):
    while isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            break
        if decoded == value:
            break
        value = decoded
    return value


def _rows(message: object) -> list[dict]:
    if not isinstance(message, dict):
        return []
    value = _decode(message.get("data"))
    while isinstance(value, dict) and "data" in value:
        value = _decode(value["data"])
    if isinstance(value, dict):
        value = [value]
    return [dict(item) for item in (value or []) if isinstance(item, dict)]


def _clean_entry(row: dict) -> dict:
    uid = _safe_part(row.get("uid"), "uid")
    files = []
    for item in row.get("files") or []:
        if not isinstance(item, dict):
            continue
        try:
            name = _safe_part(item.get("name"), "filename")
        except ValueError:
            continue
        files.append({
            "name": name,
            "size_kb": item.get("size_kb", 0),
            "mod_time": item.get("mod_time", ""),
        })
    return {"uid": uid, "host": str(row.get("host") or ""), "files": files}


def persist_server_message(message: object) -> int:
    """Persist full loot snapshots and incremental loot broadcasts."""
    if not isinstance(message, dict):
        return 0
    path = message.get("path")
    if path == "loot":
        rows = [_clean_entry(row) for row in _rows(message) if row.get("uid")]
        return replace_loots(rows)
    if path == "updateLoot":
        count = 0
        for row in _rows(message):
            if row.get("uid"):
                count += bool(merge_loot(_clean_entry(row)))
        return count
    if path == "send_delloot" and message.get("code", 200) in (200, "200"):
        payload = _decode(message.get("data"))
        while isinstance(payload, dict) and "data" in payload:
            payload = _decode(payload["data"])
        if not isinstance(payload, dict):
            payload = message
        try:
            return delete_loot_file(
                _safe_part(payload.get("uid"), "uid"),
                _safe_part(payload.get("file"), "filename"),
            )
        except ValueError:
            return 0
    return 0


def delete_loot(uid: str, filename: str, timeout: int = 30):
    """Request deletion and update PostgreSQL only after matching success."""
    uid = _safe_part(uid, "uid")
    filename = _safe_part(filename, "filename")
    since = message_count()
    send("delete_loot", {"uid": uid, "file": filename})
    response = wait_for(
        "delete_loot",
        timeout=timeout,
        since=since,
        predicate=lambda item: (
            isinstance(item, dict)
            and item.get("path") == "delete_loot"
            and item.get("code") in (200, "200")
            and str(item.get("uid", "")) == uid
            and str(item.get("file", "")) == filename
        ),
    )
    if response is not None:
        delete_loot_file(uid, filename)
    return response


def download_loot(
    uid: str,
    filename: str,
    *,
    timeout: int = 65,
    chunk_size: int = 1024 * 1024,
) -> dict:
    """Download using the server.js file_start/binary/file_end protocol."""
    uid = _safe_part(uid, "uid")
    filename = _safe_part(filename, "filename")
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    offset = 0
    total = None
    chunks = []
    while True:
        message_since = message_count()
        binary_since = binary_frame_count()
        send("download_loot", {
            "uid": uid,
            "file": filename,
            "offset": offset,
            "chunkSize": chunk_size,
        })
        start = wait_for(
            "download_loot",
            timeout=timeout,
            since=message_since,
            predicate=lambda item: isinstance(item, dict)
            and item.get("path") == "download_loot"
            and (
                item.get("type") == "file_start"
                or item.get("code", 200) not in (200, "200")
            ),
        )
        if not isinstance(start, dict) or start.get("code", 200) not in (200, "200"):
            raise RuntimeError((start or {}).get("message", "loot download failed"))

        declared_offset = int(start.get("offset", -1))
        declared_size = int(start.get("chunkSize", -1))
        total = int(start.get("size", -1))
        if (
            declared_offset != offset
            or declared_size < 0
            or total < offset + declared_size
            or (declared_size == 0 and offset < total)
        ):
            raise RuntimeError("invalid loot download range")

        received = 0
        while received < declared_size:
            frame = wait_for_binary(binary_since, timeout=timeout)
            if frame is None:
                raise TimeoutError("loot download binary chunk timeout")
            binary_since += 1
            if len(frame) > declared_size - received:
                raise RuntimeError("loot download chunk exceeds declared size")
            chunks.append(frame)
            received += len(frame)

        end = wait_for(
            "download_loot",
            timeout=timeout,
            since=message_since,
            predicate=lambda item: isinstance(item, dict)
            and item.get("path") == "download_loot"
            and item.get("type") == "file_end",
        )
        if not isinstance(end, dict):
            raise TimeoutError("loot download completion timeout")
        next_offset = offset + declared_size
        if (
            end.get("offset") != offset
            or end.get("sentSize") != received
            or end.get("nextOffset") != next_offset
            or end.get("size") != total
            or end.get("eof") != (next_offset == total)
        ):
            raise RuntimeError("invalid loot download completion")
        offset = next_offset
        if end.get("eof"):
            break

    LOOT_ROOT.mkdir(parents=True, exist_ok=True)
    destination = LOOT_ROOT / filename
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(b"".join(chunks))
    if destination.stat().st_size != total:
        raise RuntimeError("downloaded loot size mismatch")
    return {"path": str(destination), "size": total, "uid": uid, "file": filename}