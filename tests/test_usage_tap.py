"""The status-line tap: saves rate_limits, prints a short line, never fails."""

import io
import json

from app.usage_tap import main


def test_tap_saves_rate_limits_and_prints_the_status_line(tmp_path):
    target = tmp_path / "sub" / "snap.json"
    blob = {"model": {"id": "x"}, "rate_limits": {
        "five_hour": {"used_percentage": 34.4, "resets_at": 1}, "seven_day": {"used_percentage": 12}}}
    line = main(["tap", str(target)], io.StringIO(json.dumps(blob)))
    assert line == "5h 34% | 7d 12%"
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["rate_limits"] == blob["rate_limits"]
    assert saved["fields"] == ["model", "rate_limits"] and saved["saved_at"]
    assert list(target.parent.iterdir()) == [target]       # no temp files left


def test_tap_without_rate_limits_still_saves_the_field_list(tmp_path):
    target = tmp_path / "snap.json"
    assert main(["tap", str(target)], io.StringIO('{"model": {}}')) == "5h ? | 7d ?"
    assert json.loads(target.read_text(encoding="utf-8"))["fields"] == ["model"]


def test_tap_never_raises_on_bad_input(tmp_path):
    target = tmp_path / "snap.json"
    assert main(["tap", str(target)], io.StringIO("not json")).startswith("usage tap:")
    assert main(["tap", str(target)], io.StringIO("[1]")) == "usage tap: no data"
    assert not target.exists()
