"""Create, preview, picks and approval on the Content board (social pipeline SP5)."""

import json
import subprocess
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
import yaml

from app import main, publish_record, social_content, social_create, social_post
from app import phone_view
from app.routes import project_pages as project_pages_routes
from app import core
from app.routes import social as social_routes
from app.db import connect
from app.social_content import find
from app.social_scripts import parse, write_new
from tests.test_publish import OK, FakeDrive
from tests.test_social_create import FakeTool, comfy_make, video_make
from tests.test_social_scripts import ANSWER
from tests.test_trend_run import FakeClaude

REWRITE = """SCRIPTS-START
- format: dan_video
  title: Faceless app demos
  slug: faceless-app-demos
  trend: 1. Faceless demos
  caption: "One app, zero faces. #indiedev"
  lines:
    - {id: "1", text: "Nobody wants to see my face."}
    - {id: "2", text: "So here is the app, shorter."}
SCRIPTS-END
"""


@pytest.fixture
def social(client, settings, monkeypatch):
    made = {"comfyui": FakeTool("comfyui", comfy_make), "dan_voice": FakeTool("dan_voice"),
            "dan_video": FakeTool("dan_video", video_make)}
    monkeypatch.setattr(core, "tools", made)
    monkeypatch.setattr(core, "tool_health", {name: True for name in made})
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeClaude()})
    monkeypatch.setattr(core, "health", {"claude_code": True})
    monkeypatch.setattr(social_create, "load_config", lambda: social_create.Config(timezone="Europe/London"))
    FakeClaude.seen, FakeClaude.answer, FakeClaude.exit_code = [], REWRITE, 0
    client.post("/projects", data={"name": "Social", "type": "social", "goal": "Indie apps"})
    with closing(connect(settings.db_path)) as conn:
        row = conn.execute("SELECT id, path FROM projects WHERE type = 'social'").fetchone()
    folder = Path(row["path"])
    for draft in parse(ANSWER)[0]:
        card = social_content.load(write_new(folder, draft, date(2026, 12, 21), "notes/trends/2026-W52.md", 1))
        social_content.save(social_content.move(card, "script_ok", "approved"))
    subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
    subprocess.run(["git", "commit", "-qm", "cards"], cwd=folder, check=True)
    return row["id"], folder, made


def _card(folder, fmt):
    return next(c for c in find(folder) if c.format == fmt)


def _create(client, project_id, card):
    return client.post(f"/projects/{project_id}/content/{card.name}/create", data={"seen": card.revision})


def _run(settings, run_id):
    with closing(connect(settings.db_path)) as conn:
        return phone_view.get_run(conn, run_id)


def test_create_makes_a_carousel_and_moves_it_to_made(client, social, settings):
    project_id, folder, made = social
    card = _card(folder, "carousel")
    assert ">Create</button>" in client.get(f"/projects/{project_id}").text
    answer = _create(client, project_id, card)
    run_id = int(answer.headers["HX-Redirect"].rsplit("/", 1)[1])
    run = _run(settings, run_id)
    assert run["exit_code"] == 0 and run["agent"] == "social_create" and run["title"].startswith("Make content ")
    card = _card(folder, "carousel")
    assert card.stage == "created" and card.history[-1]["event"] == "created"
    status = subprocess.run(["git", "status", "--porcelain"], cwd=folder, capture_output=True, text=True).stdout
    assert status == ""                                                     # all committed
    page = client.get(f"/projects/{project_id}").text
    assert "Phone preview of Five tiny app ideas" in page and ">Make again</button>" in page
    assert ">Set time</button>" in page and "Use version 2 for slide 1" in page


def test_create_is_refused_when_its_tool_is_down(client, social, monkeypatch):
    project_id, folder, _ = social
    monkeypatch.setattr(core, "tool_health", {"comfyui": False, "dan_voice": True, "dan_video": True})
    page = _create(client, project_id, _card(folder, "carousel")).text
    assert "comfyui isn&#39;t available right now" in page or "comfyui isn't available right now" in page
    assert _card(folder, "carousel").stage == "script_ok"


def test_a_failed_create_leaves_the_card(client, social, settings, monkeypatch):
    project_id, folder, made = social
    made["dan_voice"].exit_code = 2
    answer = _create(client, project_id, _card(folder, "dan_video"))
    run = _run(settings, int(answer.headers["HX-Redirect"].rsplit("/", 1)[1]))
    assert run["exit_code"] == 2 and "dan_voice failed" in run["stderr"]
    assert _card(folder, "dan_video").stage == "script_ok"


def _approve(client, project_id, folder, fmt, media=None):
    card = _card(folder, fmt)
    shown = social_create.preview(card.folder)
    return client.post(f"/projects/{project_id}/content/{card.name}/approve-content",
                       data={"seen": card.revision, "media": media if media is not None else shown["digest"]})


