"""TeamServer and agent-generation menu commands."""
from __future__ import annotations

import shlex
import getpass
import json
from pathlib import Path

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


def _server_config_for_export(row: dict) -> dict:
    """Convert internal database names back to TeamServer config names."""
    aliases = {
        "cert_path": "cert",
        "key_path": "key",
        "key_part": "keyPart",
    }
    return {
        aliases.get(key, key): value
        for key, value in row.items()
        if key != "updated_at"
    }


def download_server_config() -> bool:
    """Write one stored server configuration to a local JSON file."""
    from pgsql.servers import find_by_port

    port = input("server port: ").strip()
    if not port:
        print("[!] port is required")
        return False
    rows = find_by_port(port)
    if not rows:
        print(f"[!] server not found: {port}")
        return False
    if len(rows) == 1:
        row = rows[0]
    else:
        print("multiple server records found:")
        for index, item in enumerate(rows, 1):
            print(f"  {index}) {item.get('remark') or '-'}  {item.get('hostname') or '-'}")
        choice = input("select server number: ").strip()
        try:
            row = rows[int(choice) - 1]
        except (ValueError, IndexError):
            print("[!] invalid server selection")
            return False

    default_path = Path.cwd() / f"server_config_{port}.json"
    output = input(f"output path [{default_path}]: ").strip()
    output_path = Path(output or default_path).expanduser()
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(_server_config_for_export(row), ensure_ascii=False, indent=4, default=str),
            encoding="utf-8",
        )
    except OSError as exc:
        print(f"[!] config download failed: {type(exc).__name__}: {exc}")
        return False
    print(f"[+] server config written: {output_path}")
    return True


def add_team_member_menu() -> bool:
    """Interactively create a TeamServer user without echoing the password."""
    username = input("new TeamServer username: ").strip()
    password = getpass.getpass("new TeamServer password: ")
    if not username or not password:
        print("[!] username and password are required")
        return False
    if input("create this TeamServer user? [y/N]: ").strip().lower() not in {"y", "yes"}:
        print("[!] add user cancelled")
        return False
    if not _ensure_listener():
        print("[!] WebSocket is not connected")
        return False
    from webSocket.team import add_team_member
    try:
        result = add_team_member(username, password)
    except Exception as exc:
        print(f"[!] add TeamServer user error: {type(exc).__name__}: {exc}")
        return False
    if result.get("ok"):
        print(f"[+] TeamServer user added: {username}")
        return True
    print(f"[!] add TeamServer user failed: {result.get('message') or result.get('error', 'unknown error')}")
    return False


def team_chat_menu() -> bool:
    """Open the TeamServer team-chat menu from server management."""
    from .chat_commands import chat

    chat()
    return True


def logs_menu() -> bool:
    """Show recent PostgreSQL-persisted TeamServer logs."""
    from .chat_commands import show_logs

    show_logs()
    return True


def online_users_menu() -> bool:
    """Show the currently online TeamServer users."""
    from .team_commands import online_teammates

    return bool(online_teammates())


def whitelist_menu() -> bool:
    """View or manage the TeamServer whitelist."""
    from .whitelist_commands import whitelist

    return bool(whitelist())


def download_log_menu(arguments: str = "") -> bool:
    """Download the TeamServer log through the chunked download route."""
    try:
        values = shlex.split(str(arguments or ""))
    except ValueError as exc:
        print(f"[!] invalid download arguments: {exc}")
        return False
    if len(values) > 1:
        print("Usage: downloadlog [output-path]")
        return False
    output_path = Path(values[0]).expanduser() if values else None
    if not _ensure_listener():
        print("[!] WebSocket is not connected")
        return False
    from webSocket.download import download_log

    try:
        result = download_log(output_path=output_path)
    except Exception as exc:
        print(f"[!] log download error: {type(exc).__name__}: {exc}")
        return False
    print(f"[+] TeamServer log downloaded: {result['output_path']} ({result['size']} bytes)")
    return True


