"""Minimal Telegram Bot API client: stdlib urllib only, no SDK.

Every request goes through ``_call`` (tests replace it). The request URL contains the bot token,
so errors and logs never include it: ``TelegramError`` carries only the method, the HTTP status
and Telegram's description.

``callback_data`` is capped at 64 bytes by Telegram, so task tokens never go in a button.
``inline_keyboard`` enforces that cap before anything is sent.
"""

from __future__ import annotations

import json
import secrets
import urllib.error
import urllib.request
from typing import Any

__all__ = [
    "CALLBACK_DATA_MAX_BYTES",
    "TelegramError",
    "answer_callback",
    "download_file",
    "get_file",
    "inline_keyboard",
    "send_audio",
    "send_message",
]

API = "https://api.telegram.org"
CALLBACK_DATA_MAX_BYTES = 64
TIMEOUT_S = 5.0


class TelegramError(RuntimeError):
    def __init__(self, method: str, status: int | None, description: str):
        super().__init__(f"Telegram {method} failed ({status}): {description}")
        self.method = method
        self.status = status
        self.description = description

    @property
    def undeliverable(self) -> bool:
        """403: the user never sent /start to the bot, or blocked it."""
        return self.status == 403


def _multipart(fields: dict[str, Any], files: dict[str, tuple[str, bytes, str]]) -> tuple[bytes, str]:
    boundary = "rb" + secrets.token_hex(16)
    out = bytearray()
    for name, value in fields.items():
        if value is None:
            continue
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        out += text.encode("utf-8") + b"\r\n"
    for name, (filename, data, ctype) in files.items():
        out += (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode()
        out += data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def _call(
    token: str,
    method: str,
    params: dict[str, Any] | None = None,
    files: dict[str, tuple[str, bytes, str]] | None = None,
    timeout: float = TIMEOUT_S,
) -> Any:
    """POST one Bot API method and return its ``result``."""
    url = f"{API}/bot{token}/{method}"
    if files:
        body, ctype = _multipart(params or {}, files)
    else:
        body = json.dumps(
            {k: v for k, v in (params or {}).items() if v is not None}, ensure_ascii=False
        ).encode()
        ctype = "application/json"
    request = urllib.request.Request(url, data=body, headers={"Content-Type": ctype}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            description = json.loads(exc.read().decode("utf-8")).get("description", "")
        except (ValueError, OSError):
            description = exc.reason or ""
        raise TelegramError(method, exc.code, str(description)) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise TelegramError(method, None, type(exc).__name__) from None
    if not payload.get("ok"):
        raise TelegramError(method, payload.get("error_code"), str(payload.get("description", "")))
    return payload.get("result")


def inline_keyboard(rows: list[list[tuple[str, str]]]) -> dict[str, Any]:
    """[[(label, callback_data), ...], ...] -> reply_markup. Raises if any callback_data exceeds 64 bytes."""
    keyboard = []
    for row in rows:
        buttons = []
        for label, data in row:
            if len(data.encode("utf-8")) > CALLBACK_DATA_MAX_BYTES:
                raise ValueError(f"callback_data over {CALLBACK_DATA_MAX_BYTES} bytes: {data!r}")
            buttons.append({"text": label, "callback_data": data})
        keyboard.append(buttons)
    return {"inline_keyboard": keyboard}


def send_message(token: str, chat_id: int, text: str, reply_markup: dict | None = None) -> dict:
    return _call(token, "sendMessage", {"chat_id": chat_id, "text": text, "reply_markup": reply_markup})


def send_audio(
    token: str, chat_id: int, audio: bytes, filename: str, caption: str | None = None, timeout: float = 10.0
) -> dict:
    return _call(
        token,
        "sendAudio",
        {"chat_id": str(chat_id), "caption": caption, "title": "Rain Basera Alert"},
        files={"audio": (filename, audio, "audio/mpeg")},
        timeout=timeout,
    )


def answer_callback(token: str, callback_query_id: str, text: str | None = None) -> bool:
    return _call(token, "answerCallbackQuery", {"callback_query_id": callback_query_id, "text": text})


def get_file(token: str, file_id: str) -> dict:
    """File metadata, including ``file_path`` (the download link lasts at least an hour)."""
    return _call(token, "getFile", {"file_id": file_id})


def download_file(
    token: str, file_path: str, max_bytes: int = 20 * 1024 * 1024, timeout: float = 10.0
) -> bytes:
    url = f"{API}/file/bot{token}/{file_path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        raise TelegramError("downloadFile", exc.code, exc.reason or "") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TelegramError("downloadFile", None, type(exc).__name__) from None
    if len(data) > max_bytes:
        raise TelegramError("downloadFile", None, "file over the 20 MB Bot API limit")
    return data
