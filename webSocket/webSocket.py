#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

import atexit
import ipaddress
import json
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from typing import Callable, Dict, List, Optional

import websocket

_BASE_DIR = Path(__file__).resolve().parent.parent
_CONFIG_FILE = _BASE_DIR / "config.json"
COOKIE_FILE = _BASE_DIR / "cookies.txt"        # 登錄態存這裡，下次復用
GEOIP_FILE = _BASE_DIR / "GeoLite2-City.mmdb"

# 直接 python webSocket/webSocket.py 時，sys.path[0] 是 webSocket/，補上專案根目錄
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

_geo_reader = None
_geo_reader_lock = threading.Lock()
_message_listeners = []
_message_listeners_lock = threading.RLock()
_persistence_executor = ThreadPoolExecutor(
    max_workers=1,
    thread_name_prefix="ws-persist",
)
_live_agents: Dict[str, dict] = {}
_live_agents_lock = threading.RLock()
_live_agent_snapshot_paths = set()


def _agent_value(row: dict, *names: str) -> str:
    for name in names:
        value = row.get(name)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _update_live_agents(path: str, rows: List[dict]) -> None:
    """Maintain a process-local snapshot of the latest live agent pushes."""
    if path in {"agentList", "winAgentList"}:
        with _live_agents_lock:
            _live_agent_snapshot_paths.add(path)
            if path == "agentList":
                for key in [key for key, row in _live_agents.items()
                            if row.get("source") == "agentList"]:
                    _live_agents.pop(key, None)
            else:
                for key in [key for key, row in _live_agents.items()
                            if row.get("source") == "winAgentList"]:
                    _live_agents.pop(key, None)
    with _live_agents_lock:
        source = "winAgentList" if path in {"winAgentList", "updateWinIndex"} else "agentList"
        for row in rows:
            uid = _agent_value(row, "uid", "Uid", "UID")
            if not uid:
                continue
            key = f"{source}:{uid}"
            item = dict(_live_agents.get(key, {}))
            item.update(row)
            item["uid"] = uid
            item["source"] = source
            _live_agents[key] = item


def live_agents() -> List[dict]:
    """Return the latest agentList/winAgentList snapshot from this connection."""
    with _live_agents_lock:
        return [dict(row) for row in _live_agents.values()]


def live_agent_snapshot_ready() -> bool:
    with _live_agents_lock:
        return bool(_live_agent_snapshot_paths)


def clear_live_agents() -> None:
    with _live_agents_lock:
        _live_agents.clear()
        _live_agent_snapshot_paths.clear()


def _geo_reader_instance():
    """懶加載 GeoIP reader，避免每條消息重開 120 MB 數據庫。"""
    global _geo_reader
    if _geo_reader is None:
        with _geo_reader_lock:
            if _geo_reader is None:
                import geoip2.database
                _geo_reader = geoip2.database.Reader(str(GEOIP_FILE))
    return _geo_reader


def _geo_name(value) -> str:
    names = getattr(value, "names", {}) or {}
    if isinstance(names, dict):
        return names.get("zh-CN") or names.get("en") or ""
    return getattr(value, "name", "") or ""


def _lookup_area(shell_ip) -> str:
    """按出口 IP 返回「国家 / 省州 / 城市」。"""
    if shell_ip in (None, ""):
        return ""

    ip = str(shell_ip).strip()
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ""
    if not address.is_global or not GEOIP_FILE.is_file():
        return ""

    try:
        result = _geo_reader_instance().city(ip)
    except Exception:
        return ""

    country = _geo_name(result.country)
    region = _geo_name(result.subdivisions.most_specific)
    city = _geo_name(result.city)
    return " / ".join(part for part in (country, region, city) if part)


def _decode_json_value(value):
    """把可能多次編碼的 JSON 字符串解開。"""
    while isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            break
        if decoded == value:
            break
        value = decoded
    return value


