import re
from contextlib import closing

import pytest

from app import main, workbench
from app.routes import project_pages as project_pages_routes
from app import core
from app.db import connect, init_db
from conftest import link, uid

TYPES = {"game": {"name": "game"}, "ideas": {"name": "ideas", "standing": True}}


@pytest.fixture
def conn(tmp_path):
    with closing(connect(tmp_path / "hub.db")) as conn:
        init_db(conn)
        yield conn


def add(conn, name, status="parked", type="game"):
    cursor = conn.execute(
        "INSERT INTO projects (name, type, status, path, created_at) VALUES (?, ?, ?, ?, ?)",
        (name, type, status, f"C:/p/{name}", "2026-12-08T00:00:00+00:00"),
    )
    conn.commit()
    return cursor.lastrowid


def status(conn, project_id):
    return conn.execute("SELECT status FROM projects WHERE id = ?", (project_id,)).fetchone()[0]


def test_load_cap_reads_the_file_and_falls_back_to_three(tmp_path):
    path = tmp_path / "workbench.yaml"
    assert workbench.load_cap(path) == 3                  # missing
    path.write_text("cap: 5\n", encoding="utf-8")
    assert workbench.load_cap(path) == 5
    for bad in ("cap: 0\n", "cap: lots\n", "- a list\n"):
        path.write_text(bad, encoding="utf-8")
        assert workbench.load_cap(path) == 3


def test_board_sorts_projects_into_buckets_and_leaves_out_standing_ones(conn):
    add(conn, "A", "workbench")
    add(conn, "B", "ice")
    add(conn, "C", "active")             # an old status shows as Parked
    add(conn, "Ideas", "parked", type="ideas")
    columns = {c["key"]: [i["name"] for i in c["items"]] for c in workbench.board(conn, TYPES)}
    assert columns == {"workbench": ["A"], "parked": ["C"], "ice": ["B"], "live": []}


def test_moving_onto_a_full_workbench_needs_a_swap(conn):
    on = [add(conn, name, "workbench") for name in ("A", "B")]
    newcomer = add(conn, "C", "ice")
    with pytest.raises(workbench.WorkbenchFull):
        workbench.move(conn, newcomer, "workbench", cap=2)
    assert status(conn, newcomer) == "ice"
    workbench.move(conn, newcomer, "workbench", cap=2, swap_with=on[0])
    assert (status(conn, newcomer), status(conn, on[0])) == ("workbench", "ice")


def test_swap_must_name_a_workbench_project_and_bucket_must_exist(conn):
    add(conn, "A", "workbench")
    other = add(conn, "B", "live")
    newcomer = add(conn, "C")
    with pytest.raises(ValueError):
        workbench.move(conn, newcomer, "workbench", cap=1, swap_with=other)
    with pytest.raises(ValueError):
        workbench.move(conn, newcomer, "attic", cap=1)
    assert status(conn, newcomer) == "parked"


def test_moving_between_other_buckets_ignores_the_cap(conn):
    add(conn, "A", "workbench")
    project = add(conn, "B")
    workbench.move(conn, project, "live", cap=1)
    assert status(conn, project) == "live"


def test_save_note_trims_and_keeps_the_next_action_on_one_line(conn):
    project = add(conn, "A")
    assert workbench.save_note(conn, project, "next_action", "  test-fit\n the  ring ") == "test-fit the ring"
    assert workbench.save_note(conn, project, "breadcrumb", "x" * 3000) == "x" * 2000
    with pytest.raises(ValueError):
        workbench.save_note(conn, project, "name", "hacked")
    with pytest.raises(LookupError):
        workbench.save_note(conn, 999, "breadcrumb", "x")


@pytest.fixture
def cap_two(tmp_path, monkeypatch):
    path = tmp_path / "workbench.yaml"
    path.write_text("cap: 2\n", encoding="utf-8")
    monkeypatch.setattr(workbench, "CONFIG_FILE", path)
    monkeypatch.setattr(workbench.load_cap, "__defaults__", (path,))


