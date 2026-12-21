#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

import json
from typing import Iterable, List, Optional

from .table import INT, TEXT, Table, _coerce
from .pgsql import upsert as _upsert_row

FIELDS = {
    "uid": TEXT,
    "username": TEXT,
    "host": TEXT,
    "os": TEXT,
    "version": TEXT,
    "delay": INT,
    "jitter": INT,
    "executable": TEXT,
    "online_time": TEXT,
    "check_time": TEXT,
    "external_ip": TEXT,
    "local_ip": TEXT,
    "current_dir": TEXT,
    "server": TEXT,
    "proto": TEXT,
    "remarks": TEXT,
    # Windows 專屬
    "mac_addresses": TEXT,
    "cpu_info": TEXT,
    "antivirus": TEXT,
    "browsers": TEXT,
    "chat_apps": TEXT,
    "memory_info": TEXT,
    "system_type": TEXT,
    "architecture": TEXT,
    "plugin_parameter": TEXT,
    "area": TEXT,
}

_T = Table(
    "windows_clients", FIELDS,
    pk=("uid",),
    updated_at="updated_at",
    search_fields=("username", "host", "os", "external_ip", "local_ip",
                   "antivirus", "browsers", "chat_apps", "area", "remarks"),
)

_ALIAS = {
    "Uid": "uid", "Delay": "delay", "Remarks": "remarks",
    "Username": "username", "Host": "host", "OS": "os",
    "Version": "version", "Jitter": "jitter", "Executable": "executable",
    "Server": "server", "Protocol": "proto", "Proto": "proto",
    "protocol": "proto", "currentDir": "current_dir",
    "externalIp": "external_ip", "localIp": "local_ip",
    "checkTime": "check_time", "onlineTime": "online_time",
    "macAddresses": "mac_addresses", "cpuInfo": "cpu_info",
    "chatApps": "chat_apps", "memoryInfo": "memory_info",
    "systemType": "system_type",
    "pluginParameter": "plugin_parameter",
}


def _prep(row: dict) -> dict:
    if not isinstance(row, dict):
        raise TypeError(f"windows client must be a dict, got {type(row).__name__}")
    result = {_ALIAS.get(k, k): v for k, v in row.items()}
    if isinstance(result.get("plugin_parameter"), (dict, list, tuple)):
        result["plugin_parameter"] = json.dumps(
            result["plugin_parameter"], ensure_ascii=False, separators=(",", ":")
        )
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
def save_windows_client(client: dict) -> Optional[dict]:
    return _T.upsert(_prep(client))


def save_windows_clients(clients: Iterable[dict]) -> int:
    return _T.upsert_many([_prep(c) for c in (clients or [])])


def replace_windows_clients(clients: Iterable[dict]) -> int:
    """整表替換（一次快照就是全部在線 Windows 機器時用這個）。"""
    return _T.replace_all([_prep(c) for c in (clients or [])])


def merge_windows_client(client: dict) -> Optional[dict]:
    """按 uid 部分更新 Windows 代理；缺少的字段保留原值。"""
    row = _prep(client)
    uid = row.get("uid")
    if uid in (None, ""):
        raise ValueError("windows client uid must not be empty")
    row = {key: _coerce(FIELDS[key], value) for key, value in row.items() if key in FIELDS}
    return _upsert_row("windows_clients", row, ["uid"], update_cols=list(row.keys()))


def merge_windows_clients(clients: Iterable[dict]) -> int:
    """批量部分更新 Windows 代理，按 uid 去重。"""
    unique = {}
    for client in clients or []:
        row = _prep(client)
        uid = row.get("uid")
        if uid not in (None, ""):
            unique[str(uid)] = row
    for row in unique.values():
        merge_windows_client(row)
    return len(unique)


def insert_windows_client(client: dict) -> Optional[dict]:
    return _T.insert(_prep(client))

def update_windows_client(uid: str, **fields) -> int:
    return _T.update({"uid": uid}, **{_ALIAS.get(k, k): v for k, v in fields.items()})


# =========================
# 讀
# =========================
def get_windows_client(uid: str) -> Optional[dict]:
    return _T.get({"uid": str(uid)})


def list_windows_clients(uid: Optional[str] = None,
                         os: Optional[str] = None,
                         server: Optional[str] = None,
                         area: Optional[str] = None,
                         host: Optional[str] = None,
                         username: Optional[str] = None,
                         ip: Optional[str] = None,
                         keyword: Optional[str] = None,
                         limit: int = 100,
                         offset: int = 0) -> List[dict]:
    exact = {"uid": uid, "os": os, "server": server, "area": area}
    like = {"host": host, "username": username}
    or_like = {"external_ip": ip, "local_ip": ip}
    return _T.list(exact=exact, like=like, or_like=or_like,
                   keyword=keyword, limit=limit, offset=offset)


def os_summary() -> List[dict]:
    """按系統版本分組，資產盤點用。"""
    from .pgsql import query

    return query("""
        select coalesce(nullif(os, ''), '(unknown)') as os,
               count(*) as n,
               round(avg(delay)::numeric, 1)::float8 as avg_delay
        from windows_clients group by 1 order by n desc, os
    """)


def antivirus_summary() -> List[dict]:
    from .pgsql import query

    return query("""
        select coalesce(nullif(antivirus, ''), '(not collected)') as antivirus, count(*) as n
        from windows_clients group by 1 order by n desc
    """)


def count_windows_clients(os: Optional[str] = None) -> int:
    return _T.count({"os": os})


def exists_windows_client(uid: str) -> bool:
    return _T.exists({"uid": str(uid)})


# =========================
# 刪
# =========================
def delete_windows_client(uid: str) -> int:
    return _T.delete({"uid": str(uid)})


def clear_windows_clients() -> int:
    return _T.clear()
