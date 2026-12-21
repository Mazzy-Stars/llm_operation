"""PostgreSQL persistence for TeamServer loot inventories."""

from __future__ import annotations

from typing import Iterable, List, Optional

from psycopg.types.json import Jsonb

from .pgsql import execute, execute_returning, query, query_one


def _clean(row: dict) -> dict:
    if not isinstance(row, dict):
        raise TypeError("loot row must be a dict")
    uid = str(row.get("uid") or "").strip()
    if not uid:
        raise ValueError("loot uid must not be empty")
    files = row.get("files") or []
    if not isinstance(files, list):
        raise TypeError("loot files must be a list")
    clean_files = []
    for item in files:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name:
            clean_files.append({
                "name": name,
                "size_kb": float(item.get("size_kb") or 0),
                "mod_time": str(item.get("mod_time") or ""),
            })
    return {"uid": uid, "host": str(row.get("host") or ""), "files": clean_files}


def save_loot(row: dict) -> Optional[dict]:
    row = _clean(row)
    return execute_returning(
        """
        insert into loot (uid, host, files)
        values (%(uid)s, %(host)s, %(files)s)
        on conflict (uid) do update set
            host = excluded.host,
            files = excluded.files,
            updated_at = now()
        returning *
        """,
        {**row, "files": Jsonb(row["files"])},
    )


def replace_loots(rows: Iterable[dict]) -> int:
    cleaned = [_clean(row) for row in (rows or [])]
    execute("truncate table loot")
    for row in cleaned:
        save_loot(row)
    return len(cleaned)


def merge_loot(row: dict) -> Optional[dict]:
    incoming = _clean(row)
    current = get_loot(incoming["uid"])
    if current:
        by_name = {str(item.get("name")): dict(item) for item in (current.get("files") or [])}
        by_name.update({str(item["name"]): item for item in incoming["files"]})
        incoming["files"] = list(by_name.values())
        if not incoming["host"]:
            incoming["host"] = str(current.get("host") or "")
    return save_loot(incoming)


def get_loot(uid: str) -> Optional[dict]:
    return query_one("select * from loot where uid = %s", (str(uid),))


def list_loots(limit: int = 500) -> List[dict]:
    return query("select * from loot order by uid limit %s", (int(limit),))


def delete_loot_file(uid: str, filename: str) -> int:
    row = get_loot(uid)
    if not row:
        return 0
    files = [item for item in (row.get("files") or []) if str(item.get("name")) != str(filename)]
    return execute(
        "update loot set files = %s, updated_at = now() where uid = %s",
        (Jsonb(files), str(uid)),
    )