"""Usage readers, run against small fake CLI logs."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.usage import read_usage, write_usage

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


def stamp(moment):
    return moment.isoformat().replace("+00:00", "Z")


def claude_entry(msg_id, moment, inp=10, out=90, cache_new=0, cache_read=5000):
    return {"timestamp": stamp(moment), "message": {"id": msg_id, "usage": {
        "input_tokens": inp, "output_tokens": out,
        "cache_creation_input_tokens": cache_new, "cache_read_input_tokens": cache_read}}}


def codex_entry(moment, inp, cached, out, primary=None, secondary=None):
    payload = {"type": "token_count", "info": {"total_token_usage": {
        "input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out}}}
    if primary is not None:
        payload["rate_limits"] = {"primary": primary, "secondary": secondary}
    return {"timestamp": stamp(moment), "type": "event_msg", "payload": payload}


def write_log(path: Path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\nnot json\n", encoding="utf-8")


def config(tmp_path, claude_limits=""):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text(
        "claude_code:\n  usage:\n    reader: claude_logs\n"
        f"    logs: {tmp_path / 'claude'}\n{claude_limits}"
        "codex:\n  usage:\n    reader: codex_logs\n"
        f"    logs: {tmp_path / 'codex'}\n"
        "other:\n  brief_budget_chars: 100\n",
        encoding="utf-8",
    )
    return caps


def test_claude_counts_each_message_once_without_cache_reads(tmp_path):
    write_log(tmp_path / "claude" / "proj" / "a.jsonl", [
        claude_entry("m1", NOW - timedelta(minutes=30), out=50),      # streamed twice:
        claude_entry("m1", NOW - timedelta(minutes=30), out=90),      # the last one counts
        claude_entry("m2", NOW - timedelta(hours=3), cache_new=200),
        claude_entry("m3", NOW - timedelta(days=2)),
        claude_entry("m4", NOW - timedelta(days=10)),
    ])
    usage = read_usage(config(tmp_path), NOW)["claude_code"]
    five, week = usage.windows
    assert five.tokens_used == 100 + 300
    assert week.tokens_used == 100 + 300 + 100
    assert usage.tokens_month == 600
    assert usage.burn_rate_per_hour == 100
    assert usage.confidence == "unknown" and five.pct_used is None
    assert "usage.limits" in usage.note


def test_claude_percent_comes_from_your_limit_estimate(tmp_path):
    write_log(tmp_path / "claude" / "p" / "a.jsonl", [claude_entry("m1", NOW - timedelta(hours=1), inp=0, out=250)])
    caps = config(tmp_path, "    limits:\n      5h: 1000\n      week:\n")
    usage = read_usage(caps, NOW)["claude_code"]
    assert usage.confidence == "estimated"
    assert usage.windows[0].pct_used == 0.25
    assert usage.windows[1].pct_used is None       # no estimate for the week
    assert usage.to_json()["window"] == "5h"


def test_codex_uses_the_newest_quota_reading(tmp_path):
    reset_5h = (NOW + timedelta(hours=2)).timestamp()
    reset_week = (NOW + timedelta(days=3)).timestamp()
    write_log(tmp_path / "codex" / "2026" / "old.jsonl", [
        codex_entry(NOW - timedelta(hours=4), 1000, 400, 100,
                    {"used_percent": 5.0, "resets_at": reset_5h}, {"used_percent": 1.0, "resets_at": reset_week}),
    ])
    write_log(tmp_path / "codex" / "2026" / "new.jsonl", [
        codex_entry(NOW - timedelta(minutes=20), 500, 0, 50),
        codex_entry(NOW - timedelta(minutes=10), 2000, 1000, 300,
                    {"used_percent": 42.0, "resets_at": reset_5h}, {"used_percent": 12.5, "resets_at": reset_week}),
    ])
    usage = read_usage(config(tmp_path), NOW)["codex"]
    five, week = usage.windows
    assert usage.confidence == "measured"
    assert (five.pct_used, week.pct_used) == (0.42, 0.125)
    assert five.resets_at.startswith("2026-11-23T14:00")
    assert five.tokens_used == (1000 - 400 + 100) + (2000 - 1000 + 300)   # last total per session
    assert usage.burn_rate_per_hour == 1300


def test_a_window_that_has_reset_reads_as_empty(tmp_path):
    past = (NOW - timedelta(minutes=5)).timestamp()
    write_log(tmp_path / "codex" / "s.jsonl", [
        codex_entry(NOW - timedelta(hours=6), 10, 0, 10,
                    {"used_percent": 99.0, "resets_at": past}, {"used_percent": 50.0, "resets_at": past + 86400})
    ])
    five, week = read_usage(config(tmp_path), NOW)["codex"].windows
    assert five.pct_used == 0.0
    assert week.pct_used == 0.5


def test_missing_logs_are_unknown_not_errors(tmp_path):
    readings = read_usage(config(tmp_path), NOW)
    assert set(readings) == {"claude_code", "codex"}          # no usage block: no reading
    assert readings["codex"].confidence == "unknown"
    assert "No Codex quota readings" in readings["codex"].note
    assert "No Claude Code logs" in readings["claude_code"].note
    assert read_usage(tmp_path / "missing.yaml", NOW) == {}


def test_write_usage_writes_one_json_per_agent(tmp_path):
    write_usage(read_usage(config(tmp_path), NOW), tmp_path / "out")
    data = json.loads((tmp_path / "out" / "codex.json").read_text(encoding="utf-8"))
    assert data["agent"] == "codex"
    assert {"window", "pct_used", "tokens_used", "limit_estimate", "confidence", "updated"} <= set(data)


def test_peak_hour_and_warning_light(tmp_path):
    write_log(tmp_path / "claude" / "p" / "a.jsonl", [
        claude_entry("m1", NOW - timedelta(minutes=10), inp=0, out=100),
        claude_entry("m2", NOW - timedelta(hours=30), inp=0, out=700),
        claude_entry("m3", NOW - timedelta(hours=30, minutes=20), inp=0, out=200),
        claude_entry("m4", NOW - timedelta(days=9), inp=0, out=5000),      # older than a week
    ])
    caps = config(tmp_path, "    limits:\n      5h: 110\n")
    usage = read_usage(caps, NOW)["claude_code"]
    assert usage.burn_rate_per_hour == 100
    assert usage.peak_rate_per_hour == 900
    assert usage.near_limit is True             # 100 of 110 is past 90%
    assert usage.to_json()["near_limit"] is True


def snapshot_config(tmp_path, snapshot, claude_limits=""):
    caps = config(tmp_path, claude_limits)
    path = tmp_path / "snap.json"
    if snapshot is not None:
        path.write_text(json.dumps(snapshot), encoding="utf-8")
    caps.write_text(caps.read_text(encoding="utf-8").replace(
        "codex:\n", f"    snapshot: {path}\ncodex:\n", 1), encoding="utf-8")
    return caps


def test_claude_status_line_snapshot_gives_measured_quota(tmp_path):
    write_log(tmp_path / "claude" / "p" / "a.jsonl", [claude_entry("m1", NOW - timedelta(hours=1))])
    reset = NOW + timedelta(hours=2)
    caps = snapshot_config(tmp_path, {"saved_at": "2026-11-23T11:50:00+00:00", "rate_limits": {
        "five_hour": {"used_percentage": 34, "resets_at": int(reset.timestamp())},
        "seven_day": {"used_percentage": 12.5, "resets_at": stamp(NOW + timedelta(days=3))},
    }}, "    limits:\n      5h: 1000\n")
    usage = read_usage(caps, NOW)["claude_code"]
    five, week = usage.windows
    assert usage.confidence == "measured"
    assert five.pct_used == 0.34 and five.limit_estimate is None   # snapshot beats the estimate
    assert five.resets_at == reset.isoformat(timespec="seconds")
    assert week.pct_used == 0.125
    assert five.tokens_used == 100                                 # tokens still from the logs
    assert "status line" in usage.note


def test_claude_snapshot_window_that_has_reset_is_unknown_not_empty(tmp_path):
    caps = snapshot_config(tmp_path, {"saved_at": "2026-11-20T06:12:01+00:00", "rate_limits": {
        "five_hour": {"used_percentage": 95, "resets_at": int((NOW - timedelta(minutes=1)).timestamp())}}})
    usage = read_usage(caps, NOW)["claude_code"]
    assert usage.windows[0].pct_used is None and usage.windows[1].pct_used is None
    assert usage.windows[0].resets_at is None
    assert usage.confidence == "unknown" and usage.tightest is None      # routing sees no percent
    assert "5h: the reading from 2026-11-20T06:12:01+00:00 (the Claude Code status line) is out of date" in usage.note


def test_a_stale_snapshot_window_keeps_the_estimate_and_a_fresh_one_is_measured(tmp_path):
    past, future = NOW - timedelta(days=1), NOW + timedelta(days=3)
    caps = snapshot_config(tmp_path, {"saved_at": "x", "rate_limits": {
        "five_hour": {"used_percentage": 1, "resets_at": int(past.timestamp())},
        "seven_day": {"used_percentage": 40, "resets_at": int(future.timestamp())}}},
        claude_limits="    limits:\n      5h: 1000\n")
    usage = read_usage(caps, NOW)["claude_code"]
    five, week = usage.windows
    assert five.limit_estimate == 1000 and five.pct_used == min(five.tokens_used / 1000, 1.0)
    assert week.pct_used == 0.4 and usage.confidence == "measured"
    assert usage.note.startswith("5h: the reading from x") and "Quota as of x" in usage.note


def claude_unread(tmp_path, snapshot, limits=""):
    usage = read_usage(snapshot_config(tmp_path, snapshot, limits), NOW)["claude_code"]
    return usage.unread, usage.unread_since


def test_windows_without_a_current_reading_are_named_with_the_last_one(tmp_path):
    """RV10: also while the other window's percent is current."""
    past, future = NOW - timedelta(minutes=1), NOW + timedelta(days=3)

    def reading(**resets):
        return {"saved_at": "2026-11-23T09:14:00+00:00", "rate_limits": {
            slot: {"used_percentage": 5, "resets_at": int(at.timestamp())} for slot, at in resets.items()}}

    since = "2026-11-23T09:14:00+00:00"
    assert claude_unread(tmp_path, reading(five_hour=past, seven_day=future)) == (["5h"], since)
    assert claude_unread(tmp_path, reading(five_hour=past, seven_day=past)) == (["5h", "week"], since)
    assert claude_unread(tmp_path, reading(five_hour=future, seven_day=future)) == ([], None)
    assert claude_unread(tmp_path, reading(seven_day=future)) == (["5h"], None)            # the reply left it out
    assert claude_unread(tmp_path, reading(five_hour=past)) == (["5h", "week"], None)      # not the same for both
    assert claude_unread(tmp_path, None) == (["5h", "week"], None)
    for odd in (1766000000, "x", None, ["2026"]):
        assert claude_unread(tmp_path, reading(five_hour=past, seven_day=past) | {"saved_at": odd}) == (
            ["5h", "week"], None)
    later = reading(five_hour=past, seven_day=future) | {"saved_at": "2026-11-23T11:00:00+00:00"}
    later["rate_limits"]["five_hour"]["read_at"] = since         # the later reply left it out
    assert claude_unread(tmp_path, later) == (["5h"], since)
    estimated = "    limits:\n      5h: 1000\n"
    assert claude_unread(tmp_path, reading(five_hour=past, seven_day=future), estimated) == ([], None)


