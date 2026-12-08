"""The Telegram Bot API client (PA4): the few methods the bot needs, with the
standard library only. The token is part of every URL, so no URL, request
or raw exception text ever leaves this module: errors are TelegramError with
the token removed."""

import json
import urllib.error
import urllib.request

API = "https://api.telegram.org"


class TelegramError(Exception):
    """A Telegram call failed. The message never holds the token."""


class Telegram:
    def __init__(self, token: str, opener=urllib.request.urlopen):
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
            raise TelegramError(self._clean(f"{method}: HTTP {exc.code} {self._description(exc)}")) from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise TelegramError(self._clean(f"{method}: {type(exc).__name__} {exc}")) from None
        if not body.get("ok"):
            raise TelegramError(self._clean(f"{method}: {body.get('description', 'not ok')}"))
        return body.get("result")

    def send(self, chat_id: int, text: str) -> None:
        """A plain-text message; links in it show as links."""
        self.call("sendMessage", chat_id=chat_id, text=text[:4000], disable_web_page_preview=True)

    def updates(self, offset: int, wait_s: int = 30) -> list[dict]:
        """New updates after `offset`, waiting up to `wait_s` (long polling)."""
        return self.call("getUpdates", http_timeout=wait_s + 10, offset=offset, timeout=wait_s,
                         allowed_updates=["message"]) or []

    def _clean(self, text: str) -> str:
        return text.replace(self._token, "<token>") if self._token else text

    @staticmethod
    def _description(exc: urllib.error.HTTPError) -> str:
        try:
            return str(json.loads(exc.read().decode("utf-8")).get("description", ""))
        except (OSError, ValueError, AttributeError):
            return ""
