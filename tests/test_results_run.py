"""The results run: the timer, the button and the card (social pipeline SP7), with a fake clock and agent."""

import json
import subprocess
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from app import main, publish_record, social_content, social_results
from app.routes import project_pages as project_pages_routes
from app import engine
from app import core
from app.routes import social as social_routes
from app.db import connect
from tests.test_calendar_timer import MONDAY, Answers, _turn_on, in_place, social  # noqa: F401 (fixture)
from tests.test_social_results import CAPTION, NAME, post


class Reads(Answers):
    """A results answer for the results brief, else the trend brief or scripts."""
    reply = ""

    def run(self, brief, workdir):
        result = super().run(brief, workdir)
        if brief.startswith("# Read the results"):
            result = result.__class__(**{**result.__dict__, "stdout": type(self).reply})
        return result


def reply(out, text=CAPTION):
    row = {"post": NAME, "network": "instagram", "text": text, "published": out.isoformat(),
           "url": "https://www.instagram.com/reel/x/", "numbers": {"views": 1200, "likes": 30}}
    return f"RESULTS-START\n{json.dumps(row)}\nRESULTS-END\n"


@pytest.fixture
def sent(social, monkeypatch):      # noqa: F811
    """A post that went out 49 hours before MONDAY; the weekly runs come only on Sunday night."""
    project_id, uid, folder = social
    monkeypatch.setattr(social_results, "load_config", lambda: social_results.Config(brand_id="42"))
    core.adapters["claude_code"] = Reads()
    social_routes._results_errors.clear()
    Reads.seen, Reads.exit_code = [], 0
    out = (MONDAY - timedelta(hours=49)).astimezone()
    post_folder = post(folder, NAME, out=out, networks=("instagram",))
    Reads.reply = reply(out)
    _turn_on(folder, day="sun", time="23:59")
    subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
    subprocess.run(["git", "commit", "-qm", "post"], cwd=folder, check=True)
    return project_id, uid, folder, post_folder, out


def _titles(settings):
    with closing(connect(settings.db_path)) as conn:
        return [r["title"] for r in conn.execute("SELECT t.title FROM runs r JOIN tasks t ON t.id = r.task_id ORDER BY r.id")]


def _checks(post_folder):
    return [r["check"] for r in publish_record.state(post_folder)["results"]]


def _set_clock(monkeypatch, moment):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment
    monkeypatch.setattr(main, "datetime", Clock)
    monkeypatch.setattr(social_routes, "datetime", Clock)     # the board reads it there


def test_no_results_run_while_the_timeline_is_off(sent):
    _, _, folder, post_folder, _ = sent
    (folder / "calendar.yaml").unlink()
    assert social_routes._calendar_tick(MONDAY, in_place) == []
    assert Reads.seen == [] and _checks(post_folder) == []


def test_results_first_and_once_then_the_weeks_brief_reads_them(sent, settings, client):
    project_id, _, folder, post_folder, _ = sent
    _turn_on(folder, count=1, formats=["carousel"])                     # Monday 07:00: due as well
    assert len(social_routes._calendar_tick(MONDAY, in_place)) == 1
    assert _titles(settings) == ["Results check 2026-12-21"]
    assert Reads.seen[0]["env"] == {"MCP_CONNECTION_NONBLOCKING": "0"} and Reads.seen[0]["model"] == "sonnet"
    assert "| instagram | 1200 | - | 30 |" in (post_folder / "results.md").read_text(encoding="utf-8")
    card = social_content.load(post_folder)
    assert card.stage == "published" and card.history[-1]["event"] == "published"
    log = subprocess.run(["git", "log", "-1", "--name-only", "--format=%s"], cwd=folder,
                         capture_output=True, text=True).stdout
    assert log.startswith("hub: results of 1 post(s)")
    assert f"posts/{NAME}/results.md" in log and f"posts/{NAME}/content.yaml" in log

    social_routes._calendar_tick(MONDAY + timedelta(minutes=1), in_place)
    assert _titles(settings)[1].startswith("Trend brief")
    trend = next(s["brief"] for s in Reads.seen if s["brief"].startswith("# Trend brief"))
    assert "Sleepy sloth" in trend and "1,200 views" in trend
    count = len(_titles(settings))
    social_routes._calendar_tick(MONDAY + timedelta(minutes=2), in_place)
    assert len(_titles(settings)) == count                              # never the same check twice
    page = client.get(f"/projects/{project_id}").text
    assert "After 48 hours" in page and "1,200 views, 30 likes" in page
    assert 'href="https://www.instagram.com/reel/x/"' in page


def test_each_check_runs_once_at_its_time(sent):
    _, _, folder, post_folder, _ = sent
    social_routes._calendar_tick(MONDAY, in_place)
    social_routes._calendar_tick(MONDAY + timedelta(days=5, hours=1), in_place)  # over 7 days after the post
    assert _checks(post_folder) == ["48h", "7d"]


def test_after_a_long_time_off_only_the_7_day_check_runs(sent):
    _, _, _, post_folder, _ = sent
    social_routes._calendar_tick(MONDAY + timedelta(days=5, hours=1), in_place)
    assert _checks(post_folder) == ["7d"]


