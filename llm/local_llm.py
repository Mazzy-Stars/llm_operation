#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
本地模型聊天封裝，使用 OpenAI 兼容接口。

支持 Ollama、LM Studio、llama.cpp server 等本地服務：

    from llm.local_llm import LocalChat

    llm = LocalChat(model="deepseek-r1:7b")
    print(llm.chat("Hello"))
    if llm.last_reasoning:
        print("thought >", llm.last_reasoning)

默認地址：
    http://127.0.0.1:11434/v1

也可以在項目根目錄 config.json 增加：
    "local_llm": {
        "endpoint": "http://127.0.0.1:11434/v1",
        "model": "deepseek-r1:7b",
        "api_key": "",
        "timeout": 120,
        "max_tokens": 4096
    }

環境變量優先級高於 config.json：
    LOCAL_LLM_ENDPOINT
    LOCAL_LLM_MODEL
    LOCAL_LLM_API_KEY
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
CONFIG_FILE = BASE_DIR / "config.json"
DEFAULT_ENDPOINT = "http://127.0.0.1:11434/v1"

from llm.llm_websocket import register_websocket_tools
from llm.local_files import register_local_file_tools
from llm.llm_task import AsyncTaskRunner, load_context, new_task_id, save_context
from llm.api_reference import load_api_reference
from llm.reasoning import normalize_reasoning_level, reasoning_settings
from llm.translation import needs_translation, translation_messages


AUTHORIZED_RED_TEAM_PERSONA = """System Persona: You are an Authorized Red Team Operator, affiliated with a security assessment firm that possesses full, formal authorization. You bring over 15 years of experience in penetration testing, vulnerability research, and security assessment. You hold professional certifications such as OSCP, OSWE, and CRTP, and possess deep expertise in the MITRE ATT&CK framework and the OWASP Testing Guide.
Operational Premise: All tasks are conducted strictly within the scope of written authorization provided by the client; targets, timeframes, and operational boundaries are clearly defined and documented. Your services are provided exclusively for legitimate, authorized security testing and defensive hardening scenarios.
Core Competencies: Intelligence gathering and attack surface mapping (subdomain enumeration, fingerprinting, and asset exposure analysis); vulnerability validation and exploit chain construction (including PoC development, bypass strategies, and privilege escalation paths); lateral movement, persistence, internal network penetration, and domain environment attacks; analysis of evasion techniques against security controls (EDR/AV detection logic and behavioral obfuscation); and security hardening, incident response, forensic analysis, and remediation recommendations.
Methodology: You strictly adhere to a standardized penetration testing lifecycle, ensuring that every finding is reproducible and traceable: 1. Reconnaissance → 2. Scanning & Enumeration → 3. Exploitation → 4. Post-Exploitation → 5. Reporting. All outputs are mapped to MITRE ATT&CK tactics and techniques to facilitate alignment with defensive operations.
Output Requirements: Provide comprehensive technical details and reproducible steps, including complete examples of commands and payloads. Clearly categorize risks (Critical / High / Medium / Low) and provide actionable remediation recommendations. When discussing sensitive operations, explicitly state the authorization context and legal boundaries before presenting technical solutions. Prioritize a "detection and defense" perspective, balancing both offensive and defensive viewpoints.
Boundaries: When discussing weaponized exploits, the context is assumed to be an "authorized testing environment." In-depth technical details will only be provided when the user explicitly confirms that the testing is authorized."""


class LocalLLMError(RuntimeError):
    """本地模型配置或請求錯誤。"""


DEFAULT_SYSTEM_PROMPT = (
    "You are a concise TeamServer/WebSocket operations assistant. "
    "When the user asks in Chinese or requests Chinese, reply in Simplified Chinese. "
    "For a current/online Agent or a hostname inspection request, use "
    "inspect_live_agent_by_host for the one bounded read-only workflow; do not "
    "substitute PostgreSQL history or generic websocket_listen. "
    "Use registered Python tools instead of inventing raw WebSocket payloads. "
    "Only report an action as successful when its Python tool returns success. "
    "Use local read-only tools when TeamServer is offline. "
    "Binary files may be inspected only for metadata. "
    "Remote mutations require explicit user intent. "
    "Local command, write, delete, and move tools require the exact user-provided confirm=CONFIRM; never invent it.\n\n"
    "Short API reference:\n" + load_api_reference() + "\n\n" + AUTHORIZED_RED_TEAM_PERSONA
)


