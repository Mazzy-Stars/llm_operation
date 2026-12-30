"""TeamServer team-member menu commands."""
from __future__ import annotations

from .common import _ensure_listener


def online_teammates(_arg: str = "") -> bool:
    """Show the current online TeamServer usernames and count."""
    if not _ensure_listener():
        print("[!] TeamServer is not connected")
        return False
    from webSocket.team import get_online_teammates

    result = get_online_teammates()
    if not result.get("ok"):
        print(f"[!] online teammates query failed: {result.get('error', 'unknown error')}")
        return False

    users = result.get("users") or []
    print(f"Online users: {result.get('count', len(users))}")
    for username in users:
        print(f"  - {username}")
    if not users:
        print("  (none)")
    return True
