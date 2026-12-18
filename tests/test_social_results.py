"""Results back in (social pipeline SP7): what is due, the checks on the answer, results.md."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from app import publish_record, social_results, social_trends
from app.social_results import Config, current_check, due, extract, has_numbers, parse, record, rows, summary

OUT = datetime(2026, 12, 21, 18, 0, tzinfo=timezone(timedelta(hours=1)))
CAPTION = "Four wishes, one tiny app, and a very sleepy sloth #indiedev"
NAME = "2026-12-21-wishes"


def post(project, name=NAME, out=OUT, networks=("instagram", "tiktok"), sent=True):
    folder = project / "posts" / name
    folder.mkdir(parents=True)
    (folder / "caption.txt").write_text(CAPTION + "\n", encoding="utf-8")
    lines = [f"  {n}: {{type: REEL, caption: caption.txt, title: Four wishes}}" for n in networks]
    (folder / "post.yaml").write_text(f"time: '{out.isoformat()}'\ntimezone: Europe/Berlin\nmedia: [a.mp4]\nnetworks:\n"
                                      + "\n".join(lines) + "\n", encoding="utf-8")
    (folder / "content.yaml").write_text("stage: scheduled\nformat: dan_video\ntitle: Sleepy sloth\n", encoding="utf-8")
    if sent:
        data = publish_record.state(folder)
        data["posts"] = [{"networks": list(networks), "uuid": "-1"}]
        publish_record.save_state(folder, data)
    return folder


def line(network="instagram", **changes):
    data = {"post": NAME, "network": network, "text": CAPTION[:50], "published": "2026-12-21T17:00:40Z",
            "url": "https://www.instagram.com/reel/x/", "numbers": {"views": 1200, "likes": 30, "saves": None}}
    return json.dumps(data | changes)


@pytest.mark.parametrize("age, check", [
    (timedelta(hours=47, minutes=59), ""), (timedelta(hours=48), "48h"), (timedelta(days=6, hours=23), "48h"),
    (timedelta(days=7), "7d"), (timedelta(days=28), "7d"), (timedelta(days=28, minutes=1), "")])
def test_the_newest_check_that_has_come_due(age, check):
    assert current_check(OUT, OUT + age) == check


def test_due_needs_a_sent_post_and_each_check_starts_once(tmp_path):
    post(tmp_path)
    post(tmp_path, "2026-12-21-unsent", sent=False)
    later = OUT + timedelta(hours=50)
    [want] = due(tmp_path, later)
    assert (want.name, want.check, list(want.networks)) == (NAME, "48h", ["instagram", "tiktok"])
    social_results.mark_started([want], 5, later)
    assert due(tmp_path, later) == []                                  # the timer never repeats it
    assert len(due(tmp_path, later, again=True)) == 1                  # Dan's button may
    assert due(tmp_path, OUT + timedelta(days=9))[0].check == "7d"      # the next check is its own


def test_a_failed_start_can_be_taken_back_without_losing_the_posts(tmp_path):
    folder = post(tmp_path)
    later = OUT + timedelta(hours=50)
    wanted = due(tmp_path, later)
    social_results.mark_started(wanted, 5, later)
    social_results.unmark(wanted, 5)
    assert len(due(tmp_path, later)) == 1 and publish_record.scheduled(folder)


def test_a_failed_mark_leaves_none_marked(tmp_path, monkeypatch):
    post(tmp_path)
    post(tmp_path, "2026-12-21-zzz")
    later, real, calls = OUT + timedelta(hours=50), publish_record.save_state, []

    def second_fails(folder, data):
        calls.append(folder)
        if len(calls) == 2:
            raise OSError("disk full")
        real(folder, data)
    monkeypatch.setattr(publish_record, "save_state", second_fails)
    with pytest.raises(OSError):
        social_results.mark_started(due(tmp_path, later), 5, later)
    assert len(due(tmp_path, later)) == 2


def test_a_run_takes_the_oldest_posts_first_and_not_too_many(tmp_path):
    for n in range(social_results.MAX_POSTS + 2):
        post(tmp_path, f"p{n:02d}", out=OUT - timedelta(hours=n))
    found = due(tmp_path, OUT + timedelta(hours=60))
    assert len(found) == social_results.MAX_POSTS and found[0].name == f"p{social_results.MAX_POSTS + 1:02d}"


def test_parse_takes_numbers_only_from_the_posts_own_row(tmp_path):
    post(tmp_path)
    wanted = due(tmp_path, OUT + timedelta(hours=50))
    missing = json.dumps({"post": NAME, "network": "tiktok", "missing": "no matching row"})
    found, problems = parse(line() + "\n" + missing, wanted)
    assert problems == []
    assert found[NAME] == [
        {"network": "instagram", "numbers": {"views": 1200, "likes": 30}, "url": "https://www.instagram.com/reel/x/"},
        {"network": "tiktok", "missing": "no matching row"}]


@pytest.mark.parametrize("changes, why", [
    ({"text": "Another post altogether"}, "text is not this post's"),
    ({"text": ""}, "text is not this post's"),
    ({"text": CAPTION[:10]}, "text is not this post's"),
    ({"published": "2026-12-25T17:00:00Z"}, "publish time is not this post's"),
    ({"published": "last week"}, "publish time is not this post's"),
    ({"numbers": {"views": None}}, "no numbers"),
    ({"numbers": {"views": "1,200"}}, "no numbers"),
    ({"numbers": {"views": -1, "likes": True, "reach": 1.5}}, "no numbers"),
])
def test_a_row_that_does_not_check_out_has_no_numbers(tmp_path, changes, why):
    post(tmp_path, networks=("instagram",))
    found, problems = parse(line(**changes), due(tmp_path, OUT + timedelta(hours=50)))
    [row] = found[NAME]
    assert not has_numbers(row) and why in row["missing"] and why in problems[0]


def test_parse_names_strangers_repeats_junk_and_silence(tmp_path):
    post(tmp_path)
    found, problems = parse("\n".join(["hello", line(), line(), line(post="other"), line("facebook")]),
                            due(tmp_path, OUT + timedelta(hours=50)))
    text = "\n".join(problems)
    for part in ("not a result line: hello", "answered twice", "other instagram: not asked for",
                 "facebook: not asked for", "tiktok: no answer"):
        assert part in text
    assert [has_numbers(r) for r in found[NAME]] == [True, False]


@pytest.mark.parametrize("url", ["javascript:alert(1)", "http://www.instagram.com/x",
                                 "https://instagram.com.evil.test/x", "https://evil.test/instagram.com",
                                 "https://evil.test\\\\.instagram.com/x", "https://evil.test\\.instagram.com/x",
                                 "https://www.instagram.com@evil.test/", "https://me:x@www.instagram.com/"])
def test_a_strange_link_is_left_out(tmp_path, url):
    post(tmp_path, networks=("instagram",))
    found, _ = parse(line(url=url), due(tmp_path, OUT + timedelta(hours=50)))
    assert has_numbers(found[NAME][0]) and "url" not in found[NAME][0]


def test_record_keeps_old_numbers_both_checks_and_the_post(tmp_path):
    folder = post(tmp_path)
    later = OUT + timedelta(hours=50)
    [want] = due(tmp_path, later)
    had = []
    record(want, [{"network": "instagram", "numbers": {"views": 10}}, {"network": "tiktok", "missing": "x"}], 5, later,
           then=had.append)
    assert had == [True]
    [again] = due(tmp_path, later, again=True)
    assert list(again.networks) == ["tiktok"]                           # only what is still missing
    record(want, [{"network": "instagram", "missing": "gone"}, {"network": "tiktok", "numbers": {"views": 0}}], 6, later)
    assert [r.get("numbers") for r in rows(social_results.entry(folder, "48h"))] == [{"views": 10}, {"views": 0}]
    assert due(tmp_path, later, again=True) == []
    week = OUT + timedelta(days=8)
    record(due(tmp_path, week)[0], [{"network": "instagram", "numbers": {"views": 99}}], 7, week)
    text = (folder / "results.md").read_text(encoding="utf-8")
    assert text.index("After 48 hours") < text.index("After 7 days")
    assert "| tiktok | 0 | - |" in text and "| instagram | 99 |" in text
    assert publish_record.scheduled(folder)


def test_a_broken_record_is_never_written_over(tmp_path):
    folder = post(tmp_path)
    wanted = due(tmp_path, OUT + timedelta(hours=50))
    (folder / "metricool.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(OSError):
        record(wanted[0], [{"network": "instagram", "numbers": {"views": 1}}], 5, OUT)
    assert (folder / "metricool.json").read_text(encoding="utf-8") == "{broken"


def test_the_trend_brief_reads_the_latest_numbers(tmp_path):
    post(tmp_path, networks=("instagram",))
    assert summary(tmp_path) == ""
    for hours, views in ((50, 10), (200, 4321)):
        at = OUT + timedelta(hours=hours)
        record(due(tmp_path, at)[0], [{"network": "instagram", "numbers": {"views": views}}], 5, at)
    text = summary(tmp_path)
    assert "Sleepy sloth (Digital Dan video" in text and "after 7 days" in text
    assert "instagram: 4,321 views" in text and "10 views" not in text
    config, today = social_trends.Config(), OUT.date()
    assert text in social_trends.brief("P", "x", today, config, text)
    assert "already read these" not in social_trends.brief("P", "x", today, config)


def test_the_run_has_only_the_two_reading_tools():
    args = Config(brand_id="42").run_args(["mcp__other__send", "mcp__claude_ai_Metricool_Social_Media_Management"])
    allowed = args[args.index("--allowedTools") + 1].split(",")
    refused = args[args.index("--disallowedTools") + 1].split(",")
    assert [a.rsplit("__", 1)[1] for a in allowed] == ["getAnalyticsAvailableMetrics", "getAnalyticsDataByMetrics"]
    assert args[args.index("--tools") + 1] == "WebSearch"               # named only to be refused
    for name in ("WebSearch", "WebFetch", "Read", "Bash", "Write", "mcp__other__send"):
        assert name in refused
    assert any(r.endswith("createScheduledPost") for r in refused)


def test_brief_and_extract(tmp_path):
    post(tmp_path)
    text = social_results.brief(due(tmp_path, OUT + timedelta(hours=50)), Config(brand_id="42"))
    assert "brandId 42" in text and "2026-12-21T17:00:00+00:00" in text and CAPTION[:40] in text
    assert extract("x\nRESULTS-START\n{}\nRESULTS-END\n") == "{}\n" and extract("nothing") == ""


def test_two_posts_with_the_same_text_at_nearly_the_same_time_get_no_numbers(tmp_path):
    post(tmp_path, networks=("instagram",))
    other = post(tmp_path, "2026-12-21-again", out=OUT + timedelta(hours=20), networks=("instagram",))
    wanted = due(tmp_path, OUT + timedelta(hours=50))                   # only the first is due, its twin still counts
    assert [w.name for w in wanted] == [NAME]
    found, _ = parse(line(), wanted)
    assert "fits another post as well" in found[NAME][0]["missing"]
    (other / "caption.txt").write_text(CAPTION[:45] + " but this one ends another way", encoding="utf-8")
    post_yaml = other / "post.yaml"
    post_yaml.write_text(post_yaml.read_text(encoding="utf-8").replace("Four wishes", "Other"), encoding="utf-8")
    wanted = due(tmp_path, OUT + timedelta(hours=50))
    found, _ = parse(line(text=CAPTION[:42]), wanted)                   # cut where both still agree
    assert "fits another post as well" in found[NAME][0]["missing"]
    found, problems = parse(line(text=CAPTION), wanted)
    assert has_numbers(found[NAME][0]) and problems == []


def test_one_row_cannot_be_two_posts(tmp_path):
    post(tmp_path, networks=("instagram",))
    other = post(tmp_path, "2026-12-21-other", networks=("instagram",))
    (other / "caption.txt").write_text("Something else entirely", encoding="utf-8")
    (other / "post.yaml").write_text((other / "post.yaml").read_text(encoding="utf-8").replace("Four wishes", "Other"),
                                     encoding="utf-8")
    found, _ = parse(line() + "\n" + line(post="2026-12-21-other", text="Something else entirely"),
                     due(tmp_path, OUT + timedelta(hours=50)))
    assert not any(has_numbers(r) for kept in found.values() for r in kept)


@pytest.mark.parametrize("text, same", [
    ("Four wishes", True), ("Four wishes and then some other video", False), (CAPTION + " #more", True),
    (CAPTION[:45], True), (CAPTION[:39], False), (CAPTION[:45] + "x", False)])
def test_the_rows_text_must_be_the_caption_or_exactly_the_title(tmp_path, text, same):
    post(tmp_path, networks=("instagram",))
    found, _ = parse(line(text=text), due(tmp_path, OUT + timedelta(hours=50)))
    assert has_numbers(found[NAME][0]) is same


def test_a_post_without_any_text_is_not_asked_for(tmp_path):
    folder = post(tmp_path, networks=("instagram",))
    (folder / "post.yaml").write_text((folder / "post.yaml").read_text(encoding="utf-8")
                                      .replace("{type: REEL, caption: caption.txt, title: Four wishes}", "{type: STORY}"),
                                      encoding="utf-8")
    assert due(tmp_path, OUT + timedelta(hours=50)) == []


def test_a_write_that_fails_half_way_leaves_the_record(tmp_path, monkeypatch):
    folder = post(tmp_path)
    before = (folder / "metricool.json").read_bytes()

    def broken(*args):
        raise OSError("disk full")
    monkeypatch.setattr(publish_record.os, "replace", broken)
    with pytest.raises(OSError):
        publish_record.save_state(folder, {"posts": []})
    assert (folder / "metricool.json").read_bytes() == before
    assert not list(folder.glob(".hub-*"))


@pytest.mark.parametrize("step", ["report", "card", "record"])
def test_after_any_failed_write_the_check_can_be_read_again(tmp_path, monkeypatch, step):
    folder = post(tmp_path, networks=("instagram",))
    later = OUT + timedelta(hours=50)
    [want] = due(tmp_path, later)
    row = {"network": "instagram", "numbers": {"views": 10}}

    def broken(*args):
        raise OSError("disk full")
    with monkeypatch.context() as patch:
        if step == "report":
            patch.setattr(social_results.social_content, "write_file", broken)
        if step == "record":
            patch.setattr(publish_record, "save_state", broken)
        with pytest.raises(OSError):
            record(want, [row], 5, later, then=broken if step == "card" else None)
    [again] = due(tmp_path, later, again=True)
    record(again, [row], 6, later)
    assert "| instagram | 10 |" in (folder / "results.md").read_text(encoding="utf-8")
    assert due(tmp_path, later, again=True) == []


def test_a_link_edited_into_the_record_is_not_shown(tmp_path):
    folder = post(tmp_path, networks=("instagram",))
    data = publish_record.state(folder)
    data["results"] = [{"check": "48h", "run": 1, "at": "x", "rows": [
        {"network": "instagram", "numbers": {"views": 1}, "url": "javascript:alert(1)"}]}]
    publish_record.save_state(folder, data)
    assert social_results.shown(folder)[0]["rows"][0]["url"] == ""


def test_posts_never_read_come_before_retries(tmp_path):
    later = OUT + timedelta(hours=60)
    for n in range(social_results.MAX_POSTS):
        post(tmp_path, f"old{n}", out=OUT - timedelta(hours=1))
    social_results.mark_started(due(tmp_path, later), 5, later)
    post(tmp_path, "new")
    found = due(tmp_path, later, again=True)
    assert found[0].name == "new" and len(found) == social_results.MAX_POSTS


@pytest.mark.parametrize("check", [None, "soon", ["48h"], {}])
def test_an_odd_check_in_the_record_breaks_nothing(tmp_path, check):
    folder = post(tmp_path, networks=("instagram",))
    data = publish_record.state(folder)
    data["results"] = [{"check": check, "rows": [{"network": "instagram", "numbers": {"views": 1}}]}]
    publish_record.save_state(folder, data)
    assert summary(tmp_path) == "" and social_results.shown(folder)
    later = OUT + timedelta(hours=50)
    record(due(tmp_path, later)[0], [{"network": "instagram", "numbers": {"views": 7}}], 5, later)
    assert "7 views" in summary(tmp_path)
