"""The Publish panel on social projects (S3 step M3)."""

import json
from contextlib import closing
from pathlib import Path

import pytest

from app import publish_record, social_post
from app.db import connect

from tests.test_social_post import POST_YAML

NAME = "2026-12-03-four-wishes"


@pytest.fixture
def social(client, settings):
    """A social project with one ready post package (time far in the future)."""
    client.post("/projects", data={"name": "Social", "type": "social"})
    with closing(connect(settings.db_path)) as conn:
        row = conn.execute("SELECT id, path FROM projects WHERE type = 'social'").fetchone()
    folder = Path(row["path"]) / "posts" / NAME
    folder.mkdir(parents=True)
    (folder / "post.yaml").write_text(POST_YAML.replace("2026-12-03", "2099-12-03"), encoding="utf-8")
    (folder / "final.mp4").write_bytes(b"video")
    (folder / "cover.jpg").write_bytes(b"jpg")
    (folder / "shared.txt").write_text("Four wishes #apps\n", encoding="utf-8")
    (folder / "tiktok.txt").write_text("Four wishes on TikTok", encoding="utf-8")
    return row["id"], folder


def _digest(folder):
    return publish_record.digest(social_post.fingerprint(social_post.load(folder)))


def test_the_panel_shows_each_post_with_its_captions_and_schedule(client, social):
    project_id, folder = social
    page = client.get(f"/projects/{project_id}").text
    assert 'id="publish"' in page and NAME in page
    assert "Four wishes on TikTok" in page and "title: Four wishes" in page
    assert f"/play/posts/{NAME}/final.mp4" in page
    assert "Not approved yet" in page and ">Schedule</button>" in page


def test_schedule_records_the_approval_first(client, social):
    project_id, folder = social
    (folder / "publish-record.md").write_bytes(b"# Record\r\n\r\nPlanned.")
    answer = client.post(f"/projects/{project_id}/posts/{NAME}/schedule", data={"digest": _digest(folder)}).text
    assert "not sent to Metricool yet" in answer

    [approval] = publish_record.state(folder)["approvals"]
    assert approval["hashes"] == social_post.fingerprint(social_post.load(folder))
    record = (folder / "publish-record.md").read_bytes()
    assert record.startswith(b"# Record\r\n\r\nPlanned.\r\n\r\n## Approved in the hub, ")
    assert b"- instagram, facebook at 2099-12-03T17:00:00+01:00\r\n" in record
    assert b"`final.mp4` " in record
    assert b"\n" not in record.replace(b"\r\n", b"")      # no bare LF mixed in


def test_schedule_refuses_changed_files_problems_and_a_scheduled_post(client, social):
    project_id, folder = social
    url = f"/projects/{project_id}/posts/{NAME}/schedule"
    stale = _digest(folder)
    (folder / "shared.txt").write_text("New caption", encoding="utf-8")
    assert "files changed" in client.post(url, data={"digest": stale}).text

    (folder / "tiktok.txt").write_text("", encoding="utf-8")
    assert "Fix the problems first" in client.post(url, data={"digest": _digest(folder)}).text
    (folder / "tiktok.txt").write_text("Back", encoding="utf-8")

    (folder / "metricool.json").write_text(json.dumps(
        {"posts": [{"networks": ["tiktok"], "uuid": "-1", "id": 1}]}), encoding="utf-8")
    answer = client.post(url, data={"digest": _digest(folder)}).text
    assert "already in Metricool" in answer and "uuid -1" in answer
    assert ">Schedule</button>" not in answer
    assert publish_record.state(folder)["approvals"] == []
    assert not (folder / "publish-record.md").exists()


def test_only_social_projects_have_the_panel(client, social):
    client.post("/projects", data={"name": "Farm", "type": "game"})
    project_id, _ = social
    other = project_id + 1
    assert 'id="publish"' not in client.get(f"/projects/{other}").text
    assert client.post(f"/projects/{other}/posts/{NAME}/schedule", data={"digest": "x"}).status_code == 404
    assert client.post(f"/projects/{project_id}/posts/nope/schedule", data={"digest": "x"}).status_code == 404


def test_state_survives_a_broken_file(tmp_path):
    (tmp_path / "metricool.json").write_text("{not json", encoding="utf-8")
    assert publish_record.state(tmp_path) == {"approvals": [], "posts": []}
    assert publish_record.scheduled(tmp_path) == []
