"""Shared helpers for the interactive terminal commands."""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

try:
    from webSocket import webSocket as ws
except (ImportError, ModuleNotFoundError) as _websocket_error:
    _websocket_error_message = str(_websocket_error)

    class _UnavailableWebSocket:
        """Keep local menu commands usable when optional WS deps are absent."""

        def is_connected(self) -> bool:
            return False

        def start_teamserver_listener(self) -> bool:
            print(f"[!] WebSocket unavailable: {_websocket_error_message}")
            return False

    ws = _UnavailableWebSocket()

QUIT_WORDS = {"q", "quit", "exit"}
_ACTIVE_PROMPT = ""
_PROMPT_BUFFER = ""
_PROMPT_LOCK = threading.RLock()
_ANSI_CLEAR_LINE = "\r\033[2K"


def read_prompt(prompt: str) -> str:
    """Read input while exposing the active prompt to async console output."""
    global _ACTIVE_PROMPT
    requested_prompt = str(prompt)
    with _PROMPT_LOCK:
        already_active = _ACTIVE_PROMPT == requested_prompt
    if not already_active:
        activate_prompt(requested_prompt)
    try:
        if sys.platform == "win32" and sys.stdin.isatty():
            return _read_windows_prompt()
        # The prompt is written while the registry lock is held so a worker
        # cannot redraw output between setting the state and displaying it.
        return input()
    finally:
        with _PROMPT_LOCK:
            _ACTIVE_PROMPT = ""
            _PROMPT_BUFFER = ""


def activate_prompt(prompt: str) -> None:
    """Display and register a prompt before a background task is submitted."""
    global _ACTIVE_PROMPT, _PROMPT_BUFFER
    with _PROMPT_LOCK:
        _ACTIVE_PROMPT = str(prompt)
        _PROMPT_BUFFER = ""
        sys.stdout.write(_ACTIVE_PROMPT)
        sys.stdout.flush()


def _read_windows_prompt() -> str:
    """Read a line while allowing background output to redraw it safely."""
    import msvcrt

    global _ACTIVE_PROMPT, _PROMPT_BUFFER
    while True:
        key = msvcrt.getwch()
        if key in {"\r", "\n"}:
            with _PROMPT_LOCK:
                value = _PROMPT_BUFFER
                _ACTIVE_PROMPT = ""
                _PROMPT_BUFFER = ""
                sys.stdout.write("\n")
                sys.stdout.flush()
            return value
        if key == "\x03":
            with _PROMPT_LOCK:
                _ACTIVE_PROMPT = ""
                _PROMPT_BUFFER = ""
                sys.stdout.write("\n")
                sys.stdout.flush()
            raise KeyboardInterrupt
        if key in {"\x08", "\x7f"}:
            with _PROMPT_LOCK:
                if _PROMPT_BUFFER:
                    _PROMPT_BUFFER = _PROMPT_BUFFER[:-1]
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
            continue
        if key in {"\x00", "\xe0"}:
            # Consume the second byte for function/navigation keys. Basic
            # line editing remains predictable instead of echoing a symbol.
            msvcrt.getwch()
            continue
        with _PROMPT_LOCK:
            _PROMPT_BUFFER += key
            sys.stdout.write(key)
            sys.stdout.flush()


def active_prompt() -> str:
    """Return the prompt currently waiting for user input, if any."""
    with _PROMPT_LOCK:
        return _ACTIVE_PROMPT


def write_async_output(message: str) -> None:
    """Write background output above the prompt and redraw the prompt."""
    global _PROMPT_BUFFER
    text = str(message).rstrip("\n")
    with _PROMPT_LOCK:
        prompt = _ACTIVE_PROMPT
        if prompt:
            sys.stdout.write(_ANSI_CLEAR_LINE)
            sys.stdout.write(text + "\n")
            sys.stdout.write(prompt + _PROMPT_BUFFER)
            sys.stdout.flush()
            return
        print(text, flush=True)


def clear_screen() -> None:
    """Clear the console before redrawing the main menu."""
    os.system("cls" if sys.platform == "win32" else "clear")


def _prompt_uid(uid: str = "") -> str:
    """Read and normalize an agent UID."""
    return str(uid).strip() if uid else input("uid: ").strip()


def _confirm_action() -> bool:
    """Require explicit confirmation before a destructive action."""
    return input("confirm? [y/N]: ").strip().lower() in {"y", "yes"}


def _ensure_listener() -> bool:
    """Ensure commands have a live TeamServer WebSocket."""
    if ws.is_connected():
        return True
    return bool(ws.start_teamserver_listener())