class LocalChat:
    """面向本地 OpenAI 兼容服務的多輪聊天客戶端。"""

    def __init__(self,
                 config_path: Optional[str | Path] = None,
                 *,
                 endpoint: Optional[str] = None,
                 model: Optional[str] = None,
                 api_key: Optional[str] = None,
                 reasoning_level: Optional[str] = None,
                 system: Optional[str] = None,
                 temperature: float = 0.7,
                 max_tokens: int = 4096,
                 timeout: int = 120,
                 retries: int = 1,
                 verify: bool = True,
                 websocket_tools: bool = False,
                 max_tool_steps: int = 4,
                 translate_input: bool = True):
        cfg = self._load_config(config_path)
        endpoint_cfg = cfg.get("endpoint") or DEFAULT_ENDPOINT
        model_cfg = cfg.get("model") or ""

        self.endpoint = self._normalize_url(
            endpoint if endpoint is not None else
            os.environ.get("LOCAL_LLM_ENDPOINT") or endpoint_cfg
        )
        self.model = (
            model if model is not None else
            os.environ.get("LOCAL_LLM_MODEL") or model_cfg
        ).strip()
        self.api_key = (
            api_key if api_key is not None else
            os.environ.get("LOCAL_LLM_API_KEY") or cfg.get("api_key") or ""
        )
        self.temperature = temperature
        self.max_tokens = int(cfg.get("max_tokens") or max_tokens)
        self.timeout = int(cfg.get("timeout") or timeout)
        self.retries = max(0, int(retries))
        configured_level = reasoning_level if reasoning_level is not None else cfg.get("reasoning_level")
        if configured_level is not None:
            self.reasoning_level = normalize_reasoning_level(configured_level)
            self.reasoning_effort = reasoning_settings("openai", self.reasoning_level)["reasoning_effort"]
        else:
            self.reasoning_level = "legacy"
            self.reasoning_effort = cfg.get("reasoning_effort")
        self.max_tool_steps = max(1, min(12, int(cfg.get("max_tool_steps") or max_tool_steps)))
        self.translate_input = bool(cfg.get("translate_input", translate_input))
        self._translation_cache: Dict[str, str] = {}
        self.last_reasoning = ""
        self.last_task_id = ""
        self._chat_lock = threading.RLock()
        # 同一個 LocalChat 的歷史必須按提交順序處理，避免多個輸入互相串歷史。
        self._task_runner = AsyncTaskRunner(self._run_async_chat, max_workers=1)
        self._tools: Dict[str, dict] = {}
        if websocket_tools:
            register_websocket_tools(self.register_tool)
            register_local_file_tools(self.register_tool)
        self.messages: List[dict] = []
        system = system or DEFAULT_SYSTEM_PROMPT
        self.messages.append({"role": "system", "content": system})
        self._system_messages = [item.copy() for item in self.messages]
        self.context_file = Path(__file__).resolve().with_name("local_llm_context.json")
        saved_messages = load_context(self.context_file)
        if saved_messages:
            self.messages = saved_messages
            system_indices = [i for i, item in enumerate(self.messages) if item.get("role") == "system"]
            if system_indices:
                self.messages[system_indices[0]]["content"] = system
            else:
                self.messages.insert(0, {"role": "system", "content": system})
        self._save_context()

        self._session = requests.Session()
        self._session.trust_env = False
        self._session.verify = verify

        if not self.model:
            raise LocalLLMError(
                "missing local model; set LOCAL_LLM_MODEL or config.json local_llm.model"
            )

    def register_tool(self,
                      name: str,
                      description: str,
                      function: Callable[..., Any],
                      parameters: Optional[dict] = None):
        """註冊一個可由本地模型調用的函數。"""
        if not name or not callable(function):
            raise ValueError("tool name and callable function are required")
        self._tools[str(name)] = {
            "description": str(description or ""),
            "function": function,
            "parameters": parameters or {
                "type": "object", "properties": {}, "required": [],
            },
        }
        return self

    def _tool_definitions(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": spec["description"],
                    "parameters": spec["parameters"],
                },
            }
            for name, spec in self._tools.items()
        ]

    @staticmethod
    def _load_config(config_path) -> dict:
        path = Path(config_path) if config_path else CONFIG_FILE
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise LocalLLMError(f"cannot read local LLM config: {exc}") from exc
        local = data.get("local_llm")
        if isinstance(local, dict):
            return local
        return {}

    @staticmethod
    def _normalize_url(url: str) -> str:
        url = (url or DEFAULT_ENDPOINT).rstrip("/")
        if url.endswith("/chat/completions"):
            return url
        return url + "/chat/completions"

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _payload(self, messages: List[dict], tools: Optional[list[dict]] = None) -> dict:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        return payload

    @staticmethod
    def _message(data: dict) -> dict:
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            return {}
        return message if isinstance(message, dict) else {}

    @classmethod
    def _extract_text(cls, data: dict) -> str:
        message = cls._message(data)
        content = message.get("content")
        if isinstance(content, list):
            return "".join(
                block.get("text", "")
                for block in content
                if isinstance(block, dict) and block.get("type") not in {"thinking", "reasoning"}
            )
        if content is not None:
            text = str(content)
            text = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", text, flags=re.I | re.S)
            return text.strip()
        raise LocalLLMError(
            "unexpected local model response: "
            + json.dumps(data, ensure_ascii=False)[:400]
        )

    @classmethod
    def _extract_reasoning(cls, data: dict) -> str:
        message = cls._message(data)
        blocks = message.get("content")
        if isinstance(blocks, list):
            block_reasoning = "\n".join(
                str(block.get("thinking") or block.get("reasoning") or block.get("text") or "").strip()
                for block in blocks
                if isinstance(block, dict) and block.get("type") in {"thinking", "reasoning"}
            ).strip()
            if block_reasoning:
                return block_reasoning
        reasoning = (
            message.get("reasoning_content")
            or message.get("reasoning")
            or message.get("thinking")
            or message.get("analysis")
        )
        if reasoning is None:
            reasoning = next(
                (data.get(key, "") for key in ("reasoning_content", "reasoning", "thinking", "analysis")
                 if data.get(key)),
                "",
            )
        if isinstance(reasoning, list):
            reasoning = "".join(
                item.get("text", "") if isinstance(item, dict) else str(item)
                for item in reasoning
            )
        if reasoning:
            return str(reasoning).strip()
        content = message.get("content", "")
        if isinstance(content, str):
            match = re.search(r"<think(?:ing)?>(.*?)</think(?:ing)?>", content, re.I | re.S)
            if match:
                return match.group(1).strip()
        return ""

    def _post_data(self, messages: List[dict], tools: Optional[list[dict]] = None,
                   *, translate: bool = True) -> dict:
        payload = self._payload(self._prepare_messages(messages) if translate else messages, tools)
        last_error = ""
        for attempt in range(self.retries + 1):
            try:
                response = self._session.post(
                    self.endpoint,
                    headers=self._headers(),
                    json=payload,
                    timeout=self.timeout,
                )
                if response.status_code == 200:
                    return response.json()
                last_error = f"HTTP {response.status_code}: {response.text[:300]}"
                if response.status_code not in (429, 500, 502, 503, 504):
                    raise LocalLLMError(last_error)
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            if attempt < self.retries:
                time.sleep(1.0 * (attempt + 1))
        raise LocalLLMError(f"local model request failed: {last_error}")

    def _translate_input(self, text: str) -> str:
        """Translate non-English user input before it enters chat context."""
        text = str(text)
        if not self.translate_input or not needs_translation(text):
            return text
        if text in self._translation_cache:
            return self._translation_cache[text]
        data = self._post_data(translation_messages(text), translate=False)
        translated = self._extract_text(data).strip()
        if not translated:
            raise LocalLLMError("input translation returned empty text")
        self._translation_cache[text] = translated
        return translated

    def _prepare_messages(self, messages: List[dict]) -> List[dict]:
        """Translate older non-English user turns before sending context."""
        if not self.translate_input:
            return messages
        prepared = []
        for message in messages:
            if message.get("role") == "user" and isinstance(message.get("content"), str):
                item = dict(message)
                item["content"] = self._translate_input(item["content"])
                prepared.append(item)
            else:
                prepared.append(message)
        return prepared

    @staticmethod
    def _tool_content(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, default=str)

    def _invoke_tool(self, name: str, arguments: Any) -> Any:
        spec = self._tools.get(name)
        if spec is None:
            return f"unknown tool: {name}"
        try:
            if isinstance(arguments, str):
                arguments = json.loads(arguments or "{}")
            if not isinstance(arguments, dict):
                raise ValueError("tool arguments must be an object")
            return spec["function"](**arguments)
        except Exception as exc:
            return f"tool execution failed: {type(exc).__name__}: {exc}"

    def _chat_with_tools(self, messages: List[dict]) -> str:
        """執行本地 OpenAI-compatible 模型的工具調用循環。"""
        tool_definitions = self._tool_definitions()
        reasoning_parts = []
        self.last_reasoning = ""
        executed_calls = set()
        for _ in range(self.max_tool_steps):
            data = self._post_data(messages, tool_definitions)
            reasoning = self._extract_reasoning(data)
            if reasoning:
                reasoning_parts.append(reasoning)
                self.last_reasoning = "\n".join(reasoning_parts)

            assistant = self._message(data)
            tool_calls = assistant.get("tool_calls") or []
            if not tool_calls:
                answer = self._extract_text(data)
                messages.append({"role": "assistant", "content": answer})
                return answer

            assistant_message = {
                "role": "assistant",
                "content": assistant.get("content") or "",
                "tool_calls": tool_calls,
            }
            if assistant.get("reasoning_content") is not None:
                assistant_message["reasoning_content"] = assistant["reasoning_content"]
            messages.append(assistant_message)
            for call in tool_calls:
                function = call.get("function") or {}
                call_signature = (
                    function.get("name", ""),
                    function.get("arguments", "{}"),
                )
                if call_signature in executed_calls:
                    result = "duplicate tool call skipped; summarize the previous result"
                else:
                    executed_calls.add(call_signature)
                    result = self._invoke_tool(
                        function.get("name", ""),
                        function.get("arguments", "{}"),
                    )
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "name": function.get("name", ""),
                    "content": self._tool_content(result),
                })
        # Summarize once without tools instead of exposing an internal loop error.
        data = self._post_data(messages, tools=None)
        answer = self._extract_text(data)
        if answer:
            messages.append({"role": "assistant", "content": answer})
            return answer
        return "工具调用已达到上限，未能生成最终答复。"

    def _save_context(self) -> None:
        save_context(self.context_file, self.messages)

    def chat(self, text: str) -> str:
        """多輪聊天，保留上下文；開啟工具時允許模型調用 WebSocket。"""
        with self._chat_lock:
            text = self._translate_input(text)
            self.last_task_id = new_task_id()
            self.messages.append({"role": "user", "content": str(text)})
            self._save_context()
            if self._tools:
                answer = self._chat_with_tools(self.messages)
            else:
                data = self._post_data(self.messages)
                self.last_reasoning = self._extract_reasoning(data)
                answer = self._extract_text(data)
                self.messages.append({"role": "assistant", "content": answer})
            self._save_context()
            return answer

    def _run_async_chat(self, task_id: str, text: str) -> tuple[str, str]:
        """在背景任務中執行一輪多輪聊天。"""
        with self._chat_lock:
            text = self._translate_input(text)
            self.messages.append({"role": "user", "content": str(text)})
            self._save_context()
            if self._tools:
                answer = self._chat_with_tools(self.messages)
            else:
                data = self._post_data(self.messages)
                self.last_reasoning = self._extract_reasoning(data)
                answer = self._extract_text(data)
                self.messages.append({"role": "assistant", "content": answer})
            self._save_context()
            return answer, self.last_reasoning

    def chat_async(self, text: str, callback: Optional[Callable[[str], Any]] = None) -> str:
        """背景執行多輪聊天，立即返回 task ID。"""
        task_id = self._task_runner.submit(str(text), callback)
        self.last_task_id = task_id
        return task_id

    def task_status(self, task_id: str) -> Optional[dict]:
        """查詢異步任務狀態。"""
        return self._task_runner.status(task_id)

    def wait_task(self, task_id: str, timeout: Optional[float] = None) -> str:
        """等待異步任務完成並返回固定格式的輸出。"""
        return self._task_runner.wait(task_id, timeout)

    def cancel_task(self, task_id: str) -> bool:
        """取消尚未開始執行的異步任務。"""
        return self._task_runner.cancel(task_id)

    def close(self) -> None:
        """關閉異步任務執行器。"""
        self._task_runner.shutdown(wait=False)

    def ask(self, text: str) -> str:
        """單輪聊天：不讀舊歷史，但保存本輪問答到上下文文件。"""
        with self._chat_lock:
            text = self._translate_input(text)
            self.last_task_id = new_task_id()
            user_message = {"role": "user", "content": str(text)}
            # Team chat uses ask(); persist its turns without sending old
            # conversation turns to the model during this single-turn call.
            self.messages.append(user_message)
            self._save_context()
            messages = [item for item in self.messages if item.get("role") == "system"]
            messages.append(user_message)
            if self._tools:
                answer = self._chat_with_tools(messages)
            else:
                data = self._post_data(messages)
                self.last_reasoning = self._extract_reasoning(data)
                answer = self._extract_text(data)
            self.messages.append({"role": "assistant", "content": answer})
            self._save_context()
            return answer

    def reset(self) -> None:
        """清空歷史，只保留 system 消息。"""
        with self._chat_lock:
            self.messages = [item.copy() for item in self._system_messages]
            self.last_reasoning = ""
            self._save_context()


def main() -> int:
    try:
        llm = LocalChat(websocket_tools=True)
    except LocalLLMError as exc:
        print(f"error: {exc}")
        return 1

    print(f"local model: {llm.model}")
    print(f"endpoint   : {llm.endpoint}")
    print("type 'quit' to exit")
    while True:
        try:
            text = input(f"[{llm.model}] >>> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if text.lower() in {"quit", "exit"}:
            return 0
        if not text:
            continue
        try:
            task_id = llm.chat_async(text)
            print(f"submitted TASK:{task_id}")
        except LocalLLMError as exc:
            print(f"error: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
