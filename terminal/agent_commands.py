"""Agent listing, deletion, messaging, and operating-session commands."""
from __future__ import annotations

import json
import textwrap

from .common import _ensure_listener, _prompt_uid, _confirm_action

_WINDOW_AGENT_FIELDS = (
    "uid", "username", "host", "os", "version", "delay", "jitter",
    "executable", "online_time", "check_time", "external_ip", "local_ip",
    "current_dir", "server", "proto", "remarks", "mac_addresses", "cpu_info",
    "antivirus", "browsers", "chat_apps", "memory_info", "system_type",
    "architecture", "plugin_parameter", "area", "created_at", "updated_at",
)

_CLIENT_FIELDS = (
    "uid", "username", "host", "os", "version", "delay", "jitter",
    "executable", "online_time", "check_time", "external_ip", "local_ip",
    "current_dir", "server", "proto", "remarks", "area", "created_at",
    "updated_at",
)

_SUMMARY_FIELDS = (
    "uid", "username", "host", "os", "version", "delay", "jitter",
    "check_time", "remarks",
)

def _display_value(value) -> str:
    """將表格值轉成單行文本，不截斷原始內容。"""
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        import json

        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value).replace("\r", "\\r").replace("\n", "\\n")


def _summary_parts(row: dict) -> list[str]:
    """返回摘要中的鍵值對文本片段。"""
    parts = [f"external_ip|{_display_value(row.get('external_ip', ''))}"]
    parts.extend(
        f"{field}:{_display_value(row.get(field, ''))}"
        for field in _SUMMARY_FIELDS
    )
    return parts


def _agent_summary(row: dict, widths=None) -> str:
    """生成代理列表中的單行摘要，支持固定列寬對齊。"""
    parts = _summary_parts(row)
    if widths is not None:
        parts = [part.ljust(width) for part, width in zip(parts, widths)]
    return " | ".join(parts).rstrip()


def _print_agent_info(row: dict) -> None:
    """輸出代理摘要和數據庫中的全部字段。"""
    fields = list(_WINDOW_AGENT_FIELDS if "plugin_parameter" in row else _CLIENT_FIELDS)
    fields.extend(key for key in row if key not in fields)
    border = "-" * 132

    print(border)
    print(_agent_summary(row))
    print(border)
    for field in fields:
        value_lines = textwrap.wrap(
            _display_value(row.get(field, "")),
            width=108,
            break_long_words=True,
            break_on_hyphens=False,
        ) or [""]
        print(f"{field:<18}: {value_lines[0]}")
        for value_line in value_lines[1:]:
            print(f"{'':<20}{value_line}")
    print(border)


def _print_agent_rows(rows, *, windows: bool = False) -> None:
    """以單行摘要輸出代理資料庫記錄。"""
    if not rows:
        print("no agents")
        return

    widths = [
        max(len(parts[index]) for parts in map(_summary_parts, rows))
        for index in range(1 + len(_SUMMARY_FIELDS))
    ]
    summaries = [_agent_summary(row, widths) for row in rows]
    border = "-" * max(132, max(len(f"[+] {summary}") for summary in summaries))
    print(border)
    for summary in summaries:
        print(f"[+] {summary}")
        print(border)


def agents():
    """查詢 clients 表並輸出普通代理。"""
    from pgsql.clients import list_clients

    _print_agent_rows(list_clients(limit=500))


def windows_agents():
    """查詢 windows_clients 表並輸出 Windows 代理。"""
    from pgsql.windows_clients import list_windows_clients

    _print_agent_rows(list_windows_clients(limit=500), windows=True)


def agent_info(uid: str = "") -> None:
    """按 UID 查詢普通或 Windows 代理的完整信息。"""
    uid = _prompt_uid(uid)
    if not uid:
        return

    from pgsql.clients import get_client
    from pgsql.windows_clients import get_windows_client

    row = get_windows_client(uid) or get_client(uid)
    if not row:
        print(f"agent not found: {uid}")
        return
    _print_agent_info(row)


