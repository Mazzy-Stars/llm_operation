# -*- coding: utf-8 -*-
"""pgsql 包：把 pgsql/pgsql.py 裡的常用接口提到包級，兩種導入寫法都能用。

    from pgsql import query, execute, upsert
    from pgsql.pgsql import query, execute, upsert
"""
from .pgsql import (  # noqa: F401
    DB_CONFIG,
    build_conninfo,
    close_pool,
    ensure_database,
    execute,
    execute_returning,
    executemany,
    get_conn,
    get_pool,
    health,
    list_tables,
    load_db_config,
    query,
    query_one,
    query_value,
    transaction,
    upsert,
)

__all__ = [
    "DB_CONFIG", "build_conninfo", "close_pool", "ensure_database", "execute", "execute_returning",
    "executemany", "get_conn", "get_pool", "health", "list_tables",
    "load_db_config", "query", "query_one", "query_value", "transaction", "upsert",
]
