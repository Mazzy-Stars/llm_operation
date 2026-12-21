#!/usr/bin/env python
# -*- coding: utf-8 -*-
import atexit
import json
import logging
import os
import threading
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

# =========================
# 配置
# =========================
BASE_DIR = Path(__file__).resolve().parent.parent      # 項目根目錄
CONFIG_FILE = BASE_DIR / "config.json"

# =========================
# 數據表結構（原 pgsql/sql.sql）
# =========================
REQUIRED_TABLES = (
    "chats",
    "innets",
    "conns",
    "windows_clients",
    "clients",
    "plugins",
    "loot",
    "servers",
    "server_logs",
)

SCHEMA_SQL = r"""
DROP TABLE IF EXISTS chats;
CREATE TABLE IF NOT EXISTS chats (
    chatid      text         PRIMARY KEY,
    username    text         NOT NULL DEFAULT '',
    message     text         NOT NULL DEFAULT '',
    type        text         NOT NULL DEFAULT '',
    time        text         NOT NULL DEFAULT '',
    created_at  timestamptz  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_chats_chatid     ON chats (chatid);
CREATE INDEX IF NOT EXISTS idx_chats_chatid_seq ON chats (chatid, created_at DESC);

DROP TABLE IF EXISTS innets;
CREATE TABLE IF NOT EXISTS innets (
    uid          text         PRIMARY KEY,
    target       text         NOT NULL DEFAULT '',
    shell_innet  text[]       NOT NULL DEFAULT '{}',
    created_at   timestamptz  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_innets_uid         ON innets (uid);
CREATE INDEX IF NOT EXISTS idx_innets_shell_innet ON innets USING gin (shell_innet);

DROP TABLE IF EXISTS conns;
CREATE TABLE IF NOT EXISTS conns (
    uid          text         PRIMARY KEY,
    host         text         NOT NULL DEFAULT '',
    shell_ip     text         NOT NULL DEFAULT '',
    online_time  text         NOT NULL DEFAULT '',
    area         text         NOT NULL DEFAULT '',
    created_at   timestamptz  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_conns_uid      ON conns (uid);
CREATE INDEX IF NOT EXISTS idx_conns_shell_ip ON conns (shell_ip);
CREATE INDEX IF NOT EXISTS idx_conns_host     ON conns (host);

DROP TABLE IF EXISTS windows_clients;
CREATE TABLE IF NOT EXISTS windows_clients (
    uid             text         PRIMARY KEY,
    username        text         NOT NULL DEFAULT '',
    host            text         NOT NULL DEFAULT '',
    os              text         NOT NULL DEFAULT '',
    version         text         NOT NULL DEFAULT '',
    delay           integer      NOT NULL DEFAULT 0,
    jitter          integer      NOT NULL DEFAULT 0,
    executable      text         NOT NULL DEFAULT '',
    online_time     text         NOT NULL DEFAULT '',
    check_time      text         NOT NULL DEFAULT '',
    external_ip     text         NOT NULL DEFAULT '',
    local_ip        text         NOT NULL DEFAULT '',
    current_dir     text         NOT NULL DEFAULT '',
    server          text         NOT NULL DEFAULT '',
    proto           text         NOT NULL DEFAULT '',
    remarks         text         NOT NULL DEFAULT '',
    mac_addresses   text         NOT NULL DEFAULT '',
    cpu_info        text         NOT NULL DEFAULT '',
    antivirus       text         NOT NULL DEFAULT '',
    browsers        text         NOT NULL DEFAULT '',
    chat_apps       text         NOT NULL DEFAULT '',
    memory_info     text         NOT NULL DEFAULT '',
    system_type     text         NOT NULL DEFAULT '',
    architecture    text         NOT NULL DEFAULT '',
    plugin_parameter text        NOT NULL DEFAULT '',
    area            text         NOT NULL DEFAULT '',
    created_at      timestamptz  NOT NULL DEFAULT now(),
    updated_at      timestamptz  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_wc_username ON windows_clients (username);
CREATE INDEX IF NOT EXISTS idx_wc_os       ON windows_clients (os);
CREATE INDEX IF NOT EXISTS idx_wc_server   ON windows_clients (server);
CREATE INDEX IF NOT EXISTS idx_wc_host     ON windows_clients (host);

DROP TABLE IF EXISTS clients;
CREATE TABLE IF NOT EXISTS clients (
    uid             text         PRIMARY KEY,
    username        text         NOT NULL DEFAULT '',
    host            text         NOT NULL DEFAULT '',
    os              text         NOT NULL DEFAULT '',
    version         text         NOT NULL DEFAULT '',
    delay           integer      NOT NULL DEFAULT 0,
    jitter          integer      NOT NULL DEFAULT 0,
    executable      text         NOT NULL DEFAULT '',
    online_time     text         NOT NULL DEFAULT '',
    check_time      text         NOT NULL DEFAULT '',
    external_ip     text         NOT NULL DEFAULT '',
    local_ip        text         NOT NULL DEFAULT '',
    current_dir     text         NOT NULL DEFAULT '',
    server          text         NOT NULL DEFAULT '',
    proto           text         NOT NULL DEFAULT '',
    remarks         text         NOT NULL DEFAULT '',
    area            text         NOT NULL DEFAULT '',
    created_at      timestamptz  NOT NULL DEFAULT now(),
    updated_at      timestamptz  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_clients_username ON clients (username);
CREATE INDEX IF NOT EXISTS idx_clients_os       ON clients (os);
CREATE INDEX IF NOT EXISTS idx_clients_server   ON clients (server);
CREATE INDEX IF NOT EXISTS idx_clients_host     ON clients (host);

DROP TABLE IF EXISTS plugins;
CREATE TABLE IF NOT EXISTS plugins (
    id              bigserial,
    remark          text         NOT NULL DEFAULT '',
    code_word       text         NOT NULL DEFAULT '',
    code            text         NOT NULL DEFAULT '',
    os              text         NOT NULL DEFAULT '',
    parameter       text[]       NOT NULL DEFAULT '{}',
    parameter_desc  text[]       NOT NULL DEFAULT '{}',
    created_at      timestamptz  NOT NULL DEFAULT now(),
    updated_at      timestamptz  NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_plugins_os        ON plugins (os);
CREATE INDEX IF NOT EXISTS idx_plugins_code_word ON plugins (code_word);

CREATE TABLE IF NOT EXISTS loot (
    uid         text PRIMARY KEY,
    host        text NOT NULL DEFAULT '',
    files       jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_loot_host ON loot (host);

DROP TABLE IF EXISTS servers;
CREATE TABLE IF NOT EXISTS servers (
    port            text         NOT NULL,
    remark          text         NOT NULL DEFAULT '',
    uid             text         NOT NULL DEFAULT '',
    hostname        text         NOT NULL DEFAULT '',
    username        text         NOT NULL DEFAULT '',
    protocol        text         NOT NULL DEFAULT '',
    path            text         NOT NULL DEFAULT '',
    conn_path       text         NOT NULL DEFAULT '',
    msg_path        text         NOT NULL DEFAULT '',
    switch_path     text         NOT NULL DEFAULT '',
    download_path   text         NOT NULL DEFAULT '',
    result_path     text         NOT NULL DEFAULT '',
    net_path        text         NOT NULL DEFAULT '',
    info_path       text         NOT NULL DEFAULT '',
    upload_path     text         NOT NULL DEFAULT '',
    list_path       text         NOT NULL DEFAULT '',
    option_path     text         NOT NULL DEFAULT '',
    cert_path       text         NOT NULL DEFAULT '',
    key_path        text         NOT NULL DEFAULT '',
    key_part        text         NOT NULL DEFAULT '',
    filekey         text         NOT NULL DEFAULT '',
    windows_pro     text         NOT NULL DEFAULT '',
    base_rounds     text         NOT NULL DEFAULT '',
    response_head   text         NOT NULL DEFAULT '',
    created_at      timestamptz  NOT NULL DEFAULT now(),
    updated_at      timestamptz  NOT NULL DEFAULT now(),
    PRIMARY KEY (port, remark)
);
CREATE INDEX IF NOT EXISTS idx_servers_uid      ON servers (uid);
CREATE INDEX IF NOT EXISTS idx_servers_hostname ON servers (hostname);

CREATE TABLE IF NOT EXISTS server_logs (
    time        text NOT NULL DEFAULT '',
    message     text NOT NULL DEFAULT ''
);
"""

