"""Posting times and the month's count (social pipeline SP6), with a fixed clock."""

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from app import publish_record, social_content, social_slots
from app.social_scripts import parse, write_new
from app.social_slots import SlotError, best_times, free, local, month, upcoming
from tests.test_social_scripts import ANSWER

MONDAY = datetime(2026, 12, 21, 9, 0)


def test_upcoming_dates_each_slot_soonest_first():
    found = upcoming(["thu 18:00", "tue 18:00", "bad"], MONDAY, weeks=1)
    assert [f"{t:%a %d %H:%M}" for t in found] == ["Tue 22 18:00", "Thu 24 18:00", "Tue 29 18:00", "Thu 31 18:00"]
    assert all(t.tzinfo is not None for t in found)


def test_a_slot_too_soon_is_skipped():
    found = upcoming(["mon 09:15"], MONDAY, weeks=1)
    assert [f"{t:%d %H:%M}" for t in found] == ["28 09:15"]


def test_free_leaves_out_taken_times():
    taken = {local(datetime(2026, 12, 22, 18, 0))}
    assert [f"{t:%d}" for t in free(["tue 18:00"], MONDAY, taken, 2)] == ["29", "05"]


def test_parse_takes_a_slot_or_a_typed_time_and_refuses_the_past():
    assert social_slots.parse("2026-12-22T18:00:00+00:00", MONDAY).utcoffset() == timedelta(0)
    typed = social_slots.parse("2026-12-23T07:30", MONDAY)
    assert typed.tzinfo is not None and f"{typed:%H:%M}" == "07:30"
    with pytest.raises(SlotError, match="too soon"):
        social_slots.parse("2026-12-21T09:10", MONDAY)
    with pytest.raises(SlotError, match="not a date"):
        social_slots.parse("next tuesday", MONDAY)


def test_best_times_read_only_their_section():
    brief = ("# Trends\n## What worked for Dan\n- Mon 09:00 was bad\n## Best times\n"
             "- instagram: Tue 18:00, thursday 7:30\n- tiktok: tue 18:00, sat 11:00\n## Trending now\n- fri 10:00\n")
    assert best_times(brief) == ["tue 18:00", "thu 07:30", "sat 11:00"]
    assert best_times("# Trends\nno section\n") == []


def _made(project, fmt="carousel"):
    draft = next(d for d in parse(ANSWER)[0] if d.format == fmt)
    card = social_content.load(write_new(project, draft, date(2026, 12, 21), "notes/trends/x.md", 1))
    (card.folder / "post.yaml").write_text("timezone: Europe/London\nmedia: [a.jpg]\nnetworks:\n"
                                           "  instagram: {caption: caption.txt}\n  tiktok: {caption: caption.txt, title: T}\n",
                                           encoding="utf-8")
    (card.folder / "a.jpg").write_bytes(b"jpg")
    return card


def test_set_time_writes_post_yaml_and_the_slot(tmp_path):
    card = _made(tmp_path)
    when = local(datetime(2026, 12, 22, 18, 0))
    social_content.save(social_slots.set_time(card, when))
    data = yaml.safe_load((card.folder / "post.yaml").read_text(encoding="utf-8"))
    assert datetime.fromisoformat(str(data["time"])) == when and data["timezone"] == "Europe/London"
    assert social_content.load(card.folder).slot == when.isoformat(timespec="seconds")
    assert social_slots.taken(tmp_path) == {when}
    assert social_slots.taken(tmp_path, but=card.name) == set()


def test_set_time_needs_a_post_yaml(tmp_path):
    card = _made(tmp_path)
    (card.folder / "post.yaml").unlink()
    with pytest.raises(SlotError, match="no post.yaml"):
        social_slots.set_time(card, local(MONDAY + timedelta(days=1)))


def test_month_counts_sent_and_planned_but_not_dropped_or_other_months(tmp_path):
    december = [_made(tmp_path) for _ in range(3)]
    for i, card in enumerate(december):
        social_content.save(social_slots.set_time(card, local(datetime(2026, 12, 22 + i, 18, 0))))
    data = publish_record.state(december[0].folder)
    data["posts"] = [{"networks": ["instagram"], "uuid": "-1"}, {"networks": ["tiktok"], "uuid": "-2"}]
    publish_record._save_state(december[0].folder, data)
    social_content.save(social_content.move(social_content.load(december[2].folder), "dropped", "dropped"))
    january = _made(tmp_path)
    social_content.save(social_slots.set_time(january, local(datetime(2027, 1, 5, 18, 0))))
    assert month(tmp_path, MONDAY, 3) == {"sent": 2, "planned": 1, "limit": 3, "over": False}
    assert month(tmp_path, MONDAY, 2)["over"]


def test_load_limit_defaults_to_twenty(tmp_path):
    path = tmp_path / "m.yaml"
    path.write_text("monthly_limit: 50\n", encoding="utf-8")
    assert social_slots.load_limit(path) == 50
    path.write_text("monthly_limit: lots\n", encoding="utf-8")
    assert social_slots.load_limit(path) == 20
    assert social_slots.load_limit(tmp_path / "missing.yaml") == 20


def test_month_counts_one_post_per_caption_and_only_what_is_left(tmp_path):
    card = _made(tmp_path)
    (card.folder / "tiktok.txt").write_text("Different words\n", encoding="utf-8")
    post = card.folder / "post.yaml"
    post.write_text(post.read_text(encoding="utf-8").replace("tiktok: {caption: caption.txt, title: T}", "tiktok: {caption: tiktok.txt, title: T}"),
                    encoding="utf-8")
    social_content.save(social_slots.set_time(social_content.load(card.folder), local(datetime(2026, 12, 22, 18, 0))))
    assert month(tmp_path, MONDAY, 20)["planned"] == 2                  # two captions: two Metricool posts
    data = publish_record.state(card.folder)
    data["posts"] = [{"networks": ["instagram"], "uuid": "-1"}]           # half sent
    publish_record._save_state(card.folder, data)
    assert month(tmp_path, MONDAY, 20) == {"sent": 1, "planned": 1, "limit": 20, "over": False}


def test_a_skipped_hour_is_never_offered_or_taken(monkeypatch):
    real = social_slots.exists
    monkeypatch.setattr(social_slots, "exists", lambda naive: not (naive.day == 22 and naive.hour == 18) and real(naive))
    assert [f"{t:%d}" for t in upcoming(["tue 18:00"], MONDAY, weeks=1)] == ["29"]
    with pytest.raises(SlotError, match="clocks skip it"):
        social_slots.parse("2026-12-22T18:00", MONDAY)


def test_apply_puts_post_yaml_back_if_the_card_cannot_be_saved(tmp_path, monkeypatch):
    card = _made(tmp_path)
    before = (card.folder / "post.yaml").read_text(encoding="utf-8")
    def broken(card):
        raise OSError("disk full")
    monkeypatch.setattr(social_content, "save", broken)
    with pytest.raises(OSError):
        social_slots.apply(card, local(datetime(2026, 12, 22, 18, 0)))
    assert (card.folder / "post.yaml").read_text(encoding="utf-8") == before


def test_month_leaves_out_posts_schedule_would_refuse(tmp_path):
    card = _made(tmp_path)
    social_content.save(social_slots.set_time(card, local(datetime(2026, 12, 22, 18, 0))))
    assert month(tmp_path, MONDAY, 20)["planned"] == 2 - 1               # one caption: one post
    (card.folder / "a.jpg").unlink()
    assert month(tmp_path, MONDAY, 20)["planned"] == 0
