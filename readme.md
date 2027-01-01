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

### Background chat-AI mode

Run without the interactive terminal menu:

```bash
python3 main.py -background
```

Background mode requires a successful TeamServer login, a live WebSocket
listener, and an enabled `ai_listener` configuration. It waits for `SIGINT` or
`SIGTERM` instead of reading from stdin, so it can run with `nohup`:

```bash
nohup python3 main.py -background > main.log 2>&1 &
```

Mention the configured TeamServer login username in team chat to assign work
to the AI. Progress and the final response are sent back to that chat.

## Terminal menu

The terminal menu includes:

| Command | Purpose | Availability |
|---|---|---|
| `mserver` | Open the TeamServer server-management submenu | Local |
| `pgsql` | Show PostgreSQL status and tables | PostgreSQL |
| `ags` | List regular agents | PostgreSQL |
| `wags` | List Windows agents | PostgreSQL |
| `sessions` | Open an interactive shell session for an agent UID | TeamServer |
| `info` | Show full agent information | PostgreSQL |
| `conns` | List connection records | PostgreSQL |
| `msg listen` | Send one `msg`, then poll `getResults` | TeamServer |
| `security` | Create and control persisted, ordered Agent workflows | Local / TeamServer for execution |
| `generate` | Generate implant source code | TeamServer |
| `llm` | Start the configured third-party LLM chat | LLM endpoint |
| `ikey` | Insert an agent key | Not implemented as a safe dedicated wrapper |
| `loots` | List loot records | Not implemented |
| `cfile` | Upload a chat file | TeamServer |
| `help` | Display the menu | Local |
| `q` / `quit` | Exit | Local |

### Manage TeamServer servers and users

```text
mserver
```

The `mserver` submenu keeps server administration out of the main menu:

| Subcommand | Purpose |
|---|---|
| `start server` | Start a TeamServer listener from a JSON configuration file |
| `servers` | View stored server records |
| `download config` | Export a stored server record to a local JSON file |
| `addteamment` | Add a TeamServer user through the `addteamment` route |
| `chat` | Open TeamServer team chat and local chat history | PostgreSQL / TeamServer |
| `logs` | Show recent TeamServer logs | PostgreSQL |
| `online users` | Show online TeamServer users | TeamServer |
| `whitelist` | View and manage the TeamServer whitelist | TeamServer |
| `downloadlog` | Download the TeamServer log | TeamServer |
| `change head` | Change a listener response-header JSON through `changeResponseHead` | TeamServer |
| `plugin` | Insert a TeamServer plugin | TeamServer |
| `delplugin` | Delete a TeamServer plugin | TeamServer |
| `del server` | Stop and delete a TeamServer listener |

The `addteamment` flow reads the password with a hidden prompt, asks for explicit confirmation, sends `{username, password}` to `addteamment`, and reports success only after the matching response is received. `add team user` is accepted as a readable alias. The `chat` option shows local PostgreSQL history first, then enables TeamServer sending when the connection is available.

Inside the `chat` branch, download an attachment with:

```text
downloadChatFile <filename> [output-path]
```

The client follows the frontend's offset/chunkSize protocol, receives each binary frame, validates the declared offsets and sizes, and atomically writes the completed file. `download file <filename> [output-path]` is accepted as a readable alias.

To modify a listener response header from `mserver`, use:

```text
change head <port> '<json-object>'
clear head <port>
```

For example, `change head 8088 '{"Cache-Control":"no-cache"}'`. The client
validates that the value is a JSON object, sends the frontend
`changeResponseHead` payload, waits for the matching port and `code=200`, then
updates the local server record.

### Send a command and wait for its result

```text
msg listen
```

The command asks for a UID, command body, optional port, and timeout. It sends `msg` once, waits for acceptance, then repeatedly calls `getResults` with the same `uid` and `taskid`. An empty result is treated as not ready.

### Run a persisted multi-step Agent task

```text
security
```

The `security` submenu keeps the plan and lifecycle outside the model's free-form
tool loop. `create` records an exact authorized target, live Agent host/UID,
written authorization scope, and ordered command steps. `start` executes one step
at a time in a background worker. Each step stores its status and real result;
the worker stops on failure and never runs a later step after pause or cancel.

