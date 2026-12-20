"""Write scripts, Approve and Ask for changes on the Content board (social pipeline SP3)."""

import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from app import main, social_scripts
from app import engine
from app import core
from app.db import connect
from app.social_content import find, load
from tests.test_social_scripts import ANSWER
from tests.test_trend_run import FakeClaude

REWRITE = """SCRIPTS-START
- format: dan_video
  title: Shorter hook
  slug: x
  trend: 1. Faceless demos
  caption: Short.
  lines:
    - {id: "1", text: "Short now."}
SCRIPTS-END
"""


@pytest.fixture
def social(client, settings, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeClaude()})
    monkeypatch.setattr(core, "health", {"claude_code": True})
    monkeypatch.setattr(social_scripts, "load_config", lambda: social_scripts.Config())
    FakeClaude.seen, FakeClaude.answer, FakeClaude.exit_code = [], ANSWER, 0
    client.post("/projects", data={"name": "Social", "type": "social", "goal": "Indie app videos"})
    with closing(connect(settings.db_path)) as conn:
        row = conn.execute("SELECT id, path FROM projects WHERE type = 'social'").fetchone()
    folder = Path(row["path"])
    (folder / "notes" / "trends").mkdir(parents=True)
    (folder / "notes" / "trends" / "2026-W51.md").write_text("# Trends\n### 1. Faceless demos\n", encoding="utf-8")
    return row["id"], folder


def _stderr(settings, run_id):
    with closing(connect(settings.db_path)) as conn:
        return conn.execute("SELECT unpack(stderr) AS stderr FROM run_texts WHERE run_id = ?", (run_id,)).fetchone()["stderr"] or ""


def _run_id(answer):
    return int(answer.headers["HX-Redirect"].rsplit("/", 1)[1])


def test_write_scripts_makes_cards_from_the_newest_brief(client, social, settings):
    project_id, folder = social
    assert ">Write scripts</button>" in client.get(f"/projects/{project_id}").text
    run_id = _run_id(client.post(f"/projects/{project_id}/scripts"))
    seen = FakeClaude.seen[-1]
    assert seen["args"][-2:] == ["--tools", ""] and seen["model"] == "sonnet"
    assert "### 1. Faceless demos" in seen["brief"] and "Write 3 new pieces" in seen["brief"]
    cards = find(folder)
    assert sorted(c.format for c in cards) == ["carousel", "dan_video"]
    assert all(c.stage == "script" and c.trend.startswith("notes/trends/2026-W51.md") for c in cards)
    assert "item 3: format reel" in _stderr(settings, run_id)
    log = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=folder, capture_output=True, text=True).stdout
    assert log.startswith(f"hub: 2 new scripts (run {run_id})")
    page = client.get(f"/projects/{project_id}").text
    assert "Faceless app demos" in page and "Nobody wants to see my face." in page
    assert ">Approve</button>" in page and ">Ask for changes</button>" in page


def test_write_scripts_needs_a_trend_brief(client, social):
    project_id, folder = social
    (folder / "notes" / "trends" / "2026-W51.md").unlink()
    page = client.post(f"/projects/{project_id}/scripts").text
    assert "Make a trend brief first" in page and FakeClaude.seen == []


def test_the_next_brief_lists_made_titles_and_drop_reasons(client, social):
    project_id, folder = social
    client.post(f"/projects/{project_id}/scripts")
    card = next(c for c in find(folder) if c.format == "dan_video")
    client.post(f"/projects/{project_id}/content/{card.name}/drop", data={"seen": card.revision, "note": "too salesy"})
    client.post(f"/projects/{project_id}/scripts")
    brief = FakeClaude.seen[-1]["brief"]
    assert "- Five tiny app ideas" in brief and "Faceless app demos: too salesy" in brief


def test_approve_moves_a_script_on(client, social):
    project_id, folder = social
    client.post(f"/projects/{project_id}/scripts")
    card = next(c for c in find(folder) if c.format == "dan_video")
    client.post(f"/projects/{project_id}/content/{card.name}/approve", data={"seen": card.revision})
    card = load(card.folder)
    assert card.stage == "script_ok" and card.last["event"] == "approved"
    page = client.post(f"/projects/{project_id}/content/{card.name}/approve", data={"seen": card.revision}).text
    assert load(card.folder).stage == "script_ok" and "not a script" in page


def test_ask_for_changes_rewrites_the_script(client, social, settings):
    project_id, folder = social
    client.post(f"/projects/{project_id}/scripts")
    card = next(c for c in find(folder) if c.format == "dan_video")
    FakeClaude.answer = REWRITE
    run_id = _run_id(client.post(f"/projects/{project_id}/content/{card.name}/changes",
                                 data={"seen": card.revision, "note": "make the hook shorter"}))
    brief = FakeClaude.seen[-1]["brief"]
    assert "make the hook shorter" in brief and "Nobody wants to see my face." in brief
    card = load(card.folder)
    assert (card.stage, card.title, card.last["event"], card.last["run"]) == ("script", "Shorter hook", "rewritten", run_id)
    assert social_scripts.summary(card.folder, "dan_video") == ["Short now."]
    log = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=folder, capture_output=True, text=True).stdout
    assert log.startswith(f"hub: rewrote script {card.name}")


