"""Chat, log, and PostgreSQL menu commands."""
from __future__ import annotations

import shlex
import threading
from pathlib import Path

from llm.llm_task import TASK_BORDER, safe_progress_question

from .common import _ensure_listener, activate_prompt, read_prompt, write_async_output

_LLM_OUTPUT_LOCK = threading.RLock()
_TASK_BORDER = TASK_BORDER
_ACTIVE_TASK_ID = ""
_TASK_BOX_OPEN = False
_PENDING_TASKS = []


def _task_id_from_output(output: str) -> str:
    """Extract the task ID from the runner's fixed completion envelope."""
    for line in str(output).splitlines():
        if line.startswith("TASK:"):
            return line[5:].strip()
    return ""


def _open_task_box(task_id: str, question: str) -> None:
    """Render one task header; callers hold the output lock."""
    global _ACTIVE_TASK_ID, _TASK_BOX_OPEN
    _ACTIVE_TASK_ID = str(task_id)
    _TASK_BOX_OPEN = True
    write_async_output(
        "\n".join(
            [
                _TASK_BORDER,
                f"submitted TASK:{task_id} | question: {safe_progress_question(question)}",
                "[LLM] background task is running; model and Python-tool progress will appear here",
            ]
        )
    )


def _read_llm_input(prompt: str) -> str:
    """Keep the LLM menu input on the shared terminal prompt registry."""
    return read_prompt(prompt)


def _print_llm_progress(message: str) -> None:
    """Print progress inside the currently open task box."""
    with _LLM_OUTPUT_LOCK:
        write_async_output(str(message).strip())


def _print_llm_task_output(output: str) -> None:
    """Complete the open task box with the model result."""
    global _ACTIVE_TASK_ID, _TASK_BOX_OPEN
    completed_task_id = _task_id_from_output(output)
    visible_lines = [
        line for line in str(output).splitlines()
        if not line.startswith(("question > ", "TASK:"))
    ]
    if visible_lines and visible_lines[0] == _TASK_BORDER:
        visible_lines.pop(0)
    if visible_lines and visible_lines[-1] == _TASK_BORDER:
        visible_lines.pop()
    with _LLM_OUTPUT_LOCK:
        # Chat's runner is single-worker, so completion order matches the
        # submission queue. Keep this guard for callbacks arriving late.
        if completed_task_id and completed_task_id != _ACTIVE_TASK_ID:
            return
        write_async_output("\n".join([*visible_lines, _TASK_BORDER]))
        _ACTIVE_TASK_ID = ""
        _TASK_BOX_OPEN = False
        if _PENDING_TASKS:
            next_task = _PENDING_TASKS.pop(0)
            _open_task_box(next_task["task_id"], next_task["question"])


def _print_llm_task_submitted(task_id: str, question: str) -> None:
    """Open one box before the worker can emit any progress."""
    with _LLM_OUTPUT_LOCK:
        if _TASK_BOX_OPEN:
            _PENDING_TASKS.append({"task_id": str(task_id), "question": str(question)})
            return
        _open_task_box(task_id, question)


def _submit_llm_task(llm, text: str) -> str:
    """Submit one task without blocking the interactive input loop."""
    return llm.chat_async(
        text,
        callback=_print_llm_task_output,
        on_submit=_print_llm_task_submitted,
    )


def _show_llm_models(llm) -> None:
    """Display models returned by the configured provider API."""
    try:
        models = llm.list_models()
    except Exception as exc:
        print(f"  model list error: {type(exc).__name__}: {exc}")
        return

    print()
    print(f"available models ({len(models)})")
    print(f"endpoint: {llm._models_endpoint()}")
    print("-" * 72)
    if not models:
        print("  no models returned")
    else:
        for index, model in enumerate(models, 1):
            owner = f"  [{model['owned_by']}]" if model.get("owned_by") else ""
            marker = "  <current>" if model.get("id") == llm.model else ""
            print(f"  {index:03}  {model['id']}{owner}{marker}")
    print("-" * 72)
    print("switch command: switch llm <exact-model-id>")
    print("switch alias: switch <exact-model-id>")


