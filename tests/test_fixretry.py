"""Fix and retry (M1): a failed tool run goes to an agent, then runs again."""

from contextlib import closing
from datetime import datetime, timezone

import pytest
from conftest import FakeAgent, FakeTool, uid
from test_main import fake_tool  # noqa: F401

from app import fixretry, main
from app.adapters.base import RunResult
from app.db import connect
from app.runs import get_run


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
    return {"finished_at": "now", "exit_code": 1, "title": "B"} | values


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
    monkeypatch.setattr(main, "tools", {"faketool": NeedsFixTool()})
    monkeypatch.setattr(main, "health", {"claude_code": True, "codex": False})
    client.post("/projects/1/tasks", data={"title": "Render", "description": "width=40",
                                           "type": "other", "agent": "faketool"})
    return client


def row(run_id):
    with closing(connect(main.settings.db_path)) as conn:
        return get_run(conn, run_id)


def fix(client, run_id, project=None):
    return client.post(f"/runs/{run_id}/fix", data={"project": project or uid(1)})


def test_a_failed_tool_run_offers_fix_and_retry(broken):
    assert row(1)["exit_code"] == 1
    assert 'hx-post="/runs/1/fix"' in broken.get("/runs/1").text


def test_fix_then_the_same_tool_runs_again_in_one_thread(broken, monkeypatch):
    agent = FixingAgent()
    monkeypatch.setattr(main, "adapters", {"claude_code": agent})
    response = fix(broken, 1)
    assert response.headers["HX-Redirect"] == "/runs/2"
    fixed, again = row(2), row(3)
    assert (fixed["title"], fixed["agent"], fixed["follows_run_id"]) == ("Fix: Render", "claude_code", 1)
    assert "error: one bad line" in agent.briefs[0] and "width=40" in agent.briefs[0]
    assert (again["title"], again["agent"], again["follows_run_id"]) == ("Retry: Render", "faketool", 2)
    assert again["exit_code"] == 0 and "width=40" in again["command"]
    assert 'hx-post="/runs/1/fix"' not in broken.get("/runs/1").text     # it has its follow-up


def test_a_fix_that_changed_nothing_is_not_retried(broken, monkeypatch):
    monkeypatch.setattr(main, "adapters", {"claude_code": FixingAgent(fix=False)})
    fix(broken, 1)
    assert row(2)["title"] == "Fix: Render" and row(3) is None


def test_fix_is_refused_on_a_stale_page_and_twice(broken, monkeypatch):
    monkeypatch.setattr(main, "adapters", {"claude_code": FixingAgent(fix=False)})
    assert "out of date" in fix(broken, 1, project="nope").text
    fix(broken, 1)
    assert "already has a follow-up" in fix(broken, 1).text


def test_the_cap_stops_after_two_fixes(broken, monkeypatch):
    class StillBroken(FixingAgent):
        def run(self, brief, workdir):
            (workdir / "scad" / f"try{len(self.briefs)}.txt").write_text("x", encoding="utf-8")
            self.fix = False
            return super().run(brief, workdir)
    monkeypatch.setattr(main, "adapters", {"claude_code": StillBroken()})
    fix(broken, 1)                       # runs 2 (fix) and 3 (retry, fails)
    assert row(3)["exit_code"] == 1
    fix(broken, 3)                       # runs 4 and 5
    assert row(5)["title"] == "Retry: Render" and row(5)["exit_code"] == 1
    assert "2 fixes already" in fix(broken, 5).text
    assert "2 fixes already" in broken.get("/runs/5").text