def _listen_items(message: dict) -> List[dict]:
    """按前端規則解包 listen/updateListen 的 data。"""
    if not isinstance(message, dict):
        return []

    value = _decode_json_value(message.get("data"))
    wrapper_uid = ""
    for uid_name in ("uid", "Uid", "UID"):
        if message.get(uid_name) not in (None, ""):
            wrapper_uid = str(message[uid_name]).strip()
            break
    while isinstance(value, dict):
        if not wrapper_uid:
            for uid_name in ("uid", "Uid", "UID"):
                if value.get(uid_name) not in (None, ""):
                    wrapper_uid = str(value[uid_name]).strip()
                    break
        if "data" in value:
            value = _decode_json_value(value["data"])
            continue
        if isinstance(value.get("conns"), list):
            value = value["conns"]
        elif isinstance(value.get("Conns"), list):
            value = value["Conns"]
        break

    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []

    items = []
    for item in value:
        if not isinstance(item, dict):
            continue
        item = dict(item)
        nested = _decode_json_value(item.get("data"))
        if isinstance(nested, dict) and not any(
            name in item for name in ("host", "Host", "shell_ip", "shellIp", "online_time", "onlineTime")
        ):
            item.pop("data", None)
            item.update(nested)
        item_uid = next(
            (item.get(name) for name in ("uid", "Uid", "UID")
             if item.get(name) not in (None, "")),
            "",
        )
        if wrapper_uid and not item_uid:
            item["uid"] = wrapper_uid
        items.append(item)
    return items


def _agent_items(message: dict) -> List[dict]:
    """按 agentList/updateIndex 的前端協議解包代理數據。"""
    if not isinstance(message, dict):
        return []

    value = _decode_json_value(message.get("data"))
    wrapper_uid = ""
    for uid_name in ("uid", "Uid", "UID"):
        if message.get(uid_name) not in (None, ""):
            wrapper_uid = str(message[uid_name]).strip()
            break

    while isinstance(value, dict):
        if not wrapper_uid:
            for uid_name in ("uid", "Uid", "UID"):
                if value.get(uid_name) not in (None, ""):
                    wrapper_uid = str(value[uid_name]).strip()
                    break
        if "data" not in value:
            break
        value = _decode_json_value(value["data"])

    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []

    rows = []
    for item in value:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        nested = _decode_json_value(row.get("data"))
        if isinstance(nested, dict):
            # 增量推送可能保留 uid 外層，再把字段放在 data 內。
            row.pop("data", None)
            nested.update(row)
            row = nested
        if wrapper_uid and not any(
            row.get(name) not in (None, "") for name in ("uid", "Uid", "UID")
        ):
            row["uid"] = wrapper_uid
        rows.append(row)
    return rows


def _chat_items(message: dict) -> List[dict]:
    """按 chat/updateChat 的協議解包聊天數據。"""
    if not isinstance(message, dict):
        return []

    value = _decode_json_value(message.get("data"))
    while isinstance(value, dict) and "data" in value and "chatid" not in value:
        value = _decode_json_value(value["data"])

    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def _chat_delete_payload(message: dict) -> dict:
    """取 send_deleteChat/deleteChat 的刪除回應內容。"""
    if not isinstance(message, dict):
        return {}
    data = _decode_json_value(message.get("data"))
    if isinstance(data, dict):
        return data
    return message


def _persist_chat_message(message) -> None:
    """轉交給 chat.py，集中處理聊天協議和 PostgreSQL 同步。"""
    try:
        from webSocket.chat import persist_server_message
        persist_server_message(message)
    except Exception as e:
        # Database outages must not terminate the WebSocket receive loop.
        print(f"[database sync error] {type(e).__name__}: {e}")


