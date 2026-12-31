# LLM API Map (short reference)

This project uses Python wrappers. Do not build raw WebSocket JSON when a named wrapper exists.
TeamServer may be offline. Local PostgreSQL and local-file tools can still work offline.
Only report a remote action as successful when the Python tool returns success.
Non-English user input is translated to English before the model request; English input is unchanged.

## Runtime progress output

This reference is injected into the model system prompt; it is documentation, not executable Python. Tool calls are dispatched through `_invoke_tool()` in `llm/llm.py` and `llm/local_llm.py`. The terminal prints safe progress lines while the background task is running:

```text
[LLM] model tool loop step 1/4
[LLM] translating user input before the model request
[LLM] requesting model response (attempt 1/3)
[LLM] calling Python tool: online_teammates (arguments: timeout)
[LLM] Python tool completed: online_teammates
[LLM] model response received
```

Only the tool name and argument names are printed. Argument values, passwords, API keys, cookies, and request bodies are never included in progress output. Tool failures print the tool name and exception type, then return the failure result to the model for summarization.

## Connection and local data

| Capability | Python tool | Status |
|---|---|---|
| Check/list WebSocket messages | `websocket_listen()` | Implemented; requires TeamServer |
| Read local chat history | `local_chat_history(limit=100)` | Implemented; PostgreSQL only |
| Find online hosts by GeoIP area | `online_agents_by_area(area, limit=100)` | Read-only `conns`/listen snapshot query; accepts Chinese or English names, returns connection count and deduplicated host count |
| Group all online hosts by GeoIP area | `online_area_distribution(limit=1000)` | Read-only `conns`/listen snapshot query; returns every stored area, connection count, and deduplicated host count |
| Read local recon files | `read_recon_pipeline_files()` | Reads the local `SKILL.md` and `scripts/recon.ps1` together; no TeamServer file access |
| Run local recon script | `run_recon_pipeline(domain, wordlist_dir, confirm="CONFIRM")` | Runs the fixed local PowerShell script after exact confirmation |
| Run one command on a named Agent | `run_agent_command_for_host(host, uid, cmd, port="", timeout=30)` | Validates the exact live host/UID pair before sending and polling `getResults` |
| Find agents by stored GeoIP area | `local_agents_by_area(area, limit=100)` | Read-only historical PostgreSQL query across regular and Windows agents; not an online-status query |
| Find current online agents | `find_live_agents(host, timeout=10)` | Exact hostname match against WebSocket `agentList`/`winAgentList`; no PostgreSQL |
| Inspect one current online agent | `inspect_live_agent_by_host(host, timeout=30)` | One bounded read-only inventory after exact live-host lookup |
| List/read local files | `list_local_directory()`, `read_local_text_file()`, `local_file_info()` | Implemented |

## Implemented TeamServer wrappers

| API | Python tool | Notes |
|---|---|---|
| `sendChat` | `send_chat(message)` | User must explicitly request sending |
| `startServer` | `start_server(config_path)` | User must explicitly request; waits for response |
| `delserver` | `delete_server(port, remark="")` | User must explicitly request; waits for response |
| `addteamment` | `add_team_member(username, password)` | Terminal: `mserver` -> `addteamment`; hidden password prompt and explicit confirmation |
| `onlineteamment` | `online_teammates(timeout=10)` | Read-only live TeamServer query |
| `getWhitelist` | `get_whitelist(timeout=10)` | Read-only live TeamServer query |
| `saveWhitelist` | `save_whitelist(text, timeout=10)` | Explicit replacement only; sends exact supplied text |
| Generic route | `websocket_send(path, body)` | Escape hatch only; do not guess path/body |
| `msg` + `getResults` | `run_agent_command(uid, cmd, port="", timeout=30)` | Implemented LLM tool; sends once, polls the same `uid` + generated `taskid`, and returns the agent result. User must explicitly request the command. |
| Read-only Agent inventory | `collect_agent_inventory(uid, os_hint="", port="", timeout=30)` | Use when the user asks to inspect an Agent or says to send commands and check the output. Runs bounded OS, hardware, network, GPU, and runtime checks. |
| `agentcode` | `webSocket.index.generate_agent_code(system, server_port)` | Terminal command: `generate -system <os> -server <port>`; requires a valid listener/keyPart |

## Agent command execution

This section is authoritative for AI behavior. The registered LLM tools are `run_agent_command`, `run_agent_command_for_host`, and `collect_agent_inventory`; do not tell the user that `webSocket.index.send_task_and_get_result` is unavailable when these tools are present.

For a local recon request, call `read_recon_pipeline_files({})` first. It reads the
fixed files on the machine running the AI process:
`C:\\Users\\Administrator\\Desktop\\project\\SKILL.md` and
`C:\\Users\\Administrator\\Desktop\\project\\scripts\\recon.ps1`.
If the user supplies an exact domain and wordlist directory and explicitly confirms
execution, call `run_recon_pipeline` with `confirm="CONFIRM"`; do not use
`read_local_text_file` through TeamServer or invent a different script path.

