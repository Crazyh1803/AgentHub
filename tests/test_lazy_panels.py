"""RV12: tabs, folders and long texts are read when opened, long lists in pages."""

import json
from contextlib import closing
from pathlib import Path

import pytest

from app import main
from app import core
from app.assets import asset_folder, asset_tree, list_assets
from app.db import RUN_TEXTS, connect, save_texts


@pytest.fixture
def project(client, settings):
    client.post("/projects", data={"name": "Alpha", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        return dict(conn.execute("SELECT * FROM projects WHERE name = 'Alpha'").fetchone())


def add_runs(settings, project, count, **columns):
    columns = {"agent": "codex", "started_at": "2026-12-20T00:00:00+00:00", "finished_at": "2026-12-20T00:00:05+00:00",
               "duration_s": 5.0, "exit_code": 0} | columns
    texts = {name: columns.pop(name) for name in RUN_TEXTS if name in columns}
    with closing(connect(settings.db_path)) as conn:
        for n in range(1, count + 1):
            task = conn.execute("INSERT INTO tasks (project_id, title, type, status, created_at) "
                                "VALUES (?, ?, 'code', 'done', '2026-12-20T00:00:00+00:00')",
                                (project["id"], f"Task {n}.")).lastrowid
            run = conn.execute(f"INSERT INTO runs (task_id, {', '.join(columns)}) "
                               f"VALUES (?, {', '.join('?' * len(columns))})", (task, *columns.values())).lastrowid
            if texts:
                save_texts(conn, run, **texts)
        conn.commit()
    return run


def test_the_project_page_leaves_the_other_tabs_for_later(client, settings, project):
    add_runs(settings, project, 3, accepted=1)       # RV23: an unjudged result would show on top
    page = client.get(f"/projects/{project['uid']}").text
    assert 'Run log <span class="muted">3</span>' in page and "Task 1." not in page
    for part in ("runs", "assets", "git"):
        assert f'hx-get="/projects/{project["uid"]}/{part}" hx-trigger="intersect once, again"' in page
    assert "/static/lazy.js" in page
    log = client.get(f"/projects/{project['uid']}/runs").text
    assert '<section id="runs"' in log and "Task 1." in log and "Show older" not in log


def test_the_run_log_comes_in_pages_with_no_run_twice_or_missing(client, settings, project, monkeypatch):
    monkeypatch.setattr(core, "ROWS_PAGE", 2)
    last = add_runs(settings, project, 5)
    url, seen = f"/projects/{project['uid']}/runs", []
    while url:
        text = client.get(url).text
        seen += [n for n in range(1, 6) if f"Task {n}." in text]
        assert len(seen) == len(set(seen))
        url = text.split('hx-get="', 1)[1].split('"', 1)[0] if "Show older runs" in text else ""
    assert sorted(seen) == [1, 2, 3, 4, 5]
    assert client.get(f"/projects/{project['uid']}/runs?before={last - 4}").text.count("<tr>") == 0
    assert client.get(f"/projects/{project['uid']}/runs?before={10**30}").status_code == 200


def test_the_plans_come_in_pages(client, project, monkeypatch):
    monkeypatch.setattr(core, "ROWS_PAGE", 2)
    read = []
    monkeypatch.setattr(main.plans, "plan_ids", lambda folder: [9, 7, 4])
    monkeypatch.setattr(main.plans, "read_plan", lambda folder, n, pid=None: read.append(n) or {
        "status": "done", "steps": [], "description": f"Plan {n}."})
    page = client.get(f"/projects/{project['uid']}").text
    assert 'Plans <span class="muted">3</span>' in page and "Plan 7." in page and "Plan 4." not in page and 4 not in read
    assert f'/projects/{project["uid"]}/plans?before=7"' in page
    older = client.get(f"/projects/{project['uid']}/plans?before=7").text
    assert "Plan 4." in older and "Plan 7." not in older and "Show older" not in older


def test_a_folder_is_read_when_opened_a_page_of_files_at_a_time(client, project, monkeypatch):
    monkeypatch.setattr(main, "FILES_PAGE", 2)
    folder = Path(project["path"]) / "assets" / "deep & odd" / "in"
    folder.mkdir(parents=True)
    for n in range(3):
        (folder / f"f{n}.png").write_bytes(b"x")
    client.post(f"/projects/{project['uid']}/rescan")
    base = f"/projects/{project['uid']}/assets"
    panel = client.get(base).text
    assert "f0.png" not in panel and 'hx-trigger="intersect once, again"' in panel
    first = client.get(f"{base}/folder", params={"path": "assets/deep & odd/in"}).text
    assert "f0.png" in first and "f1.png" in first and "f2.png" not in first and "(1 left)" in first
    rest = client.get(first.split('hx-get="', 1)[1].split('"', 1)[0].replace("&amp;", "&")).text
    assert "f2.png" in rest and "f1.png" not in rest and "left)" not in rest
    assert "folder is gone" in client.get(f"{base}/folder", params={"path": "assets/no"}).text


def test_one_projects_runs_and_files_are_found_by_an_index(client, settings, project):
    with closing(connect(settings.db_path)) as conn:
        steps = " ".join(row["detail"] for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT count(*) FROM runs JOIN tasks ON tasks.id = runs.task_id "
            "WHERE tasks.project_id = 1"))
        assert "SCAN" not in steps and "tasks_project" in steps and "runs_task" in steps
        for name in ("a/x/1", "a/x/in/2", "a/x0/3", "a/x-y/4", "a/x"):
            conn.execute("INSERT INTO assets (project_id, path, type, size) VALUES (?, ?, 'data', 1)",
                         (project["id"], name))
        assert [row["path"] for row in list_assets(conn, project["id"], "a/x")] == ["a/x/1", "a/x/in/2"]


def test_asset_folder_tells_names_that_start_the_same_apart():
    tree = asset_tree([{"path": p, "size": 1} for p in ("a/x/1", "a/xy/2", "a/xy/z/3", "b")])
    assert asset_folder(tree, "a/xy").count == 2
    assert asset_folder(tree, "a/x").count == 1
    assert asset_folder(tree, "a/q") is None and asset_folder(tree, "") is tree


def test_a_runs_long_texts_come_when_opened_and_are_cut_with_a_link_to_all(client, settings, project, monkeypatch):
    monkeypatch.setattr(main, "SHOWN_CHARS", 10)
    run = add_runs(settings, project, 1, stdout="out-" + "o" * 20, stderr="log <b>", diff="+" + "d" * 30 + "END",
                   files_changed=json.dumps(["a.txt"]))
    page = client.get(f"/runs/{run}").text
    assert f'hx-get="/runs/{run}/record" hx-trigger="intersect once, again"' in page
    assert "+ddd" not in page and "out-oooooo<" in page and f'href="/runs/{run}/text/stdout"' in page
    record = client.get(f"/runs/{run}/record").text
    assert "log &lt;b&gt;" in record and "<h2>Diff</h2>" in record and "END" not in record
    whole = client.get(f"/runs/{run}/text/diff")
    assert whole.text.endswith("END") and whole.headers["content-type"].startswith("text/plain")
    assert client.get(f"/runs/{run}/text/command").status_code == 404
    assert client.get("/runs/999999/record").status_code == 404
