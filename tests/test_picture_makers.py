"""PM1-PM3: who draws what, and a better try at a picture Dan doesn't like (.ai/plans/picture-makers.md)."""
import io
import json
import subprocess
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

from app import core, engine, limits, picture_help, planner, plans, revert, tool_rewrite
from app.adapters.base import RunResult
from app.db import connect
from app.planner import check_plan
from app.routes import planning
from app.routes.runs import _new_name
from app.runs import get_run
from app.settings import ROOT
from app.tools.comfyui import ComfyUI, _prompt_targets
from app.tools.base import ParamError
from tests.conftest import FakeAgent
from tests.test_comfyui import comfy, project, tool, workflows  # noqa: F401
from tests.test_picture_steps import Comfy, Rewriter
from tests.test_plans import Planner, hub, make_plan  # noqa: F401

KLEIN = ROOT / "config" / "workflows" / "flux2-klein-edit.json"


# -- PM1: the edit workflow ---------------------------------------------------

@pytest.fixture
def klein(tool, workflows, project):  # noqa: F811
    (workflows / KLEIN.name).write_text(KLEIN.read_text(encoding="utf-8"), encoding="utf-8")
    tool.edit_workflow = "flux2-klein-edit"
    cut = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
    cut.paste((10, 20, 30, 255), (4, 4, 8, 8))
    cut.save(project / "cut.png")
    Image.new("RGB", (8, 8), (10, 20, 30)).save(project / "full.png")
    return tool


def test_a_step_with_a_picture_gets_the_edit_workflow(klein, comfy, project):  # noqa: F811
    assert klein.run("prompt=make his shirt green\nimage=full.png\nseed=5", project).exit_code == 0
    [graph] = comfy.queued
    assert graph["8"]["inputs"]["text"] == "make his shirt green" and graph["13"]["inputs"] == {"noise_seed": 5}
    assert graph["4"]["inputs"]["image"] == "hub/server-picture.png"
    klein.run("prompt=a wall", project)
    assert "KSampler" in {node["class_type"] for node in comfy.queued[1].values()}      # from text: the usual one


def test_a_cut_out_picture_goes_on_plain_magenta(klein, comfy, project):  # noqa: F811
    klein.run("prompt=make his shirt green.\nimage=cut.png", project)
    assert comfy.queued[0]["8"]["inputs"]["text"] == "make his shirt green. Plain flat bright magenta background."
    assert (project / "cut.png").read_bytes() not in comfy.uploads[0]
    body = comfy.uploads[0]         # the picture it got: magenta where it was see-through, itself elsewhere
    sent = Image.open(io.BytesIO(body[body.index(b"\x89PNG"):body.index(b"IEND") + 8])).convert("RGBA")
    assert sent.getpixel((0, 0)) == (255, 0, 255, 255) and sent.getpixel((5, 5)) == (10, 20, 30, 255)
    klein.run("prompt=him on a grass background\nimage=cut.png", project)
    assert "magenta" not in comfy.queued[1]["8"]["inputs"]["text"]


def test_a_workflow_that_links_in_a_circle_is_refused():
    graph = json.loads(KLEIN.read_text(encoding="utf-8"))
    for node in graph.values():
        if node["class_type"] == "ReferenceLatent":
            node["inputs"]["conditioning"] = [next(i for i, n in graph.items() if n is node), 0]
    with pytest.raises(ParamError, match="can't set the prompt"):
        _prompt_targets(graph)


def test_strength_is_not_for_an_edit(klein, project):  # noqa: F811
    assert "doesn't apply" in klein.run("prompt=x\nimage=full.png\nstrength=0.6", project).stderr
    assert klein.with_look("prompt=x\nstrength=0.6", "full.png", project) == "workflow=flux2-klein-edit\nimage=full.png\nprompt=x"


