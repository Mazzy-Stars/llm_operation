#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Iterable, List, Optional

from .table import TEXT, Table

FIELDS = {
    "port": TEXT,
    "remark": TEXT,
    "uid": TEXT,
    "hostname": TEXT,
    "username": TEXT,
    "protocol": TEXT,
    "path": TEXT,
    "conn_path": TEXT,
    "msg_path": TEXT,
    "switch_path": TEXT,
    "download_path": TEXT,
    "result_path": TEXT,
    "net_path": TEXT,
    "info_path": TEXT,
    "upload_path": TEXT,
    "list_path": TEXT,
    "option_path": TEXT,
    "cert_path": TEXT,        # json:"certPath"
    "key_path": TEXT,         # json:"keyPath"
    "key_part": TEXT,         # json:"keyPart"
    "filekey": TEXT,
    "windows_pro": TEXT,
    "base_rounds": TEXT,
    "response_head": TEXT,
}

_T = Table(
    "servers", FIELDS,
    pk=("port", "remark"),
    order="port, remark",
    updated_at="updated_at",
    search_fields=("hostname", "uid", "username", "protocol", "port"),
    allow_empty_pk=True,       # remark 允許爲空串
)

_ALIAS = {
    "certPath": "cert_path",
    "keyPath": "key_path",
    "keyPart": "key_part",
}


def _prep(row: dict) -> dict:
    if not isinstance(row, dict):
        raise TypeError(f"server must be a dict, got {type(row).__name__}")
    return {_ALIAS.get(k, k): v for k, v in row.items()}


# =========================
# 寫
# =========================
def save_server(server: dict) -> Optional[dict]:
    """插入/覆蓋一臺服務器，(port, remark) 相同即視爲同一條。"""
    return _T.upsert(_prep(server))


def save_servers(servers: Iterable[dict]) -> int:
    return _T.upsert_many([_prep(s) for s in (servers or [])])


def replace_servers(servers: Iterable[dict]) -> int:
    """整表替換（服務端下發全量服務器列表時用）。"""
    return _T.replace_all([_prep(s) for s in (servers or [])])


def insert_server(server: dict) -> Optional[dict]:
    """純插入；主鍵衝突拋 UniqueViolation。"""
    return _T.insert(_prep(server))


def update_server(port: str, remark: str, **fields) -> int:
    """按 (port, remark) 局部更新，返回受影響行數。"""
    return _T.update({"port": str(port), "remark": "" if remark is None else str(remark)},
                     **{_ALIAS.get(k, k): v for k, v in fields.items()})


# =========================
# 讀
# =========================
def get_server(port: str, remark: str) -> Optional[dict]:
    return _T.get({"port": str(port), "remark": "" if remark is None else str(remark)})


def find_by_port(port: str) -> List[dict]:
    """同一端口的所有服務器（主備、多 remark）。"""
    return _T.list(exact={"port": str(port)}, limit=1000)


def list_servers(port: Optional[str] = None,
                 remark: Optional[str] = None,
                 hostname: Optional[str] = None,
                 uid: Optional[str] = None,
                 protocol: Optional[str] = None,
                 keyword: Optional[str] = None,
                 limit: int = 100,
                 offset: int = 0) -> List[dict]:
    """port/uid/protocol 精確，remark/hostname 模糊，keyword 全字段模糊。"""
    return _T.list(exact={"port": port, "uid": uid, "protocol": protocol},
                   like={"remark": remark, "hostname": hostname},
                   keyword=keyword, limit=limit, offset=offset)


def server_endpoints() -> List[dict]:
    """只取連服務器必需的字段，給 agent 下發用。"""
    from .pgsql import query

    return query("""
        select port, remark, hostname, protocol, path, conn_path, msg_path,
               switch_path, download_path, result_path, net_path, info_path,
               upload_path, list_path, option_path, cert_path, key_path,
               key_part, filekey, windows_pro, base_rounds, response_head
        from servers order by port, remark
    """)


def count_servers(port: Optional[str] = None) -> int:
    return _T.count({"port": port})


def exists_server(port: str, remark: str) -> bool:
    return _T.exists({"port": str(port), "remark": "" if remark is None else str(remark)})


# =========================
# 刪
# =========================
def delete_server(port: str, remark: str) -> int:
    return _T.delete({"port": str(port), "remark": "" if remark is None else str(remark)})


def delete_by_port(port: str) -> int:
    from .pgsql import execute

    return execute("delete from servers where port = %s", (str(port),))


def clear_servers() -> int:
    return _T.clear()
