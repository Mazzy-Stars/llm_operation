"""Loot menu commands."""
from __future__ import annotations

from .common import QUIT_WORDS, _confirm_action, _ensure_listener

def _print_loot_rows(rows) -> None:
    print("LOOT LIST")
    print("-" * 96)
    if not rows:
        print("  no loot")
        print("-" * 96)
        return
    for row in rows:
        uid = str(row.get("uid") or "-")
        host = str(row.get("host") or "-")
        files = row.get("files") or []
        print(f"  [{uid}] {host}  ({len(files)} file(s))")
        for item in files:
            print(
                f"      {item.get('name', '-'):<36} "
                f"{str(item.get('size_kb', 0)):>10} KB  {item.get('mod_time', '')}"
            )
    print("-" * 96)


def loots(_arg: str = "") -> bool:
    """Enter the loot shell: show, download UID/file, delete UID/file."""
    from pgsql.loot import list_loots

    def show() -> None:
        try:
            _print_loot_rows(list_loots(limit=500))
        except Exception as exc:
            print(f"[!] loot query failed: {type(exc).__name__}: {exc}")

    print("type 'show', 'download uid/file', 'delete uid/file', or 'quit'")
    show()
    while True:
        try:
            raw = input("[ loot ] >>> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nreturn to main menu")
            return True
        if raw.lower() in QUIT_WORDS:
            print("return to main menu")
            return True
        if not raw:
            continue
        parts = raw.split(None, 1)
        command = parts[0].lower()
        argument = parts[1].strip() if len(parts) == 2 else ""
        if command == "show":
            show()
            continue
        if command not in {"download", "delete"}:
            print("usage: show | download uid/file | delete uid/file | quit")
            continue
        if "/" not in argument:
            print(f"usage: {command} uid/file")
            continue
        uid, filename = argument.split("/", 1)
        uid, filename = uid.strip(), filename.strip()
        if not uid or not filename or "/" in filename or "\\" in filename:
            print("[!] use a safe path in the form uid/file")
            continue
        if not _ensure_listener():
            print("[!] TeamServer is not connected")
            continue
        try:
            if command == "download":
                from webSocket.loot import download_loot
                result = download_loot(uid, filename)
                print(f"[+] downloaded {result['size']} bytes to {result['path']}")
            else:
                if not _confirm_action():
                    print("[!] delete cancelled")
                    continue
                from webSocket.loot import delete_loot
                response = delete_loot(uid, filename)
                if isinstance(response, dict) and response.get("code") in (200, "200"):
                    print(f"[+] deleted {uid}/{filename}")
                else:
                    print("[!] delete failed")
        except Exception as exc:
            print(f"[!] loot {command} error: {type(exc).__name__}: {exc}")
