"""Fix and retry (M1): a failed tool run goes to an agent, then runs again."""

from contextlib import closing
from datetime import datetime, timezone

import pytest
from conftest import FakeAgent, FakeTool, uid
from test_main import fake_tool  # noqa: F401

from app import fixretry, main
from app.routes import planning as planning_routes
from app import engine
from app import core
from app.adapters.base import RunResult
from app.db import connect
from app.runs import get_run

REAL_LOAD_CONFIG = fixretry.load_config     # conftest swaps it out for every test


# --- the rules ------------------------------------------------------------------

def test_titles_never_pile_up_prefixes():
    assert fixretry.fix_title("Build APK") == "Fix: Build APK"
    assert fixretry.retry_title("Fix: Build APK") == "Retry: Build APK"
    assert fixretry.fix_title("Retry: Fix: Build APK") == "Fix: Build APK"


def test_attempts_count_fixes_back_to_the_first_plain_run():
    chain = [{"title": "Retry: B"}, {"title": "Fix: B"}, {"title": "Retry: B"}, {"title": "Fix: B"},
             {"title": "B"}, {"title": "Fix: older"}]
    assert fixretry.attempts(chain) == 2
    assert fixretry.attempts([{"title": "B"}]) == 0


def run_row(**values):
    return {"finished_at": "now", "exit_code": 1, "title": "B", "stderr": ""} | values


def test_why_not():
    chain = [{"title": "B"}]
    assert fixretry.why_not(run_row(), True, chain) is None
    assert "Only a hub tool" in fixretry.why_not(run_row(), False, chain)
    assert "still going" in fixretry.why_not(run_row(finished_at=None), True, chain)
    assert "worked" in fixretry.why_not(run_row(exit_code=0), True, chain)
    assert "hub itself" in fixretry.why_not(run_row(exit_code=125), True, chain)
    two = [{"title": "Retry: B"}, {"title": "Fix: B"}, {"title": "Retry: B"}, {"title": "Fix: B"}, {"title": "B"}]
    assert "2 fixes already" in fixretry.why_not(run_row(), True, two)


def test_the_request_has_the_tool_parameters_and_only_the_end_of_the_log():
    stdout = "\n".join(f"line {n}" for n in range(500))
    text = fixretry.fix_description("android_build", "kind=debug", 1, stdout, "BUILD FAILED")
    assert "`android_build`" in text and "kind=debug" in text and "exit code 1" in text
    assert "line 499" in text and "line 349" not in text and "line 350" in text
    assert "BUILD FAILED" in text and "Don't run the build" in text


def test_retry_only_after_a_fix_that_worked_and_changed_files():
    assert fixretry.should_retry({"exit_code": 0, "files_changed": '["a.gradle"]'})
    assert not fixretry.should_retry({"exit_code": 0, "files_changed": "[]"})
    assert not fixretry.should_retry({"exit_code": 1, "files_changed": '["a.gradle"]'})
    assert not fixretry.should_retry(None)


# --- the button and the thread ----------------------------------------------------

class NeedsFixTool(FakeTool):
    """Fails until scad/fixed.txt exists."""

    script = ("import pathlib, sys; ok = pathlib.Path('scad/fixed.txt').exists(); "
              "print('rendered' if ok else 'error: one bad line'); sys.exit(0 if ok else 1)")


class FixingAgent(FakeAgent):
    """Writes scad/fixed.txt (or nothing with fix=False) and keeps the brief."""

    def __init__(self, fix=True):
        super().__init__()
        self.fix, self.briefs = fix, []

    def run(self, brief, workdir):
        self.briefs.append(brief)
        if self.fix:
            (workdir / "scad" / "fixed.txt").write_text("fixed\n", encoding="utf-8")
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1.0,
                         exit_code=0, stdout="Fixed the bad line.", stderr="")


