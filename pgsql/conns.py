#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Iterable, List, Optional

from .pgsql import (
    execute,
    execute_returning,
    executemany,
    query,
    query_one,
    query_value,
    transaction,
)

FIELDS = ("uid", "host", "shell_ip", "online_time", "area")

_INSERT_SQL = """
    insert into conns (uid, host, shell_ip, online_time, area)
    values (%(uid)s, %(host)s, %(shell_ip)s, %(online_time)s, %(area)s)
"""

_UPSERT_SQL = _INSERT_SQL + """
    on conflict (uid) do update set
        host        = excluded.host,
        shell_ip    = excluded.shell_ip,
        online_time = excluded.online_time,
        area        = excluded.area
    returning *
"""


def _clean(conn: dict) -> dict:
    """只挑表裡的字段，缺的補空串，非字符串統一 str()。"""
    if not isinstance(conn, dict):
        raise TypeError(f"conn must be a dict, got {type(conn).__name__}")

    row = {k: ("" if conn.get(k) is None else str(conn.get(k))) for k in FIELDS}
    if not row["uid"]:
        raise ValueError("uid must not be empty (conns primary key)")
    return row


# =========================
# 寫
# =========================
def save_conn(conn: dict) -> Optional[dict]:
    """插入一條；uid 已存在就整條覆蓋。返回入庫後的行。"""
    return execute_returning(_UPSERT_SQL, _clean(conn))


def save_conns(conns: Iterable[dict]) -> int:
    """批量 upsert 整個 []getConn，返回處理條數。"""
    rows = [_clean(c) for c in (conns or [])]
    if not rows:
        return 0
    executemany(_UPSERT_SQL, rows)
    return len(rows)


def merge_conn(conn: dict) -> Optional[dict]:
    """按 uid 合併一條，未出現的字段保留數據庫原值。"""
    if not isinstance(conn, dict):
        raise TypeError(f"conn must be a dict, got {type(conn).__name__}")

    uid = "" if conn.get("uid") is None else str(conn.get("uid"))
    if not uid:
        raise ValueError("uid must not be empty (conns primary key)")

    fields = {
        field: "" if conn.get(field) is None else str(conn.get(field))
        for field in FIELDS
        if field != "uid" and field in conn
    }
    if not fields:
        return get_conn(uid)

    from psycopg import sql as _sql

    values = {"uid": uid, **fields}
    columns = ["uid", *fields]
    placeholders = [_sql.Placeholder(column) for column in columns]
    updates = _sql.SQL(", ").join(
        _sql.SQL("{column} = excluded.{column}").format(
            column=_sql.Identifier(column)
        )
        for column in fields
    )
    statement = _sql.SQL(
        "insert into conns ({columns}) values ({values}) "
        "on conflict (uid) do update set {updates} returning *"
    ).format(
        columns=_sql.SQL(", ").join(_sql.Identifier(column) for column in columns),
        values=_sql.SQL(", ").join(placeholders),
        updates=updates,
    )
    return execute_returning(statement, values)


def merge_conns(conns: Iterable[dict]) -> int:
    """合併 updateListen 增量，返回實際處理條數。"""
    count = 0
    for conn in conns or []:
        merge_conn(conn)
        count += 1
    return count


def replace_conns(conns: Iterable[dict]) -> int:
    """保存 listen 初始快照；只按 uid upsert，不清空历史记录。"""
    unique = {}
    for conn in conns or []:
        row = _clean(conn)
        unique[row["uid"]] = row
    rows = list(unique.values())

    with transaction() as cur:
        for row in rows:
            cur.execute(_UPSERT_SQL, row)
    return len(rows)


def insert_conn(conn: dict) -> Optional[dict]:
    """純插入；uid 重複拋 UniqueViolation。"""
    return execute_returning(_INSERT_SQL + " returning *", _clean(conn))


def update_conn(uid: str, **fields) -> int:
    """按 uid 局部更新（host / shell_ip / online_time / area）。"""
    allowed = {k: ("" if v is None else str(v))
               for k, v in fields.items() if k in FIELDS and k != "uid"}
    if not allowed:
        return 0

    from psycopg import sql as _sql

    sets = _sql.SQL(", ").join(
        _sql.SQL("{col} = {val}").format(col=_sql.Identifier(k), val=_sql.Placeholder(k))
        for k in allowed
    )
    stmt = _sql.SQL("update conns set {sets} where uid = {uid}").format(
        sets=sets, uid=_sql.Placeholder("uid")
    )
    return execute(stmt, {**allowed, "uid": uid})


