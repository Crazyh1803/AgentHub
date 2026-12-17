"""The content board on social projects (social pipeline SP1)."""

from contextlib import closing
from pathlib import Path

import pytest

from app.db import connect
from app.social_content import load

NAME = "2026-12-22-hook"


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
                       data={"seen": "script", "note": "too like last week"}).text
    assert load(folder).stage == "dropped"
    assert "Dropped (1)" in page and "too like last week" in page and "Restore to Script<" in page
    page = client.post(f"/projects/{project_id}/content/{NAME}/restore", data={"seen": "dropped"}).text
    card = load(folder)
    assert card.stage == "script" and card.last["event"] == "restored"
    assert "Dropped (" not in page


def test_a_stale_page_moves_nothing(client, social):
    project_id, folder = social
    page = client.post(f"/projects/{project_id}/content/{NAME}/drop", data={"seen": "created"}).text
    assert load(folder).stage == "script"
    assert "moved since this page was opened" in page


def test_scheduled_content_cannot_be_dropped(client, social):
    project_id, folder = social
    (folder / "content.yaml").write_text("stage: scheduled\nformat: carousel\n", encoding="utf-8")
    assert ">Drop</button>" not in client.get(f"/projects/{project_id}").text
    page = client.post(f"/projects/{project_id}/content/{NAME}/drop", data={"seen": "scheduled"}).text
    assert load(folder).stage == "scheduled" and "go from Scheduled to Dropped" in page


def test_only_social_projects_have_the_board(client, social):
    client.post("/projects", data={"name": "Farm", "type": "game"})
    project_id, _ = social
    other = project_id + 1
    assert 'id="board"' not in client.get(f"/projects/{other}").text
    assert client.post(f"/projects/{other}/content/{NAME}/drop", data={"seen": "script"}).status_code == 404
    assert client.post(f"/projects/{project_id}/content/nope/drop", data={"seen": "script"}).status_code == 404
