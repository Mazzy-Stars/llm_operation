# LLM API Map (short reference)

This project uses Python wrappers. Do not build raw WebSocket JSON when a named wrapper exists.
TeamServer may be offline. Local PostgreSQL and local-file tools can still work offline.
Only report a remote action as successful when the Python tool returns success.
Non-English user input is translated to English before the model request; English input is unchanged.

## Connection and local data

| Capability | Python tool | Status |
|---|---|---|
| Check/list WebSocket messages | `websocket_listen()` | Implemented; requires TeamServer |
| Read local chat history | `local_chat_history(limit=100)` | Implemented; PostgreSQL only |
| Find agents by stored GeoIP area | `local_agents_by_area(area, limit=100)` | Read-only PostgreSQL query across regular and Windows agents |
| Find current online agents | `find_live_agents(host, timeout=10)` | Exact hostname match against WebSocket `agentList`/`winAgentList`; no PostgreSQL |
| Inspect one current online agent | `inspect_live_agent_by_host(host, timeout=30)` | One bounded read-only inventory after exact live-host lookup |
| List/read local files | `list_local_directory()`, `read_local_text_file()`, `local_file_info()` | Implemented |

## Implemented TeamServer wrappers

| API | Python tool | Notes |
|---|---|---|
| `sendChat` | `send_chat(message)` | User must explicitly request sending |
| `startServer` | `start_server(config_path)` | User must explicitly request; waits for response |
| `delserver` | `delete_server(port, remark="")` | User must explicitly request; waits for response |
| Generic route | `websocket_send(path, body)` | Escape hatch only; do not guess path/body |
| `msg` + `getResults` | `run_agent_command(uid, cmd, port="", timeout=30)` | Implemented LLM tool; sends once, polls the same `uid` + generated `taskid`, and returns the agent result. User must explicitly request the command. |
| Read-only Agent inventory | `collect_agent_inventory(uid, os_hint="", port="", timeout=30)` | Use when the user asks to inspect an Agent or says to send commands and check the output. Runs bounded OS, hardware, network, GPU, and runtime checks. |
| `agentcode` | `webSocket.index.generate_agent_code(system, server_port)` | Terminal command: `generate -system <os> -server <port>`; requires a valid listener/keyPart |

## Agent command execution

This section is authoritative for AI behavior. The registered LLM tools are `run_agent_command` and `collect_agent_inventory`; do not tell the user that `webSocket.index.send_task_and_get_result` is unavailable when these tools are present.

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

## Not implemented wrappers

The following TeamServer APIs do not yet have dedicated safe Python wrappers. Do not call them as if implemented:

`insertKey`, `delInfo`, `delIndex`, `delShellInnet`, `changeMsh`, `change`, `change_pro`,
`getMsg`, `getMsgMap`, `delMsgGet`, `delMsgMap`, `getFileList`, `getFileCache`, `delFileList`,
`downloadlog`, `downloadChatFile`, `download_loot`, `delete_loot`, `changeResponseHead`,
`insertPlugin`, `delPlugin`, `getNetdata`, `deleteChat`, `onlineteamment`, `addteamment`,
`getWhitelist`, `saveWhitelist`, `cleanup`, `uploadFile`, `chatFile`, `upload_end`.

For these, answer: `This API is not implemented in the Python wrapper yet.` Do not use `websocket_send` to guess a mutation flow.

## Rules

- Use string values for TeamServer identifiers (`uid`, `taskid`, `port`).
- `run_agent_command` and each command inside `collect_agent_inventory` return success only after `msg` was accepted and non-empty `getResults` output was received.
- TeamServer mutations require explicit user intent.
- Do not expose passwords, cookies, API keys, private keys, or full sensitive responses.
- Local command/file mutations require exact `confirm=CONFIRM`.
