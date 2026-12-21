"""TeamServer and agent-generation menu commands."""
from __future__ import annotations

import shlex

from .common import _PROJECT_ROOT, _ensure_listener

def open_server(file_path: str = ""):
    """读取配置文件并调用 startServer；支持菜单参数或交互输入。"""
    file_path = str(file_path or "").strip()
    if not file_path:
        print("  Starting the TeamServer listener requires a server configuration JSON file.")
        print("  Required fields include: port, path, protocol, remark, uid, hostname")
        print("  Example: C:\\Users\\Administrator\\Desktop\\project\\c11\\server_config_8088.json")
        print("  API route: startServer")
        file_path = input("server config JSON path: ").strip()
    if not file_path:
        print("[!] config path is required")
        return
    if not _ensure_listener():
        print("[!]  WebSocket is not connected")
        return
    from webSocket.server import start_server_from_file
    try:
        response = start_server_from_file(file_path)
        if isinstance(response, dict) and response.get("code") == 200:
            print(f"[+] server started on port {response.get('port', '?')}")
        else:
            message = response.get("message", "unknown error") if isinstance(response, dict) else "no response"
            print(f"[!] server start failed: {message}")
    except Exception as exc:
        print(f"[!] server start error: {type(exc).__name__}: {exc}")


def delete_server_menu():
    port = input("server port: ").strip()
    remark = input("server remark (optional): ").strip()
    if not port:
        print("[!] port is required")
        return
    if not _ensure_listener():
        print("[!]  WebSocket is not connected")
        return
    from webSocket.server import delete_server
    try:
        response = delete_server(port, remark=remark)
        if isinstance(response, dict) and response.get("code") == 200:
            print("[+] server deleted")
        else:
            message = response.get("message", "unknown error") if isinstance(response, dict) else "no response"
            print(f"[!] server delete failed: {message}")
    except Exception as exc:
        print(f"[!] server delete error: {type(exc).__name__}: {exc}")


def show_servers():
    from pgsql.servers import list_servers

    try:
        rows = list_servers(limit=500)
    except Exception as exc:
        print(f"[!] server query failed: {type(exc).__name__}: {exc}")
        return
    print("SERVER LIST")
    print("-" * 78)
    if not rows:
        print("  no servers")
    for row in rows:
        print(f"  {row.get('port', '-'):>5}  {row.get('remark') or '-':<18} "
              f"{row.get('protocol') or '-':<7} {row.get('hostname') or '-'}")
    print("-" * 78)


def generate_agent_code_menu(arguments: str = "") -> bool:
    """Generate agent source with: generate -system <os> -server <port>."""
    import shlex

    tokens = shlex.split(str(arguments or ""))
    values = {}
    index = 0
    while index < len(tokens):
        flag = tokens[index].lower()
        if flag not in {"-system", "--system", "-server", "--server"}:
            print(f"[!] unknown option: {tokens[index]}")
            return False
        if index + 1 >= len(tokens):
            print(f"[!] missing value for {tokens[index]}")
            return False
        values[flag.lstrip("-")] = tokens[index + 1]
        index += 2

    system = values.get("system", "").strip().lower()
    server_port = values.get("server", "").strip()
    if not system or not server_port:
        print("Usage: generate -system <macos|linux|windows|android> -server <port>")
        return False
    if not _ensure_listener():
        print("[!] TeamServer is not connected; agent code was not generated")
        return False

    from webSocket.index import generate_agent_code

    try:
        result = generate_agent_code(system=system, server_port=server_port)
        output_path = _PROJECT_ROOT / "agent.go"
        output_path.write_text(result["source"], encoding="utf-8")
        print(f"[+] agent source generated: {output_path}")
        print(f"[+] taskid: {result['taskid']}")
        return True
    except Exception as exc:
        print(f"[!] agent code generation failed: {type(exc).__name__}: {exc}")
        return False
