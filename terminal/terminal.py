#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Interactive menu facade; command implementations live in sibling modules."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, List, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# Keep both ``python -m terminal.terminal`` and direct script execution valid.
if __package__ in (None, ""):
    _SCRIPT_DIR = str(Path(__file__).resolve().parent)
    if _SCRIPT_DIR in sys.path:
        sys.path.remove(_SCRIPT_DIR)
    __package__ = "terminal"

from .common import QUIT_WORDS, clear_screen, ws
from .server_commands import delete_server_menu, generate_agent_code_menu, open_server, show_servers
from .chat_commands import chat, chat_file, delete_chat_record, llm_handler_server, pgsql_status, show_logs
from .agent_commands import (
    agent_info, agents, conns, delete_agents, delete_conns, delete_loots,
    insertKey, msg, sessions, windows_agents,
)
from .loot_commands import loots
from .team_commands import online_teammates
from .whitelist_commands import whitelist


def show_help():
    """Redraw the main menu."""
    show_menu()


MENU: List[Tuple[str, str, Callable[..., object]]] = [
    ("start server", "start the teamserver server", open_server),
    ("llm", "run the LLM handler teamserver", llm_handler_server),
    ("servers", "list configured servers", show_servers),
    ("del server", "stop and delete a server", delete_server_menu),
    ("logs", "show recent logs", show_logs),
    ("chat", "interactive chat", chat),
    ("online users", "show online TeamServer users", online_teammates),
    ("whitelist", "view and manage TeamServer whitelist", whitelist),
    ("pgsql", "database status", pgsql_status),
    ("ags", "list agents", agents),
    ("wags", "list Windows agents", windows_agents),
    ("sessions", "Operating Agent", sessions),
    ("generate", "generate agent source code", generate_agent_code_menu),
    ("info", "show agent details", agent_info),
    ("conns", "list connections", conns),
    ("ikey", "insert agent switch key", insertKey),
    ("loots", "list and manage loots (type loot)", loots),
    ("del conns", "delete connections", delete_conns),
    ("del ags", "delete agents", delete_agents),
    ("del loots", "delete loots", delete_loots),
    ("del chat", "delete chat records", delete_chat_record),
    ("cfile", "chat file upload", chat_file),
    ("help", "show this menu", show_help),
]


def show_menu():
    print()
    print("=" * 52)
    print(" MAIN MENU")
    print("=" * 52)
    for title, desc, _ in MENU:
        print(f"  {title:<20} {desc}")
    print("  q) quit")
    print("=" * 52)


def _resolve_item(text: str, *, report_ambiguous: bool = True):
    """Resolve a menu command by exact name or unambiguous prefix."""
    text = text.strip()
    if not text:
        return None
    lowered = text.lower()
    for title, desc, fn in MENU:
        if lowered == title.lower():
            return title, (title, desc, fn)
    matches = [
        (title, (title, desc, fn))
        for title, desc, fn in MENU
        if title.lower().startswith(lowered)
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1 and report_ambiguous:
        print("  ambiguous:", ", ".join(f"{key}) {title}" for key, (title, _, _) in matches))
    return None


def resolve(text: str):
    """Resolve a complete menu command or command prefix."""
    return _resolve_item(text)


def resolve_command(text: str):
    """Resolve a menu command and optional trailing argument."""
    text = text.strip()
    if not text:
        return None, ()
    exact = _resolve_item(text, report_ambiguous=False)
    if exact is not None:
        return exact, ()
    words = text.split()
    for split_at in range(len(words) - 1, 0, -1):
        command = " ".join(words[:split_at])
        uid = " ".join(words[split_at:])
        item = _resolve_item(command, report_ambiguous=False)
        if item is not None:
            return item, (uid,)
    if len(words) >= 2 and words[0].lower() == "del":
        item = _resolve_item("del chat", report_ambiguous=False)
        return item, (" ".join(words[1:]),)
    return _resolve_item(text), ()


def run_choice(key: str, item, args=()):
    title, _desc, handler = item
    print(f"\n--- [{key}] {title} ---\n")
    try:
        handler(*args)
    except Exception as exc:
        print(f"  error: {type(exc).__name__}: {exc}")


def main() -> int:
    if ws.start_teamserver_listener():
        print("[+] TeamServer listener ready")
    else:
        print("[!] TeamServer offline; local menu and PostgreSQL features remain available")
    show_menu()
    while True:
        try:
            raw = input("\n[llm operation] >>> ")
        except (EOFError, KeyboardInterrupt):
            print("\nbye")
            return 0
        text = raw.strip()
        if text.lower() == "clear":
            clear_screen()
            show_menu()
            continue
        if text.lower() in QUIT_WORDS:
            print("bye")
            return 0
        if not text:
            show_menu()
            continue
        picked, args = resolve_command(text)
        if picked is None:
            print(f"  invalid choice: {text!r} (enter a menu name, or q to quit)")
            continue
        key, item = picked
        run_choice(key, item, args)


if __name__ == "__main__":
    raise SystemExit(main())