#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Iterable, List, Optional

from .table import TEXT, Table


FIELDS = {
    "time": TEXT,
    "message": TEXT,
}

_T = Table(
    "server_logs",
    FIELDS,
    pk=(),                       # 無主鍵，只支持追加和查詢
    order="time asc",
    search_fields=("message",),
)


# =========================
# 寫
# =========================
def insert_log(log: dict) -> Optional[dict]:
    """追加一條服務器日志，返回入庫後的行。"""
    return _T.insert(log)


def insert_logs(logs: Iterable[dict]) -> int:
    """批量追加服務器日志，返回寫入條數。"""
    return _T.insert_many(logs or [])


# =========================
# 讀
# =========================
def list_logs(time: Optional[str] = None,
              message: Optional[str] = None,
              keyword: Optional[str] = None,
              limit: int = 100,
              offset: int = 0) -> List[dict]:
    """
    查詢服務器日志。

    time    —— 按時間文本精確匹配
    message —— 按完整消息模糊匹配
    keyword —— 在消息內容中模糊搜索
    """
    return _T.list(
        exact={"time": time},
        like={"message": message},
        keyword=keyword,
        limit=limit,
        offset=offset,
    )


def count_logs() -> int:
    """返回服務器日志總條數。"""
    return _T.count()
