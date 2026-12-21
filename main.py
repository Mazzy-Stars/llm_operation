#!/usr/bin/env python
# -*- coding: utf-8 -*-
import json
import random
import sys
from pathlib import Path

import requests
import urllib3

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"

# 全局 session：登錄後的 cookie 留在這裡，別的模組可以 from main import session
session = requests.Session()
session.verify = False
# 不吃系統/環境變數裡的代理（Windows 登錄檔那個 127.0.0.1:7897 會讓直連也走代理），
# 代理只認 config.json 的 proxy 欄位
session.trust_env = False
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# =========================
# 讀取配置文件
# =========================
def load_config(config_file=None):
    path = Path(config_file) if config_file else CONFIG_FILE
    if not path.is_file():
        raise FileNotFoundError(f"config file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# =========================
# 構造 requests 代理配置
# =========================
def build_proxies(proxy):
    if not proxy:
        return None

    return {
        "http": f"http://{proxy}",
        "https": f"http://{proxy}",
    }


# =========================
# 登錄服務器獲取操作 cookie
# =========================
def Login(config, proxies):
    login_url = f"https://{config['main_server']}{config['login_path']}"
    data = {
        "username": config["user"],
        "password": config["password"],
    }
    headers = {
        "User-Agent": config.get("user_agent", "Mozilla/5.0"),
        "Referer": config.get("referer", ""),
        "Accept": "*/*",
    }
    try:
        resp = session.post(
            login_url,
            data=data,              # 表單提交
            headers=headers,
            proxies=proxies,
            timeout=30,
            allow_redirects=True,
        )
        if resp.status_code != 200:
            raise Exception(f"login failed, HTTP {resp.status_code}")
        # 檢查是否拿到 cookie
        if not session.cookies:
            raise Exception("login ok but no cookie received")
        print("[+]  login ok, cookies stored in session")
        return True
    except Exception as e:
        print(f"[!]  login failed: {e}")
        return False


# =========================
# 隨機輸出 ASCII 藝術
# =========================
def print_random_ascii():
    """從 ascii/ascii.py 的 ascii 列表中隨機輸出一個。"""
    from ascii import ascii as ascii_values
    arts = getattr(ascii_values, "ascii", [])
    if isinstance(arts, str):
        arts = [arts]
    arts = [art for art in arts if isinstance(art, str) and art.strip()]
    if arts:
        print()
        print(random.choice(arts).strip("\n"))
        print()


# =========================
# 主程序入口：登錄 -> 選單
# =========================
def main() -> int:
    config = load_config()
    proxies = build_proxies(config.get("proxy", ""))

    print_random_ascii()
    print("                                                   137 41 7r4v3r53 cy83r5p4c3")
    print()
    print(f"[*]  server: {config.get('main_server', '')}{config.get('main_server_path', '')}")
    print(f"[*]  user  : {config.get('user', '')}")
    print(f"[*]  proxy : {config.get('proxy') or '(none)'}")

    # 啟動時檢查項目數據表；缺任意一張就由 pgsql.py 重建整套 schema。
    try:
        from pgsql.pgsql import init_schema, reset_runtime_tables

        schema = init_schema()
        reset_runtime_tables()
        print("[+]  PostgreSQL runtime tables reset (conns, server_logs)")
        if schema["recreated"]:
            missing = ", ".join(schema["missing"])
            print(f"[+]  PostgreSQL schema recreated (missing: {missing})")
        else:
            print(f"[+]  PostgreSQL schema ready ({len(schema['tables'])} tables)")
    except Exception as e:
        # 數據庫不是面板登錄的前置條件，初始化失敗時記錄並繼續啟動。
        print(f"[!]  PostgreSQL schema initialization failed: {type(e).__name__}: {e}")

    teamserver_login_ok = Login(config, proxies)
    if not teamserver_login_ok:
        print("[!] cannot log in to team server; continuing in offline mode")
        print("[!] AI, local PostgreSQL queries, and local file features remain available")
        print("[!] TeamServer operations will report that the connection is unavailable")
    else:
        # Start the chat subscriber before the terminal menu so it remains
        # active for the entire lifetime of `python main.py`.
        try:
            from webSocket import webSocket as ws
            if ws.start_teamserver_listener(config):
                try:
                    from llm.chat_listener import send_startup_message
                    startup_response = send_startup_message(config.get("user", ""))
                    if isinstance(startup_response, dict) and startup_response.get("code") in (200, "200"):
                        print("[+] Startup chat announcement sent")
                    else:
                        print(f"[!] Startup chat announcement failed: {startup_response}")
                except Exception as exc:
                    print(f"[!] Startup chat announcement failed: {type(exc).__name__}: {exc}")

                try:
                    from llm.chat_listener import start_chat_ai_listener
                    listener = start_chat_ai_listener(config)
                    if listener is not None:
                        print("[+] Chat AI listener ready; mention the current login user to trigger it")
                except Exception as exc:
                    print(f"[!] Chat AI listener unavailable: {type(exc).__name__}: {exc}")
            else:
                print("[!] Chat AI listener unavailable: WebSocket connection failed")
        except Exception as e:
            print(f"[!] Chat AI listener unavailable: {type(e).__name__}: {e}")

    # 登錄成功才進選單；import 放這裡，避免菜單模組在登錄前被載入
    from terminal.terminal import main as run_menu

    try:
        run_menu()
    except KeyboardInterrupt:
        print("\n[!] interrupted by user")
    finally:
        try:
            from llm.chat_listener import stop_chat_ai_listener
            stop_chat_ai_listener()
        except Exception:
            pass
        print("[+] menu closed, exiting")
    return 0


if __name__ == "__main__":
    sys.exit(main())