def test_approve_records_exactly_what_was_shown(client, social):
    project_id, folder, _ = social
    _create(client, project_id, _card(folder, "dan_video"))
    page = _approve(client, project_id, folder, "dan_video", media="old").text
    assert "changed since this page was opened" in page and _card(folder, "dan_video").stage == "created"
    _approve(client, project_id, folder, "dan_video")
    card = _card(folder, "dan_video")
    assert card.stage == "content_ok"
    approval = publish_record.last_content_approval(card.folder)
    assert approval["hashes"] == social_create.content_hashes(card.folder)
    assert set(approval["hashes"]) == {f"{card.name}.mp4", f"{card.name}-cover.jpg", "caption.txt",
                                       "post.yaml (without time)"}
    assert "Content approved in the preview" in (card.folder / "publish-record.md").read_text(encoding="utf-8")
    assert not publish_record.state(card.folder)["approvals"]               # not a Schedule approval


def test_a_pick_changes_the_slide_until_approved(client, social):
    project_id, folder, _ = social
    _create(client, project_id, _card(folder, "carousel"))
    card = _card(folder, "carousel")
    digest = social_create.preview(card.folder)["digest"]
    client.post(f"/projects/{project_id}/content/{card.name}/pick", data={"media": digest, "slide": 1, "version": 2})
    assert social_create.read_picks(card.folder) == {"1": 2}
    page = client.post(f"/projects/{project_id}/content/{card.name}/pick",
                       data={"media": digest, "slide": 1, "version": 1}).text
    assert "changed since this page was opened" in page                     # the old digest
    _approve(client, project_id, folder, "carousel")
    shown = social_create.preview(card.folder)
    page = client.post(f"/projects/{project_id}/content/{card.name}/pick",
                       data={"media": shown["digest"], "slide": 1, "version": 1}).text
    assert "isn&#39;t a made carousel" in page or "isn't a made carousel" in page


def test_schedule_needs_the_preview_approval_and_the_same_files(client, social, monkeypatch):
    project_id, folder, _ = social
    monkeypatch.setattr(core, "drive", lambda: FakeDrive())
    FakeClaude.answer = OK
    _create(client, project_id, _card(folder, "dan_video"))
    card = _card(folder, "dan_video")
    post = card.folder / "post.yaml"
    post.write_text(post.read_text(encoding="utf-8").replace("timezone:", "time: 2099-12-03T18:00:00+00:00\ntimezone:"),
                    encoding="utf-8")

    def schedule():
        row = publish_record.row(project_pages_routes.social_post.load(card.folder))
        return client.post(f"/projects/{project_id}/posts/{card.name}/schedule", data={"digest": row["digest"]})
    assert "Approve it in the preview" in schedule().text
    _approve(client, project_id, folder, "dan_video")
    (card.folder / "caption.txt").write_text("Changed after the OK\n", encoding="utf-8")
    assert "changed since you approved them" in schedule().text
    (card.folder / "caption.txt").write_bytes(b"One app, zero faces. #indiedev\n")
    answer = schedule()
    assert "HX-Redirect" in answer.headers, answer.text


def test_changes_to_made_content_rewrite_then_make_again(client, social, settings):
    project_id, folder, made = social
    _create(client, project_id, _card(folder, "dan_video"))
    card = _card(folder, "dan_video")
    client.post(f"/projects/{project_id}/content/{card.name}/changes",
                data={"seen": card.revision, "note": "Shorter line 2"})
    assert "Shorter line 2" in FakeClaude.seen[-1]["brief"]
    with closing(connect(settings.db_path)) as conn:
        notes = [r["stderr"] for r in conn.execute("SELECT unpack(stderr) AS stderr FROM run_texts ORDER BY run_id")]
    assert len(made["dan_voice"].seen) == 2, notes
    assert made["dan_voice"].seen[-1].endswith("lines=2")                  # only the changed take
    card = _card(folder, "dan_video")
    assert card.stage == "created" and card.history[-1]["event"] == "made again"
    script = yaml.safe_load((card.folder / "script.yaml").read_text(encoding="utf-8"))
    assert script["lines"][1]["text"] == "So here is the app, shorter."


def test_a_rewrite_whose_remake_fails_cannot_be_approved(client, social, settings):
    project_id, folder, made = social
    _create(client, project_id, _card(folder, "dan_video"))
    made["dan_video"].make, made["dan_video"].exit_code = None, 5
    card = _card(folder, "dan_video")
    client.post(f"/projects/{project_id}/content/{card.name}/changes", data={"seen": card.revision, "note": "x"})
    assert _card(folder, "dan_video").stage == "created"
    page = client.get(f"/projects/{project_id}").text
    assert "Make again before approving" in page
    page = _approve(client, project_id, folder, "dan_video").text
    assert "Make it again first" in page and _card(folder, "dan_video").stage == "created"