For a command on a named live Agent, call `run_agent_command_for_host` with the
exact `host`, exact `uid`, and exact user-requested `cmd`. The wrapper verifies the
host/UID pair against the live Agent snapshot, resolves the listener port when
needed, sends one bounded command, and waits for non-empty `getResults`. If the
pair is not found, stop and report that result.

When the user explicitly asks to run a command on a known Agent, call:

```json
{
  "uid": "exact Agent UID",
  "cmd": "exact command requested by the user",
  "port": "optional listener port",
  "timeout": 30
}
```

Execution flow:

1. Confirm that the user provided or the current TeamServer data contains the exact `uid`.
2. Preserve a user supplied command exactly. If the user explicitly asks to "send some commands", "check the output", or inspect the Agent environment without naming individual commands, call `collect_agent_inventory` instead of asking the user to write the inventory commands.
3. Call `run_agent_command` with the exact `uid` and `cmd` when a specific command is supplied. Supply `port` only when known; the wrapper resolves it from PostgreSQL otherwise. Plain shell text is automatically wrapped as `{"command":"shell","args":["..."]}` before it is sent to the Agent.
4. The wrapper sends one `msg`, waits for the TeamServer acceptance response, then polls `getResults` with the same `uid` and generated `taskid` until non-empty output or timeout.
5. Report the returned `result` as the Agent output. Report `ok=false`, connection errors, Agent errors, and timeouts as failures.

A heartbeat or an online status proves only that the Agent is connected. It is not command output. Do not claim that a command was sent or completed unless the relevant tool was called and returned its result. If the user asks for a general environment assessment, use `collect_agent_inventory` with the exact UID already present in the conversation or current TeamServer data; do not wait for the user to repeat standard read-only commands. If the tool is missing from the provider's live tool list, report a tool registration/version problem instead of claiming that the Python wrapper does not exist.

## Local file tools

| Tool | Behavior |
|---|---|
| `upload_local_chat_file(path)` | Explicitly requested chat upload; requires TeamServer |
| `execute_local_command(..., confirm="CONFIRM")` | Requires exact user confirmation; never invent `CONFIRM` |
| `write_local_text_file(..., confirm="CONFIRM")` | Requires exact user confirmation |
| `delete_local_path(..., confirm="CONFIRM")` | Requires exact user confirmation |
| `move_local_path(..., confirm="CONFIRM")` | Requires exact user confirmation |

## Terminal-only TeamServer wrappers

These routes have Python wrappers but are not automatic LLM tools. Do not
claim they are unavailable; if the user explicitly asks for one, direct them
to the documented terminal/session command rather than guessing a raw route:

`insertKey`, `delInfo`, `delIndex`, `changeMsh`, `change`, `change_pro`,
`getMsg`, `getMsgMap`, `delMsgGet`, `delMsgMap`, `getFileList`, `getFileCache`,
`delFileList`, `download_loot`, `delete_loot`, `deleteChat`, `cleanup`,
`uploadFile`, `chatFile`, `upload_end`.

Do not use `websocket_send` to guess a mutation flow. Only use a named Python
tool or the documented terminal/session command.

For a question such as "which online hosts are in 重庆", call
`online_agents_by_area({"area": "重庆"})`. This is a read-only query over the
current `conns`/listen snapshot, not the historical `clients` tables. The tool
normalizes common Chinese and English GeoIP names such as `重庆` and
`Chongqing`, reports `connection_count` for matching UIDs, and reports
`host_count` plus grouped `hosts` so duplicate connections are not counted as
separate machines.

For a question such as "which regions contain all online hosts" or "按地区统计
全部在线主机", call `online_area_distribution({})` once. It groups the complete
`conns`/listen snapshot by the stored GeoIP `area` field and returns every area,
its `connection_count`, deduplicated `host_count`, and grouped host records. Do
not infer a region from a hostname or IP address, and do not query one guessed
region at a time.

The `insertPlugin` and `delPlugin` routes are implemented as explicit terminal operations under `mserver`; they are not registered as automatic LLM mutation tools. Use the terminal syntax documented in the project README and require explicit user intent before either mutation.

`downloadChatFile` is available inside the interactive `chat` branch, and `downloadlog` is available inside the `mserver` branch. Both use a validated offset/chunkSize text-plus-binary download flow and write the completed file locally; they are terminal operations, not automatic LLM tools.

## Rules

- Use string values for TeamServer identifiers (`uid`, `taskid`, `port`).
- `run_agent_command` and each command inside `collect_agent_inventory` return success only after `msg` was accepted and non-empty `getResults` output was received.
- TeamServer mutations require explicit user intent.
- Do not expose passwords, cookies, API keys, private keys, or full sensitive responses.
- Local command/file mutations require exact `confirm=CONFIRM`.
