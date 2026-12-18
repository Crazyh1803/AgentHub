"""Create and preview, without the hub (social pipeline SP5): fake tools, real Pillow."""

from datetime import date, datetime, timezone
from pathlib import Path

import pytest
import yaml
from PIL import Image

from app import social_content, social_create, social_post
from app.adapters.base import RunResult
from app.social_create import Config, Create, changed_lines, lay_text, load_config, pick, preview, versions
from app.social_scripts import parse, write_new
from tests.test_social_scripts import ANSWER

DRAFTS = parse(ANSWER)[0]


class FakeTool:
    heavy_job, run_timeout_s = "", 60

    def __init__(self, name, make=None, exit_code=0):
        self.name, self.make, self.exit_code, self.seen = name, make, exit_code, []

    def command_line(self, text, workdir):
        return f"{self.name} {' '.join(text.split())}"

    def run(self, text, workdir):
        self.seen.append(text)
        stdout = self.make(dict(l.split("=", 1) for l in text.splitlines()), workdir) if self.make else ""
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1,
                         exit_code=self.exit_code, stdout=stdout, stderr="boom" if self.exit_code else "")


def comfy_make(params, workdir):
    out = workdir / params["out"]
    out.mkdir(parents=True, exist_ok=True)
    saved = []
    for i in range(1, int(params["count"]) + 1):
        path = out / f"{params['name']}_{i}.png"
        Image.new("RGB", (512, 768), (40 * i, 90, 160)).save(path)
        saved.append(f"Saved {path.relative_to(workdir).as_posix()}")
    return "\n".join(saved)


def video_make(params, workdir):
    script = workdir / params["script"]
    name = yaml.safe_load(script.read_text(encoding="utf-8"))["name"]
    (script.parent / f"{name}.mp4").write_bytes(b"fake mp4")
    Image.new("RGB", (108, 192)).save(script.parent / f"{name}-cover.jpg")
    return f"Rendered {name}.mp4"


def fakes(**overrides):
    tools = {"comfyui": FakeTool("comfyui", comfy_make), "dan_voice": FakeTool("dan_voice"),
             "dan_video": FakeTool("dan_video", video_make), **overrides}
    return tools, tools.get


@pytest.fixture
def project(tmp_path):
    return tmp_path


def _card(project, fmt):
    draft = next(d for d in DRAFTS if d.format == fmt)
    return social_content.load(write_new(project, draft, date(2026, 12, 21), "notes/trends/2026-W52.md", 1))


def test_lay_text_crops_and_writes_a_jpeg(tmp_path):
    source = tmp_path / "in.png"
    Image.new("RGB", (512, 512), (10, 200, 10)).save(source)
    out = lay_text(source, "A long line of slide text that has to wrap onto more than one line", tmp_path / "o.jpg", Config())
    with Image.open(out) as image:
        assert image.format == "JPEG" and image.size == (1080, 1350)
        assert image.getpixel((540, 1340))[1] < 120          # the dark band behind the text
        assert image.getpixel((540, 100))[1] > 180            # the picture above it


def test_a_carousel_is_made_with_versions_and_a_post(project):
    card = _card(project, "carousel")
    tools, get = fakes()
    result = Create(get, Config(timezone="Europe/London")).run(f"post={card.name}", project)
    assert result.exit_code == 0, result.stderr
    assert "count=2" in tools["comfyui"].seen[0] and "prompt=flat illustration of a laptop" in tools["comfyui"].seen[0]
    assert sorted(p.name for p in card.folder.glob("slide-*.jpg")) == ["slide-01.jpg", "slide-02.jpg"]
    found = versions(card.folder)
    assert [len(s["versions"]) for s in found] == [2, 2] and found[0]["picked"] == 1
    data = yaml.safe_load((card.folder / "post.yaml").read_text(encoding="utf-8"))
    assert data["media"] == ["slide-01.jpg", "slide-02.jpg"] and data["timezone"] == "Europe/London"
    assert data["networks"]["instagram"] == {"caption": "caption.txt", "type": "POST", "ai_generated": True}
    assert data["networks"]["tiktok"]["title"] == "Five tiny app ideas"
    assert "time" not in data and "cover" not in data


def test_a_pick_replaces_the_slide(project):
    card = _card(project, "carousel")
    Create(fakes()[1], Config()).run(f"post={card.name}", project)
    before = (card.folder / "slide-02.jpg").read_bytes()
    pick(card.folder, 2, 2)
    assert (card.folder / "slide-02.jpg").read_bytes() == (card.folder / "pictures" / "slide-02-v2.jpg").read_bytes() != before
    assert versions(card.folder)[1]["picked"] == 2
    with pytest.raises(social_create.CreateError):
        pick(card.folder, 2, 9)


