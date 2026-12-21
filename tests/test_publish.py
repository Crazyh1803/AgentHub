"""The Publish panel and the schedule run on social projects (S3 steps M3, M4)."""

import json
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app import main, publish_record, social_post, social_schedule
from app import phone_view
from app import core
from app.routes import social as social_routes
from app.adapters.base import RunResult
from app.db import connect
from app.gdrive import DriveError

from tests.test_social_post import POST_YAML

NAME = "2026-12-03-four-wishes"
OK = ('Done.\n'
      'METRICOOL: {"networks": ["instagram", "facebook"], "id": 11, "uuid": "-11", "plannerUrl": "https://planner/11"}\n'
      'METRICOOL: {"networks": ["tiktok"], "id": 12, "uuid": "-12"}\n')


class FakeDrive:
    def __init__(self):
        self.fail, self.shared = False, []

    def status(self):
        return "connected"

    def share_file(self, path):
        if self.fail:
            raise DriveError("quota exceeded")
        self.shared.append(path.name)
        return f"https://drive/{path.name}"


class FakeClaude:
    """Stands in for `claude -p` with the Metricool connector."""
    name = "claude_code"
    run_timeout_s = 60
    model = None
    run_args = ["-p"]
    answer = ""
    seen: list = []

    def run(self, brief, workdir):
        type(self).seen.append({"brief": brief, "args": self.run_args, "model": self.model,
                                "env": getattr(self, "env", None)})
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1,
                         exit_code=0, stdout=self.answer, stderr="")


@pytest.fixture
def fakes(monkeypatch):
    drive = FakeDrive()
    monkeypatch.setattr(core, "drive", lambda: drive)
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeClaude()})
    monkeypatch.setattr(core, "health", {"claude_code": True})
    FakeClaude.seen, FakeClaude.answer = [], OK
    return drive


@pytest.fixture
def social(client, settings, fakes):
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


def _schedule(client, project_id, folder):
    return client.post(f"/projects/{project_id}/posts/{NAME}/schedule", data={"digest": _digest(folder)})


def test_the_panel_shows_each_post_with_its_captions_and_schedule(client, social):
    project_id, folder = social
    page = client.get(f"/projects/{project_id}").text
    assert 'id="publish"' in page and NAME in page
    assert "Four wishes on TikTok" in page and "title: Four wishes" in page
    assert f"/play/posts/{NAME}/final.mp4" in page
    assert "Not approved yet" in page and ">Schedule</button>" in page


def test_schedule_approves_shares_on_drive_runs_and_records(client, social, fakes):
    project_id, folder = social
    (folder / "publish-record.md").write_bytes(b"# Record\r\n\r\nPlanned.")
    hashes = social_post.fingerprint(social_post.load(folder))
    answer = _schedule(client, project_id, folder)
    assert answer.headers["HX-Redirect"].startswith("/runs/")

    assert fakes.shared == ["final.mp4", "cover.jpg"]
    [run] = FakeClaude.seen
    assert run["env"] == {"MCP_CONNECTION_NONBLOCKING": "0"}
    assert run["model"] == "haiku" and "--permission-mode" in run["args"]
    assert "mcp__claude_ai_Metricool_Social_Media_Management__createScheduledPost" in ",".join(run["args"])
    assert "https://drive/final.mp4" in run["brief"] and '"blogId": "7607067"' in run["brief"]

    state = publish_record.state(folder)
    assert state["approvals"][0]["hashes"] == hashes
    assert [p["uuid"] for p in state["posts"]] == ["-11", "-12"]
    record = (folder / "publish-record.md").read_bytes()
    assert record.startswith(b"# Record\r\n\r\nPlanned.\r\n\r\n## Approved in the hub, ")
    assert b"- instagram, facebook at 2099-12-03T17:00:00+01:00\r\n" in record
    assert b"- tiktok: scheduled, id 12, uuid -12\r\n" in record
    assert b"\n" not in record.replace(b"\r\n", b"")      # no bare LF mixed in

    page = client.get(f"/projects/{project_id}").text
    assert "uuid -11" in page and ">Schedule</button>" not in page


