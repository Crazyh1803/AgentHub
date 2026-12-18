"""The script run (social pipeline SP3): pure parts."""

from datetime import date

import pytest
import yaml

from app import social_content, social_scripts
from app.social_scripts import check, extract, parse, write_new

TODAY = date(2026, 12, 17)
ANSWER = """Here you go.
SCRIPTS-START
- format: dan_video
  title: Faceless app demos
  slug: faceless-app-demos
  trend: 1. Faceless demos
  caption: "One app, zero faces. #indiedev"
  lines:
    - {id: "1", text: "Nobody wants to see my face.", pause: 0.4, label: NO FACE}
    - {id: "2", text: "So here's the app   instead.", deadpan: true, brow: "yes"}
- format: carousel
  title: Five tiny app ideas
  slug: Not A Slug!
  trend: 3. Tiny tools
  caption: Save this for your next weekend build.
  slides:
    - {text: "5 tiny apps you can build", image: "flat illustration of a laptop"}
    - {text: "1. A tip calculator", image: "a coffee cup and coins"}
- format: reel
  title: Wrong
  caption: x
SCRIPTS-END
"""


def test_parse_keeps_good_items_and_names_bad_ones():
    drafts, problems = parse(ANSWER)
    assert [d.format for d in drafts] == ["dan_video", "carousel"]
    video, carousel = drafts
    assert video.lines == [{"id": "1", "text": "Nobody wants to see my face.", "pause": 0.4, "label": "NO FACE"},
                           {"id": "2", "text": "So here's the app instead.", "deadpan": True}]
    assert carousel.slug == "five-tiny-app-ideas"                  # a bad slug comes from the title
    assert problems == ["item 3: format reel is not one of dan_video, carousel"]


@pytest.mark.parametrize("stdout, problem", [
    ("nothing", "no answer between"),
    ("SCRIPTS-START\n- [broken\nSCRIPTS-END", "not YAML"),
    ("SCRIPTS-START\nformat: carousel\nSCRIPTS-END", "must be a list"),
])
def test_parse_without_a_usable_answer(stdout, problem):
    drafts, problems = parse(stdout)
    assert drafts == [] and problem in problems[0]


def _video(**changes):
    item = {"format": "dan_video", "title": "T", "caption": "C", "lines": [{"id": "1", "text": "Hi."}]}
    item.update(changes)
    return item


@pytest.mark.parametrize("item, problem", [
    ("text", "not a mapping"),
    (_video(title=""), "title is missing"),
    (_video(caption="x" * 2201), "caption is longer"),
    (_video(lines=[]), "at least one line"),
    (_video(lines=[{"id": str(n), "text": "a"} for n in range(41)]), "at most 40"),
    (_video(lines=[{"id": "a", "text": "x"}, {"id": "A", "text": "y"}]), "id 'A'"),
    (_video(lines=[{"id": "bad id", "text": "x"}]), "id 'bad id'"),
    (_video(lines=[{"id": "1", "text": "x" * 301}]), "1-300 characters"),
    ({"format": "carousel", "title": "T", "caption": "C", "slides": [{"text": "a", "image": "b"}]}, "2 to 10"),
    ({"format": "carousel", "title": "T", "caption": "C",
      "slides": [{"text": "a", "image": "b"}, {"text": "a"}]}, "slide 2: image"),
])
def test_check_refuses(item, problem):
    with pytest.raises(ValueError, match=problem):
        check(item)


def test_check_fills_ids_and_ignores_bad_pause():
    draft = check(_video(lines=[{"text": "a", "pause": 9}, {"text": "b", "pause": True}]))
    assert draft.lines == [{"id": "1", "text": "a"}, {"id": "2", "text": "b"}]