def test_without_its_models_a_picture_step_works_as_before(klein, comfy, project, workflows):  # noqa: F811
    def used():
        assert klein.available()
        assert klein.run("prompt=x\nimage=full.png", project).exit_code == 0
        return "ReferenceLatent" in {node["class_type"] for node in comfy.queued[-1].values()}

    (workflows / "turbo-img2img.json").write_text((workflows / "from-picture.json").read_text(), encoding="utf-8")
    assert used()                                       # it can't tell: ComfyUI will
    comfy.models = {"diffusion_models": ["flux-2-klein-4b-fp8.safetensors"],
                    "text_encoders": ["qwen_3_4b_fp4_mixed.safetensors"], "vae": ["flux2-vae.safetensors"]}
    assert used()
    for folder in list(comfy.models):                   # any one of them missing
        have, comfy.models[folder] = comfy.models[folder], ["other.safetensors"]
        assert not used()
        assert klein.with_look("prompt=x", "full.png", project).startswith("workflow=turbo-img2img")
        comfy.models[folder] = have


def test_the_hub_s_own_settings_name_it():
    tool = ComfyUI()  # noqa: F811
    import yaml
    tool.configure(yaml.safe_load((ROOT / "config/capabilities.yaml").read_text(encoding="utf-8"))["comfyui"])
    assert tool.edit_workflow == KLEIN.stem and tool.default_workflow == "z-image-turbo"


# -- PM2: agents that draw ----------------------------------------------------

def test_only_an_agent_that_can_draw_gets_a_drawing_step(monkeypatch):
    monkeypatch.setattr(core, "adapters", dict.fromkeys(("claude_code", "codex", "gemini")))
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True, "gemini": True})
    monkeypatch.setattr(engine, "_quota", dict)
    assert engine.drawer() == "gemini" and engine.drawer("codex") == "codex" and engine.drawer("claude_code") == "gemini"
    monkeypatch.setattr(engine, "_quota", lambda: {"gemini": ("week", 0.95)})
    assert engine.drawer() == "codex"
    monkeypatch.setitem(core.health, "codex", False)
    assert engine.drawer() == "gemini"          # low, but the only one
    monkeypatch.setitem(core.health, "gemini", False)
    assert engine.drawer() is None


def test_a_drawing_step_shows_its_picture_and_keeps_the_mark():
    raw = [{"title": "Run", "worker": "agent", "input": "4 poses", "draws": True},
           {"title": "Clean", "worker": "agent", "input": "tidy", "after": [1]},
           {"title": "Sprite", "worker": "comfyui", "input": "prompt=x", "draws": True}]
    steps = check_plan(raw, {"comfyui": True}, {"comfyui": ["hub"]}, True)
    plans.mark_checks(steps, lambda worker, text: False)
    assert steps[0].draws and steps[0].check and steps[0].shows == planner.PICTURE and not steps[2].draws
    assert plans.raw_steps(plans.new_plan("x", steps, {}))[0]["draws"]


