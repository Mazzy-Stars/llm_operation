#!/usr/bin/env python
# -*- coding: utf-8 -*-

from __future__ import annotations

from typing import Iterable, List, Optional

from .table import INT, TEXT, Table, _coerce
from .pgsql import upsert as _upsert_row

FIELDS = {
    "uid": TEXT,
    "username": TEXT,
    "host": TEXT,
    "os": TEXT,
    "version": TEXT,
    "delay": INT,          # json:"Delay"
    "jitter": INT,
    "executable": TEXT,
    "online_time": TEXT,
    "check_time": TEXT,    # json:"checkTime"
    "external_ip": TEXT,
    "local_ip": TEXT,
    "current_dir": TEXT,   # json:"currentDir"
    "server": TEXT,
    "proto": TEXT,
    "remarks": TEXT,       # json:"Remarks"
    "area": TEXT,
}

_T = Table(
    "clients", FIELDS,
    pk=("uid",),
    updated_at="updated_at",
    search_fields=("username", "host", "os", "external_ip", "local_ip", "server", "area", "remarks"),
)

# Go json tag -> 列名
_ALIAS = {
    "Uid": "uid", "Delay": "delay", "Remarks": "remarks",
    "Username": "username", "Host": "host", "OS": "os",
    "Version": "version", "Jitter": "jitter", "Executable": "executable",
    "Server": "server", "Protocol": "proto", "Proto": "proto",
    "protocol": "proto", "currentDir": "current_dir",
    "externalIp": "external_ip", "localIp": "local_ip",
    "checkTime": "check_time", "onlineTime": "online_time",
}


def _prep(row: dict) -> dict:
    if not isinstance(row, dict):
        raise TypeError(f"client must be a dict, got {type(row).__name__}")
    result = {_ALIAS.get(k, k): v for k, v in row.items()}
    if not result.get("area") and any(
        field in result for field in ("external_ip", "local_ip")
    ):
        from .geoip import lookup_area

        result["area"] = lookup_area(result.get("external_ip")) \
            or lookup_area(result.get("local_ip"))
    return result


# =========================
# 寫
# =========================
def save_client(client: dict) -> Optional[dict]:
    """插入/覆蓋一臺客戶端（uid 爲主鍵）。"""
    return _T.upsert(_prep(client))


def save_clients(clients: Iterable[dict]) -> int:
    """批量 upsert 整個 []Client，返回處理條數。"""
    return _T.upsert_many([_prep(c) for c in (clients or [])])


def replace_clients(clients: Iterable[dict]) -> int:
    """整表替換：清空後寫入這批（在線列表快照場景，下線機器會被移除）。"""
    return _T.replace_all([_prep(c) for c in (clients or [])])


def merge_client(client: dict) -> Optional[dict]:
    """按 uid 部分更新；推送中未出現的字段保留原值。"""
    row = _prep(client)
    uid = row.get("uid")
    if uid in (None, ""):
        raise ValueError("client uid must not be empty")
    row = {key: _coerce(FIELDS[key], value) for key, value in row.items() if key in FIELDS}
    return _upsert_row("clients", row, ["uid"], update_cols=list(row.keys()))


def merge_clients(clients: Iterable[dict]) -> int:
    """批量部分更新客戶端，按 uid 去重。"""
    unique = {}
    for client in clients or []:
        row = _prep(client)
        uid = row.get("uid")
        if uid not in (None, ""):
            unique[str(uid)] = row
    for row in unique.values():
        merge_client(row)
    return len(unique)


def insert_client(client: dict) -> Optional[dict]:
    """純插入；uid 重複拋 UniqueViolation。"""
    return _T.insert(_prep(client))


def update_client(uid: str, **fields) -> int:
    """按 uid 局部更新，返回受影響行數。"""
    return _T.update({"uid": uid}, **{_ALIAS.get(k, k): v for k, v in fields.items()})


# =========================
# 讀
# =========================
def get_client(uid: str) -> Optional[dict]:
    return _T.get({"uid": str(uid)})


def list_clients(uid: Optional[str] = None,
                 os: Optional[str] = None,
                 server: Optional[str] = None,
                 area: Optional[str] = None,
                 host: Optional[str] = None,
                 username: Optional[str] = None,
                 ip: Optional[str] = None,
                 keyword: Optional[str] = None,
                 limit: int = 100,
                 offset: int = 0) -> List[dict]:
    """
    uid/os/server/area 精確匹配；host/username/ip 模糊；keyword 全字段模糊。
    默認按 created_at 倒序。
    """
    exact = {"uid": uid, "os": os, "server": server, "area": area}
    like = {"host": host, "username": username}
    or_like = {"external_ip": ip, "local_ip": ip}
    return _T.list(exact=exact, like=like, or_like=or_like,
                   keyword=keyword, limit=limit, offset=offset)


def list_by_area(area: str, limit: int = 500) -> List[dict]:
    return _T.list(exact={"area": area}, limit=limit)


def find_by_delay(max_delay: int, limit: int = 500) -> List[dict]:
    """延遲大於閾值的機器（卡頓排查）。"""
    from .pgsql import query

    return query("select * from clients where delay > %s order by delay desc limit %s",
                 (int(max_delay), int(limit)))


def area_summary() -> List[dict]:
    from .pgsql import query

    return query("""
        select coalesce(nullif(area, ''), '(unknown)') as area,
               count(*) as n,
               round(avg(delay)::numeric, 1)::float8 as avg_delay
        from clients group by 1 order by n desc, area
    """)


def count_clients(area: Optional[str] = None) -> int:
    return _T.count({"area": area})


def exists_client(uid: str) -> bool:
    return _T.exists({"uid": str(uid)})


# =========================
# 刪
# =========================
def delete_client(uid: str) -> int:
    return _T.delete({"uid": str(uid)})


def clear_clients() -> int:
    return _T.clear()
