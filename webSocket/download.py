"""TeamServer chunked download routes."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

from webSocket.webSocket import (
    binary_frame_count,
    is_connected,
    message_count,
    send,
    wait_for,
    wait_for_binary,
)

DOWNLOAD_TIMEOUT = 65
DOWNLOAD_CHUNK_SIZE = 1024 * 1024


def _is_error(message: object) -> bool:
    if not isinstance(message, dict):
        return False
    code = message.get("code")
    return code not in (None, "", 200, "200")


def _is_start(message: object, path: str) -> bool:
    if not isinstance(message, dict) or message.get("path") != path:
        return False
    if _is_error(message):
        return True
    return (
        message.get("type") == "file_start"
        or (message.get("filename") not in (None, "") and "size" in message)
    )


def _is_end(message: object, path: str) -> bool:
    if not isinstance(message, dict) or message.get("path") != path:
        return False
    if _is_error(message):
        return True
    return (
        message.get("type") == "file_end"
        or (path == "downloadlog" and message.get("message") == "download finished")
    )


def _number(message: dict, key: str) -> int:
    value = message.get(key)
    if value is None or isinstance(value, bool):
        raise ValueError(f"download response field {key} must be an integer")
    try:
        result = int(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"download response field {key} is invalid") from exc
    if result < 0:
        raise ValueError(f"download response field {key} must not be negative")
    return result


def _safe_filename(filename: str) -> str:
    parts = re.split(r"[\\/]", str(filename or ""))
    return parts[-1].strip() or "download.bin"


def _output_path(output_path: Optional[str | Path], filename: str) -> Path:
    if output_path in (None, ""):
        return Path.cwd() / _safe_filename(filename)
    path = Path(output_path).expanduser()
    if path.exists() and path.is_dir():
        return path / _safe_filename(filename)
    return path


def download_file(
    path: str,
    body: Optional[dict] = None,
    output_path: Optional[str | Path] = None,
    *,
    timeout: int = DOWNLOAD_TIMEOUT,
    chunk_size: int = DOWNLOAD_CHUNK_SIZE,
    progress: Optional[Callable[[int, int], Any]] = None,
) -> dict:
    """Download a TeamServer file using the frontend's text/binary protocol."""
    path = str(path or "").strip()
    if not path:
        raise ValueError("download path is required")
    if not is_connected():
        raise RuntimeError("WebSocket is not connected")
    if int(chunk_size) <= 0:
        raise ValueError("chunk_size must be positive")
    timeout = max(1, int(timeout))
    chunk_size = int(chunk_size)
    request_body = dict(body or {})
    offset = 0
    total_size: Optional[int] = None
    remote_filename = ""
    destination: Optional[Path] = None
    temp_path: Optional[Path] = None
    received = 0

    try:
        while True:
            request_since = message_count()
            binary_since = binary_frame_count()
            request = dict(request_body)
            request.update({"offset": offset, "chunkSize": chunk_size})
            send(path, request)
            start = wait_for(
                path,
                timeout=timeout,
                since=request_since,
                predicate=lambda item: _is_start(item, path),
            )
            if not isinstance(start, dict):
                raise TimeoutError(f"timed out waiting for {path} file_start")
            if _is_error(start):
                raise RuntimeError(start.get("message") or f"{path} download failed")

            start_offset = _number(start, "offset")
            total = _number(start, "size")
            expected_size = _number(start, "chunkSize")
            if start_offset != offset:
                raise ValueError("download chunk offset is not contiguous")
            if total_size is None:
                total_size = total
                remote_filename = str(start.get("filename") or "download.bin")
                destination = _output_path(output_path, remote_filename)
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists() and destination.is_dir():
                    raise IsADirectoryError(str(destination))
                temp_handle = tempfile.NamedTemporaryFile(
                    mode="wb",
                    delete=False,
                    dir=str(destination.parent),
                    prefix=f".{destination.name}.",
                    suffix=".part",
                )
                temp_path = Path(temp_handle.name)
                temp_handle.close()
            elif total != total_size:
                raise ValueError("download total size changed between chunks")

            if expected_size > total - offset:
                raise ValueError("download chunk exceeds declared file size")
            if expected_size:
                chunk = wait_for_binary(since=binary_since, timeout=timeout)
                if not isinstance(chunk, (bytes, bytearray, memoryview)):
                    raise TimeoutError(f"timed out waiting for {path} binary chunk")
                chunk = bytes(chunk)
                if len(chunk) != expected_size:
                    raise ValueError("download binary chunk length mismatch")
            else:
                chunk = b""

            assert temp_path is not None
            with temp_path.open("ab") as stream:
                stream.write(chunk)
            received += len(chunk)
            next_offset = offset + expected_size
            if received != next_offset:
                raise ValueError("download received size mismatch")
            if progress is not None:
                progress(received, total_size or 0)

            end = wait_for(
                path,
                timeout=timeout,
                since=request_since,
                predicate=lambda item: _is_end(item, path),
            )
            if not isinstance(end, dict):
                raise TimeoutError(f"timed out waiting for {path} file_end")
            if _is_error(end):
                raise RuntimeError(end.get("message") or f"{path} download failed")
            end_offset = _number(end, "offset")
            sent_size = _number(end, "sentSize")
            end_next_offset = _number(end, "nextOffset")
            end_total = _number(end, "size")
            eof = bool(end.get("eof"))
            if (
                end_offset != offset
                or sent_size != expected_size
                or end_next_offset != next_offset
                or end_total != total_size
            ):
                raise ValueError("download end metadata mismatch")

            offset = next_offset
            if eof:
                if offset != total_size or received != total_size:
                    raise ValueError("download ended before the declared file size")
                break
            if offset >= total_size:
                raise ValueError("download chunk marked non-final at end of file")

        assert destination is not None and temp_path is not None
        os.replace(str(temp_path), str(destination))
        temp_path = None
        return {
            "ok": True,
            "path": path,
            "filename": remote_filename or destination.name,
            "size": received,
            "output_path": str(destination),
        }
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


def download_chat_file(
    filename: str,
    output_path: Optional[str | Path] = None,
    **kwargs,
) -> dict:
    """Download one chat attachment through ``downloadChatFile``."""
    filename = str(filename or "").strip()
    if not filename:
        raise ValueError("chat filename is required")
    return download_file(
        "downloadChatFile",
        {"filename": filename},
        output_path,
        **kwargs,
    )


def download_log(output_path: Optional[str | Path] = None, **kwargs) -> dict:
    """Download the TeamServer log through ``downloadlog``."""
    return download_file("downloadlog", {}, output_path, **kwargs)