# 既有表只補缺欄位；不改動已存在欄位的型別、約束與資料。
# 主鍵約束僅在新建表的 CREATE TABLE 時建立，避免對既有資料做破壞性修改。
REQUIRED_COLUMNS = {
    "chats": {
        "chatid": "text", "username": "text NOT NULL DEFAULT ''",
        "message": "text NOT NULL DEFAULT ''", "type": "text NOT NULL DEFAULT ''",
        "time": "text NOT NULL DEFAULT ''", "created_at": "timestamptz NOT NULL DEFAULT now()",
    },
    "innets": {
        "uid": "text", "target": "text NOT NULL DEFAULT ''",
        "shell_innet": "text[] NOT NULL DEFAULT '{}'",
        "created_at": "timestamptz NOT NULL DEFAULT now()",
    },
    "conns": {
        "uid": "text", "host": "text NOT NULL DEFAULT ''",
        "shell_ip": "text NOT NULL DEFAULT ''", "online_time": "text NOT NULL DEFAULT ''",
        "area": "text NOT NULL DEFAULT ''", "created_at": "timestamptz NOT NULL DEFAULT now()",
    },
    "windows_clients": {
        "uid": "text", "username": "text NOT NULL DEFAULT ''", "host": "text NOT NULL DEFAULT ''",
        "os": "text NOT NULL DEFAULT ''", "version": "text NOT NULL DEFAULT ''",
        "delay": "integer NOT NULL DEFAULT 0", "jitter": "integer NOT NULL DEFAULT 0",
        "executable": "text NOT NULL DEFAULT ''", "online_time": "text NOT NULL DEFAULT ''",
        "check_time": "text NOT NULL DEFAULT ''", "external_ip": "text NOT NULL DEFAULT ''",
        "local_ip": "text NOT NULL DEFAULT ''", "current_dir": "text NOT NULL DEFAULT ''",
        "server": "text NOT NULL DEFAULT ''", "proto": "text NOT NULL DEFAULT ''",
        "remarks": "text NOT NULL DEFAULT ''", "mac_addresses": "text NOT NULL DEFAULT ''",
        "cpu_info": "text NOT NULL DEFAULT ''", "antivirus": "text NOT NULL DEFAULT ''",
        "browsers": "text NOT NULL DEFAULT ''", "chat_apps": "text NOT NULL DEFAULT ''",
        "memory_info": "text NOT NULL DEFAULT ''", "system_type": "text NOT NULL DEFAULT ''",
        "architecture": "text NOT NULL DEFAULT ''",
        "plugin_parameter": "text NOT NULL DEFAULT ''", "area": "text NOT NULL DEFAULT ''",
        "created_at": "timestamptz NOT NULL DEFAULT now()",
        "updated_at": "timestamptz NOT NULL DEFAULT now()",
    },
    "clients": {
        "uid": "text", "username": "text NOT NULL DEFAULT ''", "host": "text NOT NULL DEFAULT ''",
        "os": "text NOT NULL DEFAULT ''", "version": "text NOT NULL DEFAULT ''",
        "delay": "integer NOT NULL DEFAULT 0", "jitter": "integer NOT NULL DEFAULT 0",
        "executable": "text NOT NULL DEFAULT ''", "online_time": "text NOT NULL DEFAULT ''",
        "check_time": "text NOT NULL DEFAULT ''", "external_ip": "text NOT NULL DEFAULT ''",
        "local_ip": "text NOT NULL DEFAULT ''", "current_dir": "text NOT NULL DEFAULT ''",
        "server": "text NOT NULL DEFAULT ''", "proto": "text NOT NULL DEFAULT ''",
        "remarks": "text NOT NULL DEFAULT ''", "area": "text NOT NULL DEFAULT ''",
        "created_at": "timestamptz NOT NULL DEFAULT now()",
        "updated_at": "timestamptz NOT NULL DEFAULT now()",
    },
    "plugins": {
        "id": "bigserial", "remark": "text NOT NULL DEFAULT ''",
        "code_word": "text NOT NULL DEFAULT ''", "code": "text NOT NULL DEFAULT ''",
        "os": "text NOT NULL DEFAULT ''", "parameter": "text[] NOT NULL DEFAULT '{}'",
        "parameter_desc": "text[] NOT NULL DEFAULT '{}'",
        "created_at": "timestamptz NOT NULL DEFAULT now()",
        "updated_at": "timestamptz NOT NULL DEFAULT now()",
    },
    "loot": {
        "uid": "text", "host": "text NOT NULL DEFAULT ''",
        "files": "jsonb NOT NULL DEFAULT '[]'::jsonb",
        "created_at": "timestamptz NOT NULL DEFAULT now()",
        "updated_at": "timestamptz NOT NULL DEFAULT now()",
    },
    "servers": {
        "port": "text", "remark": "text NOT NULL DEFAULT ''", "uid": "text NOT NULL DEFAULT ''",
        "hostname": "text NOT NULL DEFAULT ''", "username": "text NOT NULL DEFAULT ''",
        "protocol": "text NOT NULL DEFAULT ''", "path": "text NOT NULL DEFAULT ''",
        "conn_path": "text NOT NULL DEFAULT ''", "msg_path": "text NOT NULL DEFAULT ''",
        "switch_path": "text NOT NULL DEFAULT ''", "download_path": "text NOT NULL DEFAULT ''",
        "result_path": "text NOT NULL DEFAULT ''", "net_path": "text NOT NULL DEFAULT ''",
        "info_path": "text NOT NULL DEFAULT ''", "upload_path": "text NOT NULL DEFAULT ''",
        "list_path": "text NOT NULL DEFAULT ''", "option_path": "text NOT NULL DEFAULT ''",
        "cert_path": "text NOT NULL DEFAULT ''", "key_path": "text NOT NULL DEFAULT ''",
        "key_part": "text NOT NULL DEFAULT ''", "filekey": "text NOT NULL DEFAULT ''",
        "windows_pro": "text NOT NULL DEFAULT ''", "base_rounds": "text NOT NULL DEFAULT ''",
        "response_head": "text NOT NULL DEFAULT ''",
        "created_at": "timestamptz NOT NULL DEFAULT now()",
        "updated_at": "timestamptz NOT NULL DEFAULT now()",
    },
    "server_logs": {
        "time": "text NOT NULL DEFAULT ''",
        "message": "text NOT NULL DEFAULT ''",
    },
}


