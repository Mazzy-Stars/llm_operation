#!/usr/bin/env python
# -*- coding: utf-8 -*-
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

ANTHROPIC_VERSION = "2023-06-01"

from llm.llm_websocket import register_websocket_tools
from llm.local_files import register_local_file_tools
from llm.llm_task import (
    AsyncTaskRunner,
    compact_messages,
    context_lock,
    load_context,
    new_task_id,
    save_context,
)
from llm.reasoning import normalize_reasoning_level, reasoning_settings
from llm.translation import needs_translation, translation_messages
from llm.prompts import (
    AUTHORIZED_RED_TEAM_PERSONA,
    DEFAULT_SYSTEM_PROMPT,
    reply_language_instruction,
)


class LLMError(RuntimeError):
    pass


class Chat:
    def __init__(self,
                 config_path: Optional[str | Path] = None,
                 *,
                 endpoint: Optional[str] = None,
                 api_key: Optional[str] = None,
                 model: Optional[str] = None,
                 provider: Optional[str] = None,
                 reasoning_level: Optional[str] = None,
                 proxy: Optional[str] = None,
                 system: Optional[str] = None,
                 temperature: float = 0.7,
                 max_tokens: int = 1024,
                 timeout: int = 300,
                 retries: int = 2,
                 verify: bool = True,
                 websocket_tools: bool = False,
                 max_tool_steps: int = 4,
                 translate_input: bool = True,
                 progress_callback: Optional[Callable[[str], Any]] = None):
        cfg_ai, cfg_root = self._load_config(config_path)

        raw_url = endpoint or cfg_ai.get("endpoint") or ""
        self.provider = (provider or cfg_ai.get("provider") or self._guess_provider(raw_url)).lower()
        self.endpoint = self._normalize_url(raw_url, self.provider)

        # Explicit argument > environment override > config file. This lets a
        # rotated key replace a stale local key without editing the source tree.
        configured_api_key = os.environ.get("LLM_API_KEY", "")
        self.api_key = api_key or configured_api_key or cfg_ai.get("api_key") or ""
        self.model = model or cfg_ai.get("model") or os.environ.get("LLM_MODEL", "")
        self.max_tokens = int(cfg_ai.get("max_tokens") or max_tokens)
        self.anthropic_version = cfg_ai.get("version") or ANTHROPIC_VERSION
        configured_level = reasoning_level if reasoning_level is not None else cfg_ai.get("reasoning_level")
        if configured_level is not None:
            self.reasoning_level = normalize_reasoning_level(configured_level)
            settings = reasoning_settings(self.provider, self.reasoning_level)
            self.thinking = settings["thinking"]
            self.thinking_budget = settings["thinking_budget"]
            self.reasoning_effort = settings["reasoning_effort"]
        else:
            # Preserve older configs that used provider-specific fields.
            self.reasoning_level = "legacy"
            self.thinking = bool(cfg_ai.get("thinking", False))
            self.thinking_budget = int(cfg_ai.get("thinking_budget") or 2048)
            self.reasoning_effort = cfg_ai.get("reasoning_effort")
        if self.provider == "anthropic" and self.thinking:
            self.max_tokens = max(self.max_tokens, self.thinking_budget + 1)

        # 代理優先級：參數 > ai.proxy > 根目錄 proxy；trust_env=False 避免被系統代理劫持
        proxy = proxy if proxy is not None else (cfg_ai.get("proxy") or cfg_root.get("proxy", ""))
        self.proxies = {"http": f"http://{proxy}", "https": f"http://{proxy}"} if proxy else None

        self._session = requests.Session()
        self._session.trust_env = False
        self._session.verify = verify

        self.temperature = temperature
        configured_timeout = cfg_ai.get("timeout", timeout)
        configured_retries = cfg_ai.get("retries", retries)
        self.timeout = max(1, int(configured_timeout))
        self.retries = max(0, min(5, int(configured_retries)))
        self.max_tool_steps = max(1, min(12, int(cfg_ai.get("max_tool_steps") or max_tool_steps)))
        self.translate_input = bool(cfg_ai.get("translate_input", translate_input))
        self._translation_cache: Dict[str, str] = {}
        self.last_reasoning = ""
        self.last_task_id = ""
        self._reply_language_instruction = ""
        self._progress_callback = progress_callback
        self._chat_lock = threading.RLock()
        # 同一個 Chat 的歷史必須按提交順序處理，避免多個輸入互相串歷史。
        self._task_runner = AsyncTaskRunner(self._run_async_chat, max_workers=1)
        self._tools: Dict[str, dict] = {}
        if websocket_tools:
            register_websocket_tools(self.register_tool)
            register_local_file_tools(self.register_tool)

        self.messages: List[dict] = []
        system = system or DEFAULT_SYSTEM_PROMPT
        self.messages.append({"role": "system", "content": system})
        self._system_messages = [m.copy() for m in self.messages]
        self.context_file = Path(__file__).resolve().with_name("llm_context.json")
        saved_messages = load_context(self.context_file)
        if saved_messages:
            self.messages = saved_messages
            system_indices = [i for i, m in enumerate(self.messages) if m.get("role") == "system"]
            if system_indices:
                self.messages[system_indices[0]]["content"] = system
            else:
                self.messages.insert(0, {"role": "system", "content": system})
        self._save_context()

        if not self.endpoint or not self.api_key:
            raise LLMError("missing ai.endpoint / ai.api_key, check config.json")
        if not self.model:
            raise LLMError("missing ai.model, check config.json")

    def register_tool(self,
                      name: str,
                      description: str,
                      function: Callable[..., Any],
                      parameters: Optional[dict] = None):
        """註冊一個可由模型調用的函數。"""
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

    def _emit_progress(self, message: str) -> None:
        """Report safe model/tool progress without repeating the user question."""
        line = f"[LLM] {str(message).strip()}"
        try:
            if self._progress_callback is not None:
                self._progress_callback(line)
            else:
                print(line, flush=True)
        except Exception:
            # Progress output must never break the model request.
            pass

    # ---------------- 配置 ----------------
    @staticmethod
    def _load_config(config_path):
        path = Path(config_path) if config_path else CONFIG_FILE
        if not path.is_file():
            return {}, {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}, {}
        return data.get("ai") or {}, data

    @staticmethod
    def _guess_provider(url: str) -> str:
        u = (url or "").lower().rstrip("/")
        if "anthropic" in u or u.endswith("/messages"):
            return "anthropic"
        return "openai"

    @staticmethod
    def _normalize_url(url: str, provider: str) -> str:
        """接受 base、/v1、完整端點三種寫法。"""
        url = (url or "").rstrip("/")
        if not url:
            return ""

        if provider == "anthropic":
            if url.endswith("/messages"):
                return url
            if url.endswith("/v1"):
                return url + "/messages"
            return url + "/v1/messages"

        if url.endswith("/chat/completions"):
            return url
        if url.endswith("/v1"):
            return url + "/chat/completions"
        return url + "/v1/chat/completions"

    # ---------------- 請求 ----------------
    def _headers(self) -> dict:
        if self.provider == "anthropic":
            return {
                "x-api-key": self.api_key,
                "anthropic-version": self.anthropic_version,
                "content-type": "application/json",
            }
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _models_endpoint(self) -> str:
        """Derive the provider's model-list endpoint from the chat endpoint."""
        base = self.endpoint
        for suffix in ("/chat/completions", "/messages"):
            if base.endswith(suffix):
                base = base[:-len(suffix)]
                break
        return base.rstrip("/") + "/models"

    def list_models(self) -> list[dict]:
        """Request the models available to the configured API key."""
        url = self._models_endpoint()
        try:
            response = self._session.get(
                url,
                headers=self._headers(),
                proxies=self.proxies,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise LLMError(f"model list request failed: {type(exc).__name__}: {exc}") from exc
        if response.status_code != 200:
            raise LLMError(
                f"model list HTTP {response.status_code}: {response.text[:400]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise LLMError("model list returned invalid JSON") from exc

        raw_items = payload.get("data", []) if isinstance(payload, dict) else payload
        if isinstance(raw_items, dict):
            raw_items = [raw_items]
        if not isinstance(raw_items, list):
            raise LLMError("model list response has no data array")

        models = []
        for item in raw_items:
            if isinstance(item, str):
                models.append({"id": item, "owned_by": ""})
                continue
            if not isinstance(item, dict):
                continue
            model_id = item.get("id") or item.get("name") or item.get("model")
            if not model_id:
                continue
            models.append({
                "id": str(model_id),
                "owned_by": str(item.get("owned_by") or item.get("publisher") or ""),
            })
        return sorted(models, key=lambda item: item["id"].casefold())

    def _tool_definitions(self) -> list[dict]:
        if self.provider == "anthropic":
            return [
                {
                    "name": name,
                    "description": spec["description"],
                    "input_schema": spec["parameters"],
                }
                for name, spec in self._tools.items()
            ]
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

    def _payload(self, messages: List[dict], tools: Optional[list[dict]] = None) -> dict:
        messages = compact_messages(messages)
        if self.provider == "anthropic":
            # Anthropic：system 放頂層，messages 只能是 user / assistant
            system_parts = [m["content"] for m in messages if m.get("role") == "system"]
            convo = [{"role": m["role"], "content": m["content"]}
                     for m in messages if m.get("role") in ("user", "assistant")]
            payload = {
                "model": self.model,
                "max_tokens": self.max_tokens,
                "messages": convo,
            }
            if self.thinking:
                payload["thinking"] = {
                    "type": "enabled",
                    "budget_tokens": min(self.thinking_budget, max(1, self.max_tokens - 1)),
                }
            else:
                payload["temperature"] = self.temperature
            if system_parts:
                payload["system"] = "\n".join(system_parts)
            if tools:
                payload["tools"] = tools
            return payload

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        return payload

    @staticmethod
    def _extract_openai_message(data: dict) -> dict:
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            return {}
        return message if isinstance(message, dict) else {}

    def _extract_reasoning(self, data: dict) -> str:
        """读取供应商返回的思考字段或文本中的 think 标签。"""
        if self.provider == "anthropic":
            blocks = data.get("content") if isinstance(data, dict) else None
            if isinstance(blocks, list):
                return "\n".join(
                    str(block.get("thinking", "")).strip()
                    for block in blocks
                    if isinstance(block, dict)
                    and block.get("type") == "thinking"
                    and block.get("thinking")
                ).strip()
            return ""

        message = self._extract_openai_message(data)
        reasoning = (
            message.get("reasoning_content")
            or message.get("reasoning")
            or message.get("thinking")
            or message.get("analysis")
        )
        if reasoning is None:
            reasoning = next(
                (data.get(key, "") for key in ("reasoning_content", "reasoning", "thinking", "analysis")
                 if isinstance(data, dict) and data.get(key)),
                "",
            )
        if isinstance(reasoning, list):
            reasoning = "".join(
                item.get("text", "") if isinstance(item, dict) else str(item)
                for item in reasoning
            )
        if reasoning:
            return str(reasoning).strip()
        text = message.get("content", "")
        if isinstance(text, str):
            match = re.search(r"<think(?:ing)?>(.*?)</think(?:ing)?>", text, re.I | re.S)
            if match:
                return match.group(1).strip()
        return ""

    @staticmethod
    def _extract_text(data: dict) -> str:
        # OpenAI
        try:
            text = data["choices"][0]["message"]["content"] or ""
            if isinstance(text, str):
                text = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", text, flags=re.I | re.S)
            return text.strip() if isinstance(text, str) else text
        except (KeyError, IndexError, TypeError):
            pass
        # Anthropic：content 是 block 列表
        blocks = data.get("content")
        if isinstance(blocks, list):
            return "".join(
                b.get("text", "") for b in blocks
                if isinstance(b, dict) and b.get("type") != "thinking"
            ).strip()
        raise LLMError("unexpected response format: " + json.dumps(data, ensure_ascii=False)[:300])

    def _post_data(self, messages: List[dict], tools: Optional[list[dict]] = None,
                   *, translate: bool = True) -> dict:
        payload = self._payload(self._prepare_messages(messages) if translate else messages, tools)
        headers = self._headers()

        last_err = None
        for attempt in range(self.retries + 1):
            self._emit_progress(
                f"requesting model response (attempt {attempt + 1}/{self.retries + 1})"
            )
            try:
                resp = self._session.post(self.endpoint, headers=headers, json=payload,
                                          proxies=self.proxies, timeout=self.timeout)
                if resp.status_code == 200:
                    try:
                        data = resp.json()
                    except ValueError as exc:
                        last_err = f"invalid JSON response: {exc}"
                        if attempt < self.retries:
                            time.sleep(1.5 * (attempt + 1))
                            continue
                        raise LLMError(last_err) from exc
                    self._emit_progress("model response received")
                    return data

                if resp.status_code in (429, 500, 502, 503, 504) and attempt < self.retries:
                    last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise LLMError(f"HTTP {resp.status_code}: {resp.text[:400]}")
            except requests.RequestException as e:
                last_err = f"{type(e).__name__}: {e}"
                if attempt < self.retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise LLMError(f"request failed: {last_err}") from e
        raise LLMError(f"request failed: {last_err}")

    def _post(self, messages: List[dict]) -> str:
        data = self._post_data(messages)
        self.last_reasoning = self._extract_reasoning(data)
        return self._extract_text(data)

    def _translate_input(self, text: str, *, update_language: bool = False) -> str:
        """Translate non-English user input before it enters chat context."""
        text = str(text)
        if update_language:
            self._reply_language_instruction = reply_language_instruction(text)
        if not self.translate_input or not needs_translation(text):
            return text
        if text in self._translation_cache:
            return self._translation_cache[text]
        self._emit_progress("translating user input before the model request")
        data = self._post_data(translation_messages(text), translate=False)
        translated = self._extract_text(data).strip()
        if not translated:
            raise LLMError("input translation returned empty text")
        self._translation_cache[text] = translated
        return translated

    def _prepare_messages(self, messages: List[dict]) -> List[dict]:
        """Prepare the request without retranslating conversation history.

        The current user turn is translated once before it is appended to
        ``self.messages``. Translating every historical turn on every tool
        loop creates nested model requests and makes a short question appear
        to hang.
        """
        prepared = list(messages)
        if self._reply_language_instruction:
            insert_at = next(
                (index + 1 for index, item in enumerate(prepared)
                 if item.get("role") == "system"),
                0,
            )
            prepared.insert(insert_at, {
                "role": "system",
                "content": self._reply_language_instruction,
            })
        return prepared

    @staticmethod
    def _tool_content(value) -> str:
        return json.dumps(value, ensure_ascii=False, default=str)

    def _invoke_tool(self, name: str, arguments) -> Any:
        spec = self._tools.get(name)
        if spec is None:
            self._emit_progress(f"Python tool unavailable: {name}")
            return f"unknown tool: {name}"
        try:
            if isinstance(arguments, str):
                arguments = json.loads(arguments or "{}")
            if not isinstance(arguments, dict):
                raise ValueError("tool arguments must be an object")
            argument_keys = ", ".join(sorted(str(key) for key in arguments))
            suffix = f" (arguments: {argument_keys})" if argument_keys else ""
            self._emit_progress(f"calling Python tool: {name}{suffix}")
            result = spec["function"](**arguments)
            self._emit_progress(f"Python tool completed: {name}")
            return result
        except Exception as exc:
            self._emit_progress(f"Python tool failed: {name} ({type(exc).__name__})")
            return f"tool execution failed: {type(exc).__name__}: {exc}"

    def _chat_with_tools(self, messages: List[dict]) -> str:
        """執行模型工具循環，直到得到文本回答或達到上限。"""
        tool_definitions = self._tool_definitions()
        reasoning_parts = []
        self.last_reasoning = ""
        executed_calls = set()
        for step in range(self.max_tool_steps):
            self._emit_progress(f"model tool loop step {step + 1}/{self.max_tool_steps}")
            data = self._post_data(messages, tool_definitions)
            reasoning = self._extract_reasoning(data)
            if reasoning:
                reasoning_parts.append(reasoning)
                self.last_reasoning = "\n".join(reasoning_parts)

            if self.provider == "anthropic":
                content = data.get("content")
                blocks = content if isinstance(content, list) else []
                tool_blocks = [
                    block for block in blocks
                    if isinstance(block, dict) and block.get("type") == "tool_use"
                ]
                if not tool_blocks:
                    text = self._extract_text(data)
                    messages.append({"role": "assistant", "content": text})
                    return text

                messages.append({"role": "assistant", "content": blocks})
                results = []
                for block in tool_blocks:
                    result = self._invoke_tool(block.get("name", ""), block.get("input", {}))
                    results.append({
                        "type": "tool_result",
                        "tool_use_id": block.get("id", ""),
                        "content": self._tool_content(result),
                    })
                messages.append({"role": "user", "content": results})
                continue

            choice = (data.get("choices") or [{}])[0]
            assistant = choice.get("message") or {}
            tool_calls = assistant.get("tool_calls") or []
            if not tool_calls:
                text = self._extract_text(data)
                messages.append({"role": "assistant", "content": text})
                return text

            assistant_message = {
                "role": "assistant",
                "content": assistant.get("content") or "",
                "tool_calls": tool_calls,
            }
            # DeepSeek tool calls 需要把服務端返回的思考字段帶回下一輪。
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

        # Give the provider one tool-free turn to summarize completed results.
        # Returning the loop error directly makes the listener look stuck even
        # when the last tool call already produced enough data to answer.
        data = self._post_data(messages, tools=None)
        text = self._extract_text(data)
        if text:
            messages.append({"role": "assistant", "content": text})
            return text
        raise LLMError("tool loop exhausted before a final answer")

    # ---------------- 對話 ----------------
    def _save_context(self) -> None:
        save_context(self.context_file, self.messages)

    def _refresh_context(self) -> None:
        """Reload the shared context so CLI and Team chat see each other."""
        saved_messages = load_context(self.context_file)
        if not saved_messages:
            return
        system = self._system_messages[0]
        system_indices = [i for i, item in enumerate(saved_messages)
                          if item.get("role") == "system"]
        if system_indices:
            saved_messages[system_indices[0]] = system.copy()
        else:
            saved_messages.insert(0, system.copy())
        self.messages = saved_messages

    def chat(self, text: str) -> str:
        """多輪對話：自動帶上之前的歷史。"""
        with self._chat_lock, context_lock():
            self._refresh_context()
            text = self._translate_input(text, update_language=True)
            self.last_task_id = new_task_id()
            self.messages.append({"role": "user", "content": text})
            self._save_context()
            if self._tools:
                reply = self._chat_with_tools(self.messages)
                self._save_context()
                return reply
            reply = self._post(self.messages)
            self.messages.append({"role": "assistant", "content": reply})
            self._save_context()
            return reply

    def _run_async_chat(self, task_id: str, text: str) -> tuple[str, str]:
        """在背景任務中執行一輪多輪對話。"""
        with self._chat_lock, context_lock():
            self._refresh_context()
            text = self._translate_input(text, update_language=True)
            self.messages.append({"role": "user", "content": text})
            self._save_context()
            if self._tools:
                answer = self._chat_with_tools(self.messages)
            else:
                answer = self._post(self.messages)
                self.messages.append({"role": "assistant", "content": answer})
            self._save_context()
            return answer, self.last_reasoning

    def chat_async(self, text: str, callback: Optional[Callable[[str], Any]] = None,
                   on_submit: Optional[Callable[[str, str], Any]] = None) -> str:
        """背景執行多輪對話，立即返回 task ID。"""
        task_id = self._task_runner.submit(text, callback, on_submit=on_submit)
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
        """Team chat turn that also sends the shared conversation history."""
        with self._chat_lock, context_lock():
            self._refresh_context()
            text = self._translate_input(text, update_language=True)
            self.last_task_id = new_task_id()
            self.messages.append({"role": "user", "content": text})
            self._save_context()
            if self._tools:
                reply = self._chat_with_tools(self.messages)
            else:
                reply = self._post(self.messages)
            self.messages.append({"role": "assistant", "content": reply})
            self._save_context()
            return reply

    def reset(self):
        """清空對話，只保留 system。"""
        with self._chat_lock:
            self.messages = [m.copy() for m in self._system_messages]
            self._save_context()


if __name__ == "__main__":
    llm = Chat(system="You are a concise English assistant.", websocket_tools=True)
    print(f"provider: {llm.provider}")
    print(f"endpoint: {llm.endpoint}")
    print(f"model   : {llm.model}")
    print("type 'exit' to quit")
    while True:
        try:
            q = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not q or q.lower() in ("exit", "quit"):
            break
        try:
            task_id = llm.chat_async(q)
            print(f"submitted TASK:{task_id}")
        except LLMError as e:
            print("error:", e)
