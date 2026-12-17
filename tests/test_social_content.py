"""Content stages for social projects (social pipeline SP1)."""

from datetime import datetime, timezone

import pytest

from app import social_content
from app.social_content import ContentError, columns, find, load, move, save

NOW = datetime(2026, 12, 17, 7, 0, tzinfo=timezone.utc)


def _card(project, name, text):
    folder = project / "posts" / name
    folder.mkdir(parents=True)
    (folder / "content.yaml").write_text(text, encoding="utf-8")
    return folder


@pytest.fixture
def project(tmp_path):
    _card(tmp_path, "2026-12-22-hook", "stage: script\nformat: dan_video\ntrend: notes/trends/2026-W51.md\n")
    _card(tmp_path, "2026-12-24-slides", "stage: created\nformat: carousel\n")
    (tmp_path / "posts" / "2026-10-24").mkdir()            # an old post with no content.yaml
    return tmp_path


def test_find_reads_cards_newest_first(project):
    cards = find(project)
    assert [c.name for c in cards] == ["2026-12-24-slides", "2026-12-22-hook"]
    assert cards[1].trend == "notes/trends/2026-W51.md"
    assert not cards[0].problems


def test_bad_files_are_cards_with_problems(tmp_path):
    _card(tmp_path, "a", "stage: [broken\n")
    _card(tmp_path, "b", "- a list\n")
    _card(tmp_path, "c", "stage: posted\nformat: reel\n")
    a, b, c = (load(tmp_path / "posts" / n) for n in "abc")
    assert "can't be read" in a.problems[0]
    assert "mapping" in b.problems[0]
    assert any("stage posted" in p for p in c.problems) and any("format reel" in p for p in c.problems)
    with pytest.raises(ContentError):
        move(c, "dropped", "dropped")


def test_move_follows_the_pipeline(project):
    card = load(project / "posts" / "2026-12-22-hook")
    with pytest.raises(ContentError):
        move(card, "created", "created")                    # script must be approved first
    move(card, "script_ok", "approved", now=NOW)
    assert card.stage == "script_ok"
    assert card.last == {"at": "2026-12-17T07:00:00+00:00", "event": "approved",
                         "from": "script", "to": "script_ok"}


def test_scheduled_and_published_cannot_be_dropped(tmp_path):
    for stage in ("scheduled", "published"):
        card = load(_card(tmp_path, stage, f"stage: {stage}\nformat: carousel\n"))
        assert not card.can("dropped")


def test_drop_saves_and_restore_goes_back(project):
    folder = project / "posts" / "2026-12-24-slides"
    save(move(load(folder), "dropped", "dropped", note=" too like last week ", now=NOW))
    card = load(folder)
    assert card.stage == "dropped"
    assert card.last["note"] == "too like last week"
    assert social_content.allowed(card) == {"created"}
    save(move(card, "created", "restored", now=NOW))
    card = load(folder)
    assert card.stage == "created" and [h["event"] for h in card.history] == ["dropped", "restored"]
    assert not (folder / "content.yaml.tmp").exists()


def test_save_keeps_fields(project):
    folder = project / "posts" / "2026-12-22-hook"
    card = load(folder)
    card.slot = "2026-12-22T18:00:00+01:00"
    save(move(card, "script", "changes asked", note="shorter hook", run=812, now=NOW))
    again = load(folder)
    assert (again.stage, again.format, again.trend, again.slot) == (
        "script", "dan_video", "notes/trends/2026-W51.md", "2026-12-22T18:00:00+01:00")
    assert again.last["run"] == 812


def test_columns_in_pipeline_order(project, tmp_path):
    _card(tmp_path, "z-broken", "stage: nope\nformat: carousel\n")
    board = columns(find(project))
    assert list(board) == [*social_content.STAGES, "dropped"]
    assert [c.name for c in board["script"]] == ["z-broken", "2026-12-22-hook"]
    assert [c.name for c in board["created"]] == ["2026-12-24-slides"]