def test_after_a_partial_failure_only_the_rest_is_sent(client, social):
    project_id, folder = social
    FakeClaude.answer = ('METRICOOL: {"networks": ["instagram", "facebook"], "id": 11, "uuid": "-11"}\n'
                         'ERROR: {"networks": ["tiktok"], "message": "TikTok title is required"}\n')
    _schedule(client, project_id, folder)
    assert b"tiktok: error: TikTok title is required" in (folder / "publish-record.md").read_bytes()
    assert "uuid -11" in client.get(f"/projects/{project_id}").text

    FakeClaude.answer = 'DUPLICATE: {"networks": ["tiktok"], "id": 12, "uuid": "-12"}\n'
    _schedule(client, project_id, folder)
    second = FakeClaude.seen[-1]["brief"]
    assert "### Post 1: tiktok" in second and "instagram" not in second.split("## 2.")[1]
    assert publish_record.state(folder)["posts"][-1]["found_in_queue"] is True


def test_a_drive_failure_stops_before_metricool(client, social, fakes):
    project_id, folder = social
    fakes.fail = True
    run_url = _schedule(client, project_id, folder).headers["HX-Redirect"]
    assert FakeClaude.seen == []
    assert "quota exceeded" in client.get(f"{run_url}/record").text
    assert publish_record.scheduled(folder) == []


def test_schedule_refuses_changed_files_problems_and_a_scheduled_post(client, social, monkeypatch):
    project_id, folder = social
    url = f"/projects/{project_id}/posts/{NAME}/schedule"
    stale = _digest(folder)
    (folder / "shared.txt").write_text("New caption", encoding="utf-8")
    assert "files changed" in client.post(url, data={"digest": stale}).text

    (folder / "tiktok.txt").write_text("", encoding="utf-8")
    assert "Fix the problems first" in client.post(url, data={"digest": _digest(folder)}).text
    (folder / "tiktok.txt").write_text("Back", encoding="utf-8")

    monkeypatch.setattr(core, "health", {"claude_code": False})
    assert "only it has the Metricool connector" in client.post(url, data={"digest": _digest(folder)}).text
    monkeypatch.setattr(core, "health", {"claude_code": True})

    (folder / "metricool.json").write_text(json.dumps({"posts": [
        {"networks": ["instagram", "facebook"], "uuid": "-1"}, {"networks": ["tiktok"], "uuid": "-2"}]}),
        encoding="utf-8")
    answer = client.post(url, data={"digest": _digest(folder)}).text
    assert "already in Metricool" in answer and "uuid -1" in answer
    assert ">Schedule</button>" not in answer
    assert publish_record.state(folder)["approvals"] == []
    assert not (folder / "publish-record.md").exists()
    assert FakeClaude.seen == []


def test_only_social_projects_have_the_panel(client, social):
    client.post("/projects", data={"name": "Farm", "type": "game"})
    project_id, _ = social
    other = project_id + 1
    assert 'id="publish"' not in client.get(f"/projects/{other}").text
    assert client.post(f"/projects/{other}/posts/{NAME}/schedule", data={"digest": "x"}).status_code == 404
    assert client.post(f"/projects/{project_id}/posts/nope/schedule", data={"digest": "x"}).status_code == 404


def test_state_survives_a_broken_file(tmp_path):
    (tmp_path / "metricool.json").write_text("{not json", encoding="utf-8")
    assert publish_record.state(tmp_path) == {"approvals": [], "posts": [], "content_approvals": [], "results": []}
    assert publish_record.scheduled(tmp_path) == []


def test_results_read_only_well_formed_lines():
    found = social_schedule.results(
        'Checked the queue.\n`METRICOOL: {"networks": ["tiktok"], "id": 1, "uuid": "-1"}`\n'
        'METRICOOL: not json\nNOTE: {"networks": []}\nERROR: {"message": "x"}\n')
    assert [(f["kind"], f["networks"]) for f in found] == [("METRICOOL", ["tiktok"]), ("ERROR", [])]