def test_without_a_snapshot_set_up_nothing_is_called_unread(tmp_path):
    usage = read_usage(config(tmp_path), NOW)
    assert usage["claude_code"].unread == usage["codex"].unread == []


def test_the_strip_says_what_has_no_reading_with_a_refresh(client, monkeypatch):
    from app import main, usage
    from app import core

    reading = usage.Usage("claude_code", "measured", [usage.Window("5h"), usage.Window("week", 0.08)],
                          unread=["5h"], unread_since="2026-11-23T09:14:00+00:00")
    monkeypatch.setattr(core, "current_usage", lambda force=False: {"claude_code": reading})
    page = client.get("/usage").text
    assert f"5h: no reading since {main.short_time(reading.unread_since)}<" in page and "no limit known" not in page
    assert 'aria-label="Refresh the claude_code reading"' in page
    assert '"unread": ["5h"]' in page               # for the gauge styles
    reading.unread, reading.unread_since = [], None
    assert "no reading" not in client.get("/usage").text


def test_short_time():
    from app.main import short_time

    now = datetime.now().astimezone().replace(hour=15, minute=14, second=9)
    assert short_time(now.isoformat()) == "15:14"
    two_days = now - timedelta(days=2)
    assert short_time(two_days.isoformat()) == f"{two_days:%a} 15:14"
    assert short_time((now - timedelta(days=30)).isoformat()).startswith("20")
    in_five = now + timedelta(days=5)                       # a quota's reset (RV22)
    assert short_time(in_five.isoformat()) == f"{in_five:%a} 15:14"
    assert short_time((now + timedelta(days=30)).isoformat()).startswith("20")
    assert short_time("x") == "x" and short_time(None) == ""


