#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Iterable, List, Optional

from .pgsql import execute, execute_returning, executemany, query, query_one, query_value

# 允許寫入的列（防止調用方傳進來的髒 key 拼進 SQL）
FIELDS = ("chatid", "username", "message", "type", "time")

_INSERT_SQL = """
    insert into chats (chatid, username, message, type, time)
    values (%(chatid)s, %(username)s, %(message)s, %(type)s, %(time)s)
"""

_UPSERT_SQL = _INSERT_SQL + """
    on conflict (chatid) do update set
        username = excluded.username,
        message  = excluded.message,
        type     = excluded.type,
        time     = excluded.time
    returning *
"""


def _clean(chat: dict) -> dict:
    """只挑出表裡存在的字段，缺失的補空串；數字等非字符串統一轉 str。"""
    if not isinstance(chat, dict):
        raise TypeError(f"chat must be a dict, got {type(chat).__name__}")

    row = {k: ("" if chat.get(k) is None else str(chat.get(k))) for k in FIELDS}
    if not row["chatid"]:
        raise ValueError("chatid must not be empty (chats primary key)")
    return row


# =========================
# 寫
# =========================
def save_chat(chat: dict) -> Optional[dict]:
    """插入一條；chatid 已存在就整條覆蓋。返回入庫後的行。"""
    return execute_returning(_UPSERT_SQL, _clean(chat))


def save_chats(chats: Iterable[dict]) -> int:
    """批量插入/覆蓋整個 []Chat，返回處理條數。空列表直接返回 0。"""
    rows = [_clean(c) for c in (chats or [])]
    if not rows:
        return 0
    executemany(_UPSERT_SQL, rows)
    return len(rows)


def insert_chat(chat: dict) -> Optional[dict]:
    """純插入；chatid 重複會拋 UniqueViolation，交給調用方決定怎麼處理。"""
    return execute_returning(_INSERT_SQL + " returning *", _clean(chat))


def update_chat(chatid: str, **fields) -> int:
    """按 chatid 局部更新（只改傳了的字段），返回受影響行數。"""
    allowed = {k: v for k, v in fields.items() if k in FIELDS and k != "chatid"}
    if not allowed:
        return 0

    from psycopg import sql as _sql

    sets = _sql.SQL(", ").join(
        _sql.SQL("{col} = {val}").format(col=_sql.Identifier(k), val=_sql.Placeholder(k))
        for k in allowed
    )
    stmt = _sql.SQL("update chats set {sets} where chatid = {cid}").format(
        sets=sets, cid=_sql.Placeholder("cid")
    )
    return execute(stmt, {**allowed, "cid": chatid})


# =========================
# 讀
# =========================
def get_chat(chatid: str) -> Optional[dict]:
    """按主鍵取一條，沒有返回 None。"""
    return query_one("select * from chats where chatid = %s", (chatid,))


def list_chats(chatid: Optional[str] = None,
               username: Optional[str] = None,
               keyword: Optional[str] = None,
               limit: int = 100,
               offset: int = 0,
               oldest_first: bool = False) -> List[dict]:
    """
    條件查詢，按 created_at 倒序（命中 idx_chats_chatid_seq 索引）。
        chatid   —— 指定會話
        username —— 指定操作人（模糊匹配）
        keyword  —— message 模糊匹配
    """
    where, params = [], {}

    if chatid:
        where.append("chatid = %(chatid)s")
        params["chatid"] = chatid
    if username:
        where.append("username ilike %(username)s")
        params["username"] = f"%{username}%"
    if keyword:
        where.append("message ilike %(keyword)s")
        params["keyword"] = f"%{keyword}%"

    sql_text = "select * from chats"
    if where:
        sql_text += " where " + " and ".join(where)
    order = "asc" if oldest_first else "desc"
    sql_text += f" order by created_at {order}, chatid {order} limit %(limit)s offset %(offset)s"
    params.update(limit=int(limit), offset=int(offset))

    return query(sql_text, params)


def count_chats(chatid: Optional[str] = None) -> int:
    """條數統計。"""
    if chatid:
        return int(query_value("select count(*) from chats where chatid = %s", (chatid,), 0))
    return int(query_value("select count(*) from chats", None, 0))


def exists_chat(chatid: str) -> bool:
    return bool(query_value("select exists(select 1 from chats where chatid = %s)", (chatid,), False))


# =========================
# 刪
# =========================
def delete_chat(chatid: str) -> int:
    """按主鍵刪一條，返回受影響行數。"""
    return execute("delete from chats where chatid = %s", (chatid,))


def delete_chats_before(days: int) -> int:
    """清理 N 天前的聊天記錄（time 列是文本，用 created_at 判斷）。"""
    return execute("delete from chats where created_at < now() - make_interval(days => %s)", (int(days),))


def clear_chats() -> int:
    """清空整表（保留表結構，不重置序列——chats 沒有序列）。"""
    return execute("truncate table chats")
