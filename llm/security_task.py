"""Persistent, bounded orchestration for authorized Agent security tasks.

The model may propose a task plan, but this module owns execution, state,
checkpoints, pause/resume/cancel behavior, and evidence storage. It never
creates a command on its own: every command must be supplied in the task plan.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Optional


CONFIRMATION = "CONFIRM"
MAX_STEPS = 32
MAX_COMMAND_CHARS = 4000
MAX_RESULT_CHARS = 200_000
MAX_TIMEOUT = 3600
DEFAULT_TIMEOUT = 600
DEFAULT_POLL_INTERVAL = 2.0


class _TaskControl:
    def __init__(self) -> None:
        self.pause = threading.Event()
        self.cancel = threading.Event()
        self.future: Optional[Future] = None


class SecurityTaskManager:
    """Run a user-approved sequence of Agent commands with checkpoints."""

    def __init__(
        self,
        store_path: Optional[str | Path] = None,
        *,
        command_runner: Optional[Callable[..., Dict[str, Any]]] = None,
        max_workers: int = 2,
    ) -> None:
        self.store_path = Path(store_path) if store_path else Path(__file__).with_name("security_tasks.json")
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.command_runner = command_runner or self._default_command_runner
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(max_workers)),
            thread_name_prefix="security-task",
        )
        self._tasks: Dict[str, dict] = {}
        self._controls: Dict[str, _TaskControl] = {}
        self._load()

    @staticmethod
    def _now() -> float:
        return time.time()

    @staticmethod
    def _default_command_runner(**kwargs) -> Dict[str, Any]:
        from llm.llm_websocket import run_agent_command_for_host

        return run_agent_command_for_host(**kwargs)

    @staticmethod
    def _text(value: Any, field: str, *, required: bool = True, limit: int = 4000) -> str:
        if not isinstance(value, str):
            if required:
                raise ValueError(f"{field} must be a string")
            return ""
        result = value.strip()
        if required and not result:
            raise ValueError(f"{field} must not be empty")
        if len(result) > limit:
            raise ValueError(f"{field} exceeds {limit} characters")
        return result

    @classmethod
    def _normalize_steps(cls, steps: Any) -> list[dict]:
        if not isinstance(steps, list) or not steps:
            raise ValueError("steps must be a non-empty array")
        if len(steps) > MAX_STEPS:
            raise ValueError(f"steps cannot contain more than {MAX_STEPS} items")

        normalized = []
        for index, raw in enumerate(steps, 1):
            if not isinstance(raw, dict):
                raise ValueError(f"steps[{index}] must be an object")
            name = cls._text(raw.get("name") or f"step-{index}", f"steps[{index}].name", limit=120)
            command = cls._text(raw.get("cmd"), f"steps[{index}].cmd", limit=MAX_COMMAND_CHARS)
            try:
                timeout = int(raw.get("timeout", DEFAULT_TIMEOUT))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"steps[{index}].timeout must be an integer") from exc
            if timeout <= 0 or timeout > MAX_TIMEOUT:
                raise ValueError(f"steps[{index}].timeout must be between 1 and {MAX_TIMEOUT}")
            try:
                poll_interval = float(raw.get("poll_interval", DEFAULT_POLL_INTERVAL))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"steps[{index}].poll_interval must be a number") from exc
            if poll_interval < 0 or poll_interval > 60:
                raise ValueError("step poll_interval must be between 0 and 60")
            port = cls._text(raw.get("port", ""), f"steps[{index}].port", required=False, limit=32)
            active = bool(raw.get("active", True))
            normalized.append({
                "index": index,
                "name": name,
                "cmd": command,
                "port": port,
                "timeout": timeout,
                "poll_interval": poll_interval,
                "active": active,
                "status": "pending",
                "started_at": None,
                "finished_at": None,
                "result": None,
                "error": None,
            })
        return normalized

    @staticmethod
    def _sanitize(value: Any) -> Any:
        """Bound persisted evidence so a command cannot exhaust the task store."""
        if isinstance(value, dict):
            return {str(key): SecurityTaskManager._sanitize(item) for key, item in value.items()}
        if isinstance(value, list):
            return [SecurityTaskManager._sanitize(item) for item in value]
        if isinstance(value, str):
            if len(value) > MAX_RESULT_CHARS:
                return value[:MAX_RESULT_CHARS] + "...[truncated]"
            return value
        return value

    def _load(self) -> None:
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        records = raw.get("tasks", []) if isinstance(raw, dict) else raw
        if not isinstance(records, list):
            records = []
        changed = False
        for task in records:
            if not isinstance(task, dict) or not task.get("task_id"):
                continue
            task = self._sanitize(task)
            # A process restart cannot keep an in-memory worker alive. Make the
            # checkpoint resumable instead of claiming that it is still running.
            if task.get("status") == "running":
                task["status"] = "paused"
                task["error"] = "process restarted; review before retrying the current step"
                task["resume_requires_review"] = True
                for step in task.get("steps", []):
                    if step.get("status") == "running":
                        step["status"] = "interrupted"
                        step["error"] = "process restarted while this Agent command was running"
                changed = True
            task.setdefault("pause_requested", False)
            task.setdefault("cancel_requested", False)
            task.setdefault("resume_requires_review", False)
            self._tasks[str(task["task_id"])] = task
        if changed:
            self._save_locked()

    def _save_locked(self) -> None:
        temporary = self.store_path.with_suffix(self.store_path.suffix + ".tmp")
        payload = {"version": 1, "tasks": list(self._tasks.values())}
        temporary.write_text(
            json.dumps(self._sanitize(payload), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(self.store_path)

    def _snapshot_locked(self, task: dict) -> dict:
        return json.loads(json.dumps(self._sanitize(task), ensure_ascii=False))

    def create_task(
        self,
        *,
        target: str,
        host: str,
        uid: str,
        authorization_scope: str,
        steps: list[dict],
        confirm: str = "",
    ) -> dict:
        """Create a queued task; active Agent work requires exact confirmation."""
        if confirm != CONFIRMATION:
            raise PermissionError(f"this operation requires confirm={CONFIRMATION}")
        target = self._text(target, "target", limit=2000)
        host = self._text(host, "host", limit=255)
        uid = self._text(uid, "uid", limit=255)
        authorization_scope = self._text(authorization_scope, "authorization_scope", limit=4000)
        normalized_steps = self._normalize_steps(steps)
        task_id = uuid.uuid4().hex[:12]
        now = self._now()
        task = {
            "task_id": task_id,
            "target": target,
            "host": host,
            "uid": uid,
            "authorization_scope": authorization_scope,
            "status": "queued",
            "current_step": 0,
            "created_at": now,
            "updated_at": now,
            "started_at": None,
            "finished_at": None,
            "error": None,
            "pause_requested": False,
            "cancel_requested": False,
            "resume_requires_review": False,
            "steps": normalized_steps,
        }
        with self._lock:
            self._tasks[task_id] = task
            self._save_locked()
            return self._snapshot_locked(task)

    def _get_locked(self, task_id: str) -> dict:
        key = self._text(task_id, "task_id", limit=128)
        task = self._tasks.get(key)
        if task is None:
            raise KeyError(f"unknown security task: {key}")
        return task

    def start_task(self, task_id: str, *, confirm: str = "") -> dict:
        if confirm != CONFIRMATION:
            raise PermissionError(f"this operation requires confirm={CONFIRMATION}")
        with self._lock:
            task = self._get_locked(task_id)
            if task["status"] == "running":
                return self._snapshot_locked(task)
            if task["status"] in {"completed", "cancelled", "failed"}:
                raise ValueError(f"cannot start task in status {task['status']}")
            if task.get("resume_requires_review"):
                raise ValueError(
                    "task resume requires review; use resume_task with retry_interrupted=True"
                )
            control = self._controls.get(task["task_id"])
            if control is None:
                control = _TaskControl()
                self._controls[task["task_id"]] = control
            control.pause.clear()
            control.cancel.clear()
            task["status"] = "running"
            task["pause_requested"] = False
            task["cancel_requested"] = False
            task["started_at"] = task["started_at"] or self._now()
            task["updated_at"] = self._now()
            task["error"] = None
            self._save_locked()
            if control.future is None or control.future.done():
                control.future = self._executor.submit(self._run_task, task["task_id"])
            return self._snapshot_locked(task)

    def pause_task(self, task_id: str) -> dict:
        with self._lock:
            task = self._get_locked(task_id)
            if task["status"] == "running":
                control = self._controls.setdefault(task["task_id"], _TaskControl())
                control.pause.set()
                task["pause_requested"] = True
                task["updated_at"] = self._now()
                task["error"] = "pause requested; the current Agent command will finish first"
                self._save_locked()
            return self._snapshot_locked(task)

    def resume_task(
        self,
        task_id: str,
        *,
        confirm: str = "",
        retry_interrupted: bool = False,
    ) -> dict:
        if confirm != CONFIRMATION:
            raise PermissionError(f"this operation requires confirm={CONFIRMATION}")
        with self._lock:
            task = self._get_locked(task_id)
            if task["status"] != "paused":
                raise ValueError(f"cannot resume task in status {task['status']}")
            if task.get("resume_requires_review") and not retry_interrupted:
                raise ValueError(
                    "resume requires retry_interrupted=True after a process restart"
                )
            if task.get("resume_requires_review"):
                for step in task["steps"]:
                    if step.get("status") == "interrupted":
                        step["status"] = "pending"
                        step["started_at"] = None
                        step["finished_at"] = None
                        step["result"] = None
                        step["error"] = None
                task["resume_requires_review"] = False
            control = self._controls.setdefault(task["task_id"], _TaskControl())
            control.pause.clear()
            control.cancel.clear()
            task["status"] = "running"
            task["pause_requested"] = False
            task["cancel_requested"] = False
            task["updated_at"] = self._now()
            task["error"] = None
            self._save_locked()
            if control.future is None or control.future.done():
                control.future = self._executor.submit(self._run_task, task["task_id"])
            return self._snapshot_locked(task)

    def cancel_task(self, task_id: str) -> dict:
        with self._lock:
            task = self._get_locked(task_id)
            control = self._controls.setdefault(task["task_id"], _TaskControl())
            control.cancel.set()
            if task["status"] == "running":
                task["cancel_requested"] = True
                task["updated_at"] = self._now()
                task["error"] = "cancel requested; the current Agent command will finish first"
                self._save_locked()
            elif task["status"] in {"queued", "paused"}:
                task["status"] = "cancelled"
                task["cancel_requested"] = False
                task["finished_at"] = self._now()
                task["updated_at"] = self._now()
                task["error"] = "cancelled by user"
                self._save_locked()
            return self._snapshot_locked(task)

    def get_status(self, task_id: str) -> dict:
        with self._lock:
            return self._snapshot_locked(self._get_locked(task_id))

    def list_tasks(self) -> list[dict]:
        """Return bounded read-only summaries of persisted tasks."""
        with self._lock:
            summaries = []
            for task in self._tasks.values():
                summaries.append({
                    "task_id": task["task_id"],
                    "target": task["target"],
                    "host": task["host"],
                    "uid": task["uid"],
                    "status": task["status"],
                    "current_step": task["current_step"],
                    "step_count": len(task["steps"]),
                    "created_at": task["created_at"],
                    "updated_at": task["updated_at"],
                    "error": task["error"],
                })
            return summaries

    def wait_task(
        self,
        task_id: str,
        timeout: int = MAX_TIMEOUT,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
    ) -> dict:
        """Wait for a checkpoint or terminal state without issuing a command."""
        try:
            timeout = int(timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError("timeout must be an integer") from exc
        if timeout <= 0 or timeout > MAX_TIMEOUT:
            raise ValueError(f"timeout must be between 1 and {MAX_TIMEOUT}")
        try:
            poll_interval = float(poll_interval)
        except (TypeError, ValueError) as exc:
            raise ValueError("poll_interval must be a number") from exc
        if poll_interval < 0 or poll_interval > 60:
            raise ValueError("poll_interval must be between 0 and 60")

        deadline = time.monotonic() + timeout
        while True:
            status = self.get_status(task_id)
            if status["status"] in {"completed", "failed", "cancelled", "paused"}:
                return status
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                status["wait_timed_out"] = True
                return status
            time.sleep(min(poll_interval or 0.05, remaining))

    def get_report(self, task_id: str) -> dict:
        with self._lock:
            task = self._snapshot_locked(self._get_locked(task_id))
        return {
            "ok": task["status"] == "completed",
            "task_id": task["task_id"],
            "status": task["status"],
            "target": task["target"],
            "host": task["host"],
            "uid": task["uid"],
            "authorization_scope": task["authorization_scope"],
            "current_step": task["current_step"],
            "step_count": len(task["steps"]),
            "steps": task["steps"],
            "error": task["error"],
        }

    def _run_task(self, task_id: str) -> None:
        while True:
            with self._lock:
                task = self._tasks.get(task_id)
                control = self._controls.get(task_id)
                if task is None or control is None:
                    return
                if control.cancel.is_set() or task["status"] == "cancelled":
                    task["status"] = "cancelled"
                    task["cancel_requested"] = False
                    task["finished_at"] = self._now()
                    task["updated_at"] = self._now()
                    self._save_locked()
                    return
                if control.pause.is_set() or task["status"] == "paused":
                    task["status"] = "paused"
                    task["pause_requested"] = False
                    task["updated_at"] = self._now()
                    task["error"] = "paused between steps"
                    self._save_locked()
                    return
                index = int(task.get("current_step", 0))
                if index >= len(task["steps"]):
                    task["status"] = "completed"
                    task["finished_at"] = self._now()
                    task["updated_at"] = self._now()
                    task["error"] = None
                    self._save_locked()
                    return
                step = task["steps"][index]
                step["status"] = "running"
                step["started_at"] = self._now()
                task["updated_at"] = self._now()
                self._save_locked()

            try:
                result = self.command_runner(
                    host=task["host"],
                    uid=task["uid"],
                    cmd=step["cmd"],
                    port=step.get("port", ""),
                    timeout=step["timeout"],
                    poll_interval=step["poll_interval"],
                )
                result = self._sanitize(result)
                success = isinstance(result, dict) and bool(result.get("ok"))
            except Exception as exc:
                result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                success = False

            with self._lock:
                task = self._tasks.get(task_id)
                if task is None:
                    return
                step = task["steps"][index]
                step["finished_at"] = self._now()
                step["result"] = result
                step["status"] = "completed" if success else "failed"
                step["error"] = None if success else str(result.get("error", "step failed"))
                task["current_step"] = index + 1
                task["updated_at"] = self._now()
                if control.cancel.is_set() or task.get("cancel_requested"):
                    step["status"] = "cancelled"
                    step["result"] = None
                    step["error"] = "cancelled while the Agent command was running"
                    task["status"] = "cancelled"
                    task["cancel_requested"] = False
                    task["finished_at"] = self._now()
                    task["error"] = "cancelled by user"
                    self._save_locked()
                    return
                if not success:
                    task["status"] = "failed"
                    task["finished_at"] = self._now()
                    task["error"] = f"step {index + 1} failed"
                    self._save_locked()
                    return
                self._save_locked()

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