# =========================
# 讀
# =========================
def get_conn(uid: str) -> Optional[dict]:
    """按主鍵取一行，沒有返回 None。
    注意與 pgsql.pgsql.get_conn() 區分：那個是借連接的上下文管理器。
    """
    return query_one("select * from conns where uid = %s", (str(uid),))


def get_conn_index(uid: str) -> Optional[int]:
    """按服務端列表順序取得 uid 的 0-based 連接下標。"""
    row = query_one(
        """
        select idx
        from (
            select uid,
                   row_number() over (order by created_at desc, uid) - 1 as idx
            from conns
        ) ranked
        where uid = %s
        """,
        (str(uid),),
    )
    return int(row["idx"]) if row else None


def list_conns(uid: Optional[str] = None,
               host: Optional[str] = None,
               shell_ip: Optional[str] = None,
               area: Optional[str] = None,
               keyword: Optional[str] = None,
               limit: int = 100,
               offset: int = 0) -> List[dict]:
    """
    條件查詢，按 created_at 倒序。
        uid       —— 精確
        host      —— 模糊（like）
        shell_ip  —— 精確（命中 idx_conns_shell_ip）
        area      —— 模糊
        keyword   —— host / shell_ip / area 任一模糊匹配
    """
    where, params = [], {}

    if uid:
        where.append("uid = %(uid)s")
        params["uid"] = str(uid)
    if host:
        where.append("host ilike %(host)s")
        params["host"] = f"%{host}%"
    if shell_ip:
        where.append("shell_ip = %(ip)s")
        params["ip"] = str(shell_ip)
    if area:
        where.append("area ilike %(area)s")
        params["area"] = f"%{area}%"
    if keyword:
        where.append("(host ilike %(kw)s or shell_ip ilike %(kw)s or area ilike %(kw)s)")
        params["kw"] = f"%{keyword}%"

    sql_text = "select * from conns"
    if where:
        sql_text += " where " + " and ".join(where)
    sql_text += " order by created_at desc, uid limit %(limit)s offset %(offset)s"
    params.update(limit=int(limit), offset=int(offset))

    return query(sql_text, params)


def find_by_ip(shell_ip: str) -> List[dict]:
    """按出口 IP 精確查（走 idx_conns_shell_ip）。"""
    return query("select * from conns where shell_ip = %s order by uid", (str(shell_ip),))


def find_by_host(host: str) -> List[dict]:
    """按主機名模糊查（走 idx_conns_host 的前綴部分）。"""
    return query("select * from conns where host ilike %s order by host, uid", (f"%{host}%",))


def list_hosts(limit: int = 500) -> List[str]:
    """所有不重複的主機名。"""
    rows = query("select distinct host from conns where host <> '' order by host limit %s",
                 (int(limit),))
    return [r["host"] for r in rows]


def count_conns(area: Optional[str] = None) -> int:
    if area:
        return int(query_value("select count(*) from conns where area ilike %s",
                               (f"%{area}%",), 0))
    return int(query_value("select count(*) from conns", None, 0))


def area_summary() -> List[dict]:
    """按 area 分組統計，運營看板用。"""
    return query("""
        select coalesce(nullif(area, ''), '(unknown)') as area, count(*) as n
        from conns group by 1 order by n desc, area
    """)


def exists_conn(uid: str) -> bool:
    return bool(query_value("select exists(select 1 from conns where uid = %s)",
                            (str(uid),), False))


# =========================
# 刪
# =========================
def delete_conn(uid: str) -> int:
    return execute("delete from conns where uid = %s", (str(uid),))


def delete_conns_before(days: int) -> int:
    """清理 N 天前入庫的記錄（用 created_at 判斷，online_time 是文本）。"""
    return execute("delete from conns where created_at < now() - make_interval(days => %s)",
                   (int(days),))


def clear_conns() -> int:
    return execute("truncate table conns")