@pytest.fixture
def broken(client, fake_tool, monkeypatch):  # noqa: F811
    monkeypatch.setattr(core, "tools", {"faketool": NeedsFixTool()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": False})
    client.post("/projects/1/tasks", data={"title": "Render", "description": "width=40",
                                           "type": "other", "agent": "faketool"})
    return client


def row(run_id):
    with closing(connect(core.settings.db_path)) as conn:
        return get_run(conn, run_id)


def fix(client, run_id, project=None):
    return client.post(f"/runs/{run_id}/fix", data={"project": project or uid(1)})


def test_a_failed_tool_run_offers_fix_and_retry(broken):
    assert row(1)["exit_code"] == 1
    assert 'hx-post="/runs/1/fix"' in broken.get("/runs/1").text


def test_fix_then_the_same_tool_runs_again_in_one_thread(broken, monkeypatch):
    agent = FixingAgent()
    monkeypatch.setattr(core, "adapters", {"claude_code": agent})
    response = fix(broken, 1)
    assert response.headers["HX-Redirect"] == "/runs/2"
    fixed, again = row(2), row(3)
    assert (fixed["title"], fixed["agent"], fixed["follows_run_id"]) == ("Fix: Render", "claude_code", 1)
    assert "error: one bad line" in agent.briefs[0] and "width=40" in agent.briefs[0]
    assert (again["title"], again["agent"], again["follows_run_id"]) == ("Retry: Render", "faketool", 2)
    assert again["exit_code"] == 0 and "width=40" in again["command"]
    assert 'hx-post="/runs/1/fix"' not in broken.get("/runs/1").text     # it has its follow-up


def test_a_fix_that_changed_nothing_is_not_retried(broken, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FixingAgent(fix=False)})
    fix(broken, 1)
    assert row(2)["title"] == "Fix: Render" and row(3) is None


def test_fix_is_refused_on_a_stale_page_and_twice(broken, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FixingAgent(fix=False)})
    assert "out of date" in fix(broken, 1, project="nope").text
    fix(broken, 1)
    assert "already has a follow-up" in fix(broken, 1).text


def test_the_cap_stops_after_two_fixes(broken, monkeypatch):
    class StillBroken(FixingAgent):
        def run(self, brief, workdir):
            (workdir / "scad" / f"try{len(self.briefs)}.txt").write_text("x", encoding="utf-8")
            self.fix = False
            return super().run(brief, workdir)
    monkeypatch.setattr(core, "adapters", {"claude_code": StillBroken()})
    fix(broken, 1)                       # runs 2 (fix) and 3 (retry, fails)
    assert row(3)["exit_code"] == 1
    fix(broken, 3)                       # runs 4 and 5
    assert row(5)["title"] == "Retry: Render" and row(5)["exit_code"] == 1
    assert "2 fixes already" in fix(broken, 5).text
    assert "2 fixes already" in broken.get("/runs/5").text


# --- review round 1 -----------------------------------------------------------------

def test_signed_bundles_wait_for_dan():
    assert fixretry.signs("android_build", "kind=aab\ndir=android")
    assert not fixretry.signs("android_build", "kind=debug")
    assert not fixretry.signs("windows_build", "kind=aab")
    assert fixretry.signs("android_build", "kind = aab")             # as the builder reads it
    assert fixretry.signs("android_build", "not parameters")         # can't tell: assume it signs
    assert "Dan checks your change" in fixretry.fix_description("android_build", "kind=aab", 1, "", "")


def test_only_a_failed_tool_run_can_be_fixed(broken, monkeypatch):
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool()})
    broken.post("/projects/1/tasks", data={"title": "Render", "description": "width=40",
                                           "type": "other", "agent": "faketool"})
    assert row(2)["exit_code"] == 0
    assert "worked" in fix(broken, 2).text and row(3) is None
    assert 'hx-post="/runs/2/fix"' not in broken.get("/runs/2").text
    assert "nothing to fix" not in broken.get("/runs/2").text       # no reason shown on a good run


def test_a_failed_agent_run_shows_no_fix_button_and_is_refused(broken, monkeypatch):
    class Failing(FixingAgent):
        def run(self, brief, workdir):
            result = super().run(brief, workdir)
            result.exit_code = 1
            return result
    monkeypatch.setattr(core, "adapters", {"claude_code": Failing(fix=False)})
    broken.post("/projects/1/tasks", data={"title": "Think", "description": "x", "type": "code",
                                           "agent": "claude_code"})
    assert row(2)["exit_code"] == 1
    assert 'hx-post="/runs/2/fix"' not in broken.get("/runs/2").text
    assert "Only a hub tool run" in fix(broken, 2).text and row(3) is None


