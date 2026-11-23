"""Usage readings per agent, from the CLIs' own local logs (v0.2).

Nothing is sent anywhere and no model is called: each reader only reads files
the CLI already writes. The result is one `usage.json` per agent in the shape
ARCHITECTURE.md ("Usage gauges") describes, which the gauges draw.

- Codex writes its real quota (percent of the 5-hour and weekly windows used,
  and when each resets) into every session log: confidence "measured".
- Claude Code logs tokens per message but not its quota, so its percent is
  tokens against a limit you estimate in capabilities.yaml: "estimated", or
  "unknown" while no limit is set.
"""

import json
import os
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

WINDOWS = {"5h": timedelta(hours=5), "week": timedelta(days=7)}
MONTH = timedelta(days=30)
HOUR = timedelta(hours=1)


@dataclass
class Window:
    name: str                           # "5h" or "week"
    pct_used: float | None = None       # 0..1; None: not known
    resets_at: str | None = None        # ISO time, when the CLI reports it
    tokens_used: int = 0
    limit_estimate: int | None = None   # Claude only: your estimate, in tokens


@dataclass
class Usage:
    agent: str
    confidence: str = "unknown"         # measured | estimated | unknown
    windows: list[Window] = field(default_factory=list)
    tokens_month: int = 0               # the last 30 days
    burn_rate_per_hour: int = 0         # tokens in the last hour
    updated: str = ""
    note: str = ""                      # why something is unknown

    # The spec's single-window fields, taken from the fullest window.
    @property
    def tightest(self) -> Window | None:
        known = [w for w in self.windows if w.pct_used is not None]
        return max(known, key=lambda w: w.pct_used) if known else None

    def to_json(self) -> dict:
        data = asdict(self)
        tight = self.tightest
        data.update(
            window=tight.name if tight else None,
            pct_used=tight.pct_used if tight else None,
            tokens_used=tight.tokens_used if tight else None,
            limit_estimate=tight.limit_estimate if tight else None,
        )
        return data


# ---------------------------------------------------------------- reading files

class _FileCache:
    """Per-file results, kept until the file changes, so a refresh only
    re-reads the logs that grew since the last one."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, int, object]] = {}

    def get(self, path: Path, parse: Callable[[Path], object]) -> object:
        stat = path.stat()
        key = str(path)
        cached = self._entries.get(key)
        if cached and cached[:2] == (stat.st_mtime, stat.st_size):
            return cached[2]
        value = parse(path)
        self._entries[key] = (stat.st_mtime, stat.st_size, value)
        return value


_cache = _FileCache()


def _recent_logs(root: Path, since: datetime) -> Iterator[Path]:
    """*.jsonl files under root changed since the given time."""
    if not root.is_dir():
        return
    cutoff = since.timestamp()
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if name.endswith(".jsonl"):
                path = Path(dirpath) / name
                try:
                    if path.stat().st_mtime >= cutoff:
                        yield path
                except OSError:
                    continue


def _lines(path: Path) -> Iterator[dict]:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    yield data
    except OSError:
        return


def _time(text) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat(timespec="seconds") if moment else None


# ---------------------------------------------------------------- Claude Code

def _claude_messages(path: Path) -> dict[str, tuple[datetime, int]]:
    """message id -> (time, tokens). A message is logged several times while
    it streams; the last entry has its final usage. Cache reads are left out:
    they are cheap and would drown out everything else."""
    messages = {}
    for entry in _lines(path):
        message = entry.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
            continue
        moment = _time(entry.get("timestamp"))
        if moment is None:
            continue
        usage = message["usage"]
        tokens = sum(
            int(usage.get(key) or 0)
            for key in ("input_tokens", "output_tokens", "cache_creation_input_tokens")
        )
        key = message.get("id") or f"{path.name}:{entry.get('uuid')}"
        messages[key] = (moment, tokens)
    return messages


def read_claude(agent: str, config: dict, now: datetime) -> Usage:
    root = Path(config.get("logs") or "~/.claude/projects").expanduser()
    limits = config.get("limits") or {}
    messages: dict[str, tuple[datetime, int]] = {}
    for path in _recent_logs(root, now - MONTH):
        messages.update(_cache.get(path, _claude_messages))
    usage = _from_token_times(agent, messages.values(), now)
    for window in usage.windows:
        limit = limits.get(window.name)
        if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0:
            window.limit_estimate = limit
            window.pct_used = min(window.tokens_used / limit, 1.0)
    if any(w.pct_used is not None for w in usage.windows):
        usage.confidence = "estimated"
    else:
        usage.note = "Claude Code does not log its quota. Set usage.limits in capabilities.yaml to see a percent."
    if not root.is_dir():
        usage.note = f"No Claude Code logs at {root}."
    return usage


# ---------------------------------------------------------------- Codex

def _codex_session(path: Path) -> dict:
    """The session's last token total and last quota reading."""
    tokens, limits, moment = 0, None, None
    for entry in _lines(path):
        payload = entry.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            continue
        moment = _time(entry.get("timestamp")) or moment
        info = payload.get("info") or {}
        total = (info.get("total_token_usage") or {}) if isinstance(info, dict) else {}
        tokens = int(total.get("input_tokens") or 0) - int(total.get("cached_input_tokens") or 0) \
            + int(total.get("output_tokens") or 0)
        if isinstance(payload.get("rate_limits"), dict):
            limits = (moment, payload["rate_limits"])
    return {"time": moment, "tokens": max(tokens, 0), "limits": limits}