def test_home_page_shows_the_board_with_the_new_project_parked(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    page = client.get("/").text
    assert 'id="workbench"' in page
    assert "0/3" in page
    assert '<span class="side-name">MyGame</span>' in page      # parked: in the project bar


def test_full_workbench_asks_which_project_to_swap_out(client, settings, cap_two):
    with closing(connect(settings.db_path)) as conn:
        ids = [add(conn, name, status) for name, status in
               (("A", "workbench"), ("B", "workbench"), ("C", "parked"))]
    board = client.post(f"/projects/{ids[2]}/bucket", data={"bucket": "workbench"}).text
    assert "Which one makes room for <strong>C</strong>" in board
    assert "Swap out A" in board and "Swap out B" in board
    client.post(f"/projects/{ids[2]}/bucket", data={"bucket": "workbench", "swap_with": uid(ids[1])})
    with closing(connect(settings.db_path)) as conn:
        assert (status(conn, ids[2]), status(conn, ids[1])) == ("workbench", "parked")


def test_note_route_saves_and_refuses_other_fields(client, settings):
    with closing(connect(settings.db_path)) as conn:
        project = add(conn, "A")
    response = client.post(f"/projects/{project}/note", data={"field": "next_action", "text": "Glue base"})
    assert "Saved" in response.text
    assert client.post(f"/projects/{project}/note", data={"field": "path", "text": "x"}).status_code == 400
    assert client.post("/projects/999/note", data={"field": "breadcrumb", "text": "x"}).status_code == 404
    assert 'value="Glue base"' in client.get(f"/projects/{project}/bar").text


def test_bucket_route_refuses_standing_projects_and_bad_swap_ids(client, settings):
    with closing(connect(settings.db_path)) as conn:
        ideas = add(conn, "Ideas", type="ideas")
        project = add(conn, "A")
    assert client.post(f"/projects/{ideas}/bucket", data={"bucket": "workbench"}).status_code == 400
    response = client.post(f"/projects/{project}/bucket", data={"bucket": "workbench", "swap_with": "²"})
    assert response.status_code == 404
    response = client.post(f"/projects/{project}/bucket", data={"bucket": "workbench", "swap_with": str(ideas)})
    assert response.status_code == 404          # the swap names a uid, never an id


def test_imported_projects_start_parked_even_on_an_old_database(client, settings, tmp_path):
    with closing(connect(settings.db_path)) as conn:     # an upgraded database keeps the old default
        conn.execute("ALTER TABLE projects RENAME COLUMN status TO old_status")
        conn.execute("ALTER TABLE projects ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
        conn.commit()
    folder = tmp_path / "Elsewhere"
    folder.mkdir()
    client.post("/projects/import", data={"folder": str(folder), "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT status FROM projects WHERE name = 'Elsewhere'").fetchone()[0] == "parked"


def test_load_cap_survives_infinity(tmp_path):
    path = tmp_path / "workbench.yaml"
    path.write_text("cap: .inf\n", encoding="utf-8")
    assert workbench.load_cap(path) == 3


def test_saving_a_next_action_updates_the_collapsed_line(client, settings):
    with closing(connect(settings.db_path)) as conn:
        project = add(conn, "A")
    text = client.post(f"/projects/{project}/note", data={"field": "next_action", "text": "Glue", "preview": "1"}).text
    assert f'id="next-line-{project}" hx-swap-oob="true">' in text and "Glue" in text
    workbench_card = client.post(f"/projects/{project}/note", data={"field": "next_action", "text": "Glue"}).text
    assert "next-line" not in workbench_card


# W2: the Squirrel bar and the Parking lot's ideas.

def test_capture_saves_a_finished_note_thread_with_no_agent(conn):
    from app import ideas
    from app.runs import get_run, whole_runs
    project = add(conn, "Ideas", type="ideas")
    run_id = ideas.capture(conn, project, "  Lo-fi seesaw wallpaper  ")
    run = get_run(conn, run_id)
    assert (run["agent"], run["exit_code"], run["title"], run["description"]) == \
        ("note", 0, "Lo-fi seesaw wallpaper", "")
    assert run["finished_at"] is not None
    assert conn.execute("SELECT status FROM tasks").fetchone()[0] == "done"
    (thread,) = ideas.threads(whole_runs(conn, project))
    assert thread["root"] == run_id


def test_capture_cuts_a_long_first_line_and_keeps_the_whole_text(conn):
    from app import ideas
    from app.runs import get_run
    project = add(conn, "Ideas", type="ideas")
    text = "word " * 30 + "\nsecond line"
    run = get_run(conn, ideas.capture(conn, project, text))
    assert len(run["title"]) <= 80 and run["title"].endswith("…")
    assert len(get_run(conn, ideas.capture(conn, project, "x" * 200))["title"]) == 80
    assert run["description"] == text.strip()
    with pytest.raises(ValueError):
        ideas.capture(conn, project, "   ")


def test_open_ideas_leaves_out_promoted_ones():
    from app import ideas
    threads = [{"root": 1}, {"root": 2}]
    assert ideas.open_ideas(threads, {1: "Made"}) == [{"root": 2}]


def ideas_project(settings):
    folder = settings.projects_root / "Ideas"
    folder.mkdir(parents=True)
    with closing(connect(settings.db_path)) as conn:
        cursor = conn.execute(
            "INSERT INTO projects (name, type, path, created_at) VALUES ('Ideas', 'ideas', ?, 'now')",
            (str(folder),))
        conn.commit()
        return cursor.lastrowid


def test_squirrel_bar_parks_an_idea_in_the_parking_lot(client, settings):
    project = ideas_project(settings)
    response = client.post("/squirrel", data={"text": "Whiplash Shift racer"})
    assert response.headers["HX-Trigger"] == "squirrel-saved, parking-changed"
    card = client.get(f"/projects/{project}/bar").text       # under Ideas in the project bar
    assert f'href="{link(project)}#idea-' in card and "Whiplash Shift racer" in card


def test_squirrel_bar_errors_keep_the_text(client, settings):
    response = client.post("/squirrel", data={"text": "no ideas project"})
    assert "There is no Ideas project" in response.text
    assert "HX-Trigger" not in response.headers          # the draft stays in the bar
    ideas_project(settings)
    assert "Type the idea first." in client.post("/squirrel", data={"text": "  "}).text


def test_parking_lot_shows_the_newest_ideas_and_links_to_the_rest(client, settings, monkeypatch):
    monkeypatch.setattr(project_pages_routes, "PARKING_IDEAS", 2)
    project = ideas_project(settings)
    for n in range(3):
        client.post("/squirrel", data={"text": f"Idea {n}"})
    card = client.get(f"/projects/{project}/bar").text
    assert "Idea 2" in card and "Idea 1" in card and "Idea 0" not in card
    assert f'<a href="{link(project)}">All 3 ideas</a>' in card


def test_a_captured_idea_is_never_taken_for_a_retry(conn):
    from app import ideas
    from app.runs import create_task, get_run, retried_as, start_run
    project = add(conn, "Ideas", type="ideas")
    failed = start_run(conn, create_task(conn, project, "Same idea", "", "docs", "claude_code"), "claude_code")
    ideas.capture(conn, project, "Same idea")
    assert retried_as(conn, get_run(conn, failed)) is None


def test_ideas_page_shows_a_captured_ideas_whole_text(client, settings):
    project = ideas_project(settings)
    client.post("/squirrel", data={"text": "Coin display\nLED ring, ESP32, test-fit first"})
    assert "LED ring, ESP32, test-fit first" in client.get(f"/projects/{project}").text


# W3: check-in intervals on Live projects.

from datetime import datetime, timedelta, timezone  # noqa: E402

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def ago(days):
    return (NOW - timedelta(days=days)).isoformat()


def test_due_is_ok_then_soon_at_85_percent_then_overdue():
    assert workbench.due(None, ago(5), NOW) is None
    assert workbench.due(100, ago(84), NOW) == {"state": "ok", "days_left": 16, "never": False}
    assert workbench.due(100, ago(85), NOW) == {"state": "soon", "days_left": 15, "never": False}
    assert workbench.due(100, ago(100), NOW) == {"state": "overdue", "days_left": 0, "never": False}
    assert workbench.due(30, ago(34), NOW) == {"state": "overdue", "days_left": -4, "never": False}
    assert workbench.due(30, None, NOW) == {"state": "overdue", "days_left": 0, "never": True}
    assert workbench.due(30, "not a date", NOW)["never"]
    assert workbench.due(30, "2026-12-01T00:00:00", NOW)["days_left"] == 23    # no zone: UTC


def test_load_cadences_falls_back_on_bad_lists(tmp_path):
    path = tmp_path / "workbench.yaml"
    assert workbench.load_cadences(path) == workbench.DEFAULT_CADENCES
    path.write_text("cadences: [90, 7, 7]\n", encoding="utf-8")
    assert workbench.load_cadences(path) == (7, 90)
    for bad in ("cadences: [0]\n", "cadences: [soon]\n", "cadences: []\n", "cadences: 5\n",
                'cadences: "30"\n', "cadences: ['37']\n", "cadences: [true]\n", "cadences: [30.9]\n"):
        path.write_text(bad, encoding="utf-8")
        assert workbench.load_cadences(path) == workbench.DEFAULT_CADENCES


def test_set_cadence_starts_the_clock_once_and_checked_restarts_it(conn):
    project = add(conn, "A", "live")
    workbench.set_cadence(conn, project, 30, (30, 60), now=NOW - timedelta(days=10))
    workbench.set_cadence(conn, project, 60, (30, 60), now=NOW)     # keeps the first start
    row = conn.execute("SELECT check_days, checked_at FROM projects").fetchone()
    assert (row[0], row[1]) == (60, ago(10))
    workbench.mark_checked(conn, project, now=NOW)
    assert conn.execute("SELECT checked_at FROM projects").fetchone()[0] == NOW.isoformat()
    with pytest.raises(ValueError):
        workbench.set_cadence(conn, project, 45, (30, 60))
    workbench.set_cadence(conn, project, None, (30, 60))
    assert conn.execute("SELECT check_days FROM projects").fetchone()[0] is None


def test_live_column_puts_the_most_urgent_first(conn):
    def live(name, days, checked):
        project = add(conn, name, "live")
        conn.execute("UPDATE projects SET check_days = ?, checked_at = ? WHERE id = ?",
                     (days, checked, project))
        conn.commit()
    live("None", None, None)
    live("Fine", 90, ago(10))
    live("Late", 30, ago(40))
    live("Soon", 30, ago(27))
    columns = {c["key"]: c for c in workbench.board(conn, TYPES, now=NOW)}
    assert [i["name"] for i in columns["live"]["items"]] == ["Late", "Soon", "Fine", "None"]


def test_live_card_shows_its_badge_and_checked_today_resets_it(client, settings):
    with closing(connect(settings.db_path)) as conn:
        project = add(conn, "Pantry Logic", "live")
        conn.execute("UPDATE projects SET check_days = 30, checked_at = ? WHERE id = ?",
                     ((datetime.now(timezone.utc) - timedelta(days=34)).isoformat(), project))
        conn.commit()
    board = client.get("/workbench").text
    assert "Overdue 4d" in board and "1 overdue" in board and "Checked today" in board
    board = client.post(f"/projects/{project}/checked").text
    assert "OK · due in 30d" in board and "overdue" not in board.split('id="bucket-live"')[1].split("</h3>")[0]


def test_cadence_route_sets_clears_and_refuses_odd_values(client, settings):
    with closing(connect(settings.db_path)) as conn:
        project = add(conn, "A", "live")
    assert "OK · due in 90d" in client.post(f"/projects/{project}/cadence", data={"days": "90"}).text
    assert "Pick one of the intervals offered." in client.post(f"/projects/{project}/cadence", data={"days": "45"}).text
    assert client.post(f"/projects/{project}/cadence", data={"days": "soon"}).status_code == 400
    board = client.post(f"/projects/{project}/cadence", data={"days": ""}).text
    assert "Checked today" not in board
    assert client.post("/projects/999/checked").status_code == 404


def test_clearing_an_interval_never_set_starts_no_clock(conn):
    project = add(conn, "A", "live")
    workbench.set_cadence(conn, project, None, (30,), now=NOW - timedelta(days=90))
    assert conn.execute("SELECT checked_at FROM projects").fetchone()[0] is None
    workbench.set_cadence(conn, project, 30, (30,), now=NOW)
    checked = conn.execute("SELECT checked_at FROM projects").fetchone()[0]
    assert workbench.due(30, checked, NOW)["state"] == "ok"


def test_every_board_action_blocks_the_board_while_it_runs(client, settings):
    with closing(connect(settings.db_path)) as conn:
        add(conn, "A", "live")
        project = add(conn, "B")
    board = client.post(f"/projects/{project}/cadence", data={"days": "30"}).text
    assert board.count('hx-target="#workbench"') == board.count('hx-indicator="#workbench"') > 0
    assert board.count('hx-target="#workbench"') == board.count('hx-disabled-elt="#workbench input,')


def test_a_live_card_never_checked_says_so(client, settings):
    with closing(connect(settings.db_path)) as conn:
        project = add(conn, "A", "live")
        conn.execute("UPDATE projects SET check_days = 30 WHERE id = ?", (project,))
        conn.commit()
    assert "Overdue · never checked" in client.get("/workbench").text


def test_board_writes_given_a_uid_skip_a_row_that_no_longer_has_it(conn):
    """A project deleted and its id given to a new one between the route's
    read and its write: the write names the uid, so the new one is untouched."""
    a, b = add(conn, "A", "workbench"), add(conn, "B", "parked")
    stale = "0" * 32
    with pytest.raises(LookupError):
        workbench.save_note(conn, a, "next_action", "x", uid=stale)
    with pytest.raises(LookupError):
        workbench.mark_checked(conn, a, uid=stale)
    with pytest.raises(LookupError):
        workbench.set_cadence(conn, a, 30, (30,), uid=stale)
    with pytest.raises(LookupError):
        workbench.move(conn, b, "live", cap=3, uid=stale)
    with pytest.raises(LookupError):
        workbench.move(conn, b, "workbench", cap=1, swap_with=a, swap_uid=stale)
    assert (status(conn, a), status(conn, b)) == ("workbench", "parked")
    real = conn.execute("SELECT uid FROM projects WHERE id = ?", (a,)).fetchone()["uid"]
    assert workbench.save_note(conn, a, "next_action", "glue", uid=real) == "glue"


def test_home_board_and_content_board_do_not_share_a_class():
    # Both once used .board, so the Content board's six columns squeezed the home page.
    web = core.ROOT / "web"
    css = (web / "base.css").read_text(encoding="utf-8")
    assert re.findall(r"^\.board \{", css, re.M) == [".board {"]
    assert len(re.findall(r"^\.content-board \{", css, re.M)) == 1
    home = (web / "templates" / "_workbench.html").read_text(encoding="utf-8")
    content = (web / "templates" / "_board.html").read_text(encoding="utf-8")
    assert 'class="board"' in home and 'class="content-board"' not in home
    assert 'class="content-board"' in content and 'class="board"' not in content