def _persist_agent_message(message) -> None:
    """收到代理全量/增量推送後同步到對應代理表。"""
    if not isinstance(message, dict):
        return

    path = message.get("path")
    if path not in {"agentList", "updateIndex", "winAgentList", "updateWinIndex"}:
        return

    try:
        rows = _agent_items(message)
        _update_live_agents(path, rows)
        if path == "agentList":
            from pgsql.clients import save_clients
            save_clients(rows)
        elif path == "updateIndex":
            from pgsql.clients import merge_clients
            merge_clients(rows)
        elif path == "winAgentList":
            from pgsql.windows_clients import save_windows_clients
            save_windows_clients(rows)
        else:
            from pgsql.windows_clients import merge_windows_clients
            merge_windows_clients(rows)
    except Exception as e:
        print(f"[database sync error] {type(e).__name__}: {e}")


def _persist_log_message(message) -> None:
    """收到 log/updatelog 後同步到 server_logs 表。"""
    if not isinstance(message, dict) or message.get("path") not in {"log", "updatelog"}:
        return

    try:
        from webSocket.log import persist_server_message
        persist_server_message(message)
    except Exception as e:
        print(f"[database sync error] {type(e).__name__}: {e}")


def _persist_server_message(message) -> None:
    """收到 server/updateServer 後同步到 servers 表。"""
    if not isinstance(message, dict) or message.get("path") not in {"server", "updateServer"}:
        return
    try:
        from webSocket.server import persist_server_message
        persist_server_message(message)
    except Exception as e:
        print(f"[database sync error] {type(e).__name__}: {e}")


def _persist_loot_message(message) -> None:
    if not isinstance(message, dict) or message.get("path") not in {"loot", "updateLoot", "send_delloot"}:
        return
    try:
        from webSocket.loot import persist_server_message
        persist_server_message(message)
    except Exception as e:
        print(f"[database sync error] {type(e).__name__}: {e}")


def _persist_plugin_message(message) -> None:
    if not isinstance(message, dict) or message.get("path") not in {
        "PluginList", "updatePlugin", "send_delPlugin"
    }:
        return
    try:
        from webSocket.plugin import persist_server_message
        persist_server_message(message)
    except Exception as e:
        print(f"[database sync error] {type(e).__name__}: {e}")


def _persist_received_message(message) -> None:
    """Persist one frame off the receive thread and isolate every sink."""
    for handler in (
        _persist_agent_message,
        _persist_listen_message,
        _persist_chat_message,
        _persist_log_message,
        _persist_server_message,
        _persist_loot_message,
        _persist_plugin_message,
    ):
        try:
            handler(message)
        except Exception as e:
            print(f"[database sync error] {type(e).__name__}: {e}")


def _connection_fields(item: dict, *, partial: bool) -> dict:
    """將服務端字段轉成 conns.py 的字段名。"""
    aliases = {
        "uid": ("uid", "Uid", "UID"),
        "host": ("host", "Host"),
        "shell_ip": ("shell_ip", "shellIp", "ShellIp"),
        "online_time": ("online_time", "onlineTime", "OnlineTime"),
        "area": ("area", "Area"),
    }
    result = {}
    for field, names in aliases.items():
        for name in names:
            if name in item:
                result[field] = item[name]
                break

    if not result.get("uid"):
        return {}

    if result.get("shell_ip"):
        area = _lookup_area(result["shell_ip"])
        if area:
            result["area"] = area

    if not partial:
        result.setdefault("host", "")
        result.setdefault("shell_ip", "")
        result.setdefault("online_time", "")
        result.setdefault("area", "")
    return result


def _persist_listen_message(message) -> None:
    """收到 listen/updateListen 後同步到 conns 表。"""
    if not isinstance(message, dict):
        return

    path = message.get("path")
    if path not in {"listen", "updateListen"}:
        return

    try:
        items = _listen_items(message)
        if path == "listen":
            rows = [_connection_fields(item, partial=False) for item in items]
            rows = [row for row in rows if row]
            from pgsql.conns import replace_conns
            replace_conns(rows)
            return

        rows = [_connection_fields(item, partial=True) for item in items]
        rows = [row for row in rows if row]
        rows = list({row["uid"]: row for row in rows}.values())
        if rows:
            from pgsql.conns import merge_conns
            merge_conns(rows)
    except Exception as e:
        print(f"[database sync error] {type(e).__name__}: {e}")


