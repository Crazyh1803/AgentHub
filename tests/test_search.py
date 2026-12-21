"""RV25: search over projects, runs, plans and files, on its page and in the Ctrl+K palette."""

import json
from contextlib import closing
from pathlib import Path

from app import plans, search
from app.db import connect

HX = {"HX-Request": "true"}


def _seed(client, settings):
    client.post("/projects", data={"name": "Farm Game", "type": "game"})
    client.post("/projects", data={"name": "Space Shooter", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        folder = Path(conn.execute("SELECT path FROM projects WHERE name = 'Farm Game'").fetchone()[0])
        pid = conn.execute("SELECT id FROM projects WHERE name = 'Farm Game'").fetchone()[0]
        for n, (title, description) in enumerate([("Add the crop shop", "Wheat and corn, 3 coins each"),
                                                   ("Plan: A day and night cycle", "Darker nights"),
                                                   ("Fix 100% CPU_use", "")], start=1):
            task = conn.execute("INSERT INTO tasks (project_id, title, description, type, status, created_at) "
                                "VALUES (?, ?, ?, 'code', 'done', '2026-12-20T00:00:00+00:00')", (pid, title, description)).lastrowid
            conn.execute("INSERT INTO runs (id, task_id, agent, started_at, finished_at, duration_s, exit_code) "
                         "VALUES (?, ?, 'codex', '2026-12-20T00:00:00+00:00', '2026-12-20T00:01:00+00:00', 60, 0)", (n, task))
        conn.execute("INSERT INTO assets (project_id, path, type, size, tags) VALUES (?, 'art/crops/wheat_icon.png', 'image', 10, 'crop,ui')", (pid,))
        conn.commit()
    plans.plan_path(folder, 2).parent.mkdir(parents=True, exist_ok=True)
    plans.plan_path(folder, 2).write_text(json.dumps({"status": "draft", "steps": []}), encoding="utf-8")


def test_every_word_must_match_in_any_order_and_case(client, settings):
    _seed(client, settings)
    with closing(connect(settings.db_path)) as conn:
        assert [(h.kind, h.title) for h in search.search(conn, "SHOP crop")] == [("run", "Add the crop shop")]
        assert [h.kind for h in search.search(conn, "farm")] == ["project"]
        found = search.search(conn, "night")
        assert [(h.kind, h.title) for h in found] == [("plan", "A day and night cycle")]
        assert found[0].href.endswith("/plans/2")
        assert [(h.kind, h.title) for h in search.search(conn, "wheat")] == [("run", "Add the crop shop"), ("file", "wheat_icon.png")]
        assert search.search(conn, "x") == [] and search.search(conn, "   ") == []


def test_percent_and_underscore_are_only_letters(client, settings):
    _seed(client, settings)
    with closing(connect(settings.db_path)) as conn:
        assert [h.title for h in search.search(conn, "100%")] == ["Fix 100% CPU_use"]
        assert [h.title for h in search.search(conn, "cpu_use")] == ["Fix 100% CPU_use"]
        assert search.search(conn, "%%") == [] and search.search(conn, "c_u") == []


def test_the_page_and_the_palette(client, settings):
    _seed(client, settings)
    page = client.get("/search?q=crop").text
    assert 'id="search-page-q"' in page and 'value="crop"' in page and "Add the crop shop" in page
    hits = client.get("/search?q=crop", headers=HX).text
    assert hits.lstrip().startswith("<div id=\"search-hits\"") and "<html" not in hits
    assert "Nothing found for" in client.get("/search?q=zebra", headers=HX).text
    assert "at least two letters" in client.get("/search?q=z", headers=HX).text
    home = client.get("/").text
    assert '<dialog id="palette"' in home and "/static/palette.js" in home and 'aria-keyshortcuts="Control+K"' in home


def test_a_run_is_found_by_its_own_words_not_its_project_s_name(client, settings):
    """A run is found by its own words; its project's name only shows beside it."""
    _seed(client, settings)
    with closing(connect(settings.db_path)) as conn:
        assert {h.kind for h in search.search(conn, "farm")} == {"project"}


def test_the_page_and_the_palette_never_share_a_results_id(client, settings):
    """Codex's RV25 review: typing on /search updated the hidden palette's list."""
    _seed(client, settings)
    page = client.get("/search?q=crop").text
    assert page.count('id="search-hits"') == 1 and page.count('id="palette-hits"') == 1
    asked = client.get("/search?q=crop", headers=HX | {"HX-Target": "palette-hits"}).text
    assert 'id="palette-hits"' in asked and 'data-q="crop"' in asked
    assert 'id="search-hits"' in client.get("/search?q=crop", headers=HX | {"HX-Target": "search-hits"}).text


def test_case_folds_in_every_alphabet(client, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        conn.execute("UPDATE projects SET name = 'École Straße' WHERE name = 'MyGame'")
        conn.commit()
        assert [h.title for h in search.search(conn, "école")] == ["École Straße"]
        assert [h.title for h in search.search(conn, "STRASSE")] == ["École Straße"]


def test_an_unreadable_project_folder_makes_a_plain_run_not_a_failed_search(client, settings, monkeypatch):
    _seed(client, settings)
    monkeypatch.setattr(Path, "is_file", lambda self: (_ for _ in ()).throw(PermissionError("no")))
    with closing(connect(settings.db_path)) as conn:
        assert [(h.kind, h.title) for h in search.search(conn, "night")] == [("run", "Plan: A day and night cycle")]


def test_one_limit_for_matching_showing_and_typing(client, settings):
    _seed(client, settings)
    long = "crop " + "x" * 300
    page = client.get(f"/search?q={long}").text
    assert f'value="{long[:search.MAX_CHARS]}"' in page and f'maxlength="{search.MAX_CHARS}"' in page


def test_many_newer_runs_never_hide_an_older_plan_and_each_kind_keeps_its_limit(client, settings):
    """Codex's RV25 review, round 2: runs and plans shared one 16-row cut."""
    _seed(client, settings)
    with closing(connect(settings.db_path)) as conn:
        pid = conn.execute("SELECT id FROM projects WHERE name = 'Farm Game'").fetchone()[0]
        for n in range(20):
            task = conn.execute("INSERT INTO tasks (project_id, title, description, type, status, created_at) "
                                "VALUES (?, ?, '', 'code', 'done', 'x')", (pid, f"Night lights {n}")).lastrowid
            conn.execute("INSERT INTO runs (task_id, agent, started_at, finished_at, exit_code) "
                         "VALUES (?, 'codex', 'x', '2026-12-20T00:00:00+00:00', 0)", (task,))
        conn.commit()
        found = search.search(conn, "night")
    assert [h.kind for h in found].count("plan") == 1 and found[0].title == "A day and night cycle"
    assert [h.kind for h in found].count("run") == search.LIMIT
