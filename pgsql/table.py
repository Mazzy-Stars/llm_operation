#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

import logging
from typing import Dict, Iterable, List, Optional, Sequence

from psycopg import sql

from .pgsql import execute, execute_returning, executemany, query, query_one, query_value, transaction

log = logging.getLogger("pgsql")

TEXT, INT, ARRAY = "text", "int", "array"


def _coerce(kind: str, value):
    """按列類型做歸一化，None/空值給默認值。"""
    if kind == INT:
        if value is None or value == "":
            return 0
        return int(value)
    if kind == ARRAY:
        if value is None:
            return []
        if isinstance(value, str):
            return [p.strip() for p in value.split(",") if p.strip()]
        return [str(x).strip() for x in value if str(x).strip()]
    # TEXT
    return "" if value is None else str(value)


class Table:
    """一張表的輕量封裝。

    Args:
        name:  表名
        fields: {列名: 類型}，類型是 "text" / "int" / "array"
        pk:    主鍵列名元組；空表示無主鍵（只支持 insert）
        order: 默認排序，None 時用 created_at desc（表裡沒這列就不排序）
        updated_at: 若有這一列，upsert/update 時自動刷新
        search_fields: list(keyword=...) 模糊搜索的列
    """
    def __init__(self,
                 name: str,
                 fields: Dict[str, str],
                 pk: Sequence[str] = (),
                 order: Optional[str] = "created_at desc",
                 updated_at: Optional[str] = None,
                 search_fields: Sequence[str] = (),
                 allow_empty_pk: bool = False):
        self.name = name
        self.fields = dict(fields)
        self.pk = tuple(pk)
        self.order = order
        self.updated_at = updated_at
        self.search_fields = tuple(search_fields)
        self.allow_empty_pk = allow_empty_pk

        if self.pk:
            missing = [c for c in self.pk if c not in self.fields]
            if missing:
                raise ValueError(f"{name}: pk columns {missing} not in fields")

    # ---------- 基礎 SQL ----------
    @property
    def _cols(self) -> List[str]:
        return list(self.fields)

    def _insert_stmt(self) -> sql.Composable:
        return sql.SQL("insert into {t} ({c}) values ({p})").format(
            t=sql.Identifier(self.name),
            c=sql.SQL(", ").join(map(sql.Identifier, self._cols)),
            p=sql.SQL(", ").join(sql.Placeholder() * len(self._cols)),
        )

    def _upsert_stmt(self) -> sql.Composable:
        if not self.pk:
            raise RuntimeError(f"{self.name} has no primary key, use insert instead of upsert")
        stmt = self._insert_stmt()
        others = [c for c in self._cols if c not in self.pk]
        if others:
            sets = [
                sql.SQL("{c} = excluded.{c}").format(c=sql.Identifier(c))
                for c in others
            ]
            if self.updated_at and self.updated_at in self.fields \
                    and self.updated_at not in others:
                sets.append(sql.SQL("{c} = now()").format(c=sql.Identifier(self.updated_at)))
            stmt = stmt + sql.SQL(" on conflict ({k}) do update set {s}").format(
                k=sql.SQL(", ").join(map(sql.Identifier, self.pk)),
                s=sql.SQL(", ").join(sets),
            )
        else:
            stmt = stmt + sql.SQL(" on conflict ({k}) do nothing").format(
                k=sql.SQL(", ").join(map(sql.Identifier, self.pk)))
        return stmt + sql.SQL(" returning *")

    # ---------- 歸一化 ----------
    def clean(self, row: dict) -> dict:
        if not isinstance(row, dict):
            raise TypeError(f"{self.name}: expected dict, got {type(row).__name__}")
        out = {c: _coerce(k, row.get(c)) for c, k in self.fields.items()}
        if not self.allow_empty_pk:
            for c in self.pk:
                if out[c] in ("", 0):
                    raise ValueError(f"{self.name}: primary key {c} must not be empty")
        return out

    def _where_pk(self, key: dict):
        if not self.pk:
            raise RuntimeError(f"{self.name} has no primary key")
        if not isinstance(key, dict) or set(key) != set(self.pk):
            raise ValueError(f"{self.name}: key must be {list(self.pk)}, got {key}")
        clauses = [sql.SQL("{c} = {p}").format(c=sql.Identifier(c), p=sql.Placeholder(c))
                   for c in self.pk]
        return sql.SQL(" and ").join(clauses), dict(key)

    # ---------- 寫 ----------
    def insert(self, row: dict) -> Optional[dict]:
        return execute_returning(self._insert_stmt() + sql.SQL(" returning *"),
                                 list(self.clean(row).values()))

    def insert_many(self, rows: Iterable[dict]) -> int:
        rows = [self.clean(r) for r in (rows or [])]
        if not rows:
            return 0
        executemany(self._insert_stmt(), [list(r.values()) for r in rows])
        return len(rows)

    def upsert(self, row: dict) -> Optional[dict]:
        return execute_returning(self._upsert_stmt(), list(self.clean(row).values()))

    def upsert_many(self, rows: Iterable[dict]) -> int:
        rows = [self.clean(r) for r in (rows or [])]
        if not rows:
            return 0
        executemany(self._upsert_stmt(), [list(r.values()) for r in rows])
        return len(rows)

    def update(self, key: dict, **fields) -> int:
        allowed = {c: _coerce(self.fields[c], v) for c, v in fields.items()
                   if c in self.fields and c not in self.pk}
        if not allowed:
            return 0
        where, params = self._where_pk(key)
        sets = sql.SQL(", ").join(
            sql.SQL("{c} = {p}").format(c=sql.Identifier(c), p=sql.Placeholder(c))
            for c in allowed
        )
        if self.updated_at and self.updated_at in self.fields and self.updated_at not in allowed:
            sets = sets + sql.SQL(", {c} = now()").format(c=sql.Identifier(self.updated_at))
        stmt = sql.SQL("update {t} set {s} where {w}").format(
            t=sql.Identifier(self.name), s=sets, w=where)
        return execute(stmt, {**allowed, **params})

    def replace_all(self, rows: Iterable[dict]) -> int:
        """清空整表再批量寫入（一個事務內），用於「這批就是全部」的場景。"""
        rows = [self.clean(r) for r in (rows or [])]
        with transaction() as cur:
            cur.execute(sql.SQL("truncate table {}").format(sql.Identifier(self.name)))
            if rows:
                cur.executemany(self._insert_stmt(), [list(r.values()) for r in rows])
        return len(rows)

    def delete(self, key: dict) -> int:
        where, params = self._where_pk(key)
        return execute(sql.SQL("delete from {t} where {w}").format(
            t=sql.Identifier(self.name), w=where), params)

    def clear(self) -> int:
        return execute(sql.SQL("truncate table {}").format(sql.Identifier(self.name)))

    # ---------- 讀 ----------
    def get(self, key: dict) -> Optional[dict]:
        where, params = self._where_pk(key)
        return query_one(sql.SQL("select * from {t} where {w}").format(
            t=sql.Identifier(self.name), w=where), params)

    def exists(self, key: dict) -> bool:
        where, params = self._where_pk(key)
        return bool(query_value(sql.SQL("select exists(select 1 from {t} where {w})").format(
            t=sql.Identifier(self.name), w=where), params, False))

    def list(self,
             exact: Optional[dict] = None,
             like: Optional[dict] = None,
             or_like: Optional[dict] = None,
             keyword: Optional[str] = None,
             limit: int = 100,
             offset: int = 0,
             order: Optional[str] = None) -> List[dict]:
        """exact=精確匹配，like=ilike 模糊(AND)，or_like=ilike 模糊(整組 OR)，
        keyword=在 search_fields 裡模糊搜。"""
        clauses, params = [], {}

        for c, v in (exact or {}).items():
            if c not in self.fields or v in (None, ""):
                continue
            clauses.append(sql.SQL("{c} = {p}").format(c=sql.Identifier(c), p=sql.Placeholder(c)))
            params[c] = _coerce(self.fields[c], v)

        for c, v in (like or {}).items():
            if c not in self.fields or v in (None, ""):
                continue
            clauses.append(sql.SQL("{c} ilike {p}").format(c=sql.Identifier(c), p=sql.Placeholder(c)))
            params[c] = f"%{v}%"

        if or_like:
            ors = []
            for i, (c, v) in enumerate(or_like.items()):
                if c not in self.fields or v in (None, ""):
                    continue
                k = f"ol{i}"
                ors.append(sql.SQL("{c} ilike {p}").format(c=sql.Identifier(c), p=sql.Placeholder(k)))
                params[k] = f"%{v}%"
            if ors:
                clauses.append(sql.SQL("(") + sql.SQL(" or ").join(ors) + sql.SQL(")"))

        if keyword:
            if not self.search_fields:
                raise ValueError(f"{self.name} search_fields not configured, keyword unavailable")
            ors = []
            for i, c in enumerate(self.search_fields):
                k = f"kw{i}"
                ors.append(sql.SQL("{c} ilike {p}").format(c=sql.Identifier(c), p=sql.Placeholder(k)))
                params[k] = f"%{keyword}%"
            clauses.append(sql.SQL("(") + sql.SQL(" or ").join(ors) + sql.SQL(")"))

        stmt = sql.SQL("select * from {t}").format(t=sql.Identifier(self.name))
        if clauses:
            stmt = stmt + sql.SQL(" where ") + sql.SQL(" and ").join(clauses)
        if order or self.order:
            stmt = stmt + sql.SQL(" order by ") + sql.SQL(order or self.order)
        stmt = stmt + sql.SQL(" limit {l} offset {o}").format(
            l=sql.Placeholder("limit"), o=sql.Placeholder("offset"))
        params.update(limit=int(limit), offset=int(offset))
        return query(stmt, params)

    def count(self, exact: Optional[dict] = None) -> int:
        clauses, params = [], {}
        for c, v in (exact or {}).items():
            if c not in self.fields or v in (None, ""):
                continue
            clauses.append(sql.SQL("{c} = {p}").format(c=sql.Identifier(c), p=sql.Placeholder(c)))
            params[c] = _coerce(self.fields[c], v)
        stmt = sql.SQL("select count(*) from {t}").format(t=sql.Identifier(self.name))
        if clauses:
            stmt = stmt + sql.SQL(" where ") + sql.SQL(" and ").join(clauses)
        return int(query_value(stmt, params, 0))