def test_write_new_makes_a_card_and_digital_dan_files(tmp_path):
    video, carousel = parse(ANSWER)[0]
    folder = write_new(tmp_path, video, TODAY, "notes/trends/2026-W51.md", 7)
    again = write_new(tmp_path, video, TODAY, "notes/trends/2026-W51.md", 8)
    assert (folder.name, again.name) == ("2026-12-17-faceless-app-demos", "2026-12-17-faceless-app-demos-2")
    card = social_content.load(folder)
    assert (card.stage, card.format, card.title) == ("script", "dan_video", "Faceless app demos")
    assert card.trend == "notes/trends/2026-W51.md · 1. Faceless demos"
    assert card.last["event"] == "made" and card.last["run"] == 7
    script = yaml.safe_load((folder / "script.yaml").read_text(encoding="utf-8"))
    assert script["name"] == folder.name and script["size"] == "1080x1920" and len(script["lines"]) == 2
    assert (folder / "caption.txt").read_text(encoding="utf-8") == "One app, zero faces. #indiedev\n"
    slides_folder = write_new(tmp_path, carousel, TODAY, "b.md", 7)
    slides = yaml.safe_load((slides_folder / "slides.yaml").read_text(encoding="utf-8"))
    assert slides["title"] == "Five tiny app ideas" and len(slides["slides"]) == 2
    assert not (slides_folder / "script.yaml").exists()
    assert social_scripts.summary(folder, "dan_video") == ["Nobody wants to see my face.", "So here's the app instead."]
    assert social_scripts.summary(slides_folder, "carousel")[1] == "1. A tip calculator  [picture: a coffee cup and coins]"


def test_rewrite_replaces_files_and_keeps_the_stage(tmp_path):
    video = parse(ANSWER)[0][0]
    folder = write_new(tmp_path, video, TODAY, "b.md", 7)
    card = social_content.load(folder)
    new = check(_video(title="Shorter", lines=[{"id": "1", "text": "Short now."}]))
    social_scripts.rewrite(card, new, "shorter hook", 9)
    card = social_content.load(folder)
    assert (card.stage, card.title) == ("script", "Shorter")
    assert card.last == {**card.last, "event": "rewritten", "note": "shorter hook", "run": 9}
    assert social_scripts.summary(folder, "dan_video") == ["Short now."]
    with pytest.raises(ValueError, match="is a carousel"):
        social_scripts.rewrite(card, parse(ANSWER)[0][1], "x", 10)


def test_briefs_carry_the_trend_titles_dropped_reasons_and_note(tmp_path):
    text = social_scripts.brief("SMM", "indie apps", "notes/trends/2026-W51.md", "# Trends\n### 1. Faceless",
                                3, ["dan_video", "carousel"], ["Old title"], ["Old: too salesy"])
    assert "Write 3 new pieces" in text and "### 1. Faceless" in text and "- Old title" in text
    assert "- Old: too salesy" in text and "`SCRIPTS-START`" in text
    folder = write_new(tmp_path, parse(ANSWER)[0][0], TODAY, "b.md", 7)
    change = social_scripts.change_brief(social_content.load(folder), "make the hook shorter")
    assert "make the hook shorter" in change and "Nobody wants to see my face." in change
    assert "exactly one dan_video item" in change


def test_dropped_notes_and_config(tmp_path):
    folder = write_new(tmp_path, parse(ANSWER)[0][0], TODAY, "b.md", 7)
    card = social_content.load(folder)
    social_content.save(social_content.move(card, "dropped", "dropped", note="too salesy"))
    assert social_scripts.dropped_notes(social_content.find(tmp_path)) == ["Faceless app demos: too salesy"]
    path = tmp_path / "social.yaml"
    path.write_text("model: opus\ncount: 50\nformats: [carousel]\n", encoding="utf-8")
    config = social_scripts.load_config(path)
    assert (config.model, config.count, config.formats) == ("opus", 3, ["carousel"])
    assert config.run_args()[-2:] == ["--tools", ""]


def test_extract_takes_the_last_pair():
    assert extract("SCRIPTS-START\n- a\nSCRIPTS-END\nSCRIPTS-START\n- b\nSCRIPTS-END") == "- b"


def test_accept_enforces_count_and_formats():
    drafts = parse(ANSWER)[0] * 3                       # 3 videos, 3 carousels
    kept, problems = social_scripts.accept(drafts, 2, ["carousel"])
    assert [d.format for d in kept] == ["carousel", "carousel"]
    assert sum("not one of this project's formats" in p for p in problems) == 3
    assert sum("more than the 2 asked for" in p for p in problems) == 1