def test_a_carousel_made_again_starts_clean(project):
    card = _card(project, "carousel")
    Create(fakes()[1], Config(versions=3)).run(f"post={card.name}", project)
    Create(fakes()[1], Config(versions=1)).run(f"post={card.name}", project)
    assert [len(s["versions"]) for s in versions(card.folder)] == [1, 1]


def test_a_video_runs_voice_then_video(project):
    card = _card(project, "dan_video")
    tools, get = fakes()
    result = Create(get, Config(voice_device="cuda")).run(f"post={card.name}\nremake=2", project)
    assert result.exit_code == 0, result.stderr
    assert tools["dan_voice"].seen == [f"script=posts/{card.name}/script.yaml\nseed=7\ndevice=cuda\nlines=2"]
    assert tools["dan_video"].seen == [f"script=posts/{card.name}/script.yaml"]
    data = yaml.safe_load((card.folder / "post.yaml").read_text(encoding="utf-8"))
    assert data["media"] == [f"{card.name}.mp4"] and data["cover"] == f"{card.name}-cover.jpg"
    assert data["networks"]["instagram"]["type"] == "REEL" and data["networks"]["facebook"]["type"] == "REEL"
    assert "dan_voice" in result.command and "dan_video" in result.command


def test_a_time_already_set_is_kept(project):
    card = _card(project, "dan_video")
    (card.folder / "post.yaml").write_text("time: 2027-01-05T18:00:00+00:00\ntimezone: Europe/London\n", encoding="utf-8")
    Create(fakes()[1], Config()).run(f"post={card.name}", project)
    data = yaml.safe_load((card.folder / "post.yaml").read_text(encoding="utf-8"))
    assert str(data["time"]).startswith("2027-01-05") and data["timezone"] == "Europe/London"


def test_a_failed_tool_stops_before_post_yaml(project):
    card = _card(project, "dan_video")
    tools, get = fakes(dan_voice=FakeTool("dan_voice", exit_code=3))
    result = Create(get, Config()).run(f"post={card.name}", project)
    assert result.exit_code == 3 and "dan_voice failed" in result.stderr
    assert tools["dan_video"].seen == [] and not (card.folder / "post.yaml").exists()


@pytest.mark.parametrize("text, problem", [
    ("post=../x", "a folder name under posts/"),
    ("post=nothing-here", "has no content.yaml"),
])
def test_bad_input_is_refused(project, text, problem):
    result = Create(fakes()[1], Config()).run(text, project)
    assert result.exit_code != 0 and problem in result.stderr


def test_a_missing_tool_is_named(project):
    card = _card(project, "carousel")
    result = Create(lambda name: None, Config()).run(f"post={card.name}", project)
    assert "the comfyui tool isn't available" in result.stderr


def test_preview_cuts_the_caption_and_sets_time_aside(project):
    card = _card(project, "carousel")
    Create(fakes()[1], Config(timezone="Europe/London")).run(f"post={card.name}", project)
    (card.folder / "caption.txt").write_text("x" * 200 + "\n", encoding="utf-8")
    shown = preview(card.folder)
    assert shown["caption_short"] == "x" * 125 and shown["caption_more"]
    assert shown["no_time"] and shown["problems"] == []
    assert "post.yaml (without time)" in shown["digest"] and "slide-01.jpg" in shown["digest"]


def test_changed_lines_names_new_and_changed_ids():
    before = "lines:\n- {id: '1', text: Hi}\n- {id: '2', text: There}\n"
    after = "lines:\n- {id: '1', text: Hi}\n- {id: '2', text: Here}\n- {id: '3', text: New}\n"
    assert changed_lines(before, after) == ["2", "3"]


def test_load_config_keeps_defaults_for_bad_values(tmp_path):
    path = tmp_path / "social.yaml"
    path.write_text("create:\n  networks: [myspace]\n  versions: 9\n  size: [10, 10]\n  timezone: Europe/Paris\n",
                    encoding="utf-8")
    config = load_config(path)
    assert config.networks == list(social_post.NETWORKS) and config.versions == 2
    assert config.size == (1080, 1350) and config.timezone == "Europe/Paris"


