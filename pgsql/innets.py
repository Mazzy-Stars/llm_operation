#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Iterable, List, Optional

from .pgsql import execute, execute_returning, executemany, query, query_one, query_value

FIELDS = ("uid", "target", "shell_innet")

_INSERT_SQL = """
    insert into innets (uid, target, shell_innet)
    values (%(uid)s, %(target)s, %(shell_innet)s)
"""

_UPSERT_SQL = _INSERT_SQL + """
    on conflict (uid) do update set
        target      = excluded.target,
        shell_innet = excluded.shell_innet
    returning *
"""


# =========================
# 入參歸一化
# =========================
def _norm_ips(value) -> List[str]:
    """[]string / list / tuple / set / "a,b" 都轉成乾淨的 list[str]。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [p.strip() for p in value.split(",") if p.strip()]
    if isinstance(value, (list, tuple, set, frozenset)):
        return [str(x).strip() for x in value if str(x).strip()]
    raise TypeError(f"unsupported type for shell_innet: {type(value).__name__}")


def _clean(innet: dict) -> dict:
    if not isinstance(innet, dict):
        raise TypeError(f"innet must be a dict, got {type(innet).__name__}")

    uid = innet.get("uid") or innet.get("Uid")      # Go 端 json tag 是 "Uid"
    uid = "" if uid is None else str(uid)
    if not uid:
        raise ValueError("uid must not be empty (innets primary key)")

    target = innet.get("target")
    return {
        "uid": uid,
        "target": "" if target is None else str(target),
        "shell_innet": _norm_ips(innet.get("shell_innet")),
    }


# =========================
# 寫
# =========================
def save_innet(innet: dict) -> Optional[dict]:
    """插入一條；uid 已存在就覆蓋 target 和整段 shell_innet。"""
    return execute_returning(_UPSERT_SQL, _clean(innet))


def save_innets(innets: Iterable[dict]) -> int:
    """批量 upsert 整個 []Innet，返回處理條數。"""
    rows = [_clean(i) for i in (innets or [])]
    if not rows:
        return 0
    executemany(_UPSERT_SQL, rows)
    return len(rows)


def insert_innet(innet: dict) -> Optional[dict]:
    """純插入；uid 重複拋 UniqueViolation。"""
    return execute_returning(_INSERT_SQL + " returning *", _clean(innet))


def update_innet(uid: str, **fields) -> int:
    """按 uid 局部更新（target / shell_innet），返回受影響行數。"""
    data = {}
    if "target" in fields:
        data["target"] = "" if fields["target"] is None else str(fields["target"])
    if "shell_innet" in fields:
        data["shell_innet"] = _norm_ips(fields["shell_innet"])
    if not data:
        return 0

    from psycopg import sql as _sql

    sets = _sql.SQL(", ").join(
        _sql.SQL("{col} = {val}").format(col=_sql.Identifier(k), val=_sql.Placeholder(k))
        for k in data
    )
    stmt = _sql.SQL("update innets set {sets} where uid = {uid}").format(
        sets=sets, uid=_sql.Placeholder("uid")
    )
    return execute(stmt, {**data, "uid": uid})


def add_ip(uid: str, ip: str) -> int:
    """給某個 uid 追加一個內網 IP，已存在則不重複添加。"""
    return execute(
        "update innets set shell_innet = array_append(shell_innet, %(ip)s) "
        "where uid = %(uid)s and not (%(ip)s = any(shell_innet))",
        {"uid": uid, "ip": str(ip)},
    )


def add_ips(uid: str, ips) -> int:
    """批量追加（一次 SQL 搞定，去重）。"""
    return execute(
        "update innets set shell_innet = ("
        "  select array_agg(distinct x order by x) "
        "  from unnest(shell_innet || %(ips)s::text[]) as x"
        ") where uid = %(uid)s",
        {"uid": uid, "ips": _norm_ips(ips)},
    )


def remove_ip(uid: str, ip: str) -> int:
    """從列表裡移掉一個 IP。"""
    return execute(
        "update innets set shell_innet = array_remove(shell_innet, %s) where uid = %s",
        (str(ip), uid),
    )


# =========================
# 讀
# =========================
def get_innet(uid: str) -> Optional[dict]:
    return query_one("select * from innets where uid = %s", (str(uid),))


def list_innets(uid: Optional[str] = None,
                target: Optional[str] = None,
                ip: Optional[str] = None,
                keyword: Optional[str] = None,
                limit: int = 100,
                offset: int = 0) -> List[dict]:
    """
    條件查詢，按 created_at 倒序。
        uid     —— 精確
        target  —— 模糊
        ip      —— 數組包含該 IP（shell_innet @> ARRAY[ip]，走 GIN 索引）
        keyword —— target 或任意 IP 裡模糊匹配
    """
    where, params = [], {}

    if uid:
        where.append("uid = %(uid)s")
        params["uid"] = str(uid)
    if target:
        where.append("target ilike %(target)s")
        params["target"] = f"%{target}%"
    if ip:
        where.append("shell_innet @> ARRAY[%(ip)s]::text[]")
        params["ip"] = str(ip)
    if keyword:
        where.append("(target ilike %(kw)s or array_to_string(shell_innet, ',') ilike %(kw)s)")
        params["kw"] = f"%{keyword}%"

    sql_text = "select * from innets"
    if where:
        sql_text += " where " + " and ".join(where)
    sql_text += " order by created_at desc, uid limit %(limit)s offset %(offset)s"
    params.update(limit=int(limit), offset=int(offset))

    return query(sql_text, params)


def find_uids_by_ip(ip: str) -> List[str]:
    """哪個 uid 的列表裡有這個 IP（GIN 索引命中的寫法）。"""
    rows = query("select uid from innets where shell_innet @> ARRAY[%s]::text[] order by uid",
                 (str(ip),))
    return [r["uid"] for r in rows]


def find_by_ip(ip: str) -> List[dict]:
    """同上，返回整行。"""
    return query("select * from innets where shell_innet @> ARRAY[%s]::text[] order by uid",
                 (str(ip),))


def count_innets() -> int:
    return int(query_value("select count(*) from innets", None, 0))


def count_ips() -> int:
    """所有記錄的 IP 去重總數。"""
    return int(query_value(
        "select count(distinct x) from innets, unnest(shell_innet) as x", None, 0))


def exists_innet(uid: str) -> bool:
    return bool(query_value("select exists(select 1 from innets where uid = %s)",
                            (str(uid),), False))


# =========================
# 刪
# =========================
def delete_innet(uid: str) -> int:
    return execute("delete from innets where uid = %s", (str(uid),))


def clear_innets() -> int:
    return execute("truncate table innets")