# =========================
# 單條連接
# =========================
class TerminalClient:
    """只管連接本身：發送、接收、等待、關閉。"""

    def __init__(self, url: str = "", *,
                 headers: Optional[dict] = None,
                 cookie: str = "",
                 proxy: str = "",
                 ssl_verify: bool = False,
                 buffer: int = 500):
        self.url = url
        self.headers = dict(headers or {})
        self.cookie = cookie
        self.proxy = proxy or ""
        self.ssl_verify = ssl_verify

        self.ws = None
        self.messages: deque = deque(maxlen=buffer)
        self.binary_frames: deque = deque(maxlen=buffer)
        self.binary_received = 0
        self.on_message: Optional[Callable[[object], None]] = None

        self._thread: Optional[threading.Thread] = None
        self._closed = threading.Event()
        self._shutdown = threading.Event()
        self._cond = threading.Condition()
        self._lock = threading.Lock()
        self._connect_lock = threading.RLock()

        self.connected_at = ""
        self.last_error = ""
        self.sent = 0
        self.received = 0

    # ---------- 狀態 ----------
    @property
    def connected(self) -> bool:
        return bool(self.ws is not None and getattr(self.ws, "connected", False)
                    and not self._closed.is_set()
                    and not self._shutdown.is_set())

    # ---------- 連接 ----------
    def _connect_kwargs(self) -> dict:
        kwargs = {"enable_multithread": True}
        if self.proxy:
            host, _, port = self.proxy.rpartition(":")
            kwargs["http_proxy_host"] = host
            kwargs["http_proxy_port"] = int(port)
            kwargs["proxy_type"] = "http"
        if self.url.lower().startswith("wss://") and not self.ssl_verify:
            kwargs["sslopt"] = {"cert_reqs": 0, "check_hostname": False}
        header_lines = [f"{k}: {v}" for k, v in self.headers.items()]
        if self.cookie:
            header_lines.append(f"Cookie: {self.cookie}")
        if header_lines:
            kwargs["header"] = header_lines
        return kwargs

    def connect(self, timeout: int = 20) -> "TerminalClient":
        if not self.url:
            raise RuntimeError("WebSocket url is empty")

        with self._connect_lock:
            self._shutdown.clear()
            old_ws = self.ws
            old_thread = self._thread
            self._closed.set()
            if old_ws is not None:
                try:
                    old_ws.close()
                except Exception:
                    pass
            if old_thread is not None and old_thread.is_alive() and old_thread is not threading.current_thread():
                old_thread.join(timeout=min(5, max(1, timeout)))

            self._closed.clear()
            ws = websocket.create_connection(
                self.url, timeout=timeout, **self._connect_kwargs())
            self.ws = ws
            self.connected_at = datetime.now().isoformat(timespec="seconds")
            self.last_error = ""
            self._thread = threading.Thread(
                target=self._listen, args=(ws,), name="ws-listen", daemon=True
            )
            self._thread.start()
        return self

    # ---------- 收 ----------
    def _listen(self, ws=None) -> None:
        ws = ws or self.ws
        if ws is None:
            return
        while not self._closed.is_set() and self.ws is ws:
            try:
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                # 握手超時參數也會套用到 recv；閒置時不能退出監聽線程。
                continue
            except Exception as e:
                if not self._closed.is_set():
                    self.last_error = f"{type(e).__name__}: {e}"
                break

            if raw in (None, ""):
                break

            if isinstance(raw, (bytes, bytearray, memoryview)):
                with self._cond:
                    self.binary_frames.append(bytes(raw))
                    self.binary_received += 1
                    self.received += 1
                    self._cond.notify_all()
                continue

            try:
                msg = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                msg = raw

            with self._cond:
                self.messages.append(msg)
                self.received += 1
                self._cond.notify_all()

            try:
                _persistence_executor.submit(_persist_received_message, msg)
            except Exception as e:
                print(f"[database sync error] {type(e).__name__}: {e}")

            if self.on_message is not None:
                try:
                    self.on_message(msg)
                except Exception as e:
                    print(f"[on_message error] {type(e).__name__}: {e}")

            with _message_listeners_lock:
                listeners = list(_message_listeners)
            for listener in listeners:
                try:
                    listener(msg)
                except Exception as e:
                    print(f"[message listener error] {type(e).__name__}: {e}")

        if self.ws is ws:
            self._closed.set()
        with self._cond:
            self._cond.notify_all()

    # ---------- 發 ----------
    def send_path(self, path: str, body: Optional[dict] = None) -> None:
        payload = json.dumps({"path": path, "body": body or {}}, ensure_ascii=False)
        with self._connect_lock:
            ws = self.ws
            if (ws is None or not getattr(ws, "connected", False)
                    or self._closed.is_set() or self._shutdown.is_set()):
                raise RuntimeError("WebSocket not connected")
            with self._lock:
                ws.send(payload)
                self.sent += 1

    def send_raw(self, text: str) -> None:
        """發原始文本（不想用 {path, body} 格式時）。"""
        with self._connect_lock:
            ws = self.ws
            if (ws is None or not getattr(ws, "connected", False)
                    or self._closed.is_set() or self._shutdown.is_set()):
                raise RuntimeError("WebSocket not connected")
            with self._lock:
                ws.send(text)
                self.sent += 1

    def send_binary(self, payload: bytes) -> None:
        """發送文件二進制幀。"""
        if not isinstance(payload, (bytes, bytearray, memoryview)):
            raise TypeError("binary payload must be bytes-like")
        with self._connect_lock:
            ws = self.ws
            if (ws is None or not getattr(ws, "connected", False)
                    or self._closed.is_set() or self._shutdown.is_set()):
                raise RuntimeError("WebSocket not connected")
            with self._lock:
                ws.send_binary(bytes(payload))
                self.sent += 1

    # ---------- 等 ----------
    def wait_for(self, path: Optional[str] = None, timeout: int = 30,
                 predicate: Optional[Callable[[object], bool]] = None,
                 since: int = 0):
        """
        等一條消息。path=None 表示任意消息；predicate 自定義判斷。
        先查緩衝再阻塞等待，超時返回 None。
        """
        deadline = time.time() + max(0, timeout)

        def hit(msg) -> bool:
            if predicate is not None:
                return bool(predicate(msg))
            if path is None:
                return True
            return isinstance(msg, dict) and msg.get("path") == path

        with self._cond:
            while True:
                # ``since`` is an absolute received-message count.  Using the
                # deque length here breaks once the bounded buffer evicts old
                # messages: len(messages) stays at maxlen forever.
                buffered = list(self.messages)
                oldest_count = self.received - len(buffered)
                start = max(0, since - oldest_count)
                for msg in buffered[start:]:
                    if hit(msg):
                        return msg

                remain = deadline - time.time()
                if remain <= 0 or self._closed.is_set():
                    return None
                self._cond.wait(min(remain, 0.5))

    def wait_for_binary(self, since: int = 0, timeout: int = 65):
        """Wait for the next binary frame after ``since``."""
        deadline = time.time() + max(0, timeout)
        with self._cond:
            while True:
                oldest = self.binary_received - len(self.binary_frames)
                if since < self.binary_received:
                    if since < oldest:
                        return None
                    return list(self.binary_frames)[since - oldest]
                remain = deadline - time.time()
                if remain <= 0 or self._closed.is_set():
                    return None
                self._cond.wait(min(remain, 0.5))

    def clear_messages(self) -> None:
        with self._cond:
            self.messages.clear()

    # ---------- 關 ----------
    def close(self, timeout: int = 5) -> None:
        self._shutdown.set()
        self._closed.set()
        with self._cond:
            self._cond.notify_all()

        ws = self.ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self.ws = None

    # ---------- 快照 ----------
    def state(self) -> dict:
        return {
            "connected": self.connected,
            "url": self.url,
            "connected_at": self.connected_at,
            "last_error": self.last_error,
            "sent": self.sent,
            "received": self.received,
            "buffered": len(self.messages),
            "proxy": self.proxy or "",
        }

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# =========================
# 模組級單例：整個進程一份連接
# =========================
_client: Optional[TerminalClient] = None
_client_lock = threading.Lock()
_reconnect_supervisor = None
_reconnect_supervisor_lock = threading.Lock()


