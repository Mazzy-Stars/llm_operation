"""Interactive controls for persisted, user-approved Agent workflows."""
from __future__ import annotations

import shlex

from llm.security_task import CONFIRMATION, SecurityTaskManager

from .common import QUIT_WORDS


def _manager() -> SecurityTaskManager:
    # Reuse the AI tool manager so CLI pause/cancel signals reach its worker.
    from llm.llm_websocket import _security_task_manager

    return _security_task_manager()


def _print_tasks(tasks) -> None:
    if not tasks:
        print("no security tasks")
        return
    print("task_id       status      step/total  host                 target")
    print("-" * 96)
    for task in tasks:
        print(
            f"{str(task.get('task_id', '')):<13} "
            f"{str(task.get('status', '')):<11} "
            f"{task.get('current_step', 0)}/{task.get('step_count', 0):<9} "
            f"{str(task.get('host', ''))[:20]:<21} "
            f"{str(task.get('target', ''))[:45]}"
        )


def _print_status(status: dict) -> None:
    print(
        f"task={status.get('task_id', '')} status={status.get('status', '')} "
        f"step={status.get('current_step', 0)}/{len(status.get('steps', []))}"
    )
    if status.get("pause_requested"):
        print("pause requested; waiting for the current Agent command to finish")
    if status.get("cancel_requested"):
        print("cancel requested; waiting for the current Agent command to finish")
    if status.get("error"):
        print(f"error: {status['error']}")
    for step in status.get("steps", []):
        print(f"  {step.get('index')}: {step.get('name')} [{step.get('status')}]")


def _confirm() -> str:
    return input(f"type {CONFIRMATION} to authorize this operation: ").strip()


def _create(manager: SecurityTaskManager) -> None:
    target = input("authorized target/scope: ").strip()
    host = input("exact live Agent host: ").strip()
    uid = input("exact live Agent UID: ").strip()
    scope = input("written authorization scope: ").strip()
    try:
        count = int(input("step count: ").strip())
    except ValueError:
        print("step count must be a positive integer")
        return
    if count <= 0:
        print("step count must be positive")
        return

    steps = []
    for index in range(1, count + 1):
        print(f"step {index}")
        name = input("  name: ").strip()
        command = input("  exact Agent command: ").strip()
        port = input("  port (optional): ").strip()
        timeout = input("  timeout seconds [600]: ").strip() or "600"
        poll_interval = input("  poll interval seconds [2]: ").strip() or "2"
        steps.append({
            "name": name,
            "cmd": command,
            "port": port,
            "timeout": timeout,
            "poll_interval": poll_interval,
        })

    try:
        task = manager.create_task(
            target=target,
            host=host,
            uid=uid,
            authorization_scope=scope,
            steps=steps,
            confirm=_confirm(),
        )
    except (PermissionError, TypeError, ValueError) as exc:
        print(f"task creation failed: {type(exc).__name__}: {exc}")
        return
    print(f"created task {task['task_id']} (queued)")


def _run_operation(manager: SecurityTaskManager, command: str, args: list[str]) -> bool:
    if command == "list":
        _print_tasks(manager.list_tasks())
        return True
    if command == "create":
        _create(manager)
        return True
    if not args:
        print(f"usage: {command} <task_id>")
        return True

    task_id = args[0]
    try:
        if command == "status":
            _print_status(manager.get_status(task_id))
        elif command == "report":
            report = manager.get_report(task_id)
            _print_status(report)
            for step in report.get("steps", []):
                if step.get("result") is not None:
                    print(f"  result: {step['result']}")
        elif command == "start":
            _print_status(manager.start_task(task_id, confirm=_confirm()))
        elif command == "resume":
            retry_interrupted = len(args) > 1 and args[1].lower() == "retry"
            _print_status(manager.resume_task(
                task_id,
                confirm=_confirm(),
                retry_interrupted=retry_interrupted,
            ))
        elif command == "pause":
            _print_status(manager.pause_task(task_id))
        elif command == "cancel":
            if input("cancel this task? [y/N]: ").strip().lower() not in {"y", "yes"}:
                print("cancelled by operator")
            else:
                _print_status(manager.cancel_task(task_id))
        elif command == "wait":
            timeout = int(args[1]) if len(args) > 1 else 3600
            _print_status(manager.wait_task(task_id, timeout=timeout))
        else:
            print("unknown security command; use help")
    except (KeyError, PermissionError, TypeError, ValueError) as exc:
        print(f"security task error: {type(exc).__name__}: {exc}")
    return True


def _print_help() -> None:
    print("Security task commands:")
    print("  list                              List persisted tasks")
    print("  create                            Create an ordered task plan")
    print("  start <task_id>                  Start a queued task")
    print("  status <task_id>                 Show task progress")
    print("  wait <task_id> [timeout]         Wait for a checkpoint or terminal state")
    print("  pause <task_id>                  Pause at the next step boundary")
    print("  resume <task_id> [retry]         Resume; use retry only after restart review")
    print("  cancel <task_id>                 Cancel remaining steps")
    print("  report <task_id>                 Show persisted results")
    print("  help                              Show this help")
    print("  quit                              Return to the main menu")


def security_tasks() -> bool:
    """Open the narrow security-task lifecycle menu."""
    manager = _manager()
    _print_help()
    while True:
        try:
            raw = input("[ security ] >>> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nreturn to main menu")
            return True
        if raw.lower() in QUIT_WORDS:
            return True
        if not raw:
            continue
        try:
            parts = shlex.split(raw)
        except ValueError as exc:
            print(f"invalid command: {exc}")
            continue
        command, args = parts[0].lower(), parts[1:]
        if command == "help":
            _print_help()
            continue
        _run_operation(manager, command, args)
