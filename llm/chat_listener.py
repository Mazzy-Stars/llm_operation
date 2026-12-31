"""Run tasks mentioning the current TeamServer login user."""

from __future__ import annotations

import json
import queue
import re
import threading
from typing import Any, Optional

from webSocket import webSocket


class ChatAIListener:
    """Queue chat events so the WebSocket receive thread never blocks."""

    def __init__(self, *, provider: str = "remote", username: str = "ai",
                 mention_username: Optional[str] = None,
                 allowed_users: Optional[list[str]] = None,
                 mention_sender: bool = True):
        self.provider = str(provider or "remote").strip().lower()
        self.username = str(username or "ai").strip()
        self.mention_username = str(mention_username or self.username).strip()
        self._mention_pattern = re.compile(
            rf"(?<!\w)@{re.escape(self.mention_username)}(?!\w)",
            flags=re.IGNORECASE,
        )
        self.allowed_users = {str(item).strip() for item in (allowed_users or []) if str(item).strip()}
        self.mention_sender = bool(mention_sender)
        self._queue: queue.Queue[dict] = queue.Queue()
        self._seen: set[str] = set()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._chat: Any = None
        self._progress_sender = ""

    def start(self) -> "ChatAIListener":
        if self._thread and self._thread.is_alive():
            return self
        self._load_chat()
        webSocket.add_message_listener(self._on_message)
        self._thread = threading.Thread(target=self._run, name="chat-ai-listener", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        webSocket.remove_message_listener(self._on_message)

    def _load_chat(self) -> None:
        if self.provider in {"local", "local_llm", "ollama"}:
            from llm.local_llm import LocalChat
            self._chat = LocalChat(
                websocket_tools=True,
                translate_input=False,
                progress_callback=self._on_llm_progress,
            )
        else:
            from llm.llm import Chat
            self._chat = Chat(
                websocket_tools=True,
                translate_input=False,
                progress_callback=self._on_llm_progress,
            )

    @staticmethod
    def _rows(message: object) -> list[dict]:
        if not isinstance(message, dict) or message.get("path") not in {"updateChat", "updatechat"}:
            return []
        value = message.get("data")
        while isinstance(value, str):
            try:
                decoded = json.loads(value)
            except (TypeError, json.JSONDecodeError):
                break
            if decoded == value:
                break
            value = decoded
        while isinstance(value, dict) and "data" in value:
            value = value["data"]
        if isinstance(value, dict):
            value = [value]
        return [item for item in (value or []) if isinstance(item, dict)]

    def _on_message(self, message: object) -> None:
        for row in self._rows(message):
            text = str(row.get("message") or "").strip()
            sender = str(row.get("username") or "").strip()
            chatid = str(row.get("chatid") or "")
            if not text or not self._mention_pattern.search(text) or sender == self.username:
                continue
            if self.allowed_users and sender not in self.allowed_users:
                continue
            if chatid and chatid in self._seen:
                continue
            if chatid:
                self._seen.add(chatid)
            self._queue.put(row)

    def _prompt(self, text: str) -> str:
        """Remove the current-login-user mention before model processing."""
        return self._mention_pattern.sub("", text, count=1).strip()

    def _reply_text(self, sender: str, answer: str) -> str:
        """Address the requester while replying in the shared team chat."""
        answer = str(answer).strip()
        if self.mention_sender and sender:
            return f"@{sender} {answer}"
        return answer

    def _send_chat_line(self, text: str) -> None:
        """Send a short status line without allowing it to break the LLM task."""
        from webSocket.chat import send_chat

        line = str(text or "").strip()
        if not line:
            return
        response = send_chat(self._reply_text(self._progress_sender, line))
        if not isinstance(response, dict) or response.get("code") not in (200, "200"):
            print(f"[chat-ai listener] status reply failed: {response!r}")

    def _on_llm_progress(self, line: str) -> None:
        """Mirror safe LLM progress into the current TeamServer chat."""
        try:
            self._send_chat_line(line)
        except Exception as exc:
            # Progress is best-effort; never turn a status-send failure into an
            # LLM failure or expose request data in the terminal output.
            print(f"[chat-ai listener] status reply error: {type(exc).__name__}: {exc}")

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                row = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            sender = ""
            try:
                sender = str(row.get("username") or "").strip()
                prompt = self._prompt(str(row.get("message") or ""))
                if not prompt:
                    prompt = "Please acknowledge this mention and ask for a task."
                self._progress_sender = sender
                self._send_chat_line(
                    "[LLM] background task is running; model and Python-tool progress will appear here"
                )
                answer = self._chat.ask(prompt)
                from webSocket.chat import send_chat
                response = send_chat(self._reply_text(sender, answer))
                if not isinstance(response, dict) or response.get("code") not in (200, "200"):
                    print(
                        "[chat-ai listener] TeamServer reply failed: "
                        f"{response!r}; ws={webSocket.state()}"
                    )
                elif response.get("data") in (None, ""):
                    print(
                        "[chat-ai listener] TeamServer accepted reply "
                        f"without chat data: {response!r}"
                    )
            except Exception as exc:
                print(f"[chat-ai listener error] {type(exc).__name__}: {exc}")
                # Do not leave the team chat waiting with only a terminal log.
                # Keep the error short and avoid exposing provider credentials.
                try:
                    from webSocket.chat import send_chat
                    detail = str(exc).split("api_key", 1)[0].strip()[:240]
                    failure = detail or "the AI task failed before producing a response"
                    response = send_chat(self._reply_text(sender, f"AI任务失败：{failure}"))
                    if not isinstance(response, dict) or response.get("code") not in (200, "200"):
                        print(f"[chat-ai listener] failure reply failed: {response!r}")
                except Exception as reply_exc:
                    print(f"[chat-ai listener] failure reply error: {type(reply_exc).__name__}: {reply_exc}")
            finally:
                self._progress_sender = ""
                self._queue.task_done()


_listener: Optional[ChatAIListener] = None


def start_chat_ai_listener(config: Optional[dict] = None) -> Optional[ChatAIListener]:
    """Start the login-username mention listener after WebSocket login."""
    global _listener
    cfg = config or {}
    settings = cfg.get("ai_listener", {}) if isinstance(cfg, dict) else {}
    if not isinstance(settings, dict) or not settings.get("enabled", True):
        return None
    if _listener is None:
        login_username = str(cfg.get("user") or settings.get("username") or "ai").strip()
        _listener = ChatAIListener(
            provider=settings.get("provider", "remote"),
            username=login_username,
            mention_username=login_username,
            allowed_users=settings.get("allowed_users", []),
            mention_sender=settings.get("mention_sender", True),
        ).start()
    return _listener


def send_startup_message(username: str) -> object:
    """Announce that the bot can receive tasks through a username mention."""
    from webSocket.chat import send_chat

    username = str(username or "").strip()
    if not username:
        raise ValueError("login username is required")
    return send_chat(f"You can mention @{username} to assign me a task.")


def stop_chat_ai_listener() -> None:
    global _listener
    if _listener is not None:
        _listener.stop()
        _listener = None