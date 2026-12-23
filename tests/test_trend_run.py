"""The trend brief run from the Content board (social pipeline SP2)."""

import subprocess
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from app import main, social_trends
from app import engine
from app import core
from app.adapters.base import RunResult
from app.db import connect

BRIEF = "Thinking...\nTRENDS-START\n# Trends, week W\n\n## Trending now\n### 1. Faceless demos\nTRENDS-END\n"


class FakeClaude:
    """Stands in for `claude -p` with the Metricool connector and the web tools."""
    name = "claude_code"
    run_timeout_s = 60
    model = None
    run_args = ["-p"]
    answer, exit_code = BRIEF, 0
    seen: list = []

    def run(self, brief, workdir):
        type(self).seen.append({"brief": brief, "args": self.run_args, "model": self.model,
                                "env": getattr(self, "env", None)})
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1,
                         exit_code=self.exit_code, stdout=self.answer, stderr="")


@pytest.fixture
def social(client, settings, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeClaude()})
    monkeypatch.setattr(core, "health", {"claude_code": True})
    monkeypatch.setattr(social_trends, "load_config", lambda: social_trends.Config(brand_id="42"))
    FakeClaude.seen, FakeClaude.answer, FakeClaude.exit_code = [], BRIEF, 0
    client.post("/projects", data={"name": "Social", "type": "social", "goal": "Indie app videos"})
    with closing(connect(settings.db_path)) as conn:
        row = conn.execute("SELECT id, path FROM projects WHERE type = 'social'").fetchone()
    return row["id"], Path(row["path"])


def _week():
    return social_trends.week(datetime.now().date())


def test_the_board_offers_a_trend_brief(client, social):
    project_id, _ = social
    page = client.get(f"/projects/{project_id}").text
    assert ">Trend brief</button>" in page and "no brief yet" in page
    assert "Niche: Indie app videos" in page


def test_trend_brief_runs_read_only_and_saves_the_brief(client, social):
    project_id, folder = social
    answer = client.post(f"/projects/{project_id}/trends")
    assert answer.headers["HX-Redirect"].startswith("/runs/")
    seen = FakeClaude.seen[-1]
    assert seen["env"] == {"MCP_CONNECTION_NONBLOCKING": "0"}             # waits for the Metricool connector
    assert seen["model"] == "sonnet" and "blogId) 42" in seen["brief"] and "Indie app videos" in seen["brief"]
    allowed = seen["args"][seen["args"].index("--allowedTools") + 1]
    assert "getAnalyticsDataByMetrics" in allowed and "createScheduledPost" not in allowed
    saved = folder / "notes" / "trends" / f"{_week()}.md"
    assert saved.read_text(encoding="utf-8") == "# Trends, week W\n\n## Trending now\n### 1. Faceless demos\n"
    page = client.get(f"/projects/{project_id}").text
    assert f"notes/trends/{_week()}.md" in page and "Faceless demos" in page
    log = subprocess.run(["git", "log", "-1", "--name-only", "--format=%s"], cwd=folder,
                         capture_output=True, text=True).stdout
    assert log.startswith(f"hub: trend brief {_week()} (run ") and f"notes/trends/{_week()}.md" in log


def test_a_second_brief_in_a_week_keeps_the_first(client, social):
    project_id, folder = social
    client.post(f"/projects/{project_id}/trends")
    FakeClaude.answer = BRIEF.replace("Faceless", "Second")
    client.post(f"/projects/{project_id}/trends")
    assert "Faceless" in (folder / "notes" / "trends" / f"{_week()}.md").read_text(encoding="utf-8")
    assert "Second" in (folder / "notes" / "trends" / f"{_week()}-2.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("answer, code", [("I could not finish.", 0), (BRIEF, 1)])
def test_no_brief_without_markers_or_after_a_failure(client, social, settings, answer, code):
    project_id, folder = social
    FakeClaude.answer, FakeClaude.exit_code = answer, code
    run_id = int(client.post(f"/projects/{project_id}/trends").headers["HX-Redirect"].rsplit("/", 1)[1])
    assert not list((folder / "notes").glob("trends/*.md"))
    with closing(connect(settings.db_path)) as conn:
        stderr = conn.execute("SELECT unpack(stderr) AS stderr FROM run_texts WHERE run_id = ?", (run_id,)).fetchone()["stderr"] or ""
    assert ("no brief between" in stderr) == (code == 0)


def test_a_brief_that_cant_be_saved_is_noted_on_the_run(client, social, settings, monkeypatch):
    project_id, folder = social
    def refuse(*args):
        raise OSError("disk full")
    monkeypatch.setattr(social_trends, "save", refuse)
    run_id = int(client.post(f"/projects/{project_id}/trends").headers["HX-Redirect"].rsplit("/", 1)[1])
    with closing(connect(settings.db_path)) as conn:
        stderr = conn.execute("SELECT unpack(stderr) AS stderr FROM run_texts WHERE run_id = ?", (run_id,)).fetchone()["stderr"]
    assert "not saved or committed: disk full" in stderr


def test_trend_brief_refuses_without_brand_agent_or_while_busy(client, social, monkeypatch):
    project_id, _ = social
    monkeypatch.setattr(social_trends, "load_config", lambda: social_trends.Config())
    assert "Set brand_id" in client.post(f"/projects/{project_id}/trends").text
    monkeypatch.setattr(social_trends, "load_config", lambda: social_trends.Config(brand_id="42"))
    monkeypatch.setattr(core, "health", {"claude_code": False})
    assert "isn&#39;t available" in client.post(f"/projects/{project_id}/trends").text
    monkeypatch.setattr(core, "health", {"claude_code": True})
    monkeypatch.setattr(core, "busy", lambda conn, pid: True)
    assert "already has a run in progress" in client.post(f"/projects/{project_id}/trends").text
    assert FakeClaude.seen == []


def test_only_social_projects_have_trend_briefs(client, social):
    client.post("/projects", data={"name": "Farm", "type": "game"})
    project_id, _ = social
    assert client.post(f"/projects/{project_id + 1}/trends").status_code == 404


def test_the_project_stays_held_until_the_brief_is_saved(client, social, monkeypatch):
    project_id, _ = social
    held = []
    real_save = social_trends.save
    def save(folder, text, today):
        with closing(connect(core.settings.db_path)) as conn:
            held.append(core.busy(conn, project_id))
        return real_save(folder, text, today)
    monkeypatch.setattr(social_trends, "save", save)
    client.post(f"/projects/{project_id}/trends")
    assert held == [True]
    with closing(connect(core.settings.db_path)) as conn:
        assert not core.busy(conn, project_id)


def test_a_limited_trend_run_is_not_offered_to_another_agent(client, social, monkeypatch):
    project_id, _ = social
    run_id = int(client.post(f"/projects/{project_id}/trends").headers["HX-Redirect"].rsplit("/", 1)[1])
    with closing(connect(core.settings.db_path)) as conn:
        run = conn.execute("SELECT r.*, t.title FROM runs r JOIN tasks t ON t.id = r.task_id WHERE r.id = ?",
                           (run_id,)).fetchone()
    assert engine._hub_only(run)
    assert not engine._hub_only({"title": "Schedule a meeting"})
    assert engine._hub_only({"title": "Schedule 2026-12-03-x in Metricool"})