def change_response_head_menu(arguments: str = "") -> bool:
    """Change a listener response header: change head <port> '<json-object>'."""
    try:
        values = shlex.split(str(arguments or ""))
    except ValueError as exc:
        print(f"[!] invalid response header arguments: {exc}")
        return False
    if len(values) != 2:
        print("Usage: change head <port> '<json-object>'")
        print("Example: change head 8088 '{\"Cache-Control\":\"no-cache\"}'")
        return False
    port, response_head = values
    if not _ensure_listener():
        print("[!] WebSocket is not connected")
        return False
    from webSocket.server import change_response_head

    try:
        response = change_response_head(port, response_head)
    except Exception as exc:
        print(f"[!] response header update error: {type(exc).__name__}: {exc}")
        return False
    print(f"[+] response header updated for port {port}")
    return bool(response)


def clear_response_head_menu(arguments: str = "") -> bool:
    """Clear a listener response header: clear head <port>."""
    try:
        values = shlex.split(str(arguments or ""))
    except ValueError as exc:
        print(f"[!] invalid response header arguments: {exc}")
        return False
    if len(values) != 1:
        print("Usage: clear head <port>")
        return False
    port = values[0]
    if input(f"Clear response header for port {port}? [y/N]: ").strip().lower() not in {"y", "yes"}:
        print("[!] response header clear cancelled")
        return False
    if not _ensure_listener():
        print("[!] WebSocket is not connected")
        return False
    from webSocket.server import change_response_head

    try:
        response = change_response_head(port, "")
    except Exception as exc:
        print(f"[!] response header clear error: {type(exc).__name__}: {exc}")
        return False
    print(f"[+] response header cleared for port {port}")
    return bool(response)


def _plugin_command_args(arguments: str) -> tuple[list[str], str]:
    """Parse plugin arguments and return positional values plus selected OS."""
    tokens = shlex.split(str(arguments or ""))
    os_name = "win"
    positional = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.lower() in {"-os", "--os"}:
            if index + 1 >= len(tokens):
                raise ValueError("missing value for --os")
            os_name = tokens[index + 1]
            index += 2
            continue
        positional.append(token)
        index += 1
    return positional, os_name


def plugin_menu(arguments: str = "") -> bool:
    """Insert a plugin: plugin <remark> <codeword> <code> <parameter...>."""
    try:
        values, os_name = _plugin_command_args(arguments)
    except ValueError as exc:
        print(f"[!] {exc}")
        return False
    if len(values) < 4:
        print(
            "Usage: plugin <serverremark> <codeword> <quoted-code> "
            "<parameter1> [parameter2 ...] [--os win|linux|macos|android]"
        )
        print("Example: plugin teamserver test 'fmt.Println(msg-1)' argument1")
        return False
    remark, code_word, code = values[:3]
    parameter_desc = values[3:]
    if not _ensure_listener():
        print("[!] WebSocket is not connected")
        return False
    from webSocket.plugin import insert_plugin

    try:
        response = insert_plugin(
            remark,
            code_word,
            code,
            parameter_desc,
            os_name=os_name,
        )
    except Exception as exc:
        print(f"[!] plugin insert error: {type(exc).__name__}: {exc}")
        return False
    if isinstance(response, dict) and str(response.get("code", "")) == "200":
        print(f"[+] plugin inserted: {remark}/{os_name}/{code_word}")
        return True
    message = response.get("message", "unknown error") if isinstance(response, dict) else "no response"
    print(f"[!] plugin insert failed: {message}")
    return False