def test_a_drawing_step_s_brief_says_how(hub, monkeypatch, settings):  # noqa: F811
    monkeypatch.setattr(engine, "drawer", lambda chosen="": "codex")
    monkeypatch.setattr(Planner, "answer", json.dumps([{"title": "Run", "worker": "agent", "input": "poses", "draws": True}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert "built-in image generation tool" in (folder / f"runs/{step['run_id']}-brief.md").read_text(encoding="utf-8")


GONE = ("Could not complete the task: RESOURCE_EXHAUSTED: You have exhausted your capacity on this model. "
        "Your quota will reset after 4h9m14s.")


def test_an_agent_out_of_pictures_rests_until_its_tool_is_back():
    now = datetime(2026, 12, 24, 20, 0, tzinfo=timezone.utc)
    assert limits.pictures_out(GONE) and not limits.pictures_out("Saved run.png", None)
    assert limits.rest_pictures("gemini", GONE, now=now) == now + timedelta(hours=4, minutes=10)
    assert limits.rest_pictures("gemini", "quota exhausted", 60, now=now) == now + timedelta(hours=1)
    assert "gemini" in limits.no_pictures(now) and "gemini" not in limits.no_pictures(now + timedelta(hours=2))
    assert limits.resting(now) == {}        # it still does other work


def test_a_drawing_step_goes_to_the_next_agent_when_one_has_no_pictures_left(hub, monkeypatch, settings):  # noqa: F811
    class Out(FakeAgent):
        name = "gemini"
        runs = 0
        code = 0

        def run(self, brief, workdir):
            Out.runs += 1
            (workdir / "old.png").unlink(missing_ok=True)       # a picture it only deleted is no picture
            now = datetime.now(timezone.utc)
            return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1, exit_code=self.code,
                             stdout=GONE, stderr="", tokens_in=1, tokens_out=1)

    class Draws(FakeAgent):
        name = "codex"
        works = True

        def run(self, brief, workdir):
            if self.works:
                Image.new("RGB", (4, 4), (90 * Out.code, 0, 0)).save(workdir / "run.png")
            now = datetime.now(timezone.utc)
            return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1, exit_code=0,
                             stdout="Drew it." if self.works else GONE, stderr="", tokens_in=1, tokens_out=1)

    monkeypatch.setitem(core.adapters, "gemini", Out())
    monkeypatch.setitem(core.adapters, "codex", Draws())
    for name in ("gemini", "codex"):
        monkeypatch.setitem(core.health, name, True)
    monkeypatch.setattr(engine, "_quota", dict)
    monkeypatch.setattr(planner, "load_config", lambda real=planner.load_config: replace(real(), picture_agents=("gemini", "codex")))
    monkeypatch.setattr(Planner, "answer", json.dumps([{"title": "Run", "worker": "agent", "input": "poses", "draws": True}]))
    folder = next(settings.projects_root.glob("*"))

    def drawn():
        plan_id = make_plan(hub)
        hub.post(f"/projects/1/plans/{plan_id}/run")
        return plans.read_plan(folder, plan_id, 1)["steps"][0]

    for Out.code in (0, 1):             # it says so in a run that ends well, or fails with it
        limits.clear()
        Out.runs = 0
        (folder / "old.png").write_text("x")
        step = drawn()
        assert step["status"] == "checking" and Out.runs == 1
        assert run_of(step["run_id"])["agent"] == "codex"
        assert limits.resting() == {}       # its other work goes on
    Draws.works = False
    step = drawn()
    assert step["status"] == "failed" and Out.runs == 1         # not asked again while it is out
    assert "gemini has no pictures left until about" in step["note"]


def test_a_picture_step_given_to_an_agent_is_drawn():
    step = {"worker": "comfyui", "input": "prompt=a kid"}
    planning._give_to_agent(step)
    assert step["draws"] and step["worker"] == "agent" and "prompt=a kid" in step["input"]
    step = {"worker": "openscad", "input": "file=a.scad"}
    planning._give_to_agent(step)
    assert step == {"worker": "agent", "input": "file=a.scad"}


# -- PM3: an agent looks at it and writes the next prompt ---------------------

class Looker(FakeAgent):
    name = "gemini"
    answers = []
    briefs = []
    saw = []

    def run(self, brief, workdir):
        self.briefs.append(brief)
        self.saw.append(sorted(path.name for path in workdir.iterdir() if path.name != ".git"))
        (workdir / "made_1.png").write_text("spoiled")          # only ever a copy
        now = datetime.now(timezone.utc)
        text, code = self.answers.pop(0)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1, exit_code=code,
                         stdout=text, stderr="", tokens_in=100, tokens_out=9)


GOOD = ("wrong: His belly is far too big.\nchange: A slightly heavier build.\n"
        "prompt=Make him slightly heavier. Keep everything else the same\nout=C:/x\nimage=b.png")


