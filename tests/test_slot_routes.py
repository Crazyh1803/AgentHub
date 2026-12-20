"""Posting times on the Content board (social pipeline SP6)."""

import subprocess
from datetime import datetime, timedelta

from app import main, publish_record, social_calendar, social_slots
from app.routes import social as social_routes
from app.social_post import load as load_post, publish_time
from tests.test_create_run import _approve, _card, _create, social  # noqa: F401 (fixture)


def test_create_gives_the_next_free_slot_and_commits_it(client, social):
    project_id, folder, _ = social
    social_calendar.save(folder, social_calendar.Calendar(slots=["tue 18:00", "sat 11:00"]))
    _create(client, project_id, _card(folder, "carousel"))
    _create(client, project_id, _card(folder, "dan_video"))
    times = [publish_time(load_post(_card(folder, f).folder)) for f in ("carousel", "dan_video")]
    expected = social_slots.free(["tue 18:00", "sat 11:00"], datetime.now(), set(), 2)
    assert times == expected                                          # the second took the next one
    card = _card(folder, "carousel")
    assert card.slot == times[0].isoformat(timespec="seconds") and "time " in card.history[-1]["note"]
    status = subprocess.run(["git", "status", "--porcelain", "posts"], cwd=folder, capture_output=True, text=True).stdout
    assert status == ""


def test_set_a_time_keeps_the_content_approval(client, social):
    project_id, folder, _ = social
    _create(client, project_id, _card(folder, "carousel"))
    _approve(client, project_id, folder, "carousel")
    card = _card(folder, "carousel")
    assert 'name="when"' in client.get(f"/projects/{project_id}").text
    when = (datetime.now() + timedelta(days=3)).replace(hour=19, minute=45, second=0, microsecond=0)
    client.post(f"/projects/{project_id}/content/{card.name}/time",
                data={"seen": card.revision, "when": when.strftime("%Y-%m-%dT%H:%M")})
    assert publish_time(load_post(card.folder)) == social_slots.local(when)
    assert social_routes._content_refusal(card.folder) == ""


def test_set_time_refuses_a_taken_time_a_stale_page_and_a_sent_post(client, social):
    project_id, folder, _ = social
    _create(client, project_id, _card(folder, "carousel"))
    _create(client, project_id, _card(folder, "dan_video"))
    other = publish_time(load_post(_card(folder, "dan_video").folder))
    card = _card(folder, "carousel")
    url = f"/projects/{project_id}/content/{card.name}/time"
    page = client.post(url, data={"seen": card.revision, "when": other.isoformat()}).text
    assert "another post already goes out" in page
    assert "changed since this page was opened" in client.post(url, data={"seen": "old", "when": other.isoformat()}).text
    later = (datetime.now() + timedelta(days=9)).strftime("%Y-%m-%dT%H:%M")
    data = publish_record.state(card.folder)
    data["approvals"] = [{"at": "x", "hashes": {}}]                     # a send that stopped before Metricool
    publish_record.save_state(card.folder, data)
    client.post(url, data={"seen": card.revision, "when": later})
    assert f"{publish_time(load_post(card.folder)):%Y-%m-%dT%H:%M}" == later
    card = _card(folder, "carousel")
    data["posts"] = [{"networks": ["instagram"], "uuid": "-1"}]
    publish_record.save_state(card.folder, data)
    assert "change its time there" in client.post(url, data={"seen": card.revision, "when": later}).text


def test_best_times_from_the_brief_become_the_slots(client, social):
    project_id, folder, _ = social
    trends = folder / "notes" / "trends"
    trends.mkdir(parents=True, exist_ok=True)
    (trends / "2026-W52.md").write_text("# Trends\n## Best times\n- instagram: wed 19:00, fri 12:30\n", encoding="utf-8")
    page = client.get(f"/projects/{project_id}").text
    assert "Best times in the newest brief: wed 19:00, fri 12:30" in page and "Use these as slots" in page
    client.post(f"/projects/{project_id}/calendar/best-times")
    assert social_calendar.load(folder).slots == ["wed 19:00", "fri 12:30"]


def test_the_board_counts_the_month(client, social):
    project_id, folder, _ = social
    page = client.get(f"/projects/{project_id}").text
    assert "This month: 0 in Metricool of 20" in page


def test_restoring_a_card_whose_time_was_taken_clears_it(client, social):
    project_id, folder, _ = social
    _create(client, project_id, _card(folder, "carousel"))
    card = _card(folder, "carousel")
    when = publish_time(load_post(card.folder))
    client.post(f"/projects/{project_id}/content/{card.name}/drop", data={"seen": card.revision})
    _create(client, project_id, _card(folder, "dan_video"))
    assert publish_time(load_post(_card(folder, "dan_video").folder)) == when    # the freed slot was taken
    card = _card(folder, "carousel")
    page = client.post(f"/projects/{project_id}/content/{card.name}/restore", data={"seen": card.revision}).text
    assert "another post took its time" in page
    assert publish_time(load_post(card.folder)) is None and _card(folder, "carousel").slot == ""