def conns():
    """查詢並顯示 pgsql.conns.py 裡的連接記錄。"""
    from pgsql.conns import list_conns

    rows = list_conns(limit=500)
    if not rows:
        print("no connections")
        return

    print(f"total: {len(rows)}")
    print("-" * 110)
    print(f"{'uid':<28} {'host':<24} {'shell_ip':<18} {'online_time':<22} area")
    print("-" * 110)
    for row in rows:
        print(
            f"{str(row.get('uid', ''))[:27]:<28} "
            f"{str(row.get('host', ''))[:23]:<24} "
            f"{str(row.get('shell_ip', ''))[:17]:<18} "
            f"{str(row.get('online_time', ''))[:21]:<22} "
            f"{row.get('area', '')}"
        )
    print("-" * 110)


def insertKey(uid: str = "") -> bool:
    """按 UID 請求服務端插入代理切換密鑰。"""
    uid = _prompt_uid(uid)
    if not uid:
        return False
    if not _ensure_listener():
        print("[!]  WebSocket is not connected")
        return False

    from webSocket.conn import send_insert_key

    return bool(send_insert_key(uid))


def delete_conns(uid: str = "") -> bool:
    """刪除服務端連接後同步刪除本地 conns 記錄。"""
    uid = _prompt_uid(uid)
    if not uid or not _confirm_action():
        return False
    if not _ensure_listener():
        print("[!]  WebSocket is not connected")
        return False

    from pgsql.conns import delete_conn
    from webSocket.conn import send_delete_key

    if not send_delete_key(uid):
        return False
    deleted = delete_conn(uid)
    print(f"[+]  Local connection record removed: {deleted}")
    return True


def _delete_info(uid: str, *, remove_agent_rows: bool) -> bool:
    """共用 delInfo 路由，按命令需要清理本地代理記錄。"""
    from webSocket.conn import send_delete_info

    remote_ok = bool(send_delete_info(uid))
    if not remove_agent_rows:
        return remote_ok

    from pgsql.clients import delete_client
    from pgsql.windows_clients import delete_windows_client

    # 本地資產同步清理，不因服務端回包缺少 taskid 而遺留記錄。
    deleted = delete_client(uid) + delete_windows_client(uid)
    print(f"[+]  Local agent records removed: {deleted}")
    if not remote_ok:
        print("[!]  Remote delete was not confirmed")
    return remote_ok


def delete_agents(uid: str = "") -> bool:
    """直接刪除服務端代理及 clients/windows_clients 本地記錄。"""
    uid = _prompt_uid(uid)
    if not uid:
        return False
    if not _ensure_listener():
        print("[!]  WebSocket is not connected")
        return False
    return _delete_info(uid, remove_agent_rows=True)


def delete_loots(uid: str = "") -> bool:
    """走與代理相同的 delInfo 路由；本地尚未建立 loots 表。"""
    uid = _prompt_uid(uid)
    if not uid or not _confirm_action():
        return False
    if not _ensure_listener():
        print("[!]  WebSocket is not connected")
        return False
    return _delete_info(uid, remove_agent_rows=False)


def msg_and_listen(uid: str = "") -> bool:
    """发送一次代理命令，并持续用相同 taskid 拉取 getResults。"""
    uid = _prompt_uid(uid)
    if not uid:
        return False
    command = input("agent message/command: ").strip()
    if not command:
        print("[!] message is required")
        return False
    port = input("port (optional, Enter to read PostgreSQL): ").strip()
    timeout_text = input("timeout seconds [600]: ").strip()
    try:
        timeout = int(float(timeout_text or "600"))
        if timeout <= 0:
            raise ValueError
    except ValueError:
        print("[!] timeout must be a positive number")
        return False
    if not _ensure_listener():
        print("[!] TeamServer is not connected; message was not sent")
        return False

    from webSocket.index import send_task_and_get_result

    print("[*] sending msg; the same taskid will be used for getResults polling")
    try:
        result = send_task_and_get_result(
            uid=uid, cmd=command, port=port, timeout=timeout, poll_interval=1.0
        )
    except KeyboardInterrupt:
        print("\n[!] result polling interrupted")
        return False
    except Exception as exc:
        print(f"[!] msg/getResults error: {type(exc).__name__}: {exc}")
        return False

    print(f"[+] taskid: {result['taskid']}")
    print("[+] result:")
    print(result["result"])
    return True


def msg(uid: str = "") -> bool:
    """兼容旧菜单名：发送消息并等待同一 taskid 的执行结果。"""
    return msg_and_listen(uid)


def _session_agent(uid: str) -> dict:
    """Return the current agent row, preferring Windows agents when present."""
    from pgsql.clients import get_client
    from pgsql.windows_clients import get_windows_client

    return get_windows_client(uid) or get_client(uid) or {}