Use `status` or `wait` to monitor the task, `pause`/`resume` for a checkpoint, and
`report` to read completed or partial evidence. The manager persists checkpoints
to `llm/security_tasks.json` (ignored as runtime data); an in-progress task becomes
`paused` after process restart instead of being reported as running. If the
process stopped while a command was marked `running`, the step becomes
`interrupted` and resume requires an explicit `retry` choice after human review,
so the manager does not silently resend a possibly duplicated command. A pause or
cancel requested during a sleeping Agent command is cooperative: the current
command may finish, but no next step is started. The CLI requires the literal
`CONFIRM` for create, start, and resume, and requires a separate cancellation
confirmation.

### Operate one agent in a shell session

```text
sessions <uid>
```

Or enter `sessions` and provide the UID when prompted. The session prompt is:

```text
[ <uid> ] shell >>>
```

Inside a `sessions <uid>` session, use `netdata` (or `show netdata`) to request
the Agent's internal/network data. The command follows the frontend
`getNetdata` route and sends `{"uid": "<uid>"}`; the response is displayed as
`target` and `shell_innet` rows.

To delete one target shown by the network-data view, use one of:

```text
delnet <target>
delShellInnet <target>
delete net <target>
del net <target>
```

The client asks for confirmation, sends `{"uid": "<uid>", "target": "<target>",
"taskid": "<taskid>"}` to `delShellInnet`, and reports success only after the
response matches the UID, target, task ID, and `code=200`.

Each line is sent using the same message format as the frontend terminal:

```json
{"command":"shell","args":["<user input>"]}
```

The client sends this as the TeamServer `msg` body, then polls `getResults` with the same UID and task ID. Type `quit`, `exit`, or `q` to return to the main menu.

Inside the session, `msglist` fetches and prints both frontend message queues:

- `getMsg` -> request message queue.
- `getMsgMap` -> result message queue.

The queue requests include the session UID, require a matching successful response, and do not treat a generic buffered message as the result.

Additional session commands mirror the frontend Agent/file operations:

```text
filecache
delfile <index>
delrequest <index>
delresult <index>
reorder <source-index> <position>
ports <target> <range> <delay>
friends <target> <range> <delay>
getfile <path> <split-size>
loadfile <name> <split-size>
rename <path> <new-name>
settime <path> <datetime>
delay <seconds>
jitter <value>
version <version>
agent <feature> <args...>
```

`cleanup` is also available in the session menu, but it is a confirmed,
global TeamServer runtime-memory cleanup and does not target the selected UID.

Inside the LLM menu, these local commands do not consume a model request:

```text
show llm
switch llm <exact-model-id>
```

`show llm` requests the configured provider's `/models` endpoint. `switch llm` validates the exact ID against that response, updates the active `Chat` instance, and refreshes the prompt shown for subsequent requests. It does not rewrite `config.json`; restart the program to return to the configured model.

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

While a mentioned task is running, the listener sends safe progress messages to the same team chat, including the tool-loop step, model request/retry state, and Python-tool start/completion/failure. These messages contain only status text, tool names, argument names, step counts, retry counts, and exception types; request bodies, argument values, credentials, and model reasoning are not sent to the chat. The final answer is posted after the progress messages.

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
addteamment
onlineteamment
getWhitelist
saveWhitelist
msg + getResults
agentcode
```

Some existing low-level helpers also cover parts of:

```text
insertKey
delInfo
delIndex
getMsg
getMsgMap
chatFile
```

These partial helpers should not be treated as complete, safe LLM capabilities until a dedicated wrapper validates the response and synchronizes PostgreSQL.

## Not implemented or incomplete

The following features do not yet have complete dedicated Python wrappers and should be treated as unavailable unless a future implementation explicitly adds them:

```text
changeMsh
change
change_pro
delMsgGet
delMsgMap
getFileList
getFileCache
delFileList
download_loot
delete_loot
send_del* synchronization
cleanup
uploadFile
upload_end
```

Binary upload and download routes require a text/binary frame state machine and are not equivalent to ordinary JSON requests.

TeamServer plugin management is available under the `mserver` submenu:

```text
mserver plugin <serverremark> <codeword> <quoted-go-code> <parameter1> [parameter2 ...] [--os win|linux|macos|android]
mserver delplugin <codeword> <serverremark> [--os win|linux|macos|android]
```

The insert wrapper follows the frontend `insertPlugin` flow: `msg-1`, `msg-2`, and later placeholders are normalized to `msg1`, `msg2`, and wrapped in the generated Go `case` body. It waits for the matching TeamServer response before reporting success. Deletion requires an interactive confirmation and waits for the matching `delPlugin` response.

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
