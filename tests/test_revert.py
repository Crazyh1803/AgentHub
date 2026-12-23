"""RV24: Revert a run: a new commit undoes the files it changed, or nothing changes."""

import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from conftest import FakeAgent

from app import core, revert
from app.db import connect

HX = {"HX-Request": "true"}


def _shown(folder: Path, uid: str) -> dict:
    """The Revert button's values, as the page sends them."""
    branch, tip = revert.where(folder)
    return {"project": uid, "branch": branch, "tip": tip}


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
    text = client.post("/runs/1/revert", data=_shown(folder, uid), headers=HX).text
    assert "Reverted 1 file in a new commit." in text
    assert not (folder / "src" / "hello.txt").exists()
    assert (folder / "runs" / "1.md").is_file()                 # the hub's record stays
    log = _log(folder)
    assert log[0] == "hub: revert run 1 - Say hello" and "hub: run 1 - Say hello" in log
    assert _said(settings) == (0, "Reverted")
    assert "This run was reverted already." in client.get("/runs/1").text
    again = client.post("/runs/1/revert", data=_shown(folder, uid), headers=HX).text
    assert "reverted already" in again and _log(folder) == log


def test_nothing_changes_with_uncommitted_work_or_later_changes(client, settings, ran):
    folder, uid = ran
    (folder / "notes.txt").write_text("mine\n", encoding="utf-8")
    text = client.post("/runs/1/revert", data=_shown(folder, uid), headers=HX).text
    assert "uncommitted changes" in text and (folder / "src" / "hello.txt").is_file()
    (folder / "notes.txt").unlink()
    (folder / "src" / "hello.txt").write_text("hello, changed later\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-qam", "later work"], cwd=folder, check=True)
    text = client.post("/runs/1/revert", data=_shown(folder, uid), headers=HX).text
    assert "Later work changed the same lines" in text
    assert (folder / "src" / "hello.txt").read_text(encoding="utf-8") == "hello, changed later\n"
    assert _log(folder)[0] == "later work" and _said(settings) == (None, None)


def test_revert_is_refused_from_elsewhere_or_while_busy(client, settings, ran, monkeypatch):
    folder, uid = ran
    assert client.post("/runs/1/revert", data={"project": uid}).status_code == 403     # not the page's button
    assert "changed since the page" in client.post("/runs/1/revert", data={"project": "nope"}, headers=HX).text
    monkeypatch.setattr(core, "busy", lambda conn, project_id: True)
    assert "in progress" in client.post("/runs/1/revert", data=_shown(folder, uid), headers=HX).text
    assert (folder / "src" / "hello.txt").is_file()


def test_the_run_page_works_without_the_revert_module(client, ran, monkeypatch):
    real = core.optional
    monkeypatch.setattr(core, "optional", lambda name: None if name == "app.revert" else real(name))
    page = client.get("/runs/1").text
    assert ">Accept</button>" in page and ">Revert</button>" not in page
    assert revert.find_commit(ran[0], 1) is not None


def _commit_all(folder: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
    subprocess.run(["git", "commit", "-qm", message], cwd=folder, check=True)


def _fake_run(folder: Path, run_id: int, change) -> None:
    """The two commits a run makes (app/runs.py), around `change(folder)`."""
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", f"hub: snapshot before run {run_id}"], cwd=folder, check=True)
    change(folder)
    _commit_all(folder, f"hub: run {run_id} - Fake")


def test_a_rename_is_undone_whole_and_paths_are_never_patterns(ran):
    """Codex's RV24 review: renames, `[S]TATE.md`, and a name git quotes."""
    folder, _ = ran
    (folder / "old name.txt").write_text("kept\n", encoding="utf-8")
    (folder / "STATE.md").write_text("hub's state\n", encoding="utf-8")
    _commit_all(folder, "setup")

    def change(f):
        (f / "old name.txt").rename(f / "new näme.txt")
        (f / "[S]TATE.md").write_text("a file with brackets\n", encoding="utf-8")
        (f / "STATE.md").write_text("hub's state, after the run\n", encoding="utf-8")
    _fake_run(folder, 7, change)
    assert revert.revert(folder, 7, "Fake", *revert.where(folder))
    assert (folder / "old name.txt").read_text(encoding="utf-8") == "kept\n"
    assert not (folder / "new näme.txt").exists() and not (folder / "[S]TATE.md").exists()
    assert (folder / "STATE.md").read_text(encoding="utf-8") == "hub's state, after the run\n"     # the hub's, kept
    assert not subprocess.run(["git", "status", "--porcelain"], cwd=folder, capture_output=True, text=True).stdout


def _state(folder: Path) -> tuple[str, str, str]:
    git = lambda *a: subprocess.run(["git", *a], cwd=folder, capture_output=True, text=True).stdout
    return git("rev-parse", "HEAD"), git("status", "--porcelain"), git("ls-files", "-s")


def test_a_branch_that_moved_or_changed_since_the_page_changes_nothing(client, ran):
    """Codex's RV24 review: the commit is pinned to the branch and tip the page showed."""
    folder, uid = ran
    shown = _shown(folder, uid)
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "someone else"], cwd=folder, check=True)
    before = _state(folder)
    text = client.post("/runs/1/revert", data=shown, headers=HX).text
    assert "moved since the page was drawn" in text and _state(folder) == before
    assert (folder / "src" / "hello.txt").is_file()
    subprocess.run(["git", "checkout", "-q", "-b", "other"], cwd=folder, check=True)
    shown = _shown(folder, uid) | {"branch": shown["branch"]}       # the page still shows the old branch
    before = _state(folder)
    text = client.post("/runs/1/revert", data=shown, headers=HX).text
    assert "nothing" in text.lower() and _state(folder) == before
    with pytest.raises(revert.GitError):
        revert.revert(folder, 1, "Say hello", "other", "0" * 40)       # a stale tip
    assert _state(folder) == before


def test_a_run_that_changed_a_submodule_is_not_reverted(ran):
    folder, _ = ran
    tip = subprocess.run(["git", "rev-parse", "HEAD"], cwd=folder, capture_output=True, text=True).stdout.strip()

    def change(f):
        (f / "notes.txt").write_text("plain\n", encoding="utf-8")
        subprocess.run(["git", "update-index", "--add", "--cacheinfo", f"160000,{tip},vendor/lib"], cwd=f, check=True)
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "hub: snapshot before run 8"], cwd=folder, check=True)
    change(folder)
    subprocess.run(["git", "add", "notes.txt"], cwd=folder, check=True)
    subprocess.run(["git", "commit", "-qm", "hub: run 8 - Fake"], cwd=folder, check=True)
    assert "submodule" in revert.why_not(folder, 8)


def test_an_unfinished_merge_stops_a_revert(ran):
    folder, _ = ran
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=folder, capture_output=True, text=True).stdout.strip()
    (folder / ".git" / "MERGE_HEAD").write_text(head + "\n", encoding="utf-8")
    assert "merge is unfinished" in revert.why_not(folder, 1)
