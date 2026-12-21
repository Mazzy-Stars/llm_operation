"""Chat, log, and PostgreSQL menu commands."""
from __future__ import annotations

import threading

from .common import _ensure_listener

_LLM_OUTPUT_LOCK = threading.RLock()

def _print_llm_task_output(output: str, prompt: str) -> None:
    """將後台 LLM 結果換行輸出，並重新打印輸入提示符。"""
    with _LLM_OUTPUT_LOCK:
        print()
        print()
        print(output)
        print()
        print(prompt, end="", flush=True)


def llm_handler_server():
    """使用 config.json 的 ai.model 進入 LLM 對話，quit 返回主選單。"""
    from llm.llm import Chat, DEFAULT_SYSTEM_PROMPT, LLMError

    try:
        llm = Chat(
            system=DEFAULT_SYSTEM_PROMPT,
            websocket_tools=True,
        )
    except Exception as e:
        print(f"  LLM init error: {type(e).__name__}: {e}")
        return

    prompt = f"[{llm.model}] >>> "
    print(f"chatting with model: {llm.model}")
    print("type 'quit' to return to the main menu")
    print()
    while True:
        try:
            text = input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print("\nreturn to main menu")
            return

        if text.lower() == "quit":
            print("return to main menu")
            return
        if not text:
            continue

        try:
            task_id = llm.chat_async(
                text,
                callback=lambda output: _print_llm_task_output(output, prompt),
            )
            print(f"submitted TASK:{task_id} | question: {text}")
        except LLMError as e:
            print(f"  LLM error: {e}")
        except Exception as e:
            print(f"  chat error: {type(e).__name__}: {e}")


def show_logs(limit: int = 100):
    """查询并以易读格式显示最近的服务端日志。"""
    from pgsql.logs import list_logs

    try:
        rows = list_logs(limit=limit)
    except Exception as exc:
        print(f"[!] log query failed: {type(exc).__name__}: {exc}")
        return

    print(f"Recent server logs ({len(rows)} shown)")
    print("-" * 72)
    if not rows:
        print("  no logs")
        print("-" * 72)
        return

    for row in rows:
        timestamp = str(row.get("time") or "-").replace("\\r", " ").replace("\\n", " ")
        message = str(row.get("message") or "").replace("\\r", " ").replace("\\n", " ")
        print(f"[{timestamp}] {message}")
    print("-" * 72)


def _show_chat_history(limit: int = 100) -> None:
    """以聊天记录样式显示 PostgreSQL 中保存的历史聊天。"""
    from pgsql.chats import list_chats

    try:
        rows = list_chats(limit=limit, oldest_first=True)
    except Exception as exc:
        print(f"[!] chat history query failed: {type(exc).__name__}: {exc}")
        return

    print()
    print("=" * 78)
    print(f" CHAT HISTORY  ·  {len(rows)} messages")
    print("=" * 78)
    if not rows:
        print("  no chat history")
        print("=" * 78)
        return

    for index, row in enumerate(rows, 1):
        username = str(row.get("username") or "unknown")
        timestamp = str(row.get("time") or "-").replace("\r", " ").replace("\n", " ")
        kind = str(row.get("type") or "message")
        message = " ".join(
            str(row.get("message") or "").replace("\\r", "").splitlines()
        ).strip()
        suffix = f" {message}" if message else ""
        print(f"[{index:03}] {timestamp}  {username}  <{kind}>{suffix}")
        if index != len(rows):
            print("      " + "-" * 66)
    print("=" * 78)


def chat():
    """显示历史聊天并进入单行聊天输入模式。"""
    _show_chat_history()
    if not _ensure_listener():
        print("[!] TeamServer is unavailable; showing local PostgreSQL chat history only")
        print("[!] Chat sending was skipped; returning to the main menu")
        return

    from webSocket.chat import send_chat

    print("type 'quit' to return to the main menu")
    while True:
        try:
            text = input("[ chat ] >>> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nreturn to main menu")
            return
        if text.lower() in {"q", "quit", "exit"}:
            print("return to main menu")
            return
        if not text:
            continue
        try:
            response = send_chat(text)
            if isinstance(response, dict) and response.get("code") == 200:
                print("[+] chat sent")
            else:
                message = response.get("message", "unknown error") if isinstance(response, dict) else "no response"
                print(f"[!] chat failed: {message}")
        except Exception as exc:
            print(f"[!] chat error: {type(exc).__name__}: {exc}")


def delete_chat_record(chatid: str = "") -> bool:
    """按 chatid 刪除服務端聊天並同步 PostgreSQL。"""
    chatid = str(chatid).strip() if chatid else input("chatid: ").strip()
    if not chatid:
        return False
    if not _ensure_listener():
        print("[!]  WebSocket is not connected")
        return False

    from pgsql.chats import get_chat
    from webSocket.chat import delete_chat

    row = get_chat(chatid) or {}
    try:
        response = delete_chat(chatid, row.get("message", ""))
    except Exception as exc:
        print(f"[!] delete chat error: {type(exc).__name__}: {exc}")
        return False
    ok = isinstance(response, dict) and response.get("code") == 200
    print("[+] chat deleted" if ok else "[!] delete failed")
    return ok


def chat_file(file_path: str = "") -> bool:
    """上傳本地文件到聊天，服務端回包後同步 PostgreSQL。"""
    file_path = str(file_path).strip() if file_path else input("file path: ").strip()
    if not file_path:
        return False
    if not _ensure_listener():
        print("[!]  WebSocket is not connected")
        return False

    from webSocket.chat import send_chat_file

    try:
        response = send_chat_file(file_path)
    except Exception as exc:
        print(f"[!] chat file error: {type(exc).__name__}: {exc}")
        return False
    ok = isinstance(response, dict) and response.get("code") == 200
    print("[+] chat file sent" if ok else "[!] chat file failed")
    return ok


def pgsql_status():
    # 現成的可以直接接上：連線自檢
    from pgsql.pgsql import health, list_tables, close_pool

    try:
        info = health()
        print(f"  {info['version']}")
        print(f"  db={info['database']} user={info['username']}")
        for t in list_tables():
            print(f"  - {t['table_name']}")
    finally:
        close_pool()