def delete_plugin_menu(arguments: str = "") -> bool:
    """Delete a plugin: delplugin <codeword> <serverremark>."""
    try:
        values, os_name = _plugin_command_args(arguments)
    except ValueError as exc:
        print(f"[!] {exc}")
        return False
    if len(values) != 2:
        print("Usage: delplugin <codeword> <serverremark> [--os win|linux|macos|android]")
        return False
    code_word, remark = values
    if input(f"Delete plugin {code_word} from {remark} ({os_name})? [y/N]: ").strip().lower() not in {"y", "yes"}:
        print("[!] plugin delete cancelled")
        return False
    if not _ensure_listener():
        print("[!] WebSocket is not connected")
        return False
    from webSocket.plugin import delete_plugin as route_delete_plugin

    try:
        response = route_delete_plugin(code_word, remark, os_name=os_name)
    except Exception as exc:
        print(f"[!] plugin delete error: {type(exc).__name__}: {exc}")
        return False
    if isinstance(response, dict) and str(response.get("code", "")) == "200":
        print(f"[+] plugin deleted: {remark}/{os_name}/{code_word}")
        return True
    message = response.get("message", "unknown error") if isinstance(response, dict) else "no response"
    print(f"[!] plugin delete failed: {message}")
    return False


def manager_server(initial_choice: str = "") -> bool:
    """Open the TeamServer server-management submenu."""
    options = {
        "start server": ("start a TeamServer listener", open_server),
        "servers": ("view stored server records", show_servers),
        "download config": ("download a stored server config", download_server_config),
        "addteamment": ("add a TeamServer team user", add_team_member_menu),
        "chat": ("open TeamServer team chat", team_chat_menu),
        "logs": ("show recent TeamServer logs", logs_menu),
        "online users": ("show online TeamServer users", online_users_menu),
        "whitelist": ("view and manage the TeamServer whitelist", whitelist_menu),
        "downloadlog": ("download the TeamServer log", download_log_menu),
        "change head": ("change a server response header JSON", change_response_head_menu),
        "clear head": ("clear a server response header", clear_response_head_menu),
        "plugin": ("insert a TeamServer plugin", plugin_menu),
        "delplugin": ("delete a TeamServer plugin", delete_plugin_menu),
        "del server": ("stop and delete a TeamServer listener", delete_server_menu),
    }
    aliases = {
        "view servers": "servers",
        "download server config": "download config",
        "add team user": "addteamment",
        "add team member": "addteamment",
        "insert plugin": "plugin",
        "delete plugin": "delplugin",
        "del plugin": "delplugin",
        "response head": "change head",
        "change response head": "change head",
        "changeresponsehead": "change head",
        "clear response head": "clear head",
    }
    # Keep the raw argument text: plugin Go code and parameter descriptions are
    # case-sensitive even though menu command names are not.
    pending_choice = str(initial_choice or "").strip()
    while True:
        print()
        print("=" * 52)
        print(" MANAGE SERVER")
        print("=" * 52)
        for title, (description, _) in options.items():
            print(f"  {title:<20} {description}")
        print("  q) return to main menu")
        print("=" * 52)
        if pending_choice:
            raw_choice = pending_choice
            pending_choice = ""
        else:
            try:
                raw_choice = input("[manager server] >>> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return True
        normalized_choice = raw_choice.lower()
        if normalized_choice in {"q", "quit", "exit"}:
            return True
        choice = aliases.get(normalized_choice, normalized_choice)
        item = options.get(choice)
        command_args = ""
        if item is None:
            try:
                parts = shlex.split(raw_choice)
            except ValueError as exc:
                print(f"[!] invalid manager server command: {exc}")
                continue
            for split_at in range(len(parts) - 1, 0, -1):
                candidate = " ".join(parts[:split_at]).lower()
                candidate = aliases.get(candidate, candidate)
                if candidate in options:
                    item = options[candidate]
                    choice = candidate
                    command_args = " ".join(shlex.quote(part) for part in parts[split_at:])
                    break
        if item is None:
            print("[!] invalid manager server choice")
            continue
        print(f"\n--- {choice} ---\n")
        try:
            if choice in {"plugin", "delplugin", "change head", "clear head"}:
                item[1](command_args)
            else:
                item[1]()
        except Exception as exc:
            print(f"[!] manager server error: {type(exc).__name__}: {exc}")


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