def _decode_session_value(value):
    """Decode nested JSON values used by plugin_parameter."""
    value = value
    for _ in range(4):
        if not isinstance(value, str):
            break
        try:
            decoded = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            break
        if decoded == value:
            break
        value = decoded
    return value


def _session_plugin_map(row: dict) -> dict:
    """Return the agent's OS -> codeWord -> parameter descriptions map."""
    value = _decode_session_value(row.get("plugin_parameter", ""))
    return value if isinstance(value, dict) else {}


def _same_os(left: object, right: object) -> bool:
    left = str(left or "").strip().lower()
    right = str(right or "").strip().lower()
    return left == right or {left, right} <= {"win", "windows"}


def _session_plugin_group(row: dict) -> dict:
    plugins = _session_plugin_map(row)
    os_name = str(row.get("os") or "").strip().lower()
    if isinstance(plugins.get(os_name), dict):
        return plugins[os_name]
    for key, value in plugins.items():
        if _same_os(key, os_name) and isinstance(value, dict):
            return value
    return {}


def _plugin_words(value) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(part).strip() for part in value if str(part).strip()]
    return []


def _print_session_help() -> None:
    print("Agent session commands:")
    print("  shell <command>                  Send a shell command and get the result")
    print("  msg <json-or-command>             Send a raw agent message and get the result")
    print("  msglist                            Fetch request and result message queues")
    print("  netdata                            Query the Agent internal/network data")
    print("  delnet <target>                    Delete one Agent internal-network target")
    print("  delShellInnet <target>             Delete one Agent internal-network target")
    print("  delete net <target>                Delete one Agent internal-network target")
    print("  filecache                          Fetch file history and current file list")
    print("  delfile <index>                    Delete one file-history entry")
    print("  delresult <index>                  Delete one result-message entry")
    print("  delrequest <index>                 Delete one request-message entry")
    print("  reorder <source-index> <position>  Reorder one request message")
    print("  cleanup                            Clear TeamServer runtime memory (global)")
    print("  agent <feature> <args...>          Run a documented Agent feature")
    print("  ports <target> <range> <delay>     Run GET_PORTS")
    print("  friends <target> <range> <delay>   Run GET_U_FRIENDS")
    print("  getfile <path> <split-size>        Run GET_U_FILE")
    print("  loadfile <name> <split-size>       Run LOAD_U_FILE")
    print("  rename <path> <new-name>           Run CHANG_FILE_NAME")
    print("  settime <path> <datetime>          Run CHANG_FILE_TIME")
    print("  delay <seconds>                    Run GET_DELAY")
    print("  jitter <value>                     Run GET_JITTER")
    print("  version <version>                  Run SWITCH_VERSION")
    print("  show file                         Send LOOK_UP_FILE for the agent current_dir")
    print("  show netdata                      Query the Agent internal/network data")
    print("  show plugin                       List the agent plugins and parameter details")
    print("  plugin <Remark> <p1,p2,...>      Validate parameters and send a plugin message")
    print("  help                              Show this help")
    print("  quit                              Return to the main menu")


def _print_session_result(result) -> None:
    if isinstance(result, dict):
        print(f"[+] taskid: {result.get('taskid', '-')}")
        print(result.get("result", ""))
    else:
        print(result)


def _send_session_message(uid: str, command: str, *, timeout: int = 600) -> bool:
    from webSocket.index import send_task_and_get_result

    try:
        result = send_task_and_get_result(
            uid=uid,
            cmd=command,
            timeout=timeout,
            poll_interval=1.0,
        )
    except KeyboardInterrupt:
        print("[!] request interrupted")
        return False
    except Exception as exc:
        print(f"[!] request failed: {type(exc).__name__}: {exc}")
        return False
    _print_session_result(result)
    return True


def _show_session_file(uid: str, row: dict) -> bool:
    current_dir = str(row.get("current_dir") or "").strip()
    if not current_dir:
        print("[!] current_dir is empty")
        return False
    command = json.dumps(
        {"command": "LOOK_UP_FILE", "args": [current_dir]},
        ensure_ascii=False,
    )
    print(f"[*] LOOK_UP_FILE {current_dir}")
    return _send_session_message(uid, command)


