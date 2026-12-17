"""The weekly timer and the timeline form (social pipeline SP4), with a fake clock."""

from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

from app import main, social_calendar, social_scripts, social_trends
from app.db import connect
from app.social_content import find
from tests.test_social_scripts import ANSWER
from tests.test_trend_run import BRIEF, FakeClaude

MONDAY = datetime(2026, 12, 21, 7, 5)        # week 52


class Answers(FakeClaude):
    """Trend brief first, then the scripts."""
    def run(self, brief, workdir):
        type(self).answer = BRIEF if "Trend brief for" in brief else ANSWER
        return super().run(brief, workdir)


def in_place(job, *args):
    job(*args)


@pytest.fixture
def social(client, settings, monkeypatch):
    monkeypatch.setattr(main, "adapters", {"claude_code": Answers()})
    monkeypatch.setattr(main, "health", {"claude_code": True})
    monkeypatch.setattr(social_trends, "load_config", lambda: social_trends.Config(brand_id="42"))
    monkeypatch.setattr(social_scripts, "load_config", lambda: social_scripts.Config())
    main._calendar_errors.clear()
    Answers.seen, Answers.exit_code = [], 0
    client.post("/projects", data={"name": "Social", "type": "social", "goal": "Indie apps"})
    with closing(connect(settings.db_path)) as conn:
        row = conn.execute("SELECT id, uid, path FROM projects WHERE type = 'social'").fetchone()
    return row["id"], row["uid"], Path(row["path"])


def _turn_on(folder, **changes):
    social_calendar.save(folder, social_calendar.Calendar(on=True, **changes))


def test_nothing_runs_while_the_timeline_is_off(social):
    assert main._calendar_tick(MONDAY, in_place) == []
    assert Answers.seen == []


def test_the_week_runs_trends_then_scripts_once(social, settings):
    project_id, uid, folder = social
    _turn_on(folder, count=1, formats=["carousel"])
    started = main._calendar_tick(MONDAY, in_place)
    assert len(started) == 1
    assert [s["brief"].splitlines()[0][:20] for s in Answers.seen] == ["# Trend brief for So", "# New scripts for So"]
    assert "Write 1 new pieces" in Answers.seen[1]["brief"] and "(carousel)" in Answers.seen[1]["brief"]
    assert [c.format for c in find(folder)] == ["carousel"]                 # the calendar's count and formats
    assert social_calendar.read_state(main._calendar_state_file()) == {uid: "2026-W52"}
    assert main._calendar_tick(datetime(2026, 12, 23, 9, 0), in_place) == []  # not twice in a week
    assert len(Answers.seen) == 2


def test_catch_up_later_in_the_week_but_not_before_the_moment(social):
    _, _, folder = social
    _turn_on(folder, day="wed", time="09:00")
    assert main._calendar_tick(datetime(2026, 12, 22, 9, 0), in_place) == []     # Tuesday: not yet
    assert len(main._calendar_tick(datetime(2026, 12, 25, 18, 0), in_place)) == 1  # Friday: catch-up


def test_a_refused_start_is_shown_and_tried_again(social, client, monkeypatch):
    project_id, uid, folder = social
    _turn_on(folder)
    monkeypatch.setattr(main, "health", {"claude_code": False})
    assert main._calendar_tick(MONDAY, in_place) == []
    assert social_calendar.read_state(main._calendar_state_file()) == {}
    page = client.get(f"/projects/{project_id}").text
    assert "This week's runs couldn't start" in page and "isn&#39;t available" in page
    monkeypatch.setattr(main, "health", {"claude_code": True})
    assert len(main._calendar_tick(MONDAY, in_place)) == 1
    assert uid not in main._calendar_errors


def test_scripts_are_skipped_when_no_brief_was_saved(social, settings):
    _, _, folder = social
    _turn_on(folder)

    class NoBrief(Answers):
        def run(self, brief, workdir):
            result = super().run(brief, workdir)
            return result.__class__(**{**result.__dict__, "stdout": "no markers"})
    main.adapters["claude_code"] = NoBrief()
    main._calendar_tick(MONDAY, in_place)
    assert len(Answers.seen) == 1 and find(folder) == []


