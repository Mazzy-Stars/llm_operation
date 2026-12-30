# llm_operation

A Python operations agent for a TeamServer WebSocket, PostgreSQL state, local files, and LLM tool calling.

The project can run in either mode:

- **Online mode:** TeamServer login, WebSocket routes, agent operations, and PostgreSQL synchronization.
- **Offline mode:** local PostgreSQL queries, local file tools, and LLM chat remain available when TeamServer is unreachable.

## Important status

This repository contains a working foundation, not a complete replacement for the TeamServer frontend. Only the Python wrappers listed in the API map are implemented. Unimplemented TeamServer routes are documented as unavailable and must not be guessed through the generic WebSocket function.

## Requirements

- Windows, Linux, or macOS
- Python 3.9+
- PostgreSQL with the required database available
- TeamServer access for remote operations
- An OpenAI-compatible or Anthropic-compatible LLM endpoint for remote AI
- Optional local LLM endpoint such as Ollama or LM Studio
- `GeoLite2-City.mmdb` for GeoIP features

Install the Python packages used by the project in your active environment. The main packages include:

```text
requests
urllib3
websocket-client
psycopg
```

The exact PostgreSQL driver and TLS dependencies must match the Python environment used to start the project.

## Configuration

Create the runtime configuration at the project root:

```text
config.json
```

Use `config.example.json` as a template. It contains placeholders only and must be replaced with local values before use.

Example structure:

```json
{
  "main_server": "127.0.0.1:8443",
  "main_server_path": "/websocket-route",
  "login_path": "/login",
  "user": "CHANGE_ME",
  "password": "CHANGE_ME",
  "proxy": "",
  "pgsql": {
    "host": "127.0.0.1",
    "port": 5432,
    "database": "CHANGE_ME",
    "user": "CHANGE_ME",
    "password": "CHANGE_ME"
  },
  "ai": {
    "endpoint": "https://api.example.invalid/v1",
    "api_key": "CHANGE_ME",
    "model": "CHANGE_ME",
    "provider": "openai",
    "reasoning_level": "medium",
    "proxy": "",
    "translate_input": true
  },
  "local_llm": {
    "endpoint": "http://127.0.0.1:11434/v1",
    "model": "CHANGE_ME",
    "api_key": "",
    "reasoning_level": "medium",
    "timeout": 120,
    "max_tokens": 4096,
    "translate_input": true
  },
  "ai_listener": {
    "enabled": true,
    "provider": "remote",
    "username": "ai",
    "allowed_users": [],
    "mention_sender": true
  }
}
```

`reasoning_level` accepts `off`, `low`, `medium`, or `high`. For OpenAI-compatible
providers it becomes `reasoning_effort`. For Anthropic, set `provider` to
`anthropic`; the same level enables extended thinking with a provider-safe token
budget. If `provider` is omitted, it is inferred from the endpoint URL.

For API-key rotation, `LLM_API_KEY` overrides `ai.api_key` without changing the
configuration file. Set it before starting the process and restart the listener.

For chat-triggered Agent inspection, use the live WebSocket tools rather than
the PostgreSQL history tool. `find_live_agents(host)` matches the current
`agentList`/`winAgentList` snapshot, and `inspect_live_agent_by_host(host)`
performs one bounded read-only inventory and returns the result for a final
Chinese summary. `ai.max_tool_steps` controls the model tool-call budget; after
the budget is reached the client makes one tool-free summarization request.

Do not commit real passwords, cookies, API keys, private keys, TeamServer listener JSON, chat uploads, or runtime logs.

## Start

From the project root:

```bash
python main.py
```

Startup performs these steps:

1. Load `config.json`.
2. Initialize or verify PostgreSQL schema.
3. Reset runtime-only connection and server-log tables.
4. Try to log in to TeamServer.
5. If login and WebSocket connection succeed, start the background chat AI listener.
6. Enter the terminal menu even if TeamServer is offline.

A failed TeamServer login does not prevent local PostgreSQL, local-file, or LLM features from starting. TeamServer-dependent commands return an offline error when used.

## Terminal menu

The terminal menu includes:

