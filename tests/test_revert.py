"""RV24: Revert a run: a new commit undoes the files it changed, or nothing changes."""

import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from conftest import FakeAgent

from app import core, revert
from app.db import connect

HX = {"HX-Request": "true"}


@pytest.fixture
def ran(client, settings, monkeypatch):
    """A project with one finished run that wrote src/hello.txt."""
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Say hello", "type": "code", "agent": "codex"})
    with closing(connect(settings.db_path)) as conn:
        row = conn.execute("SELECT path, uid FROM projects WHERE id = 1").fetchone()
    folder = Path(row["path"])
    assert (folder / "src" / "hello.txt").is_file()
    return folder, row["uid"]


def _log(folder: Path) -> list[str]:
    return subprocess.run(["git", "log", "--format=%s"], cwd=folder, capture_output=True, text=True).stdout.splitlines()


def _said(settings):
    with closing(connect(settings.db_path)) as conn:
        return tuple(conn.execute("SELECT accepted, accept_reason FROM runs WHERE id = 1").fetchone())


def test_the_run_page_puts_accept_ask_for_changes_and_revert_together(client, ran):
    page = client.get("/runs/1").text
    decision = page.split('id="decision"')[1].split("</section>")[0]
    assert ">Accept</button>" in decision and ">Ask for changes</a>" in decision and ">Revert</button>" in decision
    assert "Changed 1 file: src/hello.txt" in page and 'id="reply-message"' in page


def test_revert_undoes_the_files_in_a_new_commit_and_marks_it_rejected(client, settings, ran):
    folder, uid = ran
    text = client.post("/runs/1/revert", data={"project": uid}, headers=HX).text
    assert "Reverted 1 file in a new commit." in text
    assert not (folder / "src" / "hello.txt").exists()
    assert (folder / "runs" / "1.md").is_file()                 # the hub's record stays
    log = _log(folder)
    assert log[0] == "hub: revert run 1 - Say hello" and "hub: run 1 - Say hello" in log
    assert _said(settings) == (0, "Reverted")
    assert "This run was reverted already." in client.get("/runs/1").text
    again = client.post("/runs/1/revert", data={"project": uid}, headers=HX).text
    assert "reverted already" in again and _log(folder) == log


def test_nothing_changes_with_uncommitted_work_or_later_changes(client, settings, ran):
    folder, uid = ran
    (folder / "notes.txt").write_text("mine\n", encoding="utf-8")
    text = client.post("/runs/1/revert", data={"project": uid}, headers=HX).text
    assert "uncommitted changes" in text and (folder / "src" / "hello.txt").is_file()
    (folder / "notes.txt").unlink()
    (folder / "src" / "hello.txt").write_text("hello, changed later\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-qam", "later work"], cwd=folder, check=True)
    text = client.post("/runs/1/revert", data={"project": uid}, headers=HX).text
    assert "Later work changed the same lines" in text
    assert (folder / "src" / "hello.txt").read_text(encoding="utf-8") == "hello, changed later\n"
    assert _log(folder)[0] == "later work" and _said(settings) == (None, None)


def test_revert_is_refused_from_elsewhere_or_while_busy(client, settings, ran, monkeypatch):
    folder, uid = ran
    assert client.post("/runs/1/revert", data={"project": uid}).status_code == 403     # not the page's button
    assert "changed since the page" in client.post("/runs/1/revert", data={"project": "nope"}, headers=HX).text
    monkeypatch.setattr(core, "busy", lambda conn, project_id: True)
    assert "in progress" in client.post("/runs/1/revert", data={"project": uid}, headers=HX).text
    assert (folder / "src" / "hello.txt").is_file()


def test_the_run_page_works_without_the_revert_module(client, ran, monkeypatch):
    real = core.optional
    monkeypatch.setattr(core, "optional", lambda name: None if name == "app.revert" else real(name))
    page = client.get("/runs/1").text
    assert ">Accept</button>" in page and ">Revert</button>" not in page
    assert revert.find_commit(ran[0], 1) is not None
