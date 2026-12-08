import os
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import launch, opener, scanner
from app.db import connect


@pytest.fixture(autouse=True)
def empty_cache():
    scanner.forget()
    yield
    scanner.forget()


def touch(path: Path, when: float, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (when, when))


def test_scan_finds_the_newest_file_and_the_kinds_skipping_build_folders(tmp_path):
    touch(tmp_path / "project.godot", 1_000_000)
    touch(tmp_path / "parts" / "base.scad", 2_000_000)
    touch(tmp_path / "node_modules" / "late.js", 9_000_000)        # skipped
    touch(tmp_path / ".godot" / "cache.gd", 9_000_000)              # skipped
    touch(tmp_path / "a" / "b" / "c" / "d" / "deep.stl", 9_000_000)  # below MAX_DEPTH
    found = scanner.scan(tmp_path)
    assert found["exists"] and found["git"] is None and not found["partial"]
    assert found["changed_at"] == datetime.fromtimestamp(2_000_000, timezone.utc).isoformat()
    assert found["kinds"] == ["Godot", "OpenSCAD"]


def test_scan_of_a_missing_folder_says_so(tmp_path):
    assert scanner.scan(tmp_path / "gone") == {
        "exists": False, "changed_at": None, "kinds": [], "partial": False, "git": None}


def test_a_huge_folder_gives_a_partial_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(scanner, "MAX_ENTRIES", 3)
    for n in range(5):
        touch(tmp_path / f"f{n}.py", 1_000_000)
    assert scanner.scan(tmp_path)["partial"]


def git(folder, *args):
    subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)


def test_git_state_counts_changes_and_unpushed_commits(tmp_path, git_identity):
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    touch(work / "a.txt", 1_000_000)
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "one")
    assert scanner.git_state(work) == {"branch": "main", "changes": 0, "ahead": None, "error": None}
    git(work, "remote", "add", "origin", str(remote))
    git(work, "push", "-q", "-u", "origin", "main")
    touch(work / "b.txt", 1_000_000)
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "two")
    touch(work / "c.txt", 1_000_000)
    (work / "a.txt").write_text("changed", encoding="utf-8")
    assert scanner.git_state(work) == {"branch": "main", "changes": 2, "ahead": 1, "error": None}
    assert scanner.scan(work)["git"]["changes"] == 2


def test_a_slow_git_is_stopped(tmp_path, monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 2)
    monkeypatch.setattr(scanner.subprocess, "run", slow)
    assert scanner.git_state(tmp_path)["error"] == "git took too long"


def test_health_is_cached_until_it_is_old_or_fresh_is_asked(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(scanner, "scan", lambda folder: calls.append(folder) or {"n": len(calls)})
    assert scanner.health(tmp_path, now=0) == {"n": 1}
    assert scanner.health(tmp_path, now=10) == {"n": 1}
    assert scanner.health(tmp_path, now=scanner.CACHE_S + 1) == {"n": 2}
    assert scanner.health(tmp_path, fresh=True, now=scanner.CACHE_S + 2) == {"n": 3}


def test_ago_reads_like_a_person_would_say_it():
    now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    stamp = lambda **kw: (now - timedelta(**kw)).isoformat()   # noqa: E731
    assert scanner.ago(None, now) == "never"
    assert scanner.ago(stamp(seconds=5), now) == "just now"
    assert scanner.ago(stamp(minutes=5), now) == "5 min ago"
    assert scanner.ago(stamp(hours=3), now) == "3 h ago"
    assert scanner.ago(stamp(days=12), now) == "12 d ago"
    assert scanner.ago("nonsense", now) == "unknown"


# The open-in buttons.

@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(launch, "start", lambda args, cwd: calls.append((args, cwd)))
    return calls


def test_open_refuses_unknown_targets_and_missing_folders(tmp_path, started):
    with pytest.raises(opener.OpenError):
        opener.open_folder(tmp_path, "calc")
    with pytest.raises(opener.OpenError, match="no folder"):
        opener.open_folder(tmp_path / "gone", "files")
    assert started == []


def test_vscode_starts_code_exe_beside_the_cmd_script(tmp_path, started, monkeypatch):
    bin_dir = tmp_path / "VS Code" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "code.cmd").write_text("", encoding="utf-8")
    (tmp_path / "VS Code" / "Code.exe").write_text("", encoding="utf-8")
    monkeypatch.setattr(opener.shutil, "which", lambda name: str(bin_dir / "code.cmd") if name == "code" else None)
    folder = tmp_path / "My Game & Co"
    folder.mkdir()
    opener.open_folder(folder, "vscode")
    assert started == [([str(tmp_path / "VS Code" / "Code.exe"), str(folder.resolve())], folder.resolve())]


def test_vscode_missing_is_reported(tmp_path, started, monkeypatch):
    monkeypatch.setattr(opener.shutil, "which", lambda name: None)
    assert opener.available()["vscode"] is False
    with pytest.raises(opener.OpenError, match="VS Code was not found"):
        opener.open_folder(tmp_path, "vscode")


# Routes.

def add_project(settings, folder):
    with closing(connect(settings.db_path)) as conn:
        cursor = conn.execute("INSERT INTO projects (name, type, path, created_at) VALUES ('A', 'game', ?, 'now')",
                              (str(folder),))
        conn.commit()
        return cursor.lastrowid


def test_health_route_shows_the_folder_line(client, settings, tmp_path):
    folder = tmp_path / "game"
    touch(folder / "main.gd", datetime.now().timestamp())
    project = add_project(settings, folder)
    page = client.get(f"/projects/{project}/health").text
    assert "Changed just now" in page and "Godot" in page and "Rescan" in page
    assert 'hx-vals=\'{"target": "files"}\'' in page


def test_health_route_flags_a_missing_folder(client, settings, tmp_path):
    project = add_project(settings, tmp_path / "unplugged")
    assert "Folder not found" in client.get(f"/projects/{project}/health").text


def test_open_route_opens_only_the_projects_folder(client, settings, tmp_path, started):
    folder = tmp_path / "game"
    folder.mkdir()
    project = add_project(settings, folder)
    assert "Opened in Files" in client.post(f"/projects/{project}/open", data={"target": "files"}).text
    assert started[0][1] == folder.resolve()
    assert client.post(f"/projects/{project}/open", data={"target": "cmd"}).status_code == 400
    assert client.post("/projects/999/open", data={"target": "files"}).status_code == 404


def test_board_cards_load_their_folder_line(client, settings, tmp_path):
    project = add_project(settings, tmp_path)
    assert f'hx-get="/projects/{project}/health" hx-trigger="load"' in client.get("/workbench").text