_SCHEMA_NO_DROP = "\n".join(
    line for line in SCHEMA_SQL.splitlines()
    if not line.strip().upper().startswith("DROP TABLE")
)


def _schema_statements(prefix):
    """從 schema 文字中取指定類型的語句，避免執行 DROP。"""
    return tuple(
        statement.strip() + ";"
        for statement in _SCHEMA_NO_DROP.split(";")
        if statement.strip().upper().startswith(prefix)
    )


CREATE_TABLE_STATEMENTS = _schema_statements("CREATE TABLE")
CREATE_INDEX_STATEMENTS = _schema_statements("CREATE INDEX")

DEFAULTS = {
    "host": "127.0.0.1",
    "port": 5432,
    "database": "postgres",
    "maintenance_database": "postgres",  # 目標庫不存在時用它連入並建庫
    "user": "postgres",
    "password": "",
}

# 環境變量 -> 配置鍵
ENV_MAP = {
    "PGHOST": "host",
    "PGPORT": "port",
    "PGDATABASE": "database",
    "PGUSER": "user",
    "PGPASSWORD": "password",
}

POOL_MIN = int(os.environ.get("PG_POOL_MIN", "1"))
POOL_MAX = int(os.environ.get("PG_POOL_MAX", "8"))
POOL_TIMEOUT = float(os.environ.get("PG_POOL_TIMEOUT", "10"))   # 取連接最多等多久（秒）
CONN_TIMEOUT = int(os.environ.get("PGCONNECT_TIMEOUT", "5"))    # 建連接超時（秒）