def test_a_snapshot_reset_that_is_missing_or_unreadable_is_unknown(tmp_path):
    for reset in (None, "not a time", 10**20):
        reading = {"used_percentage": 30} | ({} if reset is None else {"resets_at": reset})
        caps = snapshot_config(tmp_path, {"saved_at": "x", "rate_limits": {"five_hour": reading}},
                               claude_limits="    limits:\n      5h: 1000\n")
        five = read_usage(caps, NOW)["claude_code"].windows[0]
        assert five.limit_estimate == 1000 and five.pct_used != 0.3


def test_claude_missing_or_odd_snapshot_falls_back_to_logs(tmp_path):
    for snap in (None, {"rate_limits": None, "fields": ["model"]}, ["not", "a", "dict"]):
        usage = read_usage(snapshot_config(tmp_path, snap), NOW)["claude_code"]
        assert usage.confidence == "unknown"
    (tmp_path / "snap.json").write_text("{half", encoding="utf-8")
    assert read_usage(snapshot_config(tmp_path, None), NOW)["claude_code"].confidence == "unknown"


def test_claude_note_explains_a_snapshot_without_quota(tmp_path):
    note = read_usage(snapshot_config(tmp_path, {"rate_limits": None, "fields": ["cwd", "model"]}), NOW)["claude_code"].note
    assert "sent no rate_limits" in note and "cwd, model" in note
    note = read_usage(snapshot_config(tmp_path, {"rate_limits": None, "error": "JSONDecodeError: x"}), NOW)["claude_code"].note
    assert note == "The status-line tap failed: JSONDecodeError: x"


