"""Post packages for Metricool (S3 step M2)."""

from datetime import datetime, timezone

import pytest

from app import publish_record, social_post
from app.social_post import check, fingerprint, metricool_posts

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
POST_YAML = """\
time: 2026-12-03T17:00:00+01:00
timezone: Europe/Berlin
media: [final.mp4]
cover: cover.jpg
networks:
  instagram: {type: REEL, caption: shared.txt, ai_generated: true}
  facebook: {type: REEL, caption: shared.txt}
  tiktok: {caption: tiktok.txt, title: Four wishes, own_brand: true}
"""


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "posts" / "2026-12-03-four-wishes"
    folder.mkdir(parents=True)
    (folder / "post.yaml").write_text(POST_YAML, encoding="utf-8")
    (folder / "final.mp4").write_bytes(b"video")
    (folder / "cover.jpg").write_bytes(b"jpg")
    (folder / "shared.txt").write_text("Four wishes #apps\n", encoding="utf-8")
    (folder / "tiktok.txt").write_text("Four wishes on TikTok", encoding="utf-8")
    (tmp_path / "posts" / "2026-10-24").mkdir()          # an old package with no post.yaml
    return tmp_path


def _edit(project, old, new):
    path = project / "posts" / "2026-12-03-four-wishes" / "post.yaml"
    path.write_text(path.read_text().replace(old, new), encoding="utf-8")


def test_a_good_package_is_found_and_passes(project):
    [package] = social_post.find(project)
    assert package.name == "2026-12-03-four-wishes"
    assert check(package, NOW) == []


def test_metricool_posts_group_networks_by_caption(project):
    [package] = social_post.find(project)
    links = {"final.mp4": "https://drive/v", "cover.jpg": "https://drive/c"}
    shared, tiktok = metricool_posts(package, links)

    assert shared["networks"] == ["instagram", "facebook"]
    info = shared["info"]
    assert info["text"] == "Four wishes #apps"
    assert info["media"] == ["https://drive/v"] and info["videoThumbnailUrl"] == "https://drive/c"
    assert info["publicationDate"] == {"dateTime": "2026-12-03T17:00:00", "timezone": "Europe/Berlin"}
    assert info["draft"] is False and info["autoPublish"] is True
    assert info["instagramData"] == {"type": "REEL", "isAiGenerated": True}
    assert info["facebookData"] == {"type": "REEL"}
    assert "tiktokData" not in info

    assert tiktok["networks"] == ["tiktok"]
    assert tiktok["info"]["tiktokData"]["title"] == "Four wishes"
    assert tiktok["info"]["tiktokData"]["commercialContentOwnBrand"] is True
    assert tiktok["date"] == "2026-12-03T17:00:00+01:00"


@pytest.mark.parametrize("old, new, problem", [
    ("2026-12-03T17:00:00+01:00", "2026-12-01T17:00:00+01:00", "not in the future"),
    ("2026-12-03T17:00:00+01:00", "2026-12-03T17:00:00", "UTC offset"),
    ("timezone: Europe/Berlin", "timezone: ''", "timezone is missing"),
    ("media: [final.mp4]", "media: [missing.mp4]", "media missing.mp4 is not a file"),
    ("media: [final.mp4]", "media: [../../x.mp4]", "is not a file in this folder"),
    ("media: [final.mp4]", "media: [cover.jpg]", "a REEL needs a video"),
    ("title: Four wishes, ", "", "title is missing"),
    ("caption: tiktok.txt", "caption: nope.txt", "caption nope.txt is missing or empty"),
    ("type: REEL, caption: shared.txt}", "type: CAROUSEL, caption: shared.txt}", "type must be one of"),
    ("  tiktok:", "  bluesky: {caption: shared.txt}\n  tiktok:", "bluesky: not supported yet"),
    ("cover: cover.jpg", "cover: final.mp4", "cover must be a .jpg or .png"),
])
def test_check_names_each_problem(project, old, new, problem):
    _edit(project, old, new)
    [package] = social_post.find(project)
    assert any(problem in p for p in check(package, NOW)), check(package, NOW)


def test_an_unreadable_post_yaml_is_a_problem_not_a_crash(project):
    _edit(project, "networks:", "networks: [")
    [package] = social_post.find(project)
    assert "can't be read" in check(package, NOW)[0]


def test_fingerprint_covers_every_file_the_post_uses(project):
    [package] = social_post.find(project)
    hashes = fingerprint(package)
    assert set(hashes) == {"post.yaml", "final.mp4", "cover.jpg", "shared.txt", "tiktok.txt"}
    (project / "posts" / "2026-12-03-four-wishes" / "final.mp4").write_bytes(b"changed")
    assert fingerprint(package)["final.mp4"] != hashes["final.mp4"]


@pytest.mark.parametrize("time, zone, wall, date", [
    ("2026-12-03T18:00:00+01:00", "Europe/London", "2026-12-03T17:00:00", "2026-12-03T17:00:00+00:00"),
    ("2027-07-01T18:00:00+02:00", "America/New_York", "2027-07-01T12:00:00", "2027-07-01T12:00:00-04:00"),
    ("2026-12-03T23:30:00+01:00", "Asia/Tokyo", "2026-12-04T07:30:00", "2026-12-04T07:30:00+09:00"),   # the next day
])
def test_the_time_is_converted_to_the_posts_zone(project, time, zone, wall, date):
    _edit(project, "2026-12-03T17:00:00+01:00", time)
    _edit(project, "Europe/Berlin", zone)
    [package] = social_post.find(project)
    assert check(package, NOW) == []
    for post in metricool_posts(package, {"final.mp4": "v", "cover.jpg": "c"}):
        assert post["info"]["publicationDate"] == {"dateTime": wall, "timezone": zone}
        assert post["date"] == date
        assert datetime.fromisoformat(post["date"]) == datetime.fromisoformat(time)      # the same moment


@pytest.mark.parametrize("zone", ["Europe/Nowhere", "Europe", "../x"])
def test_an_unknown_zone_is_a_problem(project, zone):
    _edit(project, "Europe/Berlin", zone)
    [package] = social_post.find(project)
    assert any("is not a known zone" in p for p in check(package, NOW))


@pytest.mark.parametrize("time, repeated", [
    ("2027-10-31T00:30:00+00:00", True),        # 02:30 in Berlin, the first time
    ("2027-10-31T01:30:00+00:00", True),        # 02:30 again
    ("2027-10-30T23:30:00+00:00", False),       # 01:30, before
    ("2027-10-31T02:30:00+00:00", False),       # 03:30, after
])
def test_both_times_round_the_repeated_hour_are_a_problem(project, time, repeated):
    _edit(project, "2026-12-03T17:00:00+01:00", time)
    [package] = social_post.find(project)
    assert any("clocks repeat" in p for p in check(package, NOW)) is repeated


@pytest.mark.parametrize("time", ["9999-12-31T23:30:00-05:00", "0001-01-01T00:30:00+05:00"])
def test_a_time_at_the_calendars_edge_is_a_problem_not_a_crash(project, time):
    _edit(project, "2026-12-03T17:00:00+01:00", f"'{time}'")
    [package] = social_post.find(project)
    assert any(p.startswith("time must be") for p in check(package, NOW))
    assert publish_record.row(package, NOW)["problems"]
