"""Claude's quota from `claude -p /usage` (free, no tokens)."""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import claude_quota, events, main
from app.claude_quota import QuotaError
from app.usage import read_usage

NOW = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
TEXT = ("You are currently using your subscription to power your Claude Code usage\n\n"
        "Current session: 21% used \u00b7 resets Dec 11, 3:59pm (UTC)\n"
        "Current week (all models): 84% used \u00b7 resets Dec 12, 4:59pm (UTC)\n"
        "Current week (Opus): 50% used \u00b7 resets Dec 12, 4:59pm (UTC)\n\n"
        "Last 24h \u00b7 1108 requests \u00b7 89 sessions\n  54%  Start fresh when you switch tasks\n")
FREE = {"local_command": "usage", "num_turns": 0, "total_cost_usd": 0, "result": TEXT}


def test_parse_reads_session_and_week_only():
    limits = claude_quota.parse(FREE, NOW)
    assert limits == {
        "five_hour": {"used_percentage": 21.0, "resets_at": int(datetime(2026, 12, 11, 15, 59, tzinfo=timezone.utc).timestamp())},
        "seven_day": {"used_percentage": 84.0, "resets_at": int(datetime(2026, 12, 12, 16, 59, tzinfo=timezone.utc).timestamp())},
    }


@pytest.mark.parametrize("change", [{"local_command": None}, {"num_turns": 1}, {"total_cost_usd": 0.17},
                                    {"result": None}])
def test_anything_but_the_free_local_command_is_refused(change):
    with pytest.raises(QuotaError, match="not Claude Code's own /usage"):
        claude_quota.parse(FREE | change, NOW)
    with pytest.raises(QuotaError, match="no session or week"):
        claude_quota.parse(FREE | {"result": "nothing here"}, NOW)
    with pytest.raises(QuotaError, match="no session or week"):        # a percent with no readable reset
        claude_quota.parse(FREE | {"result": "Current session: 5% used \u00b7 resets whenever"}, NOW)


def test_reset_times():
    assert claude_quota.reset_time("Jan 2, 9am (UTC)", datetime(2026, 12, 30, tzinfo=timezone.utc)) \
        == datetime(2027, 1, 2, 9, tzinfo=timezone.utc)             # over new year
    assert claude_quota.reset_time("5pm (UTC)", NOW) == datetime(2026, 12, 11, 17, tzinfo=timezone.utc)
    assert claude_quota.reset_time("9am (UTC)", NOW) == datetime(2026, 12, 12, 9, tzinfo=timezone.utc)
    assert claude_quota.reset_time("soon", NOW) is None
    assert claude_quota.reset_time("13pm (UTC)", NOW) is None
    # A zone this computer has no data for: read as local time, never an error.
    assert claude_quota.reset_time("Dec 12, 4:59pm (Nowhere/Land)", NOW) is not None


class Done:
    def __init__(self, stdout, returncode=0):
        self.stdout, self.returncode = stdout, returncode


def fake_run(reply, calls=None):
    def run(argv, **kwargs):
        if calls is not None:
            calls.append((argv, kwargs))
        return Done(json.dumps(reply) if isinstance(reply, dict) else reply)
    return run


def test_ask_runs_the_free_command_and_saves_a_snapshot_the_reader_uses(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_quota.shutil, "which", lambda name: "C:/bin/claude.exe")
    calls = []
    snap = tmp_path / "snap.json"
    claude_quota.ask("claude", snap, NOW, run=fake_run(FREE, calls))
    argv, kwargs = calls[0]
    assert argv == ["C:/bin/claude.exe", "-p", "/usage", "--output-format", "json", "--max-turns", "1",
                    "--tools", "", "--model", "haiku"]
    assert kwargs["shell"] is False and kwargs["stdin"] is subprocess.DEVNULL
    assert "hub-usage-" in kwargs["cwd"]                    # an empty folder, not a project
    saved = json.loads(snap.read_text(encoding="utf-8"))
    assert saved["source"] == "claude /usage" and saved["rate_limits"]["seven_day"]["used_percentage"] == 84.0

    caps = tmp_path / "caps.yaml"
    caps.write_text(f"claude_code:\n  usage:\n    reader: claude_logs\n    logs: {tmp_path / 'none'}\n"
                    f"    snapshot: {snap}\n", encoding="utf-8")
    usage = read_usage(caps, NOW)["claude_code"]
    assert [w.pct_used for w in usage.windows] == [0.21, 0.84] and usage.confidence == "measured"
    assert "from claude /usage" in usage.note


def test_ask_problems_are_quota_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_quota.shutil, "which", lambda name: None)
    with pytest.raises(QuotaError, match="not on PATH"):
        claude_quota.ask("claude", tmp_path / "s.json", NOW)
    monkeypatch.setattr(claude_quota.shutil, "which", lambda name: "claude")
    with pytest.raises(claude_quota.NotLocal, match="no JSON"):
        claude_quota.ask("claude", tmp_path / "s.json", NOW, run=fake_run("Error: not logged in"))

    def slow(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 45)
    with pytest.raises(claude_quota.NotLocal, match="no answer"):
        claude_quota.ask("claude", tmp_path / "s.json", NOW, run=slow)
    assert not (tmp_path / "s.json").exists()


def caps_file(tmp_path, ask="claude"):
    caps = tmp_path / "caps.yaml"
    caps.write_text("claude_code:\n  usage:\n    reader: claude_logs\n"
                    f"    snapshot: {tmp_path / 'snap.json'}\n    ask: {ask}\n"
                    "codex:\n  usage:\n    reader: codex_logs\n", encoding="utf-8")
    return caps


