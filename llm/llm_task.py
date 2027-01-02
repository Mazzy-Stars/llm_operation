# -*- coding: utf-8 -*-
"""遠程和本地 LLM 共用的異步任務與輸出格式。"""
from __future__ import annotations

import json
import re
import threading
import uuid
from contextlib import contextmanager
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Optional


# Keep submitted, running, and completed task output visually consistent.
TASK_BORDER = "-" * 79
_CONTEXT_LOCK = threading.RLock()
_SENSITIVE_PROGRESS_VALUE = re.compile(
    r"(?i)\b(api[_ -]?key|token|password|passwd|secret|cookie|authorization|bearer)"
    r"\b\s*[:=]\s*[^\s,;]+"
)
MAX_CONTEXT_CHARS = 120_000
MAX_CONTEXT_MESSAGES = 96


def compact_messages(messages: list[dict], *,
                     max_chars: int = MAX_CONTEXT_CHARS,
                     max_messages: int = MAX_CONTEXT_MESSAGES) -> list[dict]:
    """Keep the system prompt and newest turns within a bounded request size."""
    valid = [
        item for item in messages
        if isinstance(item, dict)
        and item.get("role") in {"system", "user", "assistant", "tool"}
    ]
    systems = [item for item in valid if item.get("role") == "system"]
    conversation = [item for item in valid if item.get("role") != "system"]
    selected = []
    total = sum(len(json.dumps(item, ensure_ascii=False, default=str))
                for item in systems)
    for item in reversed(conversation):
        encoded_size = len(json.dumps(item, ensure_ascii=False, default=str))
        if selected and (len(selected) >= max_messages or total + encoded_size > max_chars):
            break
        if not selected and total + encoded_size > max_chars:
            continue
        selected.append(item)
        total += encoded_size
    selected.reverse()

    # Do not start a request with an orphaned tool result from an older turn.
    while selected and selected[0].get("role") == "tool":
        selected.pop(0)
    return systems + selected


def load_context(path: Path) -> list[dict]:
    """讀取已保存的對話上下文；無效或不存在時返回空列表。"""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)
            and item.get("role") in {"system", "user", "assistant", "tool"}]


def save_context(path: Path, messages: list[dict]) -> None:
    """原子保存對話上下文到 JSON 文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with _CONTEXT_LOCK:
        temporary.write_text(
            json.dumps(messages, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        temporary.replace(path)


@contextmanager
def context_lock():
    """Serialize read/modify/write operations across Chat instances."""
    with _CONTEXT_LOCK:
        yield


def new_task_id() -> str:
    """生成短且可讀的任務 ID。"""
    return uuid.uuid4().hex[:10]


def safe_progress_question(text: str, limit: int = 240) -> str:
    """Keep the visible question useful while masking common credential values."""
    question = " ".join(str(text or "").split())
    question = _SENSITIVE_PROGRESS_VALUE.sub(
        lambda match: f"{match.group(1)}=[REDACTED]",
        question,
    )
    if len(question) > limit:
        return question[: max(0, limit - 3)] + "..."
    return question


def format_task_output(task_id: str, answer: Any, reasoning: str = "", question: str = "") -> str:
    """將任務 ID、原始問題和模型結果包成固定格式。"""
    lines = [TASK_BORDER, f"TASK:{task_id}"]
    if question:
        lines.append(f"question > {safe_progress_question(question)}")
    if reasoning:
        lines.append(f"thought > {reasoning}")
    lines.append(str(answer))
    lines.append(TASK_BORDER)
    return "\n".join(lines)


class AsyncTaskRunner:
    """在背景執行對話，並保存任務狀態與結果。"""

    def __init__(self, worker: Callable[[str, str], tuple[str, str]], max_workers: int = 4):
        self._worker = worker
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)),
            thread_name_prefix="llm-task",
        )
        self._lock = threading.RLock()
        self._tasks: Dict[str, dict] = {}

    def submit(self, text: str, callback: Optional[Callable[[str], Any]] = None,
               on_submit: Optional[Callable[[str, str], Any]] = None) -> str:
        """提交背景任務，立即返回 task ID，不等待模型返回。"""
        task_id = new_task_id()
        with self._lock:
            self._tasks[task_id] = {
                "task_id": task_id,
                "question": str(text),
                "status": "queued",
                "result": None,
                "error": None,
                "future": None,
            }
            if on_submit is not None:
                on_submit(task_id, str(text))
            # 持鎖提交，避免背景線程先完成而調用方還拿不到 Future。
            future = self._executor.submit(self._run, task_id, str(text), callback)
            self._tasks[task_id]["future"] = future
        return task_id

    def _run(self, task_id: str, text: str, callback: Optional[Callable[[str], Any]]) -> str:
        with self._lock:
            self._tasks[task_id]["status"] = "running"

        try:
            answer, reasoning = self._worker(task_id, text)
            output = format_task_output(task_id, answer, reasoning, text)
        except Exception as exc:
            output = format_task_output(
                task_id,
                f"error: {type(exc).__name__}: {exc}",
                question=text,
            )
            with self._lock:
                self._tasks[task_id]["status"] = "failed"
                self._tasks[task_id]["error"] = f"{type(exc).__name__}: {exc}"
        else:
            with self._lock:
                self._tasks[task_id]["status"] = "completed"

        with self._lock:
            self._tasks[task_id]["result"] = output
            if self._tasks[task_id]["status"] not in {"failed", "cancelled"}:
                self._tasks[task_id]["status"] = "completed"

        if callback is None:
            print(output, flush=True)
        else:
            callback(output)
        return output

    def status(self, task_id: str) -> Optional[dict]:
        """返回任務狀態快照，不暴露 Future 或可變內部資料。"""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            return {
                key: value
                for key, value in task.items()
                if key != "future"
            }

    def wait(self, task_id: str, timeout: Optional[float] = None) -> str:
        """等待任務完成並返回帶框結果。"""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task["future"] is None:
                raise KeyError(f"unknown task: {task_id}")
            future: Future = task["future"]
        return future.result(timeout=timeout)

    def cancel(self, task_id: str) -> bool:
        """取消尚未開始執行的任務。"""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task["future"] is None:
                return False
            cancelled = task["future"].cancel()
            if cancelled:
                task["status"] = "cancelled"
            return cancelled

    def shutdown(self, wait: bool = False) -> None:
        """關閉任務提交器；已開始的任務可按 wait 選擇是否等待。"""
        self._executor.shutdown(wait=wait, cancel_futures=True)
