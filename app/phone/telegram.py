"""The Telegram Bot API client (PA4): the few methods the bot needs, with the
standard library only. The token is part of every URL, so no URL, request
or raw exception text ever leaves this module: errors are TelegramError with
the token removed.

Certificates are checked against Windows' list plus certifi's when it is
installed: Python's view of Windows' list alone can't verify the GoDaddy
chain Telegram uses (found 2026-12-08)."""

import http.client
import json
import secrets
import ssl
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.telegram.org"


def tls_context() -> ssl.SSLContext:
    """Verified TLS: Windows' certificates, plus certifi's when it is installed."""
    context = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        return context
    context.load_verify_locations(cafile=certifi.where())
    return context


def _open_verified(request, timeout):
    return urllib.request.urlopen(request, timeout=timeout, context=tls_context())


PERMANENT = (401, 403, 404)      # a wrong or revoked token: retrying won't help


def keyboard(buttons: list[list[tuple[str, str]]]) -> dict:
    """Rows of (label, data) buttons; data that is a link opens it instead."""
    def button(label: str, data: str) -> dict:
        key = "url" if data.startswith(("https://", "http://")) else "callback_data"
        return {"text": label, key: data}
    return {"inline_keyboard": [[button(label, data) for label, data in row] for row in buttons]}


class TelegramError(Exception):
    """A Telegram call failed. The message never holds the token. `status`
    is the HTTP status if there was one; `retry_after` is Telegram's own
    wait, in seconds, when it limits the rate."""

    def __init__(self, text: str, status: int | None = None, retry_after: float | None = None):
        super().__init__(text)
        self.status, self.retry_after = status, retry_after

    @property
    def permanent(self) -> bool:
        return self.status in PERMANENT


class Telegram:
    def __init__(self, token: str, opener=_open_verified):
        self._token = token
        self._open = opener

    def call(self, method: str, http_timeout: float = 20, **params) -> object:
        """POST one Bot API method with JSON params; its `result`."""
        request = urllib.request.Request(
            f"{API}/bot{self._token}/{method}",
            data=json.dumps(params).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with self._open(request, timeout=http_timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = self._body(exc)
            raise TelegramError(self._clean(f"{method}: HTTP {exc.code} {body.get('description', '')}"),
                                exc.code, self._retry_after(body)) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            raise TelegramError(self._clean(f"{method}: {type(exc).__name__} {exc}")) from None
        if not isinstance(body, dict) or not body.get("ok"):
            body = body if isinstance(body, dict) else {}
            raise TelegramError(self._clean(f"{method}: {body.get('description', 'not ok')}"),
                                body.get("error_code"), self._retry_after(body))
        return body.get("result")

    def send(self, chat_id: int, text: str, buttons: list[list[tuple[str, str]]] | None = None) -> int | None:
        """A plain-text message (links in it show as links), with rows of
        (label, callback data) buttons; its message id."""
        params = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if buttons:
            params["reply_markup"] = keyboard(buttons)
        result = self.call("sendMessage", **params)
        return result.get("message_id") if isinstance(result, dict) else None

    def send_photo(self, chat_id: int, path, http_timeout: float = 60, caption: str = "") -> int | None:
        """CK5: upload one picture; its message id. `caption` (IP2): its number."""
        return self._upload("sendPhoto", "photo", chat_id, path, http_timeout, caption)

    def send_video(self, chat_id: int, path, http_timeout: float = 300) -> int | None:
        """SP8: upload one MP4 (a bot may send up to 50 MB); its message id."""
        return self._upload("sendVideo", "video", chat_id, path, http_timeout)

    def _upload(self, method: str, kind: str, chat_id: int, path, http_timeout: float,
                caption: str = "") -> int | None:
        """POST a local file (multipart/form-data, as Telegram needs for one)."""
        boundary = f"----agenthub{secrets.token_hex(12)}"
        name = Path(path).name.replace('"', "")
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat_id}\r\n'.encode(),
            *([f'--{boundary}\r\nContent-Disposition: form-data; name="caption"\r\n\r\n{caption}\r\n'.encode()]
              if caption else []),
            (f'--{boundary}\r\nContent-Disposition: form-data; name="{kind}"; filename="{name}"\r\n'
             "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8"),
            Path(path).read_bytes(), f"\r\n--{boundary}--\r\n".encode(),
        ]
        request = urllib.request.Request(
            f"{API}/bot{self._token}/{method}", data=b"".join(parts),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with self._open(request, timeout=http_timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = self._body(exc)
            raise TelegramError(self._clean(f"{method}: HTTP {exc.code} {body.get('description', '')}"),
                                exc.code, self._retry_after(body)) from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
            raise TelegramError(self._clean(f"{method}: {type(exc).__name__} {exc}")) from None
        if not isinstance(body, dict) or not body.get("ok"):
            raise TelegramError(self._clean(f"{method}: not ok"))
        result = body.get("result")
        return result.get("message_id") if isinstance(result, dict) else None

    def edit(self, chat_id: int, message_id: int, text: str,
             buttons: list[list[tuple[str, str]]] | None = None) -> None:
        """Replace a message's text; its buttons go unless new ones are given."""
        self.call("editMessageText", chat_id=chat_id, message_id=message_id, text=text[:4000],
                  disable_web_page_preview=True, reply_markup=keyboard(buttons or []))

    def answer(self, callback_id: str, text: str = "") -> None:
        """Stop a pressed button's spinner, with an optional short notice."""
        self.call("answerCallbackQuery", callback_query_id=callback_id, text=text[:200])

    def updates(self, offset: int, wait_s: int = 30) -> list[dict]:
        """New updates after `offset`, waiting up to `wait_s` (long polling)."""
        return self.call("getUpdates", http_timeout=wait_s + 10, offset=offset, timeout=wait_s,
                         allowed_updates=["message", "callback_query"]) or []

    def _clean(self, text: str) -> str:
        return text.replace(self._token, "<token>") if self._token else text

    @staticmethod
    def _body(exc: urllib.error.HTTPError) -> dict:
        try:
            body = json.loads(exc.read().decode("utf-8"))
        except (OSError, ValueError, http.client.HTTPException):
            return {}
        return body if isinstance(body, dict) else {}

    @staticmethod
    def _retry_after(body: dict) -> float | None:
        params = body.get("parameters")
        value = params.get("retry_after") if isinstance(params, dict) else None
        return float(value) if isinstance(value, (int, float)) else None
