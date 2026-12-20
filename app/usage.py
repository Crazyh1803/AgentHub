"""Usage readings per agent, from the CLIs' own local logs (v0.2).

No model is ever called. The Claude and Codex readers only read files the
CLI already writes; the Gemini reader asks `agy` for its quota (a local
command that costs no tokens). The result is one `usage.json` per agent in the shape
ARCHITECTURE.md ("Usage gauges") describes, which the gauges draw.

- Codex writes its real quota (percent of the 5-hour and weekly windows used,
  and when each resets) into every session log: confidence "measured".
- Claude Code logs tokens per message but not its quota. Its real quota comes
  from the status-line tap (app/usage_tap.py, `usage.snapshot`): "measured".
  Without a snapshot the percent is tokens against a limit you estimate in
  capabilities.yaml: "estimated", or "unknown" while no limit is set.
- Gemini (the Antigravity CLI) keeps no quota on disk; `agy -p /usage`
  fetches the real 5-hour and weekly limits for a model group: "measured".
  It is re-asked at most every `refresh_minutes` (default 5).
"""

import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from app.procs import NO_WINDOW

WINDOWS = {"5h": timedelta(hours=5), "week": timedelta(days=7)}
MONTH = timedelta(days=30)
HOUR = timedelta(hours=1)
WARN_AT = 0.9           # the warning light comes on at 90% of any window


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
    peak_rate_per_hour: int = 0         # the busiest hour of the last 7 days (speedometer scale)
    updated: str = ""
    note: str = ""                      # why something is unknown
    # RV10, Claude only: the windows without a real reading or an estimate, and
    # when they last had one (None: not known, or not the same for them all).
    unread: list[str] = field(default_factory=list)
    unread_since: str | None = None

    # The spec's single-window fields, taken from the fullest window.
    @property
    def tightest(self) -> Window | None:
        known = [w for w in self.windows if w.pct_used is not None]
        return max(known, key=lambda w: w.pct_used) if known else None

    @property
    def near_limit(self) -> bool:
        tight = self.tightest
        return tight is not None and tight.pct_used >= WARN_AT

    def to_json(self) -> dict:
        data = asdict(self)
        tight = self.tightest
        data.update(
            near_limit=self.near_limit,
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
    if config.get("snapshot"):
        since = _apply_snapshot(usage, Path(config["snapshot"]).expanduser(), now)
        usage.unread = [window.name for window in usage.windows if window.pct_used is None]
        times = {since.get(name) for name in usage.unread}
        usage.unread_since = times.pop() if len(times) == 1 else None
    return usage


# The status line's window names (app/usage_tap.py saves its rate_limits).
STATUSLINE_WINDOWS = (("five_hour", "5h"), ("seven_day", "week"))


def _reset_time(value) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    return _time(value)


def _apply_snapshot(usage: Usage, path: Path, now: datetime) -> dict[str, str | None]:
    """Claude's real quota, saved by the status-line tap. It replaces the
    estimate for each window it covers; tokens still come from the logs.
    Returns the windows whose reading is out of date, and when it was taken."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    limits = data.get("rate_limits")
    if not isinstance(limits, dict):
        if data.get("error"):
            usage.note = f"The status-line tap failed: {data['error']}"
        elif data.get("fields"):
            usage.note = ("Claude Code's status line sent no rate_limits (it sent: "
                          f"{', '.join(map(str, data['fields']))}).")
        return {}
    found, stale = False, {}        # stale: window -> when it was read
    for slot, name in STATUSLINE_WINDOWS:
        reading = limits.get(slot)
        percent = reading.get("used_percentage") if isinstance(reading, dict) else None
        if not isinstance(percent, (int, float)) or isinstance(percent, bool):
            continue
        resets_at = _reset_time(reading.get("resets_at"))
        if resets_at is None or resets_at <= now:
            # The window reset after this reading (or its reset can't be read, so
            # its age can't be told), and nothing has said how much was used
            # since: unknown (or the estimate), never a healthy 0%.
            stale[name] = _iso(_time(reading.get("read_at", data.get("saved_at"))))
            continue
        window = next(w for w in usage.windows if w.name == name)
        window.resets_at = _iso(resets_at)
        window.limit_estimate = None
        window.pct_used = min(max(float(percent) / 100, 0.0), 1.0)
        found = True
    source = data.get("source") or "the Claude Code status line"
    if found:
        usage.confidence = "measured"
        usage.note = f"Quota as of {data.get('saved_at')}, from {source}."
    if stale:
        usage.note = (f"{' and '.join(stale)}: the reading from {data.get('saved_at')} ({source}) "
                      "is out of date (that window has reset since), so it isn't used. Press "
                      "Refresh to ask Claude Code again." + (" " + usage.note if found else ""))
    return stale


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


# ---------------------------------------------------------------- Gemini (agy)

AGY_WINDOWS = {"5h": "5h", "weekly": "week"}    # agy's window name -> ours
AGY_TIMEOUT_S = 30
_agy_last: dict = {"at": None, "usage": None}


def _ask_agy(command: str) -> list[dict]:
    """The model groups `agy -p /usage` reports; [] if it can't be asked."""
    exe = shutil.which(command)
    if exe is None:
        return []
    try:
        done = subprocess.run(
            [exe, "-p", "/usage", "--output-format", "stream-json"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=AGY_TIMEOUT_S, shell=False, creationflags=NO_WINDOW
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    for line in done.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == "command_result":
            groups = ((event.get("command") or {}).get("data") or {}).get("groups")
            return groups if isinstance(groups, list) else []
    return []


def usage_from_agy(agent: str, groups: list[dict], group_name: str, now: datetime) -> Usage:
    """Our reading from agy's groups: the named group's 5-hour and weekly
    windows, as the fraction used."""
    usage = _from_token_times(agent, [], now)
    group = next((g for g in groups if isinstance(g, dict) and g.get("name") == group_name), None)
    if group is None:
        usage.note = f"agy reported no quota for \"{group_name}\"; is it installed and signed in?"
        return usage
    for bucket in group.get("buckets") or []:
        name = AGY_WINDOWS.get(bucket.get("window")) if isinstance(bucket, dict) else None
        remaining = bucket.get("remaining_fraction") if name else None
        if not isinstance(remaining, (int, float)) or isinstance(remaining, bool):
            continue
        window = next(w for w in usage.windows if w.name == name)
        window.pct_used = min(max(1.0 - float(remaining), 0.0), 1.0)
        resets_at = _time(bucket.get("reset_time"))
        if resets_at is not None and resets_at.year > 1970:   # 1970: never used
            window.resets_at = _iso(resets_at)
    if any(w.pct_used is not None for w in usage.windows):
        usage.confidence = "measured"
        usage.note = f"Quota for {group_name}, from agy /usage at {_iso(now)}."
    return usage


def read_agy(agent: str, config: dict, now: datetime) -> Usage:
    minutes = config.get("refresh_minutes")
    max_age_s = float(minutes) * 60 if isinstance(minutes, (int, float)) and minutes > 0 else 300
    last = _agy_last["at"]
    if last is not None and time.monotonic() - last < max_age_s and _agy_last["usage"] is not None:
        return _agy_last["usage"]
    groups = _ask_agy(str(config.get("command") or "agy"))
    usage = usage_from_agy(agent, groups, str(config.get("group") or "Gemini Models"), now)
    _agy_last.update(at=time.monotonic(), usage=usage)
    return usage


# ---------------------------------------------------------------- shared

def _from_token_times(agent: str, items, now: datetime) -> Usage:
    items = list(items)
    usage = Usage(agent=agent, updated=_iso(now))
    for name, span in WINDOWS.items():
        usage.windows.append(Window(name=name, tokens_used=sum(t for m, t in items if m >= now - span)))
    usage.tokens_month = sum(t for m, t in items if m >= now - MONTH)
    usage.burn_rate_per_hour = sum(t for m, t in items if m >= now - HOUR)
    hours: dict[int, int] = {}
    for moment, tokens in items:
        if moment >= now - WINDOWS["week"]:
            bucket = int((now - moment) / HOUR)
            hours[bucket] = hours.get(bucket, 0) + tokens
    usage.peak_rate_per_hour = max([usage.burn_rate_per_hour, *hours.values()])
    return usage


READERS = {"claude_logs": read_claude, "codex_logs": read_codex, "agy_usage": read_agy}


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