def read_codex(agent: str, config: dict, now: datetime) -> Usage:
    root = Path(config.get("logs") or "~/.codex/sessions").expanduser()
    sessions = [_cache.get(path, _codex_session) for path in _recent_logs(root, now - MONTH)]
    sessions = [s for s in sessions if s["time"] is not None]
    # Tokens per session, dated by its last reading (good enough for rates).
    usage = _from_token_times(agent, [(s["time"], s["tokens"]) for s in sessions], now)
    readings = [s["limits"] for s in sessions if s["limits"]]
    if not readings:
        usage.note = f"No Codex quota readings in {root} yet; they appear after a Codex run."
        return usage
    measured_at, limits = max(readings, key=lambda reading: reading[0])
    for slot, name in (("primary", "5h"), ("secondary", "week")):
        reading = limits.get(slot)
        window = next(w for w in usage.windows if w.name == name)
        if not isinstance(reading, dict):
            continue
        resets = reading.get("resets_at")
        resets_at = datetime.fromtimestamp(resets, timezone.utc) if isinstance(resets, (int, float)) else None
        window.resets_at = _iso(resets_at)
        if resets_at is not None and resets_at <= now:
            window.pct_used = 0.0       # the window has reset since this reading
        elif isinstance(reading.get("used_percent"), (int, float)):
            window.pct_used = float(reading["used_percent"]) / 100
    usage.confidence = "measured"
    usage.note = f"Quota as of {_iso(measured_at)}, the last Codex reading."
    return usage


# ---------------------------------------------------------------- shared

def _from_token_times(agent: str, items, now: datetime) -> Usage:
    items = list(items)
    usage = Usage(agent=agent, updated=_iso(now))
    for name, span in WINDOWS.items():
        usage.windows.append(Window(name=name, tokens_used=sum(t for m, t in items if m >= now - span)))
    usage.tokens_month = sum(t for m, t in items if m >= now - MONTH)
    usage.burn_rate_per_hour = sum(t for m, t in items if m >= now - HOUR)
    return usage


READERS = {"claude_logs": read_claude, "codex_logs": read_codex}


def read_usage(capabilities_file: Path, now: datetime | None = None) -> dict[str, Usage]:
    """A reading for every agent whose capabilities.yaml entry has `usage`."""
    now = now or datetime.now(timezone.utc)
    try:
        data = yaml.safe_load(capabilities_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    readings = {}
    for agent, entry in data.items() if isinstance(data, dict) else ():
        config = entry.get("usage") if isinstance(entry, dict) else None
        if not isinstance(config, dict):
            continue
        reader = READERS.get(config.get("reader"))
        if reader is None:
            readings[agent] = Usage(agent=agent, updated=_iso(now),
                                    note=f"Unknown usage reader: {config.get('reader')}")
            continue
        readings[agent] = reader(agent, config, now)
    return readings


def write_usage(readings: dict[str, Usage], folder: Path) -> None:
    """One <agent>.json per agent, for the gauges and for anything else."""
    folder.mkdir(parents=True, exist_ok=True)
    for agent, usage in readings.items():
        (folder / f"{agent}.json").write_text(
            json.dumps(usage.to_json(), indent=2), encoding="utf-8"
        )
