"""The project bar as the Parking lot (B1, Dan 2026-12-09)."""

from contextlib import closing

import pytest

from app import workbench
from app.db import connect
from conftest import link, uid


def add(conn, name, status="parked", type="game", pinned=0):
    cursor = conn.execute(
        "INSERT INTO projects (name, type, status, pinned, path, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (name, type, status, pinned, f"C:/p/{name}", "2026-12-09T00:00:00+00:00"),
    )
    conn.commit()
    return cursor.lastrowid


def status(settings, project_id):
    with closing(connect(settings.db_path)) as conn:
        return conn.execute("SELECT status FROM projects WHERE id = ?", (project_id,)).fetchone()[0]


TYPES = {"game": {"group": "Games", "group_order": 1}, "app": {"group": "Apps", "group_order": 2},
         "ideas": {"standing": True}}


def row(name, type="game", status="parked"):
    return {"name": name, "type": type, "status": status}


def test_bar_holds_standing_then_parked_by_type_then_on_ice():
    rows = [row("Ideas", "ideas"), row("Racer"), row("Notes", "app"), row("Old", status="ice"),
            row("Busy", status="workbench"), row("Shipped", status="live"), row("Odd", status="active")]
    bar = workbench.bar(rows, TYPES)
    assert [r["name"] for r in bar["standing"]] == ["Ideas"]
    assert [(g["label"], [r["name"] for r in g["items"]]) for g in bar["groups"]] == [
        ("Games", ["Racer", "Odd"]), ("Apps", ["Notes"]), ("On ice", ["Old"])]


def test_bar_has_no_ice_group_when_nothing_is_on_ice():
    assert [g["label"] for g in workbench.bar([row("Racer")], TYPES)["groups"]] == ["Games"]


def test_sidebar_lists_parked_and_ice_but_not_the_board(client, settings):
    with closing(connect(settings.db_path)) as conn:
        add(conn, "Parked One")
        add(conn, "Cold One", "ice")
        add(conn, "Bench One", "workbench")
        add(conn, "Live One", "live")
    bar = client.get("/sidebar").text
    assert "Parked One" in bar and "Cold One" in bar
    assert "Bench One" not in bar and "Live One" not in bar
    assert bar.index("Parked One") < bar.index('data-group="on-ice"') < bar.index("Cold One")
    board = client.get("/workbench").text
    assert "Bench One" in board and "Live One" in board
    assert "Parked One" not in board and "Cold One" not in board


def test_bar_card_opens_with_the_project_link_notes_and_moves(client, settings):
    with closing(connect(settings.db_path)) as conn:
        project = add(conn, "Parked One")
    card = client.get(f"/projects/{project}/bar").text
    assert card.index(f'href="{link(project)}"') < card.index("Next 15 minutes")
    assert 'hx-sync="closest .side-project:queue all"' in card
    assert "To Workbench" in card and "To On ice" in card and "To Live" in card
    assert "To Parking lot" not in card


def test_moving_from_the_bar_answers_small_and_reloads_both(client, settings):
    with closing(connect(settings.db_path)) as conn:
        project = add(conn, "Parked One")
    response = client.post(f"/projects/{project}/bucket", data={"bucket": "workbench", "place": "bar"})
    assert response.text == "" and response.headers["HX-Trigger"] == "projects-changed"
    assert status(settings, project) == "workbench"


@pytest.fixture
def cap_one(tmp_path, monkeypatch):
    path = tmp_path / "workbench.yaml"
    path.write_text("cap: 1\n", encoding="utf-8")
    monkeypatch.setattr(workbench, "CONFIG_FILE", path)
    monkeypatch.setattr(workbench.load_cap, "__defaults__", (path,))


def test_bar_asks_which_project_to_swap_out_of_a_full_workbench(client, settings, cap_one):
    with closing(connect(settings.db_path)) as conn:
        bench = add(conn, "Bench One", "workbench")
        project = add(conn, "Parked One")
    asked = client.post(f"/projects/{project}/bucket", data={"bucket": "workbench", "place": "bar"})
    assert 'id="workbench"' not in asked.text
    assert "Swap out Bench One" in asked.text and '"place": "bar"' in asked.text
    client.post(f"/projects/{project}/bucket",
                data={"bucket": "workbench", "swap_with": uid(bench), "place": "bar"})
    assert (status(settings, project), status(settings, bench)) == ("workbench", "parked")


def test_bar_swap_with_a_project_gone_says_so_in_the_card(client, settings):
    with closing(connect(settings.db_path)) as conn:
        project = add(conn, "Parked One")
    response = client.post(f"/projects/{project}/bucket",
                           data={"bucket": "workbench", "swap_with": "0" * 32, "place": "bar"})
    assert response.status_code == 200 and "no longer in the hub" in response.text
    assert status(settings, project) == "parked"


def test_bar_waits_for_note_saves(client, settings):
    with closing(connect(settings.db_path)) as conn:
        project = add(conn, "Parked One")
    card = client.get(f"/projects/{project}/bar").text
    # Moves queue behind the card's note saves; the bar never reloads mid-save.
    assert card.count('hx-sync="closest .side-project:queue all"') == 2 + 3
    bar = client.get("/sidebar").text
    assert "projects-changed from:body, parking-changed from:body" in bar   # sidebar.js holds swaps
    assert 'hx-trigger="toggle[target.open] from:closest details"' in bar


def test_board_moves_reload_the_bar(client, settings):
    with closing(connect(settings.db_path)) as conn:
        project = add(conn, "Bench One", "workbench")
    response = client.post(f"/projects/{project}/bucket", data={"bucket": "ice"})
    assert 'id="workbench"' in response.text
    assert response.headers["HX-Trigger"] == "parking-changed"


def test_standing_card_has_no_moves(client, settings):
    with closing(connect(settings.db_path)) as conn:
        sketchbook = add(conn, "Sketchbook", type="sketchbook")
    card = client.get(f"/projects/{sketchbook}/bar").text
    assert "Open project" in card and "To Workbench" not in card
