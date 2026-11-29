from datetime import datetime, timedelta, timezone

from app import limits

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def test_spots_the_clis_out_of_usage_replies():
    assert limits.hit_limit(1, "You've hit your 5-hour limit · resets 2:40pm · out of usage credits\n")
    assert limits.hit_limit(1, "", "ERROR: You've reached your usage limit. Try again later.")
    assert limits.hit_limit(1, "RESOURCE_EXHAUSTED: quota exceeded for model")


def test_ignores_success_and_ordinary_failures():
    assert not limits.hit_limit(0, "You've hit your 5-hour limit")      # it ran fine
    assert not limits.hit_limit(1, "SyntaxError: invalid syntax", None)
    assert not limits.hit_limit(1, None, None)


def test_an_agent_rests_until_its_time_is_up():
    limits.clear()
    until = limits.rest("claude_code", 60, now=NOW)
    assert until == NOW + timedelta(minutes=60)
    assert limits.resting(NOW + timedelta(minutes=59)) == {"claude_code": until}
    assert limits.resting(NOW + timedelta(minutes=60)) == {}
