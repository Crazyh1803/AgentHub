"""The weekly timeline (social pipeline SP4): pure parts, with a fake clock."""

from datetime import datetime

import pytest
import yaml

from app import social_calendar
from app.social_calendar import Calendar, CalendarError, check, due, load, next_moment, save, week

MON_6 = datetime(2026, 12, 21, 6, 59)          # ISO week 52, Monday
MON_7 = datetime(2026, 12, 21, 7, 0)
WED = datetime(2026, 12, 23, 15, 0)
NEXT_MON = datetime(2026, 12, 28, 7, 0)         # week 53


def test_defaults_are_weekly_and_off(tmp_path):
    calendar = load(tmp_path)
    assert (calendar.on, calendar.day, calendar.time, calendar.count) == (False, "mon", "07:00", 3)
    assert calendar.slots == ["tue 18:00", "thu 18:00", "sat 11:00"]
    assert not due(calendar, WED, "")


def test_due_once_per_week_after_the_moment():
    calendar = Calendar(on=True)
    assert not due(calendar, MON_6, "")
    assert due(calendar, MON_7, "")
    assert not due(calendar, WED, "2026-W52")          # this week started already
    assert due(calendar, WED, "2026-W51")              # catch-up: the laptop was off on Monday
    assert due(calendar, NEXT_MON, "2026-W52")


def test_a_missed_week_is_not_made_up_twice():
    calendar = Calendar(on=True, day="fri", time="09:00")
    # Off from Friday of week 51 until Tuesday of week 53: only week 53 runs, on Friday.
    tuesday = datetime(2026, 12, 29, 10, 0)
    assert not due(calendar, tuesday, "2026-W50")
    assert due(calendar, datetime(2027, 1, 1, 9, 0), "2026-W50")


def test_next_moment():
    calendar = Calendar(on=True)
    assert next_moment(calendar, MON_6, "") == MON_7
    assert next_moment(calendar, WED, "2026-W51") == WED            # due now
    assert next_moment(calendar, WED, "2026-W52") == NEXT_MON
    assert next_moment(Calendar(), WED, "") is None


def test_week_crosses_the_new_year():
    assert week(datetime(2027, 1, 1)) == "2026-W53" and week(datetime(2027, 1, 4)) == "2027-W01"


@pytest.mark.parametrize("data, problem", [
    ([], "mapping"),
    ({"on": "yes"}, "on: true or false"),
    ({"day": "someday"}, "day: one of"),
    ({"time": "7am"}, "time: HH:MM"),
    ({"time": "24:00"}, "time: HH:MM"),
    ({"count": 0}, "count"),
    ({"count": True}, "count"),
    ({"formats": []}, "formats"),
    ({"formats": ["reel"]}, "formats"),
    ({"slots": "tue 18:00"}, "slots: a list"),
    ({"slots": ["tuesday 6pm"]}, "slot 'tuesday 6pm'"),
])
def test_check_refuses(data, problem):
    with pytest.raises(CalendarError, match=problem):
        check(data)


def test_check_tidies_days_and_slots():
    calendar = check({"on": True, "day": "Friday", "slots": ["SAT  11:00", "tue 18:00", "tue 18:00"],
                      "formats": ["carousel", "carousel"]})
    assert calendar.day == "fri" and calendar.slots == ["tue 18:00", "sat 11:00"]
    assert calendar.formats == ["carousel"]


def test_save_and_load_round_trip(tmp_path):
    save(tmp_path, Calendar(on=True, day="sun", time="20:30", count=5, formats=["carousel"], slots=["mon 08:00"]))
    calendar = load(tmp_path)
    assert (calendar.on, calendar.day, calendar.time, calendar.count, calendar.formats, calendar.slots) == (
        True, "sun", "20:30", 5, ["carousel"], ["mon 08:00"])
    assert "problems" not in yaml.safe_load((tmp_path / "calendar.yaml").read_text(encoding="utf-8"))


def test_a_broken_file_is_off_with_a_problem(tmp_path):
    (tmp_path / "calendar.yaml").write_text("on: true\nday: someday\n", encoding="utf-8")
    calendar = load(tmp_path)
    assert not calendar.on and "day: one of" in calendar.problems[0]
    assert not due(calendar, WED, "")


def test_parse_slots_and_state(tmp_path):
    assert social_calendar.parse_slots("tue 18:00, thu 18:00\nsat 11:00\n\n") == ["tue 18:00", "thu 18:00", "sat 11:00"]
    path = tmp_path / "data" / "social_calendar.json"
    assert social_calendar.read_state(path) == {}
    social_calendar.mark_started(path, "abc", "2026-W52")
    social_calendar.mark_started(path, "def", "2026-W51")
    assert social_calendar.read_state(path) == {"abc": "2026-W52", "def": "2026-W51"}
    path.write_text("[broken", encoding="utf-8")
    with pytest.raises(social_calendar.StateError):
        social_calendar.read_state(path)
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(social_calendar.StateError):
        social_calendar.read_state(path)


def test_a_hand_written_on_true_is_on(tmp_path):
    (tmp_path / "calendar.yaml").write_text("on: true\nday: tue\n", encoding="utf-8")
    calendar = load(tmp_path)
    assert calendar.on and calendar.day == "tue" and not calendar.problems