# Trimmed from a real `agy -p /usage --output-format stream-json` reply.
AGY_GROUPS = [
    {"name": "Gemini Models", "buckets": [
        {"window": "weekly", "remaining_fraction": 0.75, "reset_time": "2026-12-03T08:07:50Z"},
        {"window": "5h", "remaining_fraction": 0.05, "reset_time": "2026-11-23T13:07:50Z"},
    ]},
    {"name": "Claude and GPT models", "buckets": [
        {"window": "5h", "remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"},
    ]},
]


def test_agy_quota_becomes_measured_windows():
    from app.usage import usage_from_agy

    usage = usage_from_agy("gemini", AGY_GROUPS, "Gemini Models", NOW)
    windows = {w.name: w for w in usage.windows}
    assert usage.confidence == "measured"
    assert round(windows["5h"].pct_used, 2) == 0.95
    assert round(windows["week"].pct_used, 2) == 0.25
    assert windows["week"].resets_at == "2026-12-03T08:07:50+00:00"
    assert usage.near_limit is True             # the 5-hour window is 95% used


def test_agy_unused_group_has_no_reset_time():
    from app.usage import usage_from_agy

    usage = usage_from_agy("gemini", AGY_GROUPS, "Claude and GPT models", NOW)
    window = next(w for w in usage.windows if w.name == "5h")
    assert (window.pct_used, window.resets_at) == (0.0, None)


def test_agy_without_the_group_is_unknown_with_a_reason():
    from app.usage import usage_from_agy

    usage = usage_from_agy("gemini", [], "Gemini Models", NOW)
    assert usage.confidence == "unknown"
    assert usage.tightest is None
    assert "Gemini Models" in usage.note


def test_agy_is_asked_at_most_once_per_refresh_interval(monkeypatch, tmp_path):
    from app import usage as usage_module

    calls = []
    monkeypatch.setattr(usage_module, "_ask_agy", lambda command: calls.append(command) or AGY_GROUPS)
    monkeypatch.setattr(usage_module, "_agy_last", {"at": None, "usage": None})
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("gemini:\n  usage:\n    reader: agy_usage\n    command: agy\n", encoding="utf-8")

    first = read_usage(caps, NOW)["gemini"]
    second = read_usage(caps, NOW)["gemini"]
    assert calls == ["agy"]
    assert first is second and first.confidence == "measured"
