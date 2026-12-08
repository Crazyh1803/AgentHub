"""The Telegram bot (PA4): its config, the long-polling loop and the chat check.

On only when `config/telegram.local.yaml` (git-ignored; copy
telegram.example.yaml) exists with a token. Only one private chat counts:
`chat_id`. Groups and channels are ignored. Until `chat_id` is set, a
/start in a private chat replies with that chat's id, once, so Dan can copy
it into the file; after that, every other chat is ignored and logged.
PA4 only sends; commands come in PA5.
"""

import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml

from app import events
from app.phone.notify import KINDS, Notifier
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
    notify = raw.get("notify", list(KINDS))
    notify = tuple(kind for kind in (notify if isinstance(notify, list) else []) if kind in KINDS)
    return BotConfig(str(raw["token"]).strip(), chat_id, notify)


class Bot:
    """Reads updates and answers the chat check. `client` is a Telegram."""

    def __init__(self, client, chat_id: int):
        self._client, self._chat_id = client, chat_id
        self._offset = 0
        self.stopped = threading.Event()
        self._told: set[int] = set()       # chats already given their id

    def handle(self, update: dict) -> None:
        msg = update.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            return
        chat_id, text = chat.get("id"), (msg.get("text") or "").strip()
        if self._chat_id and chat_id == self._chat_id:
            if text.startswith("/start"):
                self._client.send(chat_id, "Agent Hub is connected. You'll get a message when a "
                                           "run finishes or a plan needs you.")
            return
        print(f"Agent Hub: Telegram: ignored a message from chat {chat_id}", file=sys.stderr)
        if not self._chat_id and text.startswith("/start") and chat_id not in self._told:
            self._client.send(chat_id, f"This chat's id is {chat_id}. Put it in "
                                       "config/telegram.local.yaml as chat_id, then restart the hub.")
            self._told.add(chat_id)          # only once it was sent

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


def start(hub_url: Callable[[], str], path: Path | None = None) -> Callable[[], None] | None:
    """Start the bot and its notifier if configured; a function that stops
    them (for the lifespan's end), or None."""
    config = load_config(path)
    if config is None:
        return None
    client = Telegram(config.token)
    notifier = Notifier(client, config.chat_id, config.notify, hub_url)
    events.subscribe(notifier)
    notifier.start()
    poller = Bot(client, config.chat_id)
    threading.Thread(target=poller.run_forever, daemon=True, name="telegram-poll").start()
    state = "on" if config.chat_id else "waiting for /start to learn your chat id"
    print(f"Agent Hub: Telegram bot {state}", file=sys.stderr)

    def stop() -> None:
        events.unsubscribe(notifier)
        notifier.stop()
        poller.stopped.set()       # the poll in flight ends within WAIT_S
    return stop