def _session_file_history(uid: str, argument: str = "") -> bool:
    from webSocket.session import get_file_history

    taskid = str(argument or "").strip()
    try:
        result = get_file_history(uid, taskid=taskid)
    except Exception as exc:
        print(f"[!] file history request failed: {type(exc).__name__}: {exc}")
        return False
    print("AGENT FILE HISTORY")
    print("-" * 88)
    cache = result.get("cache", [])
    if cache:
        for index, item in enumerate(cache):
            print(f"[{index}] {item}")
    else:
        print("(empty cache)")
    print("CURRENT FILE LIST")
    print("-" * 88)
    print(result.get("file_list") or "(empty)")
    return True


def _delete_session_file(uid: str, argument: str) -> bool:
    from webSocket.session import delete_file_history

    index = str(argument or "").strip()
    if not index.isdigit():
        print("usage: delfile <index>")
        return False
    if input(f"Delete file-history entry {index}? [y/N]: ").strip().lower() not in {"y", "yes"}:
        print("[!] file-history delete cancelled")
        return False
    try:
        delete_file_history(uid, index)
    except Exception as exc:
        print(f"[!] file-history delete failed: {type(exc).__name__}: {exc}")
        return False
    print(f"[+] file-history entry deleted: {index}")
    return True


def _delete_session_result(uid: str, argument: str) -> bool:
    from webSocket.session import delete_message_result

    index = str(argument or "").strip()
    if not index.isdigit():
        print("usage: delresult <index>")
        return False
    if input(f"Delete result-message entry {index}? [y/N]: ").strip().lower() not in {"y", "yes"}:
        print("[!] result-message delete cancelled")
        return False
    try:
        delete_message_result(uid, index)
    except Exception as exc:
        print(f"[!] result-message delete failed: {type(exc).__name__}: {exc}")
        return False
    print(f"[+] result-message entry deleted: {index}")
    return True


def _delete_session_request(uid: str, argument: str) -> bool:
    from webSocket.session import delete_message_request

    index = str(argument or "").strip()
    if not index.isdigit():
        print("usage: delrequest <index>")
        return False
    if input(f"Delete request-message entry {index}? [y/N]: ").strip().lower() not in {"y", "yes"}:
        print("[!] request-message delete cancelled")
        return False
    try:
        delete_message_request(uid, index)
    except Exception as exc:
        print(f"[!] request-message delete failed: {type(exc).__name__}: {exc}")
        return False
    print(f"[+] request-message entry deleted: {index}")
    return True


def _cleanup_session_memory() -> bool:
    from webSocket.session import cleanup_memory

    if input("Clear TeamServer runtime memory globally? [y/N]: ").strip().lower() not in {"y", "yes"}:
        print("[!] cleanup cancelled")
        return False
    try:
        cleanup_memory()
    except Exception as exc:
        print(f"[!] cleanup failed: {type(exc).__name__}: {exc}")
        return False
    print("[+] cleanup request sent")
    return True


def _reorder_session_message(uid: str, argument: str) -> bool:
    from webSocket.session import reorder_message

    parts = str(argument or "").split()
    if len(parts) != 2 or not all(item.isdigit() for item in parts):
        print("usage: reorder <source-index> <position>")
        return False
    try:
        reorder_message(uid, parts[0], parts[1])
    except Exception as exc:
        print(f"[!] message reorder failed: {type(exc).__name__}: {exc}")
        return False
    print(f"[+] message reordered: {parts[0]} -> {parts[1]}")
    return True


def _run_session_agent_feature(uid: str, argument: str) -> bool:
    from webSocket.session import run_agent_feature

    parts = str(argument or "").split()
    if not parts:
        print("usage: agent <feature> <args...>")
        return False
    try:
        result = run_agent_feature(uid, parts[0], parts[1:])
    except Exception as exc:
        print(f"[!] Agent feature failed: {type(exc).__name__}: {exc}")
        return False
    _print_session_result(result.get("result"))
    return True


def _show_session_netdata(uid: str) -> bool:
    """Fetch and display the Agent network data through getNetdata."""
    from webSocket.net import get_net_data

    try:
        result = get_net_data(uid)
    except Exception as exc:
        print(f"[!] network data request failed: {type(exc).__name__}: {exc}")
        return False

    rows = result.get("data", [])
    print("AGENT NETWORK DATA")
    print("-" * 88)
    if not rows:
        print("(empty)")
        return True
    for index, item in enumerate(rows, 1):
        if not isinstance(item, dict):
            print(f"[{index}] {item}")
            continue
        target = str(item.get("target") or "").strip() or "-"
        innet = item.get("shell_innet")
        if isinstance(innet, list):
            innet_text = ", ".join(str(value) for value in innet if value not in (None, "")) or "-"
        else:
            innet_text = str(innet or "-")
        print(f"[{index}] target={target}  shell_innet={innet_text}")
    print("-" * 88)
    return True