| Command | Purpose | Availability |
|---|---|---|
| `start server` | Start a TeamServer listener from a JSON file | TeamServer |
| `servers` | List locally stored listener records | PostgreSQL |
| `del server` | Stop and remove a listener | TeamServer |
| `logs` | Show local logs | PostgreSQL |
| `chat` | Show local chat history; send chat when online | PostgreSQL / TeamServer |
| `pgsql` | Show PostgreSQL status and tables | PostgreSQL |
| `ags` | List regular agents | PostgreSQL |
| `wags` | List Windows agents | PostgreSQL |
| `sessions` | Open an interactive shell session for an agent UID | TeamServer |
| `info` | Show full agent information | PostgreSQL |
| `conns` | List connection records | PostgreSQL |
| `msg listen` | Send one `msg`, then poll `getResults` | TeamServer |
| `generate` | Generate implant source code | TeamServer |
| `llm` | Start the configured third-party LLM chat | LLM endpoint |
| `ikey` | Insert an agent key | Not implemented as a safe dedicated wrapper |
| `loots` | List loot records | Not implemented |
| `cfile` | Upload a chat file | TeamServer |
| `help` | Display the menu | Local |
| `q` / `quit` | Exit | Local |

### Send a command and wait for its result

```text
msg listen
```

The command asks for a UID, command body, optional port, and timeout. It sends `msg` once, waits for acceptance, then repeatedly calls `getResults` with the same `uid` and `taskid`. An empty result is treated as not ready.

### Operate one agent in a shell session

```text
sessions <uid>
```

Or enter `sessions` and provide the UID when prompted. The session prompt is:

```text
[ <uid> ] shell >>>
```

Each line is sent using the same message format as the frontend terminal:

```json
{"command":"shell","args":["<user input>"]}
```

The client sends this as the TeamServer `msg` body, then polls `getResults` with the same UID and task ID. Type `quit`, `exit`, or `q` to return to the main menu.

### Generate implant source

```text
generate -system macos -server 6643
generate -system android -server 6643
generate -system linux -server 6643
generate -system windows -server 6643
```

The listener configuration is read from local PostgreSQL. The `agentcode` response is written to `agent.go` in the project root. The TeamServer must support the requested platform and the listener must have valid generation fields, including `keyPart`.

## LLM tools

Remote and local LLM clients share the same registered Python tools. The short reference used in both system prompts is:

```text
llm/readme_en.md
```

The loader is implemented in:

```text
llm/api_reference.py
```

The model receives the API map automatically; it does not need to construct arbitrary Python code.

### Team chat mention listener

When a TeamServer chat message mentions the current TeamServer login user, the background listener removes that mention, sends the task to the configured LLM, and posts the answer back into the same TeamServer team chat through `sendChat`. For example, if the login username is `ai`, only `@ai` triggers the listener; `@other-user` does not. The reply addresses the original sender when possible, for example:

```text
@operator The requested task completed successfully.
```

The listener starts automatically during `python main.py`, after TeamServer login and WebSocket connection succeed, and remains active while the main menu is running. On startup, it also sends `You can mention @<login-username> to assign me a task.` to the team chat. If TeamServer login or WebSocket connection fails, the application stays in offline mode and this listener is unavailable.

The startup announcement is sent whenever TeamServer login and the WebSocket connection succeed. The listener itself is enabled by default when `ai_listener` is omitted; set `"enabled": false` to disable task processing. The mention target always comes from the main TeamServer login username in `config.json`; it is not a fixed `@ai` token. Set `allowed_users` to a list of exact TeamServer usernames to restrict who can trigger tasks; an empty list allows all authenticated chat users. Messages sent by the current login user are ignored to prevent reply loops.

### Input language

Non-English text is translated to English before it is sent to either the remote or local model. Code, file paths, URLs, API names, identifiers, flags, numbers, quoted strings, and exact confirmation tokens are preserved as far as the translation request allows. English input is sent unchanged. Set `ai.translate_input` or `local_llm.translate_input` to `false` to disable this behavior for that provider.

### WebSocket tools

