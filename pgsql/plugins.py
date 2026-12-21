#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Iterable, List, Optional

from psycopg import sql

from .table import ARRAY, TEXT, Table, _coerce

FIELDS = {
    "remark": TEXT,
    "code_word": TEXT,          # json:"codeWord"
    "code": TEXT,
    "os": TEXT,
    "parameter": ARRAY,         # json:"parameter"       []string
    "parameter_desc": ARRAY,    # json:"parameter_desc"  []string
}

_T = Table(
    "plugins", FIELDS,
    pk=(),                       # 無主鍵 → 只支持 insert
    order="id asc",
    updated_at="updated_at",
    search_fields=("remark", "code_word", "code"),
)

_ALIAS = {
    "CodeWord": "code_word",
    "codeWord": "code_word",
    "codeWords": "code_word",
    "OS": "os",
    "Parameter": "parameter",
    "ParameterDesc": "parameter_desc",
    "parameterDesc": "parameter_desc",
}

_PLUGIN_COLUMNS = tuple(FIELDS)


def _canonical_key(row: dict) -> tuple[str, str, str]:
    """Return the same identity used by server.js when merging plugins."""
    row = _prep(row)
    return (
        str(row.get("remark") or "").strip(),
        str(row.get("os") or "").strip().lower(),
        str(row.get("code_word") or "").strip(),
    )


def _prep(row: dict) -> dict:
    if not isinstance(row, dict):
        raise TypeError(f"plugin must be a dict, got {type(row).__name__}")
    return {
        _ALIAS.get(k, k): v
        for k, v in row.items()
        if _ALIAS.get(k, k) in _PLUGIN_COLUMNS or k == "id"
    }


def _clean_full(row: dict) -> dict:
    """Normalize one complete plugin record for snapshot/upsert operations."""
    prepared = _prep(row)
    return _T.clean(prepared)


# =========================
# 寫
# =========================
def save_plugin(plugin: dict) -> Optional[dict]:
    """Insert one plugin and return the database row including its id."""
    return _T.insert(_clean_full(plugin))


def save_plugins(plugins: Iterable[dict]) -> int:
    """Insert a batch of plugins and return the number inserted."""
    return _T.insert_many([_clean_full(p) for p in (plugins or [])])


def replace_plugins(plugins: Iterable[dict]) -> int:
    """清空後寫入整份插件列表（服務端下發全量配置時用這個，避免重複堆積）。"""
    return _T.replace_all([_clean_full(p) for p in (plugins or [])])


def get_all_plugins() -> List[dict]:
    """Return every plugin in the same id order used by the frontend."""
    from .pgsql import query

    return query("select * from plugins order by id asc")


def _update_where(where, params: dict, plugin: dict) -> Optional[dict]:
    """Update only supplied plugin fields and return the resulting row."""
    from .pgsql import execute_returning

    prepared = _prep(plugin)
    fields = {
        column: prepared[column]
        for column in _PLUGIN_COLUMNS
        if column in prepared
    }
    if not fields:
        return None

    assignments = []
    values = dict(params)
    for column, value in fields.items():
        value = _coerce(FIELDS[column], value)
        assignments.append(
            sql.SQL("{column} = {placeholder}").format(
                column=sql.Identifier(column),
                placeholder=sql.Placeholder(column),
            )
        )
        values[column] = value
    assignments.append(sql.SQL("updated_at = now()"))
    statement = sql.SQL(
        "update plugins set {assignments} where {where} returning *"
    ).format(
        assignments=sql.SQL(", ").join(assignments),
        where=where,
    )
    return execute_returning(statement, values)


def update_plugin(plugin_id: int, plugin: dict) -> Optional[dict]:
    """Update one plugin by its database id."""
    plugin_id = int(plugin_id)
    return _update_where(
        sql.SQL("id = {plugin_id}").format(plugin_id=sql.Placeholder("plugin_id")),
        {"plugin_id": plugin_id},
        plugin,
    )