class TeamServerReconnectSupervisor:
    """Keep the shared TeamServer connection alive with bounded backoff."""

    def __init__(self, config: Optional[dict] = None, *,
                 initial_delay: float = 1.0, max_delay: float = 30.0,
                 check_interval: float = 1.0):
        self.config = dict(config) if config is not None else None
        self.initial_delay = max(0.05, float(initial_delay))
        self.max_delay = max(self.initial_delay, float(max_delay))
        self.check_interval = max(0.05, float(check_interval))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> "TeamServerReconnectSupervisor":
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="teamserver-reconnect", daemon=True
        )
        self._thread.start()
        return self

    def _run(self) -> None:
        delay = self.initial_delay
        while not self._stop.wait(self.check_interval):
            if is_connected():
                delay = self.initial_delay
                continue
            if self._stop.wait(delay):
                return
            try:
                if start_teamserver_listener(self.config, start_supervisor=False):
                    print("[+] TeamServer WebSocket reconnected", flush=True)
                    delay = self.initial_delay
                else:
                    delay = min(self.max_delay, delay * 2)
            except Exception as exc:
                print(f"[!] TeamServer reconnect failed: {type(exc).__name__}", flush=True)
                delay = min(self.max_delay, delay * 2)

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)


def start_reconnect_supervisor(config: Optional[dict] = None) -> TeamServerReconnectSupervisor:
    global _reconnect_supervisor
    with _reconnect_supervisor_lock:
        if _reconnect_supervisor is None:
            _reconnect_supervisor = TeamServerReconnectSupervisor(config).start()
        elif config is not None:
            _reconnect_supervisor.config = dict(config)
        return _reconnect_supervisor