def test_the_schedule_run_refuses_files_changed_after_the_click(client, social, settings, monkeypatch):
    project_id, folder, _ = social
    monkeypatch.setattr(core, "drive", lambda: FakeDrive())
    _create(client, project_id, _card(folder, "dan_video"))
    card = _card(folder, "dan_video")
    post = card.folder / "post.yaml"
    post.write_text(post.read_text(encoding="utf-8").replace("timezone:", "time: 2099-12-03T18:00:00+00:00\ntimezone:"),
                    encoding="utf-8")
    _approve(client, project_id, folder, "dan_video")
    real = publish_record.approve
    def approve_then_edit(*args):
        found = real(*args)
        (card.folder / f"{card.name}.mp4").write_bytes(b"another video")
        return found
    monkeypatch.setattr(publish_record, "approve", approve_then_edit)
    row = publish_record.row(project_pages_routes.social_post.load(card.folder))
    answer = client.post(f"/projects/{project_id}/posts/{card.name}/schedule", data={"digest": row["digest"]})
    run = _run(settings, int(answer.headers["HX-Redirect"].rsplit("/", 1)[1]))
    assert run["exit_code"] == 1 and "nothing was sent" in run["stderr"]
    assert FakeClaude.seen == [] and not publish_record.scheduled(card.folder)


def test_changed_approved_content_can_be_approved_again(client, social):
    project_id, folder, _ = social
    _create(client, project_id, _card(folder, "carousel"))
    _approve(client, project_id, folder, "carousel")
    card = _card(folder, "carousel")
    assert "approve it again" not in client.get(f"/projects/{project_id}").text
    page = _approve(client, project_id, folder, "carousel").text                 # nothing changed: refused
    assert len(publish_record.state(card.folder)["content_approvals"]) == 1
    (card.folder / "caption.txt").write_bytes(b"A better caption.\n")
    assert "approve it again" in client.get(f"/projects/{project_id}").text
    _approve(client, project_id, folder, "carousel")
    assert len(publish_record.state(card.folder)["content_approvals"]) == 2
    assert social_routes._content_refusal(card.folder) == ""


def test_an_unreadable_file_at_the_schedule_check_fails_the_run_not_the_project(client, social, settings, monkeypatch):
    project_id, folder, _ = social
    monkeypatch.setattr(core, "drive", lambda: FakeDrive())
    _create(client, project_id, _card(folder, "dan_video"))
    card = _card(folder, "dan_video")
    post = card.folder / "post.yaml"
    post.write_text(post.read_text(encoding="utf-8").replace("timezone:", "time: 2099-12-03T18:00:00+00:00\ntimezone:"),
                    encoding="utf-8")
    _approve(client, project_id, folder, "dan_video")
    real, approve, clicked = project_pages_routes.social_post.fingerprint, publish_record.approve, []
    def unreadable_in_the_job(package):
        if clicked:
            raise PermissionError("locked")
        return real(package)
    def approve_then_lock(*args):
        found = approve(*args)
        clicked.append(1)                       # from here on: the job's own check
        return found
    monkeypatch.setattr(project_pages_routes.social_post, "fingerprint", unreadable_in_the_job)
    monkeypatch.setattr(publish_record, "approve", approve_then_lock)
    row = publish_record.row(project_pages_routes.social_post.load(card.folder))
    answer = client.post(f"/projects/{project_id}/posts/{card.name}/schedule", data={"digest": row["digest"]})
    run = _run(settings, int(answer.headers["HX-Redirect"].rsplit("/", 1)[1]))
    assert run["exit_code"] == 1 and "locked; nothing was sent" in run["stderr"]
    with closing(connect(settings.db_path)) as conn:
        assert not core.busy(conn, project_id)


def test_the_board_approval_is_checked_on_the_same_copy(client, social, settings, monkeypatch):
    """Both approvals are checked against the job's copy, not the live folder."""
    project_id, folder, _ = social
    monkeypatch.setattr(core, "drive", lambda: FakeDrive())
    FakeClaude.answer = OK
    _create(client, project_id, _card(folder, "dan_video"))
    card = _card(folder, "dan_video")
    post = card.folder / "post.yaml"
    post.write_text(post.read_text(encoding="utf-8").replace("timezone:", "time: 2099-12-03T18:00:00+00:00\ntimezone:"),
                    encoding="utf-8")
    _approve(client, project_id, folder, "dan_video")
    seen = []
    real = social_create.content_hashes
    monkeypatch.setattr(social_create, "content_hashes", lambda where: seen.append(Path(where)) or real(where))
    row = publish_record.row(project_pages_routes.social_post.load(card.folder))
    client.post(f"/projects/{project_id}/posts/{card.name}/schedule", data={"digest": row["digest"]})
    assert seen and not str(seen[-1]).startswith(str(folder))           # the job's check read the copy
    assert publish_record.scheduled(card.folder)
    sent = {n for made in publish_record.scheduled(card.folder) for n in made["networks"]}
    everything = set(social_post.load(card.folder).networks) <= sent
    assert social_content.load(card.folder).stage == ("scheduled" if everything else "content_ok")
