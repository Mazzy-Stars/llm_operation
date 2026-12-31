#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Local file and command tools for the LLM clients.

Mutating operations and command execution require the exact confirmation value
``CONFIRM``. This keeps accidental model tool calls from changing the machine.
"""
from __future__ import annotations

import mimetypes
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict


MAX_TEXT_CHARS = 120_000
MAX_DIRECTORY_ITEMS = 500
_TEXT_ENCODINGS = ("utf-8", "utf-8-sig", "gb18030", "cp1252")
CONFIRMATION = "CONFIRM"
PROJECT_ROOT = Path(r"C:\Users\Administrator\Desktop\project")
RECON_SKILL_PATH = PROJECT_ROOT / "SKILL.md"
RECON_SCRIPT_PATH = PROJECT_ROOT / "scripts" / "recon.ps1"


def _path(value: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("path must be a non-empty local path")
    return Path(value.strip()).expanduser()


def local_file_info(path: str) -> Dict[str, Any]:
    """Return metadata for a local file or directory without opening content."""
    target = _path(path)
    if not target.exists():
        return {"ok": False, "path": str(target), "error": "path does not exist"}
    stat = target.stat()
    is_file = target.is_file()
    return {
        "ok": True,
        "path": str(target),
        "name": target.name,
        "kind": "file" if is_file else "directory" if target.is_dir() else "other",
        "size_bytes": stat.st_size if is_file else None,
        "suffix": target.suffix.lower() if is_file else "",
        "mime_type": mimetypes.guess_type(target.name)[0] if is_file else None,
        "modified_time": stat.st_mtime,
    }


def list_local_directory(path: str = ".") -> Dict[str, Any]:
    """List immediate children of a local directory; never executes anything."""
    target = _path(path)
    if not target.exists():
        return {"ok": False, "path": str(target), "error": "path does not exist"}
    if not target.is_dir():
        return {"ok": False, "path": str(target), "error": "path is not a directory"}

    items = []
    for child in sorted(target.iterdir(), key=lambda item: item.name.lower())[:MAX_DIRECTORY_ITEMS]:
        info = local_file_info(str(child))
        items.append({
            "name": child.name,
            "path": str(child),
            "kind": info.get("kind"),
            "size_bytes": info.get("size_bytes"),
            "suffix": info.get("suffix", ""),
        })
    return {
        "ok": True,
        "path": str(target),
        "items": items,
        "truncated": len(list(target.iterdir())) > MAX_DIRECTORY_ITEMS,
    }


def read_local_text_file(path: str, max_chars: int = MAX_TEXT_CHARS) -> Dict[str, Any]:
    """Read a text file using common encodings; binary files are rejected."""
    target = _path(path)
    if not target.exists():
        return {"ok": False, "path": str(target), "error": "path does not exist"}
    if not target.is_file():
        return {"ok": False, "path": str(target), "error": "path is not a file"}

    limit = max(1, min(int(max_chars), MAX_TEXT_CHARS))
    raw = target.read_bytes()
    text = None
    encoding = None
    for candidate in _TEXT_ENCODINGS:
        try:
            text = raw.decode(candidate)
            encoding = candidate
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return {
            "ok": False,
            "path": str(target),
            "error": "binary or unsupported text encoding; use local_file_info for metadata",
        }
    return {
        "ok": True,
        "path": str(target),
        "encoding": encoding,
        "content": text[:limit],
        "truncated": len(text) > limit,
    }


def read_recon_pipeline_files() -> Dict[str, Any]:
    """Read the local recon instructions and script together."""
    skill = read_local_text_file(str(RECON_SKILL_PATH))
    script = read_local_text_file(str(RECON_SCRIPT_PATH))
    return {"ok": bool(skill.get("ok")) and bool(script.get("ok")), "skill": skill, "script": script}


def upload_local_chat_file(path: str) -> Dict[str, Any]:
    """Upload a user-requested local file through the teamserver chat route."""
    target = _path(path)
    if not target.exists():
        return {"ok": False, "path": str(target), "error": "path does not exist"}
    if not target.is_file():
        return {"ok": False, "path": str(target), "error": "path is not a file"}

    # Import lazily so loading an LLM client never opens a WebSocket.
    from webSocket.chat import send_chat_file
    response = send_chat_file(str(target))
    if isinstance(response, dict):
        return {"ok": response.get("code") == 200, "path": str(target), "response": response}
    return {"ok": False, "path": str(target), "response": response}


def _confirmed(confirm: str) -> None:
    if confirm != CONFIRMATION:
        raise PermissionError(f"this operation requires confirm={CONFIRMATION}")


def execute_local_command(command: str, cwd: str = ".", timeout: int = 30,
                          confirm: str = "") -> Dict[str, Any]:
    """Execute a user-requested local command after explicit confirmation."""
    _confirmed(confirm)
    if not isinstance(command, str) or not command.strip():
        return {"ok": False, "error": "command must be non-empty"}
    workdir = _path(cwd)
    if not workdir.is_dir():
        return {"ok": False, "error": "cwd is not a directory", "cwd": str(workdir)}
    try:
        result = subprocess.run(
            command, cwd=str(workdir), shell=True, capture_output=True,
            text=True, errors="replace", timeout=max(1, min(int(timeout), 300)),
        )
    except subprocess.TimeoutExpired as exc:
        return {"ok": False, "error": "command timed out", "stdout": exc.stdout or "", "stderr": exc.stderr or ""}
    return {"ok": result.returncode == 0, "returncode": result.returncode,
            "cwd": str(workdir), "stdout": result.stdout, "stderr": result.stderr}


def run_recon_pipeline(
    domain: str,
    wordlist_dir: str,
    out_dir: str = "",
    full_ports: bool = False,
    skip_active: bool = False,
    skip_dirs: bool = False,
    skip_exposure: bool = False,
    timeout: int = 300,
    confirm: str = "",
) -> Dict[str, Any]:
    """Run the fixed local PowerShell recon script after confirmation."""
    _confirmed(confirm)
    if not isinstance(domain, str) or not domain.strip():
        return {"ok": False, "error": "domain must be a non-empty string"}
    if not isinstance(wordlist_dir, str) or not wordlist_dir.strip():
        return {"ok": False, "error": "wordlist_dir must be a non-empty string"}
    domain = domain.strip().lower().rstrip(".")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", domain):
        return {"ok": False, "error": "domain format is invalid"}
    words = Path(wordlist_dir.strip()).expanduser()
    if not words.is_dir():
        return {"ok": False, "error": "wordlist_dir is not a directory", "wordlist_dir": str(words)}
    output = (Path(out_dir.strip()).expanduser()
              if isinstance(out_dir, str) and out_dir.strip()
              else PROJECT_ROOT / "recon" / domain)
    command = [
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
        str(RECON_SCRIPT_PATH), "-Domain", domain, "-WordlistDir", str(words),
        "-OutDir", str(output),
    ]
    for enabled, flag in ((full_ports, "-FullPorts"), (skip_active, "-SkipActive"),
                          (skip_dirs, "-SkipDirs"), (skip_exposure, "-SkipExposure")):
        if enabled:
            command.append(flag)
    try:
        result = subprocess.run(
            command, cwd=str(PROJECT_ROOT), shell=False, capture_output=True,
            text=True, errors="replace", timeout=max(1, min(int(timeout), 1800)),
        )
    except subprocess.TimeoutExpired as exc:
        return {"ok": False, "error": "recon command timed out", "stdout": exc.stdout or "", "stderr": exc.stderr or "", "out_dir": str(output)}
    return {"ok": result.returncode == 0, "returncode": result.returncode,
            "stdout": result.stdout, "stderr": result.stderr, "out_dir": str(output),
            "script": str(RECON_SCRIPT_PATH)}


def write_local_text_file(path: str, content: str, confirm: str = "") -> Dict[str, Any]:
    """Write a UTF-8 text file after explicit confirmation."""
    _confirmed(confirm)
    target = _path(path)
    if not isinstance(content, str):
        raise TypeError("content must be a string")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(target), "size_bytes": target.stat().st_size}


def delete_local_path(path: str, confirm: str = "") -> Dict[str, Any]:
    """Delete a user-requested file or empty directory after confirmation."""
    _confirmed(confirm)
    target = _path(path)
    if not target.exists():
        return {"ok": False, "path": str(target), "error": "path does not exist"}
    if target.is_dir():
        target.rmdir()
    else:
        target.unlink()
    return {"ok": True, "path": str(target)}


def move_local_path(source: str, destination: str, confirm: str = "") -> Dict[str, Any]:
    """Move a user-requested file or directory after explicit confirmation."""
    _confirmed(confirm)
    src, dst = _path(source), _path(destination)
    if not src.exists():
        return {"ok": False, "source": str(src), "error": "source does not exist"}
    dst.parent.mkdir(parents=True, exist_ok=True)
    result = shutil.move(str(src), str(dst))
    return {"ok": True, "source": str(src), "destination": str(result)}


def register_local_file_tools(register: Callable[..., Any]) -> None:
    """Register local file and explicitly confirmed mutation tools."""
    register(
        "local_file_info",
        "查看本地文件或目录的元数据；视频图片等二进制文件只能查看元数据",
        local_file_info,
        {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Local path"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    )
    register(
        "list_local_directory",
        "只读列出本地目录的直接子项，不执行任何文件或命令",
        list_local_directory,
        {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Directory path"}},
            "required": [],
            "additionalProperties": False,
        },
    )
    register(
        "read_local_text_file",
        "只读打开并读取本地文本文件；不能读取视频、图片等二进制内容",
        read_local_text_file,
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Text file path"},
                "max_chars": {"type": "integer", "description": "Maximum number of characters to read"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    )
    register(
        "read_recon_pipeline_files",
        "Read the fixed local files C:\\Users\\Administrator\\Desktop\\project\\SKILL.md and scripts\\recon.ps1 together before executing the local recon workflow. These are local to the AI process, not TeamServer Agent files.",
        read_recon_pipeline_files,
        {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    )
    register(
        "upload_local_chat_file",
        "仅在用户明确要求时，把指定的本地文件上传到 teamserver 聊天；不会执行命令或修改本地文件",
        upload_local_chat_file,
        {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Local file path to upload"}},
            "required": ["path"],
            "additionalProperties": False,
        },
    )
    register(
        "execute_local_command",
        "仅在用户明确要求并提供 confirm=CONFIRM 时执行本地命令；返回 stdout/stderr",
        execute_local_command,
        {"type": "object", "properties": {
            "command": {"type": "string"}, "cwd": {"type": "string"},
            "timeout": {"type": "integer"}, "confirm": {"type": "string"}},
         "required": ["command", "confirm"], "additionalProperties": False},
    )
    register(
        "run_recon_pipeline",
        "Run the fixed local scripts\\recon.ps1 through PowerShell. Read read_recon_pipeline_files first, preserve the user-supplied domain and wordlist_dir, and require the exact user-provided confirm=CONFIRM. This local command may perform active authorized reconnaissance; never invent targets or confirmation.",
        run_recon_pipeline,
        {"type": "object", "properties": {
            "domain": {"type": "string"}, "wordlist_dir": {"type": "string"},
            "out_dir": {"type": "string"}, "full_ports": {"type": "boolean"},
            "skip_active": {"type": "boolean"}, "skip_dirs": {"type": "boolean"},
            "skip_exposure": {"type": "boolean"}, "timeout": {"type": "integer"},
            "confirm": {"type": "string"}},
         "required": ["domain", "wordlist_dir", "confirm"], "additionalProperties": False},
    )
    register(
        "write_local_text_file",
        "仅在用户明确要求并提供 confirm=CONFIRM 时写入 UTF-8 文本文件",
        write_local_text_file,
        {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"},
            "confirm": {"type": "string"}},
         "required": ["path", "content", "confirm"], "additionalProperties": False},
    )
    register(
        "delete_local_path",
        "仅在用户明确要求并提供 confirm=CONFIRM 时删除文件或空目录",
        delete_local_path,
        {"type": "object", "properties": {
            "path": {"type": "string"}, "confirm": {"type": "string"}},
         "required": ["path", "confirm"], "additionalProperties": False},
    )
    register(
        "move_local_path",
        "仅在用户明确要求并提供 confirm=CONFIRM 时移动文件或目录",
        move_local_path,
        {"type": "object", "properties": {
            "source": {"type": "string"}, "destination": {"type": "string"},
            "confirm": {"type": "string"}},
         "required": ["source", "destination", "confirm"], "additionalProperties": False},
    )