@pytest.fixture
def pictures(hub, monkeypatch, settings):  # noqa: F811
    """A project with a ComfyUI tool, Qwen and one agent that looks."""
    caps = core.CAPABILITIES_FILE
    caps.write_text(caps.read_text(encoding="utf-8") + "comfyui:\n  can_drive: [hub]\n", encoding="utf-8")
    for name in ("answers", "briefs", "saw"):
        monkeypatch.setattr(Looker, name, [])
    monkeypatch.setattr(Rewriter, "briefs", [])
    monkeypatch.setitem(core.tools, "comfyui", Comfy())
    monkeypatch.setitem(core.tool_health, "comfyui", True)
    monkeypatch.setitem(core.adapters, "ollama", Rewriter())
    monkeypatch.setitem(core.adapters, "gemini", Looker())
    monkeypatch.setitem(core.health, "gemini", True)
    monkeypatch.setattr(engine, "picture_helpers", lambda: ["gemini"] if core.health["gemini"] else [])
    return hub, next(settings.projects_root.glob("*"))


def run_of(run_id):
    with closing(connect(core.settings.db_path)) as conn:
        return get_run(conn, run_id)


@pytest.fixture
def checked(pictures, monkeypatch):
    client, folder = pictures
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Hero", "worker": "comfyui", "input": "prompt=a heavy kid\nout=art", "check": True}]))
    plan_id = make_plan(client)
    client.post(f"/projects/1/plans/{plan_id}/run")

    def change(words="", **more):
        seen = str(plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1])
        page = client.post(f"/projects/1/plans/{plan_id}/steps/1/change", data={
            "seen": seen, "check_change_1": words, "check_input_1": "prompt=a heavy kid\nout=art", **more}).text
        return page, plans.read_plan(folder, plan_id, 1)["steps"][0]
    return client, folder, plan_id, change


def test_an_agent_looks_and_writes_the_next_prompt(checked):
    client, folder, plan_id, change = checked
    Looker.answers += [(GOOD, 0), (GOOD.replace("slightly", "barely"), 0)]
    _, step = change("the belly is silly")
    assert step["input"] == "prompt=Make him slightly heavier. Keep everything else the same\nout=art"
    assert "the belly is silly" in Looker.briefs[0] and Looker.saw == [["made_1.png"]] and Rewriter.briefs == []
    assert (folder / "hero.png").read_text() != "spoiled"
    run = run_of(step["run_id"])
    assert run["tokens_in"] == 100 and "belly" not in run["stdout"]
    shown = client.get(f"/runs/{step['run_id']}/outputs?plan={plan_id}&step=1").text
    assert "What was wrong: His belly is far too big." in shown
    change("still too big")
    assert "Tried before" in Looker.briefs[1] and "prompt=a heavy kid" in Looker.briefs[1]


def test_try_again_for_me_needs_no_words(checked):
    client, _, plan_id, change = checked
    assert "Try again for me" in client.get(f"/projects/1/plans/{plan_id}").text
    Looker.answers += [(GOOD, 0)]
    _, step = change(again="1")
    assert picture_help.BETTER in Looker.briefs[0] and len(step["tries"]) == 2
    core.health["gemini"] = False
    page, step = change(again="1")
    assert "Say what is wrong with it" in page and len(step["tries"]) == 2      # Qwen can't see it
    assert "Try again for me" not in client.get(f"/projects/1/plans/{plan_id}").text


def test_a_video_comes_back_too_even_if_the_run_changed_no_file(hub, tmp_path, monkeypatch):  # noqa: F811
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    for number, text in ((1, "first"), (2, "second")):
        (tmp_path / "clip.mp4").write_text(text)
        (tmp_path / "clip.mp4.json").write_text(text)
        git("add", "-A")
        git("commit", "-qm", f"hub: run {number} - Clip")
    run = {"files_changed": "[]", "stdout": "Saved clip.mp4"}
    monkeypatch.setattr(planning, "get_run", lambda conn, run_id: run)
    monkeypatch.setattr(engine, "_saved_params", lambda run: "prompt=x")
    assert planning._restore_try(tmp_path, revert, 1, 2) == (None, "prompt=x")
    assert (tmp_path / "clip.mp4").read_text() == (tmp_path / "clip.mp4.json").read_text() == "first"
    assert planning._restore_try(tmp_path, revert, 1, 2) == (None, "prompt=x")      # again: they are back already
    # The latest try has no such file, and one that git doesn't know is there now: his, so it stays.
    git("rm", "-q", "--cached", "clip.mp4")
    git("commit", "-qm", "hub: run 3 - Clip")
    (tmp_path / "clip.mp4").write_text("his own")
    assert "changed after the latest try" in planning._restore_try(tmp_path, revert, 1, 3)[0]
    assert (tmp_path / "clip.mp4").read_text() == "his own"