def test_ask_for_changes_refuses_stale_empty_or_wrong_stage(client, social):
    project_id, folder = social
    client.post(f"/projects/{project_id}/scripts")
    card = next(c for c in find(folder) if c.format == "dan_video")
    url = f"/projects/{project_id}/content/{card.name}/changes"
    count = len(FakeClaude.seen)
    assert "Say what to change" in client.post(url, data={"seen": card.revision, "note": "  "}).text
    assert "changed since this page" in client.post(url, data={"seen": "old", "note": "x"}).text
    client.post(f"/projects/{project_id}/content/{card.name}/approve", data={"seen": card.revision})
    card = load(card.folder)
    assert "is not waiting for your OK" in client.post(url, data={"seen": card.revision, "note": "x"}).text
    assert len(FakeClaude.seen) == count


def test_a_card_changed_during_the_rewrite_is_left_alone(client, social, settings, monkeypatch):
    project_id, folder = social
    client.post(f"/projects/{project_id}/scripts")
    card = next(c for c in find(folder) if c.format == "dan_video")
    FakeClaude.answer = REWRITE
    real_run = FakeClaude.run

    def run_and_edit(self, brief, workdir):
        path = card.folder / "content.yaml"
        path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")   # a hand edit meanwhile
        return real_run(self, brief, workdir)
    monkeypatch.setattr(FakeClaude, "run", run_and_edit)
    run_id = _run_id(client.post(f"/projects/{project_id}/content/{card.name}/changes",
                                 data={"seen": card.revision, "note": "shorter"}))
    assert load(card.folder).title == "Faceless app demos"
    assert "changed while this ran" in _stderr(settings, run_id)


def test_script_runs_are_hub_only():
    assert engine._hub_only({"title": "Scripts from 2026-W51"})
    assert engine._hub_only({"title": "Rewrite script 2026-12-17-x"})


def test_an_unreadable_brief_fails_the_run_and_frees_the_project(client, social, settings, monkeypatch):
    project_id, folder = social
    def gone(*args, **kwargs):
        raise OSError("the brief vanished")
    monkeypatch.setattr(social_scripts, "brief", gone)
    run_id = _run_id(client.post(f"/projects/{project_id}/scripts"))
    with closing(connect(settings.db_path)) as conn:
        run = conn.execute("SELECT exit_code, finished_at, unpack(stderr) AS stderr FROM runs JOIN run_texts ON run_id = runs.id WHERE id = ?", (run_id,)).fetchone()
        assert run["finished_at"] and run["exit_code"] != 0 and "the brief vanished" in run["stderr"]
        assert not core.busy(conn, project_id)
    assert FakeClaude.seen == []


def test_the_rewrite_commits_only_its_own_files(client, social):
    project_id, folder = social
    client.post(f"/projects/{project_id}/scripts")
    card = next(c for c in find(folder) if c.format == "dan_video")
    (card.folder / "notes.txt").write_text("Dan's own notes", encoding="utf-8")
    FakeClaude.answer = REWRITE
    client.post(f"/projects/{project_id}/content/{card.name}/changes",
                data={"seen": load(card.folder).revision, "note": "shorter"})
    files = subprocess.run(["git", "show", "--name-only", "--format=", "HEAD"], cwd=folder,
                           capture_output=True, text=True).stdout.split()
    assert sorted(Path(f).name for f in files) == ["caption.txt", "content.yaml", "script.yaml"]


def test_only_the_configured_formats_and_count_are_kept(client, social, settings, monkeypatch):
    project_id, folder = social
    monkeypatch.setattr(social_scripts, "load_config", lambda: social_scripts.Config(count=1, formats=["carousel"]))
    run_id = _run_id(client.post(f"/projects/{project_id}/scripts"))
    assert [c.format for c in find(folder)] == ["carousel"]
    assert "not one of this project" in _stderr(settings, run_id)


def test_a_later_draft_that_fails_does_not_lose_the_earlier_ones(client, social, settings, monkeypatch):
    project_id, folder = social
    real = social_scripts.write_new
    def second_fails(project_folder, draft, *args):
        if draft.format == "carousel":
            raise OSError("disk full")
        return real(project_folder, draft, *args)
    monkeypatch.setattr(social_scripts, "write_new", second_fails)
    run_id = _run_id(client.post(f"/projects/{project_id}/scripts"))
    assert [c.format for c in find(folder)] == ["dan_video"]
    assert "Five tiny app ideas: not written: disk full" in _stderr(settings, run_id)
    log = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=folder, capture_output=True, text=True).stdout
    assert log.startswith(f"hub: 1 new scripts (run {run_id})")


def test_only_claude_code_runs_social_jobs(client, social, monkeypatch):
    project_id, _ = social
    monkeypatch.setattr(social_scripts, "load_config", lambda: social_scripts.Config(agent="codex"))
    assert "Only claude_code can run this" in client.post(f"/projects/{project_id}/scripts").text
    assert FakeClaude.seen == []


def test_a_broken_card_history_never_leaves_the_project_busy(client, social, settings):
    project_id, folder = social
    bad = folder / "posts" / "2026-12-01-bad"
    bad.mkdir(parents=True)
    (bad / "content.yaml").write_text("stage: dropped\nformat: dan_video\nhistory: [oops]\n", encoding="utf-8")
    run_id = _run_id(client.post(f"/projects/{project_id}/scripts"))
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT finished_at FROM runs WHERE id = ?", (run_id,)).fetchone()["finished_at"]
        assert not core.busy(conn, project_id)
