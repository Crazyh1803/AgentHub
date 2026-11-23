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


def test_tap_reads_a_byte_order_mark_and_utf8(tmp_path):
    class Pipe:                       # what Windows hands the script
        buffer = io.BytesIO('﻿{"cwd": "C:/Fußball", "rate_limits": {"five_hour": {"used_percentage": 5}}}'.encode("utf-8"))
    target = tmp_path / "snap.json"
    assert main(["tap", str(target)], Pipe) == "5h 5% | 7d ?"


def test_tap_never_raises_and_records_why_it_failed(tmp_path):
    target = tmp_path / "snap.json"
    assert main(["tap", str(target)], io.StringIO("not json")).startswith("usage tap: JSONDecodeError")
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["rate_limits"] is None and saved["error"].startswith("JSONDecodeError")
    assert main(["tap", str(target)], io.StringIO("[1]")) == "usage tap: ValueError"


def test_a_failure_keeps_the_last_good_reading(tmp_path):
    target = tmp_path / "snap.json"
    main(["tap", str(target)], io.StringIO('{"rate_limits": {"five_hour": {"used_percentage": 40}}}'))
    main(["tap", str(target)], io.StringIO("garbage"))
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["rate_limits"]["five_hour"]["used_percentage"] == 40
    assert saved["error"].startswith("JSONDecodeError")