def test_a_run_whose_parameters_are_gone_is_refused(broken, monkeypatch, settings):  # noqa: F811
    monkeypatch.setattr(core, "adapters", {"claude_code": FixingAgent()})
    next(settings.projects_root.glob("*/runs/1-brief.md")).unlink()
    assert "parameters can&#x27;t be read" in fix(broken, 1).text and row(2) is None


def test_a_signed_bundle_is_fixed_but_not_run_again(broken, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FixingAgent()})
    monkeypatch.setattr(fixretry, "signs", lambda tool, params: True)
    fix(broken, 1)
    assert row(2)["title"] == "Fix: Render" and row(3) is None


def test_a_retry_that_cannot_start_says_why_on_the_fix(broken, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FixingAgent()})
    monkeypatch.setattr(engine, "_start_task", _refuse_second(engine._start_task))
    fix(broken, 1)
    assert row(3) is None
    assert "faketool was not run again: tool is gone" in row(2)["stderr"]
    assert "was not run again" in broken.get("/runs/2/record").text


def _refuse_second(real):
    calls = []

    def start(background, project, form, *args, **kwargs):
        calls.append(form["title"])
        if len(calls) > 1:
            return None, {"error": "tool is gone"}
        return real(background, project, form, *args, **kwargs)
    return start