def test_summary_survives_odd_files(tmp_path):
    folder = tmp_path / "posts" / "x"
    folder.mkdir(parents=True)
    for text in ("slides: 5\n", "- a list\n", "slides: [oops, {text: a, image: b}]\n"):
        (folder / "slides.yaml").write_text(text, encoding="utf-8")
        assert social_scripts.summary(folder, "carousel") in ([], ["a  [picture: b]"])
    (folder / "script.yaml").write_text("lines: hello\n", encoding="utf-8")
    assert social_scripts.summary(folder, "dan_video") == []


def test_a_failed_write_leaves_no_half_made_folder(tmp_path, monkeypatch):
    def broken(*args):
        raise OSError("disk full")
    monkeypatch.setattr(social_content, "save", broken)
    with pytest.raises(OSError):
        write_new(tmp_path, parse(ANSWER)[0][0], TODAY, "b.md", 7)
    assert list((tmp_path / "posts").iterdir()) == []


def test_rewrite_replaces_a_linked_caption_instead_of_following_it(tmp_path, tmp_path_factory):
    folder = write_new(tmp_path, parse(ANSWER)[0][0], TODAY, "b.md", 7)
    outside = tmp_path_factory.mktemp("outside") / "keep.txt"
    outside.write_text("do not touch", encoding="utf-8")
    (folder / "caption.txt").unlink()
    try:
        (folder / "caption.txt").symlink_to(outside)
    except OSError:
        pytest.skip("this Windows account can't make links")
    written = social_scripts.rewrite(social_content.load(folder), check(_video()), "x", 9)
    assert outside.read_text(encoding="utf-8") == "do not touch"
    assert not (folder / "caption.txt").is_symlink()
    assert sorted(p.name for p in written) == ["caption.txt", "content.yaml", "script.yaml"]


def test_the_revision_covers_the_script_and_caption(tmp_path):
    folder = write_new(tmp_path, parse(ANSWER)[0][0], TODAY, "b.md", 7)
    first = social_content.load(folder).revision
    (folder / "caption.txt").write_text("edited by hand\n", encoding="utf-8")
    second = social_content.load(folder).revision
    (folder / "script.yaml").unlink()
    assert len({first, second, social_content.load(folder).revision}) == 3


def test_run_args_refuse_inherited_grants_and_keep_no_tools():
    args = social_scripts.Config().run_args(["mcp__zip__submit_application"])
    assert args[args.index("--disallowedTools") + 1] == "mcp__zip__submit_application"
    assert args[-2:] == ["--tools", ""]


def test_linked_script_files_are_never_read(tmp_path, tmp_path_factory):
    folder = write_new(tmp_path, parse(ANSWER)[0][0], TODAY, "b.md", 7)
    secret = tmp_path_factory.mktemp("outside") / "secret.txt"
    secret.write_text("lines: [{text: SECRET}]\n", encoding="utf-8")
    for name in ("script.yaml", "caption.txt"):
        (folder / name).unlink()
        try:
            (folder / name).symlink_to(secret)
        except OSError:
            pytest.skip("this Windows account can't make links")
    card = social_content.load(folder)
    assert social_scripts.summary(folder, "dan_video") == [] and social_scripts.caption(folder) == ""
    assert "SECRET" not in social_scripts.change_brief(card, "x")


def test_a_failed_rewrite_puts_every_file_back(tmp_path, monkeypatch):
    folder = write_new(tmp_path, parse(ANSWER)[0][0], TODAY, "b.md", 7)
    before = {n: (folder / n).read_bytes() for n in ("script.yaml", "caption.txt", "content.yaml")}
    def broken(card):
        raise OSError("disk full")
    monkeypatch.setattr(social_content, "save", broken)
    with pytest.raises(OSError):
        social_scripts.rewrite(social_content.load(folder), check(_video()), "x", 9)
    assert {n: (folder / n).read_bytes() for n in before} == before


def test_dropped_notes_skip_cards_with_a_broken_history(tmp_path):
    folder = write_new(tmp_path, parse(ANSWER)[0][0], TODAY, "b.md", 7)
    (folder / "content.yaml").write_text("stage: dropped\nformat: dan_video\nhistory: [oops]\n", encoding="utf-8")
    assert social_scripts.dropped_notes(social_content.find(tmp_path)) == []


def test_a_bad_date_scalar_is_a_problem_not_a_crash():
    drafts, problems = parse("SCRIPTS-START\n- format: carousel\n  title: 2026-02-31\nSCRIPTS-END")
    assert drafts == [] and "not YAML" in problems[0]