def _delete_session_netdata(uid: str, argument: str) -> bool:
    """Delete one target from the Agent network-data view."""
    target = str(argument or "").strip()
    if not target:
        print("usage: delnet <target>")
        return False
    if input(f"Delete network target {target}? [y/N]: ").strip().lower() not in {"y", "yes"}:
        print("[!] network target delete cancelled")
        return False
    from webSocket.net import delete_shell_innet

    try:
        response = delete_shell_innet(uid, target)
    except Exception as exc:
        print(f"[!] network target delete failed: {type(exc).__name__}: {exc}")
        return False
    print(f"[+] network target deleted: {response.get('target', target)}")
    return True


def _show_session_message_queues(uid: str) -> bool:
    """Fetch and print both queues used by the frontend message dialog."""
    from webSocket.conn import get_message_queues

    try:
        result = get_message_queues(uid)
    except Exception as exc:
        print(f"[!] message queue request failed: {type(exc).__name__}: {exc}")
        return False

    print("REQUEST MESSAGE QUEUE")
    print("-" * 88)
    messages = result.get("messages", [])
    if messages:
        for index, item in enumerate(messages):
            print(f"[{index}] {item}")
    else:
        print("(empty)")
    print("RESULT MESSAGE QUEUE")
    print("-" * 88)
    results = result.get("results", [])
    if results:
        for index, item in enumerate(results):
            print(f"[{index}] {item}")
    else:
        print("(empty)")
    if not result.get("ok"):
        print("[!] one or more queue requests failed")
        for key in ("message_queue", "result_queue"):
            queue = result.get(key, {})
            if not queue.get("ok"):
                print(f"    {queue.get('path', key)}: {queue.get('error', 'request failed')}")
    return bool(result.get("ok"))


def _show_session_plugins(row: dict) -> bool:
    from pgsql.plugins import list_plugins

    group = _session_plugin_group(row)
    if not group:
        print("no loaded plugins for this agent")
        return True

    try:
        definitions = list_plugins(limit=1000)
    except Exception as exc:
        print(f"[!] plugin query failed: {type(exc).__name__}: {exc}")
        definitions = []
    by_code = {
        str(item.get("code_word") or "").strip().lower(): item
        for item in definitions
        if _same_os(item.get("os"), row.get("os"))
    }
    print("CURRENT AGENT PLUGINS")
    print("-" * 88)
    for code_word, descriptions in group.items():
        code_word = str(code_word).strip()
        item = by_code.get(code_word.lower(), {})
        remark = str(item.get("remark") or "-")
        params = _plugin_words(item.get("parameter"))
        desc = _plugin_words(descriptions)
        if not desc:
            desc = _plugin_words(item.get("parameter_desc"))
        print(
            f"  {remark}  codeWord={code_word}  "
            f"parameters={len(params) if params else len(desc)}"
        )
        if desc:
            print(f"      descriptions: {', '.join(desc)}")
    print("-" * 88)
    return True