def test_a_run_with_no_parameters_can_still_be_fixed(client, fake_tool, monkeypatch):  # noqa: F811
    monkeypatch.setattr(core, "tools", {"faketool": NeedsFixTool()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": False})
    monkeypatch.setattr(core, "adapters", {"claude_code": FixingAgent()})
    client.post("/projects/1/tasks", data={"title": "Render", "description": "", "type": "other",
                                           "agent": "faketool"})
    assert row(1)["exit_code"] == 1
    fix(client, 1)
    assert row(3)["title"] == "Retry: Render" and row(3)["exit_code"] == 0


def test_a_tool_removed_during_the_fix_is_not_replaced_by_an_agent(broken, monkeypatch):
    class Removing(FixingAgent):
        def run(self, brief, workdir):
            monkeypatch.setattr(core, "tools", {})
            return super().run(brief, workdir)
    monkeypatch.setattr(core, "adapters", {"claude_code": Removing()})
    fix(broken, 1)
    assert row(3) is None and "no longer a tool" in row(2)["stderr"]


def test_a_missing_brief_hides_the_button(broken, settings):  # noqa: F811
    next(settings.projects_root.glob("*/runs/1-brief.md")).unlink()
    page = broken.get("/runs/1").text
    assert 'hx-post="/runs/1/fix"' not in page and "t be read (runs/&lt;id&gt;-brief.md)" in page


# --- M2: automatic (Dan 2026-12-13) -------------------------------------------------

def test_the_setting_defaults_to_automatic_and_ignores_bad_values(tmp_path):
    config = tmp_path / "settings.yaml"
    assert REAL_LOAD_CONFIG(tmp_path / "missing.yaml") == fixretry.Config(True, 2)
    config.write_text("fix_and_retry:\n  auto: false\n  max_attempts: 3\n", encoding="utf-8")
    assert REAL_LOAD_CONFIG(config) == fixretry.Config(False, 3)
    config.write_text("fix_and_retry:\n  auto: maybe\n  max_attempts: -1\n", encoding="utf-8")
    assert REAL_LOAD_CONFIG(config) == fixretry.Config(True, 2)
    config.write_text("fix_and_retry:\n  max_attempts: 9\n", encoding="utf-8")
    assert REAL_LOAD_CONFIG(config).max_attempts == fixretry.MOST_ATTEMPTS == 5     # _chain() counts 6
    config.write_text("fix_and_retry: [1, 2]\n", encoding="utf-8")
    assert REAL_LOAD_CONFIG(config) == fixretry.Config(True, 2)


def test_unreadable_settings_never_start_a_paid_fix(tmp_path, capsys):
    config = tmp_path / "settings.yaml"
    config.write_text("fix_and_retry:\n  auto: true\n", encoding="utf-8")
    local = tmp_path / "settings.local.yaml"
    for bad in (b"fix_and_retry: {auto: false}\nhub_url: [unclosed\n", b"a: \xff"):
        local.write_bytes(bad)
        loaded = REAL_LOAD_CONFIG(config)
        assert loaded.auto is False and "settings.local.yaml" in capsys.readouterr().err
        failed = {"finished_at": "x", "exit_code": 1, "stdout": "", "stderr": ""}
        assert "settings.local.yaml can't be read" in fixretry.auto_why_not(failed, True, [{"title": "x"}], loaded)


def test_auto_why_not():
    failed = {"finished_at": "x", "exit_code": 1, "stdout": "error: bad line", "stderr": ""}
    chain = [{"title": "Render"}]
    assert fixretry.auto_why_not(failed, True, chain, fixretry.Config(True, 2)) is None
    assert "off" in fixretry.auto_why_not(failed, True, chain, fixretry.Config(False, 2))
    limited = failed | {"stderr": "You've hit your usage limit"}
    assert "usage limit" in fixretry.auto_why_not(limited, True, chain, fixretry.Config(True, 2))
    assert "hub tool" in fixretry.auto_why_not(failed, False, chain, fixretry.Config(True, 2))


class _JoinedThreads:
    """engine._Threads for a test: real threads, all joined by `wait()`."""

    started = []

    def add_task(self, fn, *args):
        import threading
        thread = threading.Thread(target=fn, args=args, daemon=True)
        type(self).started.append(thread)
        thread.start()

    @classmethod
    def wait(cls):
        while cls.started:
            cls.started.pop(0).join(timeout=30)


@pytest.fixture
def automatic(client, fake_tool, monkeypatch):  # noqa: F811
    """`broken` with automatic fix and retry on; the failing run is not started yet."""
    monkeypatch.setattr(fixretry, "load_config", lambda *a, **k: fixretry.Config(True, 2))
    monkeypatch.setattr(engine, "_Threads", _JoinedThreads)
    _JoinedThreads.started = []
    monkeypatch.setattr(core, "tools", {"faketool": NeedsFixTool()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": False})
    return client


def render(client):
    client.post("/projects/1/tasks", data={"title": "Render", "description": "width=40",
                                           "type": "other", "agent": "faketool"})
    _JoinedThreads.wait()


def test_a_failed_tool_run_fixes_itself_and_runs_again(automatic, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FixingAgent()})
    render(automatic)
    assert row(1)["exit_code"] == 1
    assert (row(2)["title"], row(2)["follows_run_id"]) == ("Fix: Render", 1)
    assert (row(3)["title"], row(3)["exit_code"], row(3)["follows_run_id"]) == ("Retry: Render", 0, 2)
    assert row(4) is None


def test_automatic_fixes_stop_at_the_cap_with_a_note(automatic, monkeypatch):
    class StillBroken(FixingAgent):
        def run(self, brief, workdir):
            (workdir / "scad" / f"try{len(self.briefs)}.txt").write_text("x", encoding="utf-8")
            self.fix = False
            return super().run(brief, workdir)
    monkeypatch.setattr(core, "adapters", {"claude_code": StillBroken()})
    render(automatic)
    titles = [row(n)["title"] for n in range(1, 6)]
    assert titles == ["Render", "Fix: Render", "Retry: Render", "Fix: Render", "Retry: Render"]
    assert row(6) is None
    assert "stopped after 2 fixes" in automatic.get("/runs/5/record").text


def test_with_auto_off_nothing_starts_but_the_button_stays(automatic, monkeypatch):
    monkeypatch.setattr(fixretry, "load_config", lambda *a, **k: fixretry.Config(False, 2))
    monkeypatch.setattr(core, "adapters", {"claude_code": FixingAgent()})
    render(automatic)
    assert row(2) is None
    assert 'hx-post="/runs/1/fix"' in automatic.get("/runs/1").text


def test_a_fix_that_cannot_start_says_why_on_the_failed_run(automatic, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FixingAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": False, "codex": False})
    render(automatic)
    assert row(2) is None
    assert "Automatic fix and retry didn&#39;t start" in automatic.get("/runs/1/record").text


def test_a_retry_replays_the_failed_runs_parameters_exactly(broken, monkeypatch):
    # e.g. quality.yaml edited, or another position, since the run
    monkeypatch.setattr(planning_routes.quality.QualityConfig, "tool_params", lambda self, tool, text, position: text + "\nkind=aab")
    monkeypatch.setattr(core, "adapters", {"claude_code": FixingAgent()})
    fix(broken, 1)
    assert row(3)["title"] == "Retry: Render"
    assert "width=40" in row(3)["command"] and "kind=aab" not in row(3)["command"]