log = logging.getLogger("pgsql")
if not log.handlers:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


def load_db_config(config_path=None):
    """讀取 config.json 的 pgsql 段，再用環境變量覆蓋。文件不存在不報錯。"""
    cfg = dict(DEFAULTS)

    path = Path(config_path) if config_path else CONFIG_FILE
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            log.warning("[*] failed to read config %s: %s", path, e)
            data = {}
        pg = data.get("pgsql") or {}
        for k in cfg:
            if pg.get(k) not in (None, ""):
                cfg[k] = pg[k]

    for env, key in ENV_MAP.items():
        val = os.environ.get(env)
        if val not in (None, ""):
            cfg[key] = val

    cfg["port"] = int(cfg["port"])
    return cfg


DB_CONFIG = load_db_config()

# =========================
# 連接池（懶加載，線程安全）
# =========================
_pool = None
_pool_lock = threading.Lock()


def build_conninfo(cfg=None, database=None):
    """拼 conninfo 字符串；關鍵字對形式，密碼裡的空格/引號也不用轉義。"""
    cfg = cfg or DB_CONFIG
    parts = {
        "host": cfg["host"],
        "port": cfg["port"],
        "dbname": database or cfg["database"],
        "user": cfg["user"],
        "password": cfg["password"],
        "connect_timeout": CONN_TIMEOUT,
        "application_name": "lain_operation",
    }
    return " ".join(f"{k}={v}" for k, v in parts.items() if v not in (None, ""))