def update_plugin_by_identity(
    remark: str,
    os_name: str,
    code_word: str,
    plugin: dict,
) -> Optional[dict]:
    """Update one plugin using server.js's remark/os/codeWord identity."""
    return _update_where(
        sql.SQL(
            "id = (select id from plugins where "
            "remark = {remark} and lower(os) = lower({os}) and code_word = {code_word} "
            "order by id asc limit 1)"
        ).format(
            remark=sql.Placeholder("identity_remark"),
            os=sql.Placeholder("identity_os"),
            code_word=sql.Placeholder("identity_code_word"),
        ),
        {
            "identity_remark": str(remark).strip(),
            "identity_os": str(os_name).strip(),
            "identity_code_word": str(code_word).strip(),
        },
        plugin,
    )


def upsert_plugin(plugin: dict) -> Optional[dict]:
    """Update a pushed plugin, or insert it when it is not stored yet."""
    prepared = _prep(plugin)
    plugin_id = prepared.get("id")
    if plugin_id not in (None, ""):
        updated = update_plugin(int(plugin_id), prepared)
        if updated:
            return updated

    remark, os_name, code_word = _canonical_key(prepared)
    if remark and os_name and code_word:
        updated = update_plugin_by_identity(remark, os_name, code_word, prepared)
        if updated:
            return updated
    return save_plugin(prepared)


# =========================
# 讀
# =========================
def get_plugin(plugin_id: int) -> Optional[dict]:
    """按自增 id 取一條（id 不是主鍵，但唯一）。"""
    from .pgsql import query_one

    return query_one("select * from plugins where id = %s", (int(plugin_id),))


def get_plugin_by_word(code_word: str, os_name: Optional[str] = None) -> Optional[dict]:
    """按 code_word（+ 可選 os）取一條，匹配多個時返回第一個。"""
    where = "code_word = %(w)s"
    params = {"w": str(code_word)}
    if os_name:
        where += " and os = %(os)s"
        params["os"] = str(os_name)
    from .pgsql import query_one

    return query_one(f"select * from plugins where {where} order by id limit 1", params)


def list_plugins(os: Optional[str] = None,
                 code_word: Optional[str] = None,
                 remark: Optional[str] = None,
                 keyword: Optional[str] = None,
                 limit: int = 200,
                 offset: int = 0) -> List[dict]:
    """
    os/lock_word 精確，remark 模糊，keyword 在 remark/code_word/code 裡模糊。
    默認按 id 升序（保持下發順序）。
    """
    return _T.list(exact={"os": os, "code_word": code_word},
                   like={"remark": remark},
                   keyword=keyword, limit=limit, offset=offset)


def list_by_os(os_name: str) -> List[dict]:
    return _T.list(exact={"os": str(os_name)}, limit=1000)


def count_plugins(os: Optional[str] = None) -> int:
    return _T.count({"os": os})


def exists_plugin(plugin_id: int) -> bool:
    from .pgsql import query_value

    return bool(query_value("select exists(select 1 from plugins where id = %s)",
                            (int(plugin_id),), False))


# =========================
# 刪
# =========================
def delete_plugin(plugin_id: int) -> int:
    from .pgsql import execute

    return execute("delete from plugins where id = %s", (int(plugin_id),))


def delete_plugin_by_identity(remark: str, os_name: str, code_word: str) -> int:
    """Delete exactly the plugin identified by a server.js delete push."""
    from .pgsql import execute

    return execute(
        """
        delete from plugins
        where id = (
            select id from plugins
            where remark = %s and lower(os) = lower(%s) and code_word = %s
            order by id asc limit 1
        )
        """,
        (str(remark).strip(), str(os_name).strip(), str(code_word).strip()),
    )


def delete_plugin_record(plugin: dict) -> int:
    """Delete by id when available, otherwise by the frontend composite key."""
    prepared = _prep(plugin)
    if prepared.get("id") not in (None, ""):
        deleted = delete_plugin(int(prepared["id"]))
        if deleted:
            return deleted
    remark, os_name, code_word = _canonical_key(prepared)
    if not remark or not os_name or not code_word:
        return 0
    return delete_plugin_by_identity(remark, os_name, code_word)


def delete_plugins_by_code(code_word: str) -> int:
    from .pgsql import execute

    return execute("delete from plugins where code_word = %s", (str(code_word),))


def clear_plugins() -> int:
    """清空並重置自增 id（下次從 1 開始）。"""
    from .pgsql import execute

    return execute("truncate table plugins restart identity")