def _switch_llm_model(llm, model_name: str) -> bool:
    """Validate a model against the provider list and switch future requests."""
    model_name = model_name.strip()
    if not model_name:
        print("usage: switch llm <exact-model-id>")
        return False
    try:
        models = llm.list_models()
    except Exception as exc:
        print(f"  model list error: {type(exc).__name__}: {exc}")
        return False

    available = {str(item.get("id")) for item in models}
    if model_name not in available:
        print(f"  model not found: {model_name}")
        print("  use 'show llm' to view the exact available model IDs")
        return False

    old_model = llm.model
    llm.model = model_name
    print(f"[+] model switched: {old_model} -> {llm.model}")
    return True


def llm_handler_server():
    """使用 config.json 的 ai.model 進入 LLM 對話，quit 返回主選單。"""
    from llm.llm import Chat, DEFAULT_SYSTEM_PROMPT, LLMError

    try:
        llm = Chat(
            system=DEFAULT_SYSTEM_PROMPT,
            websocket_tools=True,
            progress_callback=_print_llm_progress,
        )
    except Exception as e:
        print(f"  LLM init error: {type(e).__name__}: {e}")
        return

    try:
        prompt = f"[{llm.model}] >>> "
        print(f"chatting with model: {llm.model}")
        print("type 'show llm' to list models; type 'switch llm <model-id>' to switch; type 'quit' to return")
        print()
        while True:
            try:
                text = _read_llm_input(prompt).strip()
            except (EOFError, KeyboardInterrupt):
                print("\nreturn to main menu")
                return

            if text.lower() == "quit":
                print("return to main menu")
                return
            if text.lower() in {"show llm", "show lmm"}:
                _show_llm_models(llm)
                continue
            if text.lower().startswith("switch llm"):
                _switch_llm_model(llm, text[len("switch llm"):])
                prompt = f"[{llm.model}] >>> "
                continue
            if text.lower() == "switch" or text.lower().startswith("switch "):
                _switch_llm_model(llm, text[len("switch"):])
                prompt = f"[{llm.model}] >>> "
                continue
            if not text:
                continue

            try:
                # Do not wait here. The worker owns progress/final output while
                # the main thread immediately returns to read_prompt().
                activate_prompt(prompt)
                _submit_llm_task(llm, text)
            except LLMError as e:
                write_async_output(f"  LLM error: {e}")
            except Exception as e:
                write_async_output(f"  chat error: {type(e).__name__}: {e}")
    finally:
        # Returning to the main menu must not leave a task executor behind.
        llm.close()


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

    print("type 'downloadChatFile <filename> [output-path]' to download an attachment")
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
        if text.lower().startswith("downloadchatfile") or text.lower().startswith("download file"):
            if text.lower().startswith("downloadchatfile"):
                arguments = text[len("downloadChatFile"):].strip()
            else:
                arguments = text[len("download file"):].strip()
            download_chat_file(arguments)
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


def download_chat_file(arguments: str = "") -> bool:
    """Download a chat attachment using ``downloadChatFile``."""
    try:
        values = shlex.split(str(arguments or ""))
    except ValueError as exc:
        print(f"[!] invalid download arguments: {exc}")
        return False
    if not values:
        values = [input("chat attachment filename: ").strip()]
    if not values[0]:
        print("[!] filename is required")
        return False
    if len(values) > 2:
        print("Usage: downloadChatFile <filename> [output-path]")
        return False
    filename = values[0]
    output_path = Path(values[1]).expanduser() if len(values) == 2 else None
    if not _ensure_listener():
        print("[!] WebSocket is not connected")
        return False
    from webSocket.download import download_chat_file as route_download_chat_file

    try:
        result = route_download_chat_file(filename, output_path=output_path)
    except Exception as exc:
        print(f"[!] chat file download error: {type(exc).__name__}: {exc}")
        return False
    print(f"[+] chat file downloaded: {result['output_path']} ({result['size']} bytes)")
    return True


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
