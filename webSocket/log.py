#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Persist TeamServer log snapshots and updates."""
from __future__ import annotations

import json
from typing import Any, List


def _decode(value: Any) -> Any:
    """Unwrap JSON-encoded payloads used by some TeamServer responses."""
    while isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            break
        if decoded == value:
            break
        value = decoded
    return value


def _log_rows(message: dict) -> List[dict]:
    value = _decode(message.get("data"))
    while isinstance(value, dict) and "data" in value:
        value = _decode(value["data"])
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []

    rows = []
    for item in value:
        if not isinstance(item, dict):
            continue
        rows.append({
            "time": "" if item.get("time") is None else str(item.get("time")),
            "message": "" if item.get("message") is None else str(item.get("message")),
        })
    return rows


def persist_server_message(message: Any) -> int:
    """Store log/log-update payloads; return inserted row count."""
    if not isinstance(message, dict) or message.get("path") not in {"log", "updatelog"}:
        return 0

    rows = _log_rows(message)
    if not rows:
        return 0

    from pgsql.logs import insert_logs
    return insert_logs(rows)