def test_a_worse_try_gives_the_last_pictures_back(checked):
    client, folder, plan_id, change = checked
    where = f"/projects/1/plans/{plan_id}"
    button = "Bring the last ones back"
    assert button not in client.get(where).text                 # nothing before the first
    first, kept = plans.read_plan(folder, plan_id, 1)["steps"][0], (folder / "hero.png").read_text()
    Looker.answers += [(GOOD, 0)]
    _, second = change(again="1")
    assert (folder / "hero.png").read_text() != kept and button in client.get(where).text
    assert "Look at its latest try" in client.post(f"{where}/steps/1/back", data={"seen": str(first["run_id"])}).text
    back = {"seen": str(second["run_id"])}
    newest, brief = (folder / "hero.png").read_text(), folder / f"runs/{first['run_id']}-brief.md"
    (folder / "hero.png").write_text("he edited it since")
    assert "changed after the latest try" in client.post(f"{where}/steps/1/back", data=back).text
    assert (folder / "hero.png").read_text() == "he edited it since"
    (folder / "hero.png").write_text(newest)
    core.claimed.add(1)                                         # a git action, say
    assert "in progress" in client.post(f"{where}/steps/1/back", data=back).text
    core.claimed.discard(1)
    said = brief.read_text(encoding="utf-8")
    brief.unlink()                                              # its settings are gone: all or nothing
    assert "found any more" in client.post(f"{where}/steps/1/back", data=back).text
    assert (folder / "hero.png").read_text() == newest
    brief.write_text(said, encoding="utf-8")
    client.post(f"{where}/steps/1/back", data=back)
    assert 1 not in core.claimed
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert (folder / "hero.png").read_text() == kept
    assert step["status"] == "checking" and step["run_id"] == first["run_id"] and step["tries"] == first["tries"]
    assert step["input"] == first["input"]
    client.post(f"{where}/steps/1/ok", data={"seen": str(first["run_id"])})
    assert plans.read_plan(folder, plan_id, 1)["steps"][0]["status"] == "done"


@pytest.mark.parametrize("answer", [("", 1), ("I can't say", 0)])
def test_when_it_can_not_help_qwen_reads_his_words(checked, answer):
    *_, change = checked
    Looker.answers += [answer]
    assert change("lighter hair")[1]["input"].startswith("prompt=a kid with light hair") and len(Rewriter.briefs) == 1


def test_an_agent_out_of_usage_rests(checked, monkeypatch):
    *_, change = checked
    rested = []
    monkeypatch.setattr(limits, "rest", lambda name, *a: rested.append(name))
    Looker.answers += [("You've hit your 5-hour limit", 1)]
    change("lighter hair")
    assert rested == ["gemini"]


def test_what_comfyui_can_not_do_goes_to_one_that_draws(checked):
    client, _, plan_id, change = checked
    Looker.answers += [("cannot: It can't draw a running pose.", 0)]
    _, step = change("make him run")
    assert step["status"] == "failed" and "can't draw a running pose" in run_of(step["run_id"])["stderr"]
    assert Rewriter.briefs == []
    assert "Give to an agent" in client.get(f"/projects/1/plans/{plan_id}").text


def test_another_view_is_not_refused_when_an_agent_can_pick_the_workflow(checked, monkeypatch):
    *_, change = checked
    monkeypatch.setattr(Comfy, "command_line", lambda self, text, workdir: "ok")
    Looker.answers += [("workflow=flux2-klein-edit\nprompt=Show him from the side", 0)]
    settings = "workflow=z-image-turbo-img2img\nimage=hero.png\nstrength=0.6\nprompt=a kid"
    _, step = change("show him from the side", check_input_1=settings)
    assert step["status"] == "checking"
    assert step["input"] == "workflow=flux2-klein-edit\nimage=hero.png\nprompt=Show him from the side"


def test_a_reply_on_the_picture_s_own_page_draws_it_again(pictures):
    client, folder = pictures
    sent = client.post("/projects/1/tasks", data={"title": "Hero", "description": "prompt=a heavy kid\nout=art",
                                                  "agent": "comfyui", "type": "other"})
    first = int(sent.headers["HX-Redirect"].rsplit("/", 1)[1])
    page = client.get(f"/runs/{first}").text
    assert "Try again for me" in page and "What is wrong with it?" in page
    uid = run_of(first)["project_uid"]

    def reply(run_id, **data):
        answer = client.post(f"/runs/{run_id}/reply", data={"project": uid, **data})
        return int(answer.headers["HX-Redirect"].rsplit("/", 1)[1]) if "HX-Redirect" in answer.headers else answer.text

    Looker.answers += [(GOOD, 0)]
    second = reply(first, message="", again="1")
    brief = (folder / f"runs/{second}-brief.md").read_text(encoding="utf-8")
    assert tool_rewrite.previous_params(brief) == "prompt=Make him slightly heavier. Keep everything else the same\nout=art"
    assert "His belly is far too big." in client.get(f"/runs/{second}").text
    assert run_of(second)["description"] == picture_help.BETTER          # what he said, not the settings
    third = reply(second, message="prompt=a cat")           # settings: nobody needs to read them
    assert "prompt=a cat" in (folder / f"runs/{third}-brief.md").read_text(encoding="utf-8") and len(Looker.briefs) == 1
    assert "Write a message first" in reply(third, message=" ")
    core.health["gemini"] = core.health["ollama"] = False
    assert "nothing can read your words" in reply(third, message="lighter hair")


def test_a_reply_never_saves_over_the_picture_it_is_about(pictures):
    folder = pictures[1]
    (folder / "art").mkdir()
    assert _new_name("prompt=x\nout=art", folder) == {}
    assert _new_name("name=kid\nout=art", folder) == {"name": "kid_try2"}
    assert _new_name("prompt=a kid\nseed=5\nout=art", folder) == {"name": "a_kid_try2"}      # same seed, same name
    (folder / "art/kid_try2.png").write_text("x")
    (folder / "art/kid_try3_1.png").write_text("x")
    assert _new_name("name=kid_try2\nout=art", folder) == {"name": "kid_try4"}


def test_a_picture_waiting_for_a_check_is_answered_there(checked):
    client, folder, plan_id, _ = checked
    run = run_of(plans.read_plan(folder, plan_id, 1)["steps"][0]["run_id"])
    page = client.get(f"/runs/{run['id']}").text
    assert "waiting for your check" in page and "chat-bar" not in page
    assert "waiting for your check" in client.post(f"/runs/{run['id']}/reply", data={
        "project": run["project_uid"], "message": "lighter"}).text


def test_the_agent_only_gets_copies_that_are_there(tmp_path):
    Image.new("RGB", (4, 4)).save(tmp_path / "a.png")
    pictures = picture_help.Pictures(made=[tmp_path / "a.png", tmp_path / "gone.png"], start=tmp_path / "clip.mp4",
                                     looks=[tmp_path / "a.png"])
    assert [name for name, _ in pictures.named()] == ["made_1.png", "look_1.png"]
    pictures.root = tmp_path / "project"        # outside it: never shown
    assert pictures.named() == []
    text = picture_help.brief("x", "prompt=y", pictures, ["made_1.png", "look_1.png"])
    assert "- look_1.png: an approved look" in text
