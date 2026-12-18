"""The Telegram bot (PA4): its config, the long-polling loop and the chat check.

On only when `config/telegram.local.yaml` (git-ignored; copy
telegram.example.yaml) exists with a token. Only one private chat counts:
`chat_id`. Groups and channels are ignored. Until `chat_id` is set, a
/start in a private chat replies with that chat's id, once, so Dan can copy
it into the file; after that, every other chat is ignored and logged.
Dan's own chat gets the commands of app/phone/chat.py (PA5) when the hub
passes a `Hub`; button presses count only from that chat too.
"""

import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml

from app import events
from app.phone.chat import Chat
from app.phone.commands import Hub
from app.phone.notify import DEFAULT_KINDS, KINDS, Notifier
from app.phone.telegram import Telegram, TelegramError
from app.settings import ROOT

LOCAL_FILE = ROOT / "config" / "telegram.local.yaml"
WAIT_S = 30         # long-poll wait
BACKOFF_S = 5       # after a failed poll, doubling up to MAX_BACKOFF_S
MAX_BACKOFF_S = 300


@dataclass(frozen=True)
class BotConfig:
    token: str
    chat_id: int
    notify: tuple[str, ...]


def load_config(path: Path | None = None) -> BotConfig | None:
    """The bot's config, or None when the file is missing or has no token."""
    path = path or LOCAL_FILE
    if not path.is_file():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError) as exc:      # ValueError: not UTF-8
        print(f"Agent Hub: Telegram is off: {path.name} can't be read ({type(exc).__name__})",
              file=sys.stderr)
        return None
    if not isinstance(raw, dict) or not str(raw.get("token") or "").strip():
        return None
    try:
        chat_id = int(raw.get("chat_id") or 0)
    except (TypeError, ValueError):
        chat_id = 0
    notify = raw.get("notify", list(DEFAULT_KINDS))
    notify = tuple(kind for kind in (notify if isinstance(notify, list) else []) if kind in KINDS)
    return BotConfig(str(raw["token"]).strip(), chat_id, notify)


class Bot:
    """Reads updates and answers the chat check. `client` is a Telegram."""

    def __init__(self, client, chat_id: int, chat: Chat | None = None):
        self._client, self._chat_id, self._chat = client, chat_id, chat
        self._offset = 0
        self.stopped = threading.Event()
        self._told: set[int] = set()       # chats already given their id

    def handle(self, update: dict) -> None:
        if "callback_query" in update:
            self._button(update["callback_query"])
            return
        msg = update.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            return
        chat_id, text = chat.get("id"), (msg.get("text") or "").strip()
        if self._chat_id and chat_id == self._chat_id:
            if self._chat is not None:
                self._chat.on_message(msg)
            elif text.startswith("/start"):
                self._client.send(chat_id, "Agent Hub is connected. You'll get a message when a "
                                           "run finishes or a plan needs you.")
            return
        print(f"Agent Hub: Telegram: ignored a message from chat {chat_id}", file=sys.stderr)
        if not self._chat_id and text.startswith("/start") and chat_id not in self._told:
            self._client.send(chat_id, f"This chat's id is {chat_id}. Put it in "
                                       "config/telegram.local.yaml as chat_id, then restart the hub.")
            self._told.add(chat_id)          # only once it was sent

    def _button(self, callback: dict) -> None:
        """A pressed button counts only on a message in Dan's private chat."""
        chat = (callback.get("message") or {}).get("chat") or {}
        if (self._chat is None or not self._chat_id or chat.get("type") != "private"
                or chat.get("id") != self._chat_id
                or (callback.get("from") or {}).get("id") != self._chat_id):
            print(f"Agent Hub: Telegram: ignored a button from chat {chat.get('id')}", file=sys.stderr)
            return
        self._chat.on_button(callback)

    def poll_once(self, wait_s: int = WAIT_S) -> None:
        for update in self._client.updates(self._offset, wait_s):
            if self.stopped.is_set():           # the hub is shutting down
                return
            self._offset = max(self._offset, int(update.get("update_id", 0)) + 1)
            try:
                self.handle(update)
            except TelegramError as exc:
                print(f"Agent Hub: Telegram: {exc}", file=sys.stderr)

    def run_forever(self, sleep=time.sleep) -> None:
        """Poll until stopped. Failures wait longer each time (capped), or
        Telegram's own wait; a refused token stops the bot."""
        backoff = BACKOFF_S
        while not self.stopped.is_set():
            try:
                self.poll_once()
                backoff = BACKOFF_S
            except TelegramError as exc:
                if exc.permanent:
                    print(f"Agent Hub: Telegram is off: the token was refused ({exc})", file=sys.stderr)
                    return
                print(f"Agent Hub: Telegram: {exc}", file=sys.stderr)
                sleep(exc.retry_after or backoff)      # Telegram's own wait in full
                backoff = min(backoff * 2, MAX_BACKOFF_S)
            except Exception as exc:         # the poller never dies on a surprise
                print(f"Agent Hub: Telegram: polling failed ({type(exc).__name__})", file=sys.stderr)
                sleep(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF_S)


def start(hub_url: Callable[[], str], path: Path | None = None,
          hub: Hub | None = None) -> Callable[[], None] | None:
    """Start the bot and its notifier if configured; a function that stops
    them (for the lifespan's end), or None."""
    config = load_config(path)
    if config is None:
        return None
    client = Telegram(config.token)
    chat = Chat(client, config.chat_id, hub, hub_url) if hub and config.chat_id else None
    notifier = Notifier(client, config.chat_id, config.notify, hub_url,
                        offer=chat.offer if chat else None, bind=chat.bind if chat else None,
                        release=chat.release if chat else None)
    events.subscribe(notifier)
    notifier.start()
    poller = Bot(client, config.chat_id, chat)
    threading.Thread(target=poller.run_forever, daemon=True, name="telegram-poll").start()
    state = "on" if config.chat_id else "waiting for /start to learn your chat id"
    print(f"Agent Hub: Telegram bot {state}", file=sys.stderr)

    def stop() -> None:
        events.unsubscribe(notifier)
        notifier.stop()
        poller.stopped.set()       # the poll in flight ends within WAIT_S
    return stop
