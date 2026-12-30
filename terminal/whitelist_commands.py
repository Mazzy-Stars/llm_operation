"""Interactive TeamServer whitelist management."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from .common import QUIT_WORDS, _confirm_action, _ensure_listener


def _print_whitelist(result: dict) -> None:
    entries = result.get("entries") or []
    print(f"Whitelist entries: {len(entries)}")
    if not entries:
        print("  (empty)")
        return
    for index, entry in enumerate(entries, 1):
        print(f"  {index:>4}: {entry}")


def _show() -> Optional[dict]:
    from webSocket.whitelist import get_whitelist

    result = get_whitelist()
    if result.get("ok"):
        _print_whitelist(result)
    else:
        print(f"[!] get whitelist failed: {result.get('error', 'unknown error')}")
    return result


def whitelist(arg: str = "") -> bool:
    """Show or replace the TeamServer whitelist from a local text file."""
    if not _ensure_listener():
        print("[!] TeamServer is not connected")
        return False

    print("type 'show', 'save <text-file>', or 'quit'")
    _show()
    if arg.strip():
        _save_file(arg.strip())
        return True

    while True:
        try:
            raw = input("[ whitelist ] >>> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nreturn to main menu")
            return True
        if raw.lower() in QUIT_WORDS:
            print("return to main menu")
            return True
        if raw.lower() == "show":
            _show()
            continue
        parts = raw.split(None, 1)
        if len(parts) == 2 and parts[0].lower() in {"save", "load"}:
            _save_file(parts[1].strip())
            continue
        print("usage: show | save <text-file> | quit")


def _save_file(file_name: str) -> bool:
    path = Path(file_name).expanduser()
    if not path.is_file():
        print(f"[!] whitelist file not found: {path}")
        return False
    text = path.read_text(encoding="utf-8")
    if not _confirm_action():
        print("[!] whitelist update cancelled")
        return False
    from webSocket.whitelist import save_whitelist

    result = save_whitelist(text)
    if result.get("ok"):
        print(f"[+] Whitelist saved from {path}")
        return True
    print(f"[!] save whitelist failed: {result.get('error', 'unknown error')}")
    return False