def test_brief_checks_the_day_and_passes_info_as_a_string(tmp_path):
    folder = tmp_path / "posts" / NAME
    folder.mkdir(parents=True)
    (folder / "post.yaml").write_text(POST_YAML, encoding="utf-8")
    for name, text in {"shared.txt": "Hi", "tiktok.txt": "Tok"}.items():
        (folder / name).write_text(text, encoding="utf-8")
    package = social_post.load(folder)
    posts = social_post.metricool_posts(package, {"final.mp4": "https://v", "cover.jpg": "https://c"})
    text = social_schedule.brief(NAME, posts, social_schedule.Config(brand_id="42"))
    assert '"fromDate": "2026-12-03T00:00:00+01:00"' in text and '"timezone": "Europe/Berlin"' in text
    assert '"info": "{\\"draft\\": false' in text and "### Post 2: tiktok" in text
    assert social_schedule.pending(posts, [{"networks": ["tiktok"], "uuid": "1"}]) == posts[:1]


def test_schedule_refuses_a_post_dropped_on_the_board(client, social):
    project_id, folder = social
    (folder / "content.yaml").write_text("stage: dropped\nformat: dan_video\nhistory:\n"
                                         "- {at: x, event: dropped, from: content_ok, to: dropped}\n",
                                         encoding="utf-8")
    page = _schedule(client, project_id, folder).text
    assert "dropped on the Content board" in page
    assert not publish_record.state(folder)["approvals"]


def test_an_edit_during_the_upload_is_never_sent(client, social, monkeypatch):
    """Drive and Metricool get the copy checked against the approval, never the live files."""
    project_id, folder = social

    class EditingDrive(FakeDrive):
        def __init__(self):
            super().__init__()
            self.bytes = {}

        def share_file(self, path):
            if not self.bytes:                      # Dan (or anything) edits the folder mid-upload
                (folder / "final.mp4").write_bytes(b"a different video")
                (folder / "shared.txt").write_text("Edited after the click\n", encoding="utf-8")
            self.bytes[path.name] = path.read_bytes()
            assert folder not in path.parents       # never the project's own file
            return super().share_file(path)
    drive = EditingDrive()
    monkeypatch.setattr(core, "drive", lambda: drive)
    _schedule(client, project_id, folder)
    assert drive.bytes["final.mp4"] == b"video"
    brief = FakeClaude.seen[-1]["brief"]
    assert "Four wishes #apps" in brief and "Edited after the click" not in brief


def test_a_snapshot_leaves_out_what_fingerprint_leaves_out(tmp_path):
    (tmp_path / "post.yaml").write_text("media: [a.jpg]\nnetworks: {instagram: {type: STORY, caption: gone.txt}}\n",
                                        encoding="utf-8")
    (tmp_path / "a.jpg").write_bytes(b"jpg")
    copy_of = social_post.snapshot(social_post.load(tmp_path), tmp_path / "copy")
    assert social_post.fingerprint(copy_of) == social_post.fingerprint(social_post.load(tmp_path))


def test_the_job_uses_this_clicks_approval(client, social, monkeypatch):
    """A later approval record can't stand in for the one this click made."""
    project_id, folder = social
    real = publish_record.approve
    def approve_then_replace(*args):
        found = real(*args)
        (folder / "final.mp4").write_bytes(b"swapped")
        real(folder, social_post.fingerprint(social_post.load(folder)), [], datetime.now(timezone.utc))
        return found
    monkeypatch.setattr(publish_record, "approve", approve_then_replace)
    _schedule(client, project_id, folder)
    assert FakeClaude.seen == [] and not publish_record.scheduled(folder)


def test_no_temporary_folder_fails_the_run_not_the_project(client, social, settings, monkeypatch):
    project_id, folder = social
    def no_temp(*args, **kwargs):
        raise OSError("no space for a temporary folder")
    monkeypatch.setattr(social_routes.tempfile, "TemporaryDirectory", no_temp)
    answer = _schedule(client, project_id, folder)
    run_id = int(answer.headers["HX-Redirect"].rsplit("/", 1)[1])
    with closing(connect(settings.db_path)) as conn:
        run = phone_view.get_run(conn, run_id)
        assert run["finished_at"] and "no space for a temporary folder" in run["stderr"]
        assert not core.busy(conn, project_id)
    assert FakeClaude.seen == []