def ensure_database(cfg=None):
    """目標資料庫不存在時，從 maintenance_database 連入並建立它。"""
    cfg = cfg or DB_CONFIG
    database = str(cfg.get("database") or "").strip()
    maintenance_database = str(cfg.get("maintenance_database") or "postgres").strip()
    if not database:
        raise ValueError("pgsql database must not be empty")
    if database == maintenance_database:
        # 目標庫就是 postgres 時，改從系統 template1 連入，才能在 postgres
        # 被手動刪除後仍有一個庫可用於 CREATE DATABASE。
        maintenance_database = "template1"

    conninfo = build_conninfo(cfg, database=maintenance_database)
    with psycopg.connect(conninfo, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("select 1 from pg_database where datname = %s", (database,))
            if cur.fetchone():
                return False
            try:
                cur.execute(sql.SQL("create database {}").format(sql.Identifier(database)))
            except psycopg.errors.DuplicateDatabase:
                # 多個進程同時初始化時，另一個已先建好即可。
                return False
    log.info("[*] created PostgreSQL database: %s", database)
    return True


def get_pool():
    """返回全局連接池，首次調用時創建。"""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                ensure_database()
                _pool = ConnectionPool(
                    conninfo=build_conninfo(),
                    min_size=POOL_MIN,
                    max_size=POOL_MAX,
                    timeout=POOL_TIMEOUT,
                    kwargs={"row_factory": dict_row},
                    open=False,
                )
                _pool.open(wait=True, timeout=CONN_TIMEOUT + 5)
    return _pool


def close_pool():
    """關閉連接池（進程退出時自動調用）。"""
    global _pool
    with _pool_lock:
        if _pool is not None:
            _pool.close()
            _pool = None
            log.info("[*] PG pool closed")


atexit.register(close_pool)


# =========================
# 基礎操作
# =========================
@contextmanager
def get_conn():
    """借一條連接，退出時自動 commit / 異常 rollback / 歸還連接池。"""
    pool = get_pool()
    with pool.connection() as conn:
        yield conn


@contextmanager
def transaction():
    """多語句原子操作，用法：
        with transaction() as cur:
            cur.execute(...)
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            yield cur


def query(sql_text, params=None):
    """查詢多行，返回 list[dict]。"""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql_text, params)
            return cur.fetchall()


def query_one(sql_text, params=None):
    """查詢單行，返回 dict 或 None。"""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql_text, params)
            return cur.fetchone()


def query_value(sql_text, params=None, default=None):
    """查詢單個標量（count / max / exists 之類）。"""
    row = query_one(sql_text, params)
    return next(iter(row.values())) if row else default


def execute(sql_text, params=None):
    """執行寫操作，返回受影響行數。"""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql_text, params)
            return cur.rowcount


def execute_returning(sql_text, params=None):
    """執行寫操作並返回 RETURNING 的第一行（dict）；沒有 RETURNING 時返回受影響行數。"""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql_text, params)
            if cur.description is None:       # 語句沒有 RETURNING
                return cur.rowcount
            return cur.fetchone()


def executemany(sql_text, seq_of_params):
    """批量執行，返回受影響行數。"""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.executemany(sql_text, seq_of_params)
            return cur.rowcount


# =========================
# 數據表初始化
# =========================
def existing_tables():
    """返回當前 schema 已存在的項目表。"""
    rows = query(
        """
        select table_name
        from information_schema.tables
        where table_schema = current_schema()
          and table_name = any(%s)
        """,
        (list(REQUIRED_TABLES),),
    )
    return {row["table_name"] for row in rows}


def existing_columns(table):
    """返回指定項目表已存在的列名。"""
    if table not in REQUIRED_COLUMNS:
        raise ValueError(f"unknown project table: {table}")
    rows = query(
        """
        select column_name
        from information_schema.columns
        where table_schema = current_schema() and table_name = %s
        """,
        (table,),
    )
    return {row["column_name"] for row in rows}


def init_schema():
    """
    非破壞式初始化項目資料表。

    缺表時只 CREATE TABLE；既有表缺列時只 ADD COLUMN；任何既有表、列與資料
    都不 DROP、不改型別、不重建。返回本次新建的表與補上的列。
    """
    current = existing_tables()
    created_tables = sorted(set(REQUIRED_TABLES) - current)

    if created_tables:
        log.warning("[*] missing tables: %s; creating only missing tables", ", ".join(created_tables))
        with get_conn() as conn:
            with conn.cursor() as cur:
                # 每條都是 CREATE TABLE IF NOT EXISTS，既有表不會被動到。
                for statement in CREATE_TABLE_STATEMENTS:
                    cur.execute(statement)

    added_columns = {}
    for table, required in REQUIRED_COLUMNS.items():
        current_columns = existing_columns(table)
        missing_columns = [column for column in required if column not in current_columns]
        if not missing_columns:
            continue

        with get_conn() as conn:
            with conn.cursor() as cur:
                for column in missing_columns:
                    statement = sql.SQL(
                        "ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}"
                    ).format(
                        table=sql.Identifier(table),
                        column=sql.Identifier(column),
                        definition=sql.SQL(required[column]),
                    )
                    cur.execute(statement)
        added_columns[table] = missing_columns

    # 新建表或補列後，補齊 schema 中的索引；IF NOT EXISTS 不會重建既有索引。
    if created_tables or added_columns:
        with get_conn() as conn:
            with conn.cursor() as cur:
                for statement in CREATE_INDEX_STATEMENTS:
                    cur.execute(statement)

    tables = sorted(set(REQUIRED_TABLES))
    return {
        "initialized": True,
        "recreated": False,
        "missing": created_tables,       # 舊調用方兼容欄位
        "created_tables": created_tables,
        "added_columns": added_columns,
        "tables": tables,
    }


def reset_runtime_tables() -> None:
    """每次程序啟動時清空連接和服務器日志快照。"""
    with transaction() as cur:
        cur.execute("TRUNCATE TABLE conns, server_logs")


# =========================
# 按字典整行 upsert（表名/列名走 Identifier，防注入）
# =========================
def upsert(table, row, conflict_cols, update_cols=None, touch_updated_at=True):
    """
    INSERT ... ON CONFLICT DO UPDATE，行用 dict 表示。

    例：
        upsert("clients", {"uid": "U1", "host": "h1", "delay": 30}, ["uid"])
    """
    if not row:
        raise ValueError("row must not be empty")

    cols = list(row.keys())
    vals = [row[c] for c in cols]
    conflict_cols = list(conflict_cols)

    if update_cols is None:
        update_cols = [c for c in cols if c not in conflict_cols]
    update_cols = [c for c in update_cols if c not in conflict_cols]

    stmt = sql.SQL("insert into {tbl} ({cols}) values ({ph}) on conflict ({cfl}) ").format(
        tbl=sql.Identifier(table),
        cols=sql.SQL(", ").join(map(sql.Identifier, cols)),
        ph=sql.SQL(", ").join(sql.Placeholder() * len(cols)),
        cfl=sql.SQL(", ").join(map(sql.Identifier, conflict_cols)),
    )

    if update_cols:
        assigns = [
            sql.SQL("{c} = excluded.{c}").format(c=sql.Identifier(c))
            for c in update_cols
        ]
        if touch_updated_at and "updated_at" in _table_columns(table):
            assigns.append(sql.SQL("updated_at = now()"))
        stmt = stmt + sql.SQL("do update set ") + sql.SQL(", ").join(assigns)
    else:
        stmt = stmt + sql.SQL("do nothing")

    return execute_returning(stmt + sql.SQL(" returning *"), vals)


_col_cache = {}
_col_cache_lock = threading.Lock()


def _table_columns(table):
    """取表的列名集合，帶緩存。"""
    with _col_cache_lock:
        if table in _col_cache:
            return _col_cache[table]
    rows = query(
        "select column_name from information_schema.columns "
        "where table_schema = current_schema() and table_name = %s",
        (table,),
    )
    cols = {r["column_name"] for r in rows}
    with _col_cache_lock:
        _col_cache[table] = cols
    return cols


# =========================
# 自檢
# =========================
def health():
    """連通性自檢，返回 dict。"""
    row = query_one("""
        select version() as version,
               current_database() as database,
               current_user as username,
               inet_server_addr()::text as server_addr,
               inet_server_port() as server_port,
               now() as server_time
    """)
    row["version"] = (row["version"] or "").split(",")[0]
    return row


def list_tables():
    rows = query("""
        select c.relname as table_name, c.reltuples::bigint as est_rows
        from pg_class c
        join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = current_schema() and c.relkind = 'r'
        order by 1
    """)
    return rows


if __name__ == "__main__":
    try:
        print("connection params:", {k: ("***" if k == "password" else v)
                        for k, v in DB_CONFIG.items()})
        info = health()
        print(f"[OK] {info['version']}")
        print(f"     db={info['database']} user={info['username']} "
              f"server={info['server_addr']}:{info['server_port']} time={info['server_time']}")
        print("     tables:")
        for t in list_tables():
            n = t["est_rows"]
            print(f"       - {t['table_name']}" + (f" (~{n} rows)" if n >= 0 else " (not analyzed)"))
    except Exception as e:
        print(f"[FAIL] {type(e).__name__}: {e}")
        raise
    finally:
        close_pool()