@pytest.mark.parametrize("bad", ["no markers", "wrong row"])
def test_a_bad_answer_is_not_repeated_by_the_timer_but_dan_can(sent, client, monkeypatch, bad):
    project_id, _, _, post_folder, out = sent
    Reads.reply = "I could not read them." if bad == "no markers" else reply(out, "Some other post of mine, not this one")
    social_routes._calendar_tick(MONDAY, in_place)
    assert social_routes._calendar_tick(MONDAY + timedelta(minutes=1), in_place) == []
    assert len(Reads.seen) == 1 and social_content.load(post_folder).stage == "scheduled"
    _set_clock(monkeypatch, MONDAY)
    assert ">Read results</button>" in client.get(f"/projects/{project_id}").text
    Reads.reply = reply(out)
    assert client.post(f"/projects/{project_id}/results").headers["HX-Redirect"].startswith("/runs/")
    assert social_content.load(post_folder).stage == "published"
    page = client.post(f"/projects/{project_id}/results").text
    assert "No post has results to read now." in page and ">Read results</button>" not in page


def test_a_failed_run_keeps_what_was_there(sent, settings):
    project_id, _, _, post_folder, _ = sent
    social_routes._calendar_tick(MONDAY, in_place)
    before = (post_folder / "results.md").read_bytes()
    Reads.exit_code = 1
    social_routes._calendar_tick(MONDAY + timedelta(days=5, hours=1), in_place)
    assert (post_folder / "results.md").read_bytes() == before
    assert _checks(post_folder) == ["48h", "7d"]
    with closing(connect(settings.db_path)) as conn:
        assert not core.busy(conn, project_id)


def test_a_start_that_fails_is_shown_and_tried_again(sent, settings, client):
    project_id, uid, _, _, _ = sent

    def no_thread(job, *args):
        raise RuntimeError("no new thread")
    assert social_routes._calendar_tick(MONDAY, no_thread) == []
    page = client.get(f"/projects/{project_id}").text
    assert "Results couldn't be read" in page and "no new thread" in page
    with closing(connect(settings.db_path)) as conn:
        assert not core.busy(conn, project_id)
    assert len(social_routes._calendar_tick(MONDAY, in_place)) == 1 and uid not in social_routes._results_errors


def test_a_missing_agent_is_shown_and_costs_no_check(sent, monkeypatch):
    _, uid, _, post_folder, _ = sent
    monkeypatch.setattr(core, "health", {"claude_code": False})
    assert social_routes._calendar_tick(MONDAY, in_place) == []
    assert "isn't available" in social_routes._results_errors[uid] and _checks(post_folder) == []


def test_a_busy_project_is_tried_again_without_a_word(sent, monkeypatch):
    _, uid, _, post_folder, _ = sent
    real = core.busy
    monkeypatch.setattr(core, "busy", lambda conn, project_id: True)
    assert social_routes._calendar_tick(MONDAY, in_place) == []
    assert uid not in social_routes._results_errors and _checks(post_folder) == []
    monkeypatch.setattr(core, "busy", real)
    assert len(social_routes._calendar_tick(MONDAY, in_place)) == 1


def test_a_results_run_is_never_handed_to_another_agent():
    assert engine._hub_only({"title": "Results check 2026-12-21"})


def test_a_watched_folder_is_left_alone_by_the_timer(sent, settings, client):
    project_id, _, folder, post_folder, _ = sent
    _turn_on(folder)                                                     # the weekly runs are due too
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    with closing(connect(settings.db_path)) as conn:
        conn.execute("UPDATE projects SET watch_only = 1 WHERE id = ?", (project_id,))
        conn.commit()
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    assert social_routes._calendar_tick(MONDAY, in_place) == []
    assert social_routes._results_admit(project, MONDAY, again=True)[1] == core.WATCH_ONLY_ERROR
    assert Reads.seen == [] and {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == before


def test_a_brief_that_cannot_be_made_costs_no_run_and_no_check(sent, settings, monkeypatch):
    _, uid, _, post_folder, _ = sent
    real = social_results.brief

    def broken(*args):
        raise RuntimeError("boom")
    monkeypatch.setattr(social_results, "brief", broken)
    assert social_routes._calendar_tick(MONDAY, in_place) == []
    assert "could not be prepared: boom" in social_routes._results_errors[uid]
    assert _titles(settings) == [] and _checks(post_folder) == []
    monkeypatch.setattr(social_results, "brief", real)
    assert len(social_routes._calendar_tick(MONDAY, in_place)) == 1


def test_a_partly_sent_post_keeps_its_stage_so_the_rest_can_go(sent):
    _, _, folder, post_folder, _ = sent
    post_yaml = post_folder / "post.yaml"
    text = post_yaml.read_text(encoding="utf-8")
    post_yaml.write_text(text + "  tiktok: {caption: caption.txt, title: Four wishes}\n", encoding="utf-8")
    card = post_folder / "content.yaml"
    card.write_text(card.read_text(encoding="utf-8").replace("scheduled", "content_ok"), encoding="utf-8")
    social_routes._calendar_tick(MONDAY, in_place)
    assert "| instagram | 1200 |" in (post_folder / "results.md").read_text(encoding="utf-8")
    assert social_content.load(post_folder).stage == "content_ok"
    social_routes._card_scheduled(project_pages_routes.social_post.load(post_folder), 1)
    assert social_content.load(post_folder).stage == "content_ok"
    post_yaml.write_text(text, encoding="utf-8")                        # now everything it names is sent
    social_routes._card_scheduled(project_pages_routes.social_post.load(post_folder), 1)
    assert social_content.load(post_folder).stage == "scheduled"