def test_settings_and_agents(tmp_path, monkeypatch):
    monkeypatch.undo()          # the real settings(), not conftest's "off"
    assert claude_quota.settings(caps_file(tmp_path)) == ("claude", tmp_path / "snap.json")
    assert claude_quota.settings(caps_file(tmp_path, ask="")) is None
    assert claude_quota.agents(caps_file(tmp_path)) == {"claude_code"}


def test_refresh_never_raises_and_always_rereads(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_quota, "settings", lambda caps: ("claude", tmp_path / "snap.json"))
    monkeypatch.setattr(claude_quota, "ask", lambda *a: (_ for _ in ()).throw(QuotaError("not on PATH")))
    reread = []
    assert claude_quota.refresh(Path("x"), lambda: reread.append(1)) == "not on PATH"
    assert reread == [1]


def test_off_asks_nothing(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(claude_quota, "ask", lambda *a: asked.append(a))
    assert claude_quota.refresh(caps_file(tmp_path)) is None and asked == []


def test_listener_asks_after_claude_runs_and_plans_only(tmp_path, monkeypatch):
    monkeypatch.undo()
    asked = []
    monkeypatch.setattr(claude_quota, "in_background", lambda caps, then=None: asked.append(1))
    listen = claude_quota.listener(caps_file(tmp_path))
    events.subscribe(listen)
    try:
        events.emit("run_finished", run={"agent": "codex"}, folder=None)
        assert asked == []
        events.emit("run_finished", run={"agent": "claude_code"}, folder=None)
        events.emit("plan_settled", project_id=1, plan_id=2, status="done")
        assert asked == [1, 1]
    finally:
        events.unsubscribe(listen)


def test_a_window_left_out_keeps_its_unexpired_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_quota.shutil, "which", lambda name: "claude")
    snap = tmp_path / "snap.json"
    later = int(NOW.timestamp()) + 3600
    snap.write_text(json.dumps({"rate_limits": {"seven_day": {"used_percentage": 60, "resets_at": later},
                                                "five_hour": {"used_percentage": 9, "resets_at": later}}}),
                    encoding="utf-8")
    only_session = FREE | {"result": "Current session: 30% used \u00b7 resets 5pm (UTC)"}
    claude_quota.ask("claude", snap, NOW, run=fake_run(only_session))
    saved = json.loads(snap.read_text(encoding="utf-8"))["rate_limits"]
    assert saved["five_hour"]["used_percentage"] == 30.0 and saved["seven_day"]["used_percentage"] == 60


def test_each_window_keeps_when_it_was_read_also_once_it_has_reset(tmp_path, monkeypatch):
    """RV10: "no reading since ..." stays true after a reply that left a window out."""
    monkeypatch.setattr(claude_quota.shutil, "which", lambda name: "claude")
    snap = tmp_path / "snap.json"
    first = "2026-12-01T08:00:00+00:00"
    snap.write_text(json.dumps({"saved_at": first, "rate_limits": {
        "seven_day": {"used_percentage": 60, "resets_at": int(NOW.timestamp()) - 60}, "odd": None}}), encoding="utf-8")
    only_session = FREE | {"result": "Current session: 30% used \u00b7 resets 5pm (UTC)"}
    for minutes in (0, 5):
        claude_quota.ask("claude", snap, NOW + timedelta(minutes=minutes), run=fake_run(only_session))
    saved = json.loads(snap.read_text(encoding="utf-8"))
    assert saved["rate_limits"]["seven_day"]["read_at"] == first != saved["saved_at"]
    assert saved["rate_limits"]["five_hour"]["read_at"] == saved["saved_at"]
    caps = tmp_path / "caps.yaml"
    caps.write_text(f"claude_code:\n  usage:\n    reader: claude_logs\n    logs: {tmp_path / 'none'}\n"
                    f"    snapshot: {snap}\n", encoding="utf-8")
    usage = read_usage(caps, NOW + timedelta(minutes=5))["claude_code"]
    assert (usage.unread, usage.unread_since) == (["week"], first)


def test_a_reply_from_a_model_stops_asking_until_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_quota, "settings", lambda caps: ("claude", tmp_path / "snap.json"))
    monkeypatch.setattr(claude_quota, "_stopped", [])
    monkeypatch.setattr(claude_quota.shutil, "which", lambda name: "claude")
    calls = []
    real_ask = claude_quota.ask
    monkeypatch.setattr(claude_quota, "ask", lambda cmd, snap: real_ask(
        cmd, snap, NOW, run=fake_run(FREE | {"num_turns": 1, "total_cost_usd": 0.01}, calls)))
    assert "off until the hub restarts" in claude_quota.refresh(Path("x"))
    assert "off until the hub restarts" in claude_quota.refresh(Path("x"))
    assert len(calls) == 1


def test_bad_settings_never_raise(monkeypatch):
    monkeypatch.setattr(claude_quota, "settings", lambda caps: (_ for _ in ()).throw(RuntimeError("no home")))
    assert "no home" in claude_quota.refresh(Path("x"))


def test_polling_the_panel_never_asks_and_refresh_is_a_post(client, monkeypatch):
    asked = []
    monkeypatch.setattr(claude_quota, "refresh", lambda caps, then=None, wait=True: asked.append(wait))
    client.get("/usage")
    client.get("/usage?refresh=true")
    assert asked == []
    response = client.post("/usage/refresh")
    assert response.status_code == 200 and asked == [False]         # never queues behind another ask
    assert 'hx-post="/usage/refresh"' in response.text
    assert client.post("/usage/refresh", headers={"Origin": "https://evil.example"}).status_code == 403
    assert asked == [False]

    monkeypatch.setattr(claude_quota, "refresh", lambda caps, then=None, wait=True: "claude is not on PATH")
    assert "quota wasn&#39;t refreshed: claude is not on PATH" in client.post("/usage/refresh").text
    assert "refreshed" not in client.get("/usage").text