def _send_session_plugin(uid: str, row: dict, argument: str) -> bool:
    from pgsql.plugins import list_plugins

    parts = argument.split(None, 1)
    remark = parts[0].strip() if parts else ""
    raw_params = parts[1].strip() if len(parts) == 2 else ""
    values = _plugin_words(raw_params)
    if not remark:
        print("usage: plugin <Remark> <Parameter1,Parameter2,...>")
        return False

    group = _session_plugin_group(row)
    if not group:
        print("[!] current agent has no plugin_parameter data")
        return False
    try:
        definitions = list_plugins(limit=1000)
    except Exception as exc:
        print(f"[!] plugin query failed: {type(exc).__name__}: {exc}")
        return False

    candidates = [
        item for item in definitions
        if _same_os(item.get("os"), row.get("os"))
        and str(item.get("remark") or "").strip().lower() == remark.lower()
    ]
    candidates = [
        item for item in candidates
        if any(
            str(item.get("code_word") or "").strip().lower() == str(code).strip().lower()
            for code in group
        )
    ]
    if not candidates:
        print(f"[!] plugin Remark not found on this agent: {remark}")
        return False
    plugin = candidates[0]
    code_word = str(plugin.get("code_word") or "").strip()
    expected = _plugin_words(plugin.get("parameter"))
    descriptions = _plugin_words(plugin.get("parameter_desc"))
    if not expected:
        group_values = next(
            (
                value for key, value in group.items()
                if str(key).strip().lower() == code_word.lower()
            ),
            [],
        )
        expected = _plugin_words(group_values)
    if len(values) != len(expected):
        labels = descriptions or expected
        print(
            f"[!] {remark} requires {len(expected)} parameter(s), "
            f"but received {len(values)}"
        )
        if labels:
            print(f"    expected: {', '.join(labels)}")
        return False
    if any(value == "" for value in values):
        print("[!] plugin parameters cannot be empty")
        return False

    command = json.dumps(
        {"command": code_word, "args": values},
        ensure_ascii=False,
    )
    print(f"[*] plugin {remark} -> {code_word} ({len(values)} parameter(s))")
    return _send_session_message(uid, command)


def sessions(uid: str = "") -> bool:
    """Open the interactive operating-agent session for one agent UID."""
    uid = _prompt_uid(uid)
    if not uid:
        return False
    if not _ensure_listener():
        print("[!] TeamServer is not connected; session was not opened")
        return False

    row = _session_agent(uid)
    print(f"[+] operating agent: {uid}")
    _print_session_help()
    while True:
        try:
            message = input(f"[ {uid} ] >>> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n[!] session closed")
            return True

        if message.lower() in {"q", "quit", "exit"}:
            print("[+] session closed")
            return True
        if not message:
            continue
        command, _, argument = message.partition(" ")
        command = command.lower()
        argument = argument.strip()
        if command == "help":
            _print_session_help()
        elif command in {"shell", "msg"}:
            if not argument:
                print(f"usage: {command} <command>")
                continue
            if command == "shell":
                argument = json.dumps(
                    {"command": "shell", "args": [argument]},
                    ensure_ascii=False,
                )
            _send_session_message(uid, argument)
        elif command == "show" and argument.lower() == "file":
            _show_session_file(uid, _session_agent(uid) or row)
        elif command == "show" and argument.lower() == "plugin":
            _show_session_plugins(_session_agent(uid) or row)
        elif command == "netdata" and not argument:
            _show_session_netdata(uid)
        elif command == "show" and argument.lower() == "netdata":
            _show_session_netdata(uid)
        elif command == "delnet":
            _delete_session_netdata(uid, argument)
        elif command == "delshellinnet":
            _delete_session_netdata(uid, argument)
        elif command == "delete" and argument.lower().startswith("net "):
            _delete_session_netdata(uid, argument[4:].strip())
        elif command == "del" and argument.lower().startswith("net "):
            _delete_session_netdata(uid, argument[4:].strip())
        elif command == "msglist" and not argument:
            _show_session_message_queues(uid)
        elif command == "filecache":
            _session_file_history(uid, argument)
        elif command == "delfile":
            _delete_session_file(uid, argument)
        elif command == "delresult":
            _delete_session_result(uid, argument)
        elif command in {"delrequest", "delmsgget"}:
            _delete_session_request(uid, argument)
        elif command == "reorder":
            _reorder_session_message(uid, argument)
        elif command == "cleanup":
            _cleanup_session_memory()
        elif command == "agent":
            _run_session_agent_feature(uid, argument)
        elif command in {"ports", "friends"}:
            feature = "GET_PORTS" if command == "ports" else "GET_U_FRIENDS"
            _run_session_agent_feature(uid, f"{feature} {argument}")
        elif command in {"getfile", "loadfile", "rename", "settime", "delay", "jitter", "version"}:
            feature = {
                "getfile": "GET_U_FILE",
                "loadfile": "LOAD_U_FILE",
                "rename": "CHANG_FILE_NAME",
                "settime": "CHANG_FILE_TIME",
                "delay": "GET_DELAY",
                "jitter": "GET_JITTER",
                "version": "SWITCH_VERSION",
            }[command]
            _run_session_agent_feature(uid, f"{feature} {argument}")
        elif command == "plugin":
            _send_session_plugin(uid, row, argument)
        else:
            print("[!] unknown command; type help")
