"""The content board on social projects (social pipeline SP1)."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from app import main
from app import core
from app.db import connect
from app.social_content import load

NAME = "2026-12-22-hook"


def _rev(folder):
    return load(folder).revision


@pytest.fixture
def social(client, settings):
    """A social project with one script card."""
    client.post("/projects", data={"name": "Social", "type": "social"})
    with closing(connect(settings.db_path)) as conn:
        row = conn.execute("SELECT id, path FROM projects WHERE type = 'social'").fetchone()
    folder = Path(row["path"]) / "posts" / NAME
    folder.mkdir(parents=True)
    (folder / "content.yaml").write_text(
        "stage: script\nformat: dan_video\ntrend: notes/trends/2026-W51.md\n", encoding="utf-8")
    return row["id"], folder


def test_the_board_shows_cards_in_their_stage(client, social):
    project_id, _ = social
    page = client.get(f"/projects/{project_id}").text
    assert 'id="board"' in page and NAME in page
    assert "Digital Dan video" in page and "notes/trends/2026-W51.md" in page
    assert ">Drop</button>" in page


def test_drop_then_restore(client, social):
    project_id, folder = social
    page = client.post(f"/projects/{project_id}/content/{NAME}/drop",
                       data={"seen": _rev(folder), "note": "too like last week"}).text
    assert load(folder).stage == "dropped"
    assert "Dropped (1)" in page and "too like last week" in page and "Restore to Script<" in page
    page = client.post(f"/projects/{project_id}/content/{NAME}/restore", data={"seen": _rev(folder)}).text
    card = load(folder)
    assert card.stage == "script" and card.last["event"] == "restored"
    assert "Dropped (" not in page


def test_a_stale_page_moves_nothing(client, social):
    project_id, folder = social
    page = client.post(f"/projects/{project_id}/content/{NAME}/drop", data={"seen": "0123456789abcdef"}).text
    assert load(folder).stage == "script"
    assert "changed since this page was opened" in page


def test_scheduled_content_cannot_be_dropped(client, social):
    project_id, folder = social
    (folder / "content.yaml").write_text("stage: scheduled\nformat: carousel\n", encoding="utf-8")
    assert ">Drop</button>" not in client.get(f"/projects/{project_id}").text
    page = client.post(f"/projects/{project_id}/content/{NAME}/drop", data={"seen": _rev(folder)}).text
    assert load(folder).stage == "scheduled" and "go from Scheduled to Dropped" in page


def test_only_social_projects_have_the_board(client, social):
    client.post("/projects", data={"name": "Farm", "type": "game"})
    project_id, _ = social
    other = project_id + 1
    assert 'id="board"' not in client.get(f"/projects/{other}").text
    assert client.post(f"/projects/{other}/content/{NAME}/drop", data={"seen": "script"}).status_code == 404
    assert client.post(f"/projects/{project_id}/content/nope/drop", data={"seen": "script"}).status_code == 404


def test_an_old_form_fails_after_drop_and_restore(client, social):
    project_id, folder = social
    old = _rev(folder)
    client.post(f"/projects/{project_id}/content/{NAME}/drop", data={"seen": old})
    client.post(f"/projects/{project_id}/content/{NAME}/restore", data={"seen": _rev(folder)})
    assert load(folder).stage == "script"
    page = client.post(f"/projects/{project_id}/content/{NAME}/drop", data={"seen": old}).text
    assert load(folder).stage == "script" and "changed since this page was opened" in page


def test_restore_never_moves_a_card_that_isnt_dropped(client, social):
    project_id, folder = social
    page = client.post(f"/projects/{project_id}/content/{NAME}/restore", data={"seen": _rev(folder)}).text
    assert load(folder).stage == "script" and "go from Script to" in page


def test_overlapping_drops_move_once(client, social):
    project_id, folder = social
    seen = _rev(folder)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: client.post(f"/projects/{project_id}/content/{NAME}/drop",
                                            data={"seen": seen}), range(4)))
    assert [h["event"] for h in load(folder).history] == ["dropped"]


def test_content_in_metricool_cannot_be_dropped(client, social):
    project_id, folder = social
    (folder / "metricool.json").write_text(
        json.dumps({"approvals": [{"at": "x", "hashes": {}}], "posts": [{"uuid": "1", "networks": ["tiktok"]}]}),
        encoding="utf-8")
    assert ">Drop</button>" not in client.get(f"/projects/{project_id}").text
    page = client.post(f"/projects/{project_id}/content/{NAME}/drop", data={"seen": _rev(folder)}).text
    assert load(folder).stage == "script" and "in Metricool" in page


def test_an_approval_that_made_nothing_does_not_block_drop(client, social):
    project_id, folder = social           # e.g. Drive failed before Metricool was touched
    (folder / "metricool.json").write_text(json.dumps({"approvals": [{"at": "x", "hashes": {}}], "posts": []}),
                                           encoding="utf-8")
    assert ">Drop</button>" in client.get(f"/projects/{project_id}").text
    client.post(f"/projects/{project_id}/content/{NAME}/drop", data={"seen": _rev(folder)})
    assert load(folder).stage == "dropped"


def test_an_approval_while_a_run_is_going_blocks_drop(client, social, monkeypatch):
    project_id, folder = social
    (folder / "metricool.json").write_text(json.dumps({"approvals": [{"at": "x", "hashes": {}}], "posts": []}),
                                           encoding="utf-8")
    monkeypatch.setattr(core, "busy", lambda conn, pid: True)
    page = client.post(f"/projects/{project_id}/content/{NAME}/drop", data={"seen": _rev(folder)}).text
    assert load(folder).stage == "script" and "being sent there" in page


def test_a_hand_edit_makes_an_old_form_fail(client, social):
    project_id, folder = social
    old = _rev(folder)
    path = folder / "content.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("W51", "W52"), encoding="utf-8")
    page = client.post(f"/projects/{project_id}/content/{NAME}/drop", data={"seen": old}).text
    assert load(folder).stage == "script" and "changed since this page was opened" in page