def test_the_timeline_form_saves_and_shows(social, client):
    project_id, _, folder = social
    page = client.get(f"/projects/{project_id}").text
    assert "off: no runs start by themselves" in page and ">Save timeline</button>" in page
    page = client.post(f"/projects/{project_id}/calendar", data={
        "on": "on", "day": "thu", "time": "08:30", "count": "2", "formats": ["dan_video"],
        "slots": "fri 18:00\nsun 10:00"}).text
    calendar = social_calendar.load(folder)
    assert (calendar.on, calendar.day, calendar.time, calendar.count) == (True, "thu", "08:30", 2)
    assert calendar.formats == ["dan_video"] and calendar.slots == ["fri 18:00", "sun 10:00"]
    assert "weekly, Thu 08:30" in page and "next " in page


def test_the_timeline_form_refuses_bad_input(social, client):
    project_id, _, folder = social
    page = client.post(f"/projects/{project_id}/calendar", data={
        "day": "mon", "time": "07:00", "count": "3", "slots": "someday"}).text
    assert "Timeline not saved: formats" in page or "Timeline not saved: slot" in page
    assert not (folder / "calendar.yaml").exists()


def test_a_manual_script_run_uses_the_calendar_too(social, client):
    project_id, _, folder = social
    _turn_on(folder, count=2, formats=["dan_video"])
    (folder / "notes" / "trends").mkdir(parents=True)
    (folder / "notes" / "trends" / "2026-W52.md").write_text("# T\n", encoding="utf-8")
    client.post(f"/projects/{project_id}/scripts")
    assert "Write 2 new pieces" in Answers.seen[-1]["brief"]
    assert [c.format for c in find(folder)] == ["dan_video"]


def test_a_corrupt_week_record_holds_every_start(social, client):
    project_id, uid, folder = social
    _turn_on(folder)
    main._calendar_state_file().write_text("{broken", encoding="utf-8")
    assert main._calendar_tick(MONDAY, in_place) == []
    assert Answers.seen == [] and "fix or delete it" in main._calendar_errors[uid]
    assert "fix or delete it" in client.get(f"/projects/{project_id}").text


def test_a_failed_week_record_closes_the_run_and_tries_again(social, settings, monkeypatch):
    project_id, uid, folder = social
    _turn_on(folder)
    real = social_calendar.mark_started
    def broken(*args):
        raise OSError("disk full")
    monkeypatch.setattr(social_calendar, "mark_started", broken)
    assert main._calendar_tick(MONDAY, in_place) == []
    with closing(connect(settings.db_path)) as conn:
        run = conn.execute("SELECT finished_at, stderr FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        assert run["finished_at"] and "disk full" in run["stderr"]
        assert not main._busy(conn, project_id)
    monkeypatch.setattr(social_calendar, "mark_started", real)
    assert len(main._calendar_tick(MONDAY, in_place)) == 1


def test_the_chain_uses_the_saved_brief_and_the_same_project(social):
    project_id, uid, folder = social
    _turn_on(folder)
    (folder / "notes" / "trends").mkdir(parents=True)
    (folder / "notes" / "trends" / "2026-W53.md").write_text("# Newer by name\n", encoding="utf-8")
    main._calendar_tick(MONDAY, in_place)
    assert "notes/trends/2026-W52.md" in Answers.seen[-1]["brief"] or "Faceless demos" in Answers.seen[-1]["brief"]
    assert "Newer by name" not in Answers.seen[-1]["brief"]
    count = len(Answers.seen)
    main._chain_scripts(project_id, "some-other-uid", folder, 1, folder / "notes" / "trends" / "2026-W53.md")
    assert len(Answers.seen) == count                          # not the same project: nothing starts


def test_an_odd_count_is_refused_not_a_crash(social, client):
    project_id, _, folder = social
    _turn_on(folder, count=4)
    page = client.post(f"/projects/{project_id}/calendar", data={
        "on": "on", "day": "mon", "time": "07:00", "count": "\u00b2", "formats": ["carousel"], "slots": ""}).text
    assert "Timeline not saved: count" in page and social_calendar.load(folder).count == 4
