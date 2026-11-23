"""Claude Code status-line tap: saves Claude's real quota for the hub (v0.2).

Claude Code runs the status-line command after each message and pipes it a
JSON blob that includes `rate_limits` (percent used of the 5-hour and weekly
windows, and when each resets). This script saves that part to a snapshot
file, which the hub's `claude_logs` reader picks up (`usage.snapshot` in
capabilities.yaml), and prints a short status line for the CLI.

No model is called and nothing is sent anywhere. Standard library only, so
Claude Code can run it with plain `python`, outside the hub.

In ~/.claude/settings.json:
    "statusLine": {"type": "command",
                   "command": "python <hub folder>/app/usage_tap.py"}
An optional argument is the snapshot path (default ~/.claude/usage_snapshot.json).
"""

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SNAPSHOT = "~/.claude/usage_snapshot.json"


def snapshot(data: dict, now: datetime) -> dict:
    """What gets saved. `fields` lists the blob's top-level keys, so a missing
    `rate_limits` (an older CLI, or a renamed field) is easy to spot."""
    return {
        "saved_at": now.isoformat(timespec="seconds"),
        "rate_limits": data.get("rate_limits"),
        "fields": sorted(data),
    }


def status_text(rate_limits) -> str:
    def pct(slot):
        window = rate_limits.get(slot) if isinstance(rate_limits, dict) else None
        value = window.get("used_percentage") if isinstance(window, dict) else None
        return f"{value:.0f}%" if isinstance(value, (int, float)) else "?"
    return f"5h {pct('five_hour')} | 7d {pct('seven_day')}"


def save(path: Path, content: dict) -> None:
    """Write atomically, so the hub never reads a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(content, out, indent=2)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def read_blob(stdin) -> dict:
    """The status-line JSON. Read as bytes: on Windows the pipe can start with
    a byte-order mark and the console code page isn't UTF-8."""
    raw = stdin.buffer.read() if hasattr(stdin, "buffer") else stdin.read().encode("utf-8")
    return json.loads(raw.decode("utf-8-sig", errors="replace"))


def main(argv: list[str], stdin=sys.stdin) -> str:
    target = Path(argv[1] if len(argv) > 1 else DEFAULT_SNAPSHOT).expanduser()
    now = datetime.now(timezone.utc)
    try:
        data = read_blob(stdin)
        if not isinstance(data, dict):
            raise ValueError("the status line sent JSON that is not an object")
        content = snapshot(data, now)
        save(target, content)
        return status_text(content["rate_limits"])
    except Exception as error:     # never break the status line
        try:                        # leave the reason where the hub looks,
            try:                    # keeping the last good reading
                previous = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = {}
            if not isinstance(previous, dict) or not previous.get("rate_limits"):
                previous = {"saved_at": now.isoformat(timespec="seconds"), "rate_limits": None}
            save(target, previous | {"error": f"{type(error).__name__}: {error}"})
        except Exception:
            pass
        return f"usage tap: {type(error).__name__}"


if __name__ == "__main__":
    print(main(sys.argv))