def test_approval_covers_order_title_and_networks_but_not_time(project):
    card = _card(project, "carousel")
    Create(fakes()[1], Config(timezone="Europe/London")).run(f"post={card.name}", project)
    post = card.folder / "post.yaml"
    first = social_create.content_hashes(card.folder)
    data = yaml.safe_load(post.read_text(encoding="utf-8"))
    post.write_text(yaml.safe_dump({"time": "2099-01-01T10:00:00+00:00", **data}), encoding="utf-8")
    assert social_create.content_hashes(card.folder) == first
    for change in ({"media": data["media"][::-1]}, {"networks": {"instagram": data["networks"]["instagram"]}},
                   {"networks": {**data["networks"], "tiktok": {**data["networks"]["tiktok"], "title": "Other"}}}):
        post.write_text(yaml.safe_dump({**data, **change}), encoding="utf-8")
        assert social_create.content_hashes(card.folder) != first


def test_a_failed_make_again_keeps_the_old_carousel(project):
    card = _card(project, "carousel")
    Create(fakes()[1], Config()).run(f"post={card.name}", project)
    pick(card.folder, 1, 2)
    slide = (card.folder / "slide-01.jpg").read_bytes()
    result = Create(fakes(comfyui=FakeTool("comfyui", exit_code=1))[1], Config()).run(f"post={card.name}", project)
    assert result.exit_code == 1
    assert (card.folder / "slide-01.jpg").read_bytes() == slide and social_create.read_picks(card.folder) == {"1": 2}
    assert not (card.folder / "pictures.new").exists()


def test_text_that_cannot_fit_is_an_error_and_long_words_break(tmp_path):
    source = tmp_path / "in.png"
    Image.new("RGB", (200, 200)).save(source)
    with pytest.raises(social_create.CreateError, match="doesn't fit"):
        lay_text(source, "word " * 200, tmp_path / "o.jpg", Config(size=(320, 400)))
    lay_text(source, "W" * 60, tmp_path / "long.jpg", Config(size=(320, 400)))   # one long word: broken, not clipped


def test_a_rewrite_after_making_needs_making_again(project):
    card = _card(project, "dan_video")
    Create(fakes()[1], Config()).run(f"post={card.name}", project)
    card = social_content.load(card.folder)
    social_content.save(social_content.move(card, "script_ok", "approved") if card.stage == "script" else card)
    card = social_content.load(card.folder)
    card = social_content.move(card, "created", "created")
    social_content.save(card)
    assert not preview(card.folder)["stale"]
    social_content.save(social_content.move(social_content.load(card.folder), "created", "rewritten"))
    assert preview(card.folder)["stale"]


def test_a_malformed_network_does_not_break_the_preview(project):
    card = _card(project, "carousel")
    Create(fakes()[1], Config()).run(f"post={card.name}", project)
    (card.folder / "post.yaml").write_text("media: [slide-01.jpg]\nnetworks:\n  instagram: null\n  facebook: {caption: caption.txt}\n",
                                           encoding="utf-8")
    shown = preview(card.folder)
    assert shown["caption"] == "Save this for your next weekend build." and shown["problems"]


def test_a_failure_while_installing_puts_the_old_carousel_back(project, monkeypatch):
    card = _card(project, "carousel")
    Create(fakes()[1], Config()).run(f"post={card.name}", project)
    pick(card.folder, 2, 2)
    slides = {p.name: p.read_bytes() for p in card.folder.glob("slide-*.jpg")}
    def broken(*args):
        raise OSError("disk full")
    monkeypatch.setattr(social_create, "write_post", broken)
    result = Create(fakes()[1], Config(versions=1)).run(f"post={card.name}", project)
    assert result.exit_code != 0 and "disk full" in result.stderr
    assert {p.name: p.read_bytes() for p in card.folder.glob("slide-*.jpg")} == slides
    assert social_create.read_picks(card.folder) == {"2": 2} and len(versions(card.folder)[0]["versions"]) == 2
    assert not (card.folder / "pictures.old").exists() and not (card.folder / "pictures.new").exists()


def test_odd_yaml_keys_do_not_break_the_hash(project):
    card = _card(project, "carousel")
    Create(fakes()[1], Config()).run(f"post={card.name}", project)
    (card.folder / "post.yaml").write_text("media: [slide-01.jpg]\nnetworks:\n  instagram: {caption: caption.txt}\n  123: {}\n",
                                           encoding="utf-8")
    shown = preview(card.folder)
    assert any("123" in p for p in shown["problems"])