def stop_reconnect_supervisor() -> None:
    global _reconnect_supervisor
    with _reconnect_supervisor_lock:
        supervisor = _reconnect_supervisor
        _reconnect_supervisor = None
    if supervisor is not None:
        supervisor.stop()


def _load_config() -> dict:
    if not _CONFIG_FILE.is_file():
        return {}
    try:
        return json.loads(_CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


# =========================
# 登錄 / cookie 管理（統一走 main.py 的 Login 和 main.session）
# =========================
def _main_module():
    """專案根目錄的 main.py（提供 session 和 Login）。"""
    try:
        import main
        return main
    except Exception as e:
        print(f"[!] cannot import main: {type(e).__name__}: {e}")
        return None


def http_session():
    m = _main_module()
    return m.session if m else None


def cookie_header() -> str:
    """當前 cookie 轉成 Cookie 頭。"""
    sess = http_session()
    if sess is None:
        return ""
    return "; ".join(f"{c.name}={c.value}" for c in sess.cookies)


def load_cookies() -> bool:
    """從 cookies.txt 讀回上次的登錄態。"""
    sess = http_session()
    if sess is None or not COOKIE_FILE.is_file():
        return False

    jar = MozillaCookieJar(str(COOKIE_FILE))
    try:
        jar.load(ignore_discard=True, ignore_expires=True)
    except Exception as e:
        print(f"[!] cookie file unreadable: {e}")
        return False

    sess.cookies.update(jar)
    return bool(sess.cookies)


def save_cookies() -> None:
    """登錄成功後落盤。"""
    sess = http_session()
    if sess is None:
        return

    jar = MozillaCookieJar(str(COOKIE_FILE))
    for c in sess.cookies:
        jar.set_cookie(c)
    try:
        jar.save(ignore_discard=True, ignore_expires=True)
        print(f"[*] cookies saved to {COOKIE_FILE.name}")
    except Exception as e:
        print(f"[!] save cookies failed: {e}")


def _proxies(cfg: dict):
    proxy = cfg.get("proxy", "")
    return {"http": f"http://{proxy}", "https": f"http://{proxy}"} if proxy else None


def probe_session(cfg=None, timeout: int = 10) -> bool:
    """
    拿現有 cookie 訪問一次面板路徑：
        200/3xx/400 -> 有效（400 = 缺 WebSocket 升級頭，說明已通過校驗）
        404         -> 失效
    """
    cfg = cfg or _load_config()
    sess = http_session()
    if sess is None or not sess.cookies:
        return False

    url = f"https://{cfg.get('main_server', '')}{cfg.get('main_server_path', '')}"
    try:
        resp = sess.get(url, proxies=_proxies(cfg), timeout=timeout,
                        allow_redirects=False)
    except Exception as e:
        print(f"[!] probe failed: {type(e).__name__}: {e}")
        return False

    print(f"[*] probe {url} -> HTTP {resp.status_code}")
    return resp.status_code != 404 and resp.status_code < 500


def login(cfg=None) -> bool:
    """直接調 main.Login，成功後把 cookie 存到 cookies.txt。"""
    cfg = cfg or _load_config()
    m = _main_module()
    if m is None:
        raise RuntimeError("main.py not importable, cannot login")

    m.session.cookies.clear()            # 丢掉旧 cookie，避免同名两条
    ok = bool(m.Login(cfg, _proxies(cfg)))
    if ok:
        save_cookies()
    return ok


def ensure_session(cfg=None, force: bool = False) -> bool:
    """讀 cookie -> 驗證；沒有或 404 就重新登錄。"""
    cfg = cfg or _load_config()
    sess = http_session()
    if sess is None:
        return False

    if not sess.cookies:
        load_cookies()

    if not force and probe_session(cfg):
        print("[+] existing cookie is valid")
        return True

    print("[*] no valid cookie, logging in...")
    return login(cfg)


def get_client() -> TerminalClient:
    """取全局連接對象（沒有就新建，但不連接）。"""
    global _client
    with _client_lock:
        if _client is None:
            _client = TerminalClient()
        return _client


def connect(config: Optional[dict] = None, *,
            url: Optional[str] = None,
            cookie: Optional[str] = None,
            proxy: Optional[str] = None,
            scheme: str = "wss",
            timeout: int = 20,
            ensure: bool = True,
            force_login: bool = False) -> dict:
    """保證登錄態後建立連接（阻塞到握手完成），返回狀態快照。"""
    cfg = config if config is not None else _load_config()
    host = cfg.get("main_server", "")
    path = cfg.get("main_server_path", "")

    if ensure and not ensure_session(cfg, force=force_login):
        raise RuntimeError("login failed, cannot connect")

    client = get_client()
    # A new WebSocket connection must not expose an agent snapshot from the
    # previous session as if those agents were still online.
    clear_live_agents()
    client.url = url or f"{cfg.get('ws_scheme') or scheme}://{host}{path}"
    client.headers = {
        "User-Agent": cfg.get("user_agent", "Mozilla/5.0"),
        "Origin": f"https://{host}",
    }
    client.cookie = cookie if cookie is not None else cookie_header()
    client.proxy = proxy if proxy is not None else cfg.get("proxy", "")

    try:
        client.connect(timeout=timeout)
    except Exception as e:
        client.last_error = f"{type(e).__name__}: {e}"
        raise
    return client.state()



def start_teamserver_listener(config: Optional[dict] = None, **kwargs) -> bool:
    """建立服務端連接，但不把服務端推送消息輸出到終端。"""
    start_supervisor = bool(kwargs.pop("start_supervisor", True))
    set_on_message(None)
    if is_connected():
        if start_supervisor:
            start_reconnect_supervisor(config)
        return True

    try:
        state_info = connect(config, **kwargs)
    except Exception as e:
        print(f"[!] teamserver listener connect failed: {type(e).__name__}: {e}")
        if start_supervisor:
            start_reconnect_supervisor(config)
        return False

    print(f"[+] teamserver listener connected: {state_info['url']}")
    if start_supervisor:
        start_reconnect_supervisor(config)
    return True


def send(path: str, body: Optional[dict] = None) -> None:
    """給服務端發 {path, body}。"""
    get_client().send_path(path, body or {})


def send_raw(text: str) -> None:
    get_client().send_raw(text)


def send_binary(payload: bytes) -> None:
    get_client().send_binary(payload)


def wait_for(path: Optional[str] = None, timeout: int = 30,
             predicate: Optional[Callable[[object], bool]] = None,
             since: int = 0):
    """等一條消息；超時返回 None。"""
    return get_client().wait_for(path, timeout=timeout,
                                 predicate=predicate, since=since)


def messages(limit: Optional[int] = None) -> List[object]:
    """收到過的消息（原始），limit 取最近 N 條。"""
    buf = list(get_client().messages)
    return buf[-limit:] if limit else buf


def message_count() -> int:
    """Return the absolute number of received frames, not deque length."""
    return get_client().received


def binary_frame_count() -> int:
    return get_client().binary_received


def wait_for_binary(since: int = 0, timeout: int = 65):
    return get_client().wait_for_binary(since=since, timeout=timeout)


def state() -> dict:
    return get_client().state()


def is_connected() -> bool:
    return get_client().connected


def wait_until_connected(timeout: float = 30.0) -> bool:
    """Wait for the current or supervisor-managed connection to become live."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while time.monotonic() < deadline:
        if is_connected():
            return True
        time.sleep(min(0.2, max(0.01, deadline - time.monotonic())))
    return is_connected()


def set_on_message(fn: Optional[Callable[[object], None]]) -> None:
    """註冊回調：每收到一條原始消息就調 fn(msg)。"""
    get_client().on_message = fn


def add_message_listener(fn: Callable[[object], None]) -> None:
    """Register a subscriber without replacing the existing callback."""
    if not callable(fn):
        raise TypeError("message listener must be callable")
    with _message_listeners_lock:
        if fn not in _message_listeners:
            _message_listeners.append(fn)


def remove_message_listener(fn: Callable[[object], None]) -> None:
    """Remove a previously registered message subscriber."""
    with _message_listeners_lock:
        if fn in _message_listeners:
            _message_listeners.remove(fn)


def clear_messages() -> None:
    get_client().clear_messages()


def close() -> None:
    """關閉連接（保留對象，state() 仍可查最後狀態）。"""
    stop_reconnect_supervisor()
    client = _client
    if client is not None:
        client.close()
    clear_live_agents()


atexit.register(close)


# =========================
# 自檢
# =========================
if __name__ == "__main__":
    import main

    cfg = main.load_config()
    print(f"[*] {cfg.get('main_server')}{cfg.get('main_server_path')}")
    print("[*] login:", main.Login(cfg, main.build_proxies(cfg.get("proxy", ""))))

    print("[*] connect:", connect(cfg))
    send("agentList", {})
    msg = wait_for("agentList", timeout=10)
    if msg:
        data = msg.get("data")
        rows = data.get("data") if isinstance(data, dict) else data
        print("[+] agentList:", len(rows) if isinstance(rows, list) else rows)
    else:
        print("[-] no agentList within 10s")

    print("[*] state:", state())
    close()
    print("[*] closed:", state()["connected"] if _client else "no client")
