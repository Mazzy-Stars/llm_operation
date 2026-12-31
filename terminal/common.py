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
_PROMPT_LOCK = threading.RLock()


def read_prompt(prompt: str) -> str:
    """Read input while exposing the active prompt to async console output."""
    global _ACTIVE_PROMPT
    with _PROMPT_LOCK:
        _ACTIVE_PROMPT = str(prompt)
    try:
        return input(prompt)
    finally:
        with _PROMPT_LOCK:
            _ACTIVE_PROMPT = ""


def active_prompt() -> str:
    """Return the prompt currently waiting for user input, if any."""
    with _PROMPT_LOCK:
        return _ACTIVE_PROMPT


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