| Tool | Function | Status |
|---|---|---|
| `websocket_listen` | `websocket_listen()` | Implemented; TeamServer required |
| `local_chat_history` | `local_chat_history(limit)` | Implemented; local PostgreSQL |
| `websocket_send` | `websocket_send(path, body)` | Low-level escape hatch; use only with explicit route data |
| `send_chat` | `send_chat(message)` | Implemented; explicit user intent required |
| `start_server` | `start_server(config_path)` | Implemented; explicit user intent required |
| `delete_server` | `delete_server(port, remark)` | Implemented; explicit user intent required |
| `send_task_and_get_result` | `webSocket.index.send_task_and_get_result(...)` | Implemented; not currently registered as a separate LLM tool |
| `generate_agent_code` | `webSocket.index.generate_agent_code(...)` | Implemented; terminal wrapper available |

### Local file tools

Read-only tools:

- `local_file_info`
- `list_local_directory`
- `read_local_text_file`

Explicitly requested remote upload:

- `upload_local_chat_file`

The following operations require the exact argument `confirm=CONFIRM` supplied by the user:

- `execute_local_command`
- `write_local_text_file`
- `delete_local_path`
- `move_local_path`

The model must not invent or silently add the confirmation value.

## PostgreSQL synchronization

The `pgsql/` package stores local records for agents, Windows agents, connections, chats, logs, servers, plugins, and internal-network data.

The WebSocket listener persists supported snapshots and updates through modules under `webSocket/`:

- `agentList` / `updateIndex`
- `winAgentList` / `updateWinIndex`
- `listen` / `updateListen`
- `server` / `updateServer`
- `chat` / `updateChat`
- `log` / `updatelog`

Full snapshots and incremental updates are handled differently: snapshots replace local state, while updates merge or upsert records where supported.

## Implemented TeamServer API wrappers

The following routes have dedicated Python support or are used by implemented flows:

```text
sendChat
startServer
delserver
msg + getResults
agentcode
```

Some existing low-level helpers also cover parts of:

```text
insertKey
delInfo
delIndex
getMsg
chatFile
```

These partial helpers should not be treated as complete, safe LLM capabilities until a dedicated wrapper validates the response and synchronizes PostgreSQL.

## Not implemented or incomplete

The following features do not yet have complete dedicated Python wrappers and should be treated as unavailable unless a future implementation explicitly adds them:

```text
changeMsh
change
change_pro
getMsgMap
delMsgGet
delMsgMap
getFileList
getFileCache
delFileList
downloadlog
downloadChatFile
download_loot
delete_loot
changeResponseHead
insertPlugin
delPlugin
getNetdata
send_del* synchronization
onlineteamment
addteamment
getWhitelist
saveWhitelist
cleanup
uploadFile
upload_end
```

Binary upload and download routes require a text/binary frame state machine and are not equivalent to ordinary JSON requests.

## Project layout

```text
main.py                    Application entry point
terminal/terminal.py       Interactive terminal menu
llm/                       Remote/local LLM clients and tools
llm/readme_en.md           Short API map injected into both LLM prompts
pgsql/                     PostgreSQL schema and CRUD modules
webSocket/                 Transport, route wrappers, and synchronization
ascii/                     Startup ASCII art
GeoLite2-City.mmdb        GeoIP database
config.example.json        Sanitized configuration template
```

## Security notes

- Keep `config.json`, `cookies.txt`, TeamServer listener files, private keys, logs, chat uploads, and LLM context files local.
- Do not paste credentials into chat or source files.
- TLS certificate verification is deliberately relaxed in parts of the current TeamServer client because the deployment may use self-signed certificates. Use a trusted certificate and stricter verification in production.
- Remote mutations require explicit user intent.
- Local command and filesystem mutations require `confirm=CONFIRM` inside the Python function.
- A successful WebSocket `send()` is not proof that the TeamServer operation succeeded. Wrappers must wait for and validate the matching response.

## Verification

Compile the Python source files:

```bash
python -m py_compile main.py terminal/terminal.py \
  llm/*.py pgsql/*.py webSocket/*.py ascii/*.py
```

Run the application only after configuring PostgreSQL and `config.json`. TeamServer round-trip tests require an authorized live TeamServer and are not performed by the offline syntax checks.

## License

No license file is currently included. Add a license before distributing this project publicly.
