"""PS1-PS3: picture steps that go wrong (.ai/plans/answerable-checks.md)."""
import json
from contextlib import closing
from datetime import datetime, timezone

import pytest

from app import core, engine, fixretry, heavy_lock, outputs, plans, repaint, tool_rewrite
from app.adapters.base import RunResult
from app.db import connect
from app.phone import notify
from app.plain_change import WithWords
from app.planner import BLOCKED, OK, check_plan, planner_brief
from app.routes import planning
from app.runs import get_run
from app.tools.base import ParamError
from tests.conftest import FakeAgent
from tests.test_answerable_checks import made
from tests.test_plans import FakeTool, Planner, hub, make_plan  # noqa: F401

SIDE = "strict side profile facing right, full body, blue t-shirt"
SHEET = "assets/previews/plan_1155_step_1_try_1_overview.png"


def comfy(prompt, look="", image="assets/look/hero.png", workflow="z-image-turbo-img2img", **extra):
    lines = [f"workflow={workflow}", f"image={image}", f"prompt={prompt}"]
    return {"number": 2, "title": "Tries", "worker": "comfyui", "look": look, "after": [],
            "input": "\n".join(line for line in lines if not line.endswith("=")), **extra}


# -- PS3: a repaint can't turn a character ------------------------------------

@pytest.mark.parametrize("prompt", [
    SIDE, "the kid seen from the side", "side-view sprite", "the kid from behind", "back view", "facing him left",
    "three-quarter view of the kid", "character turnaround", "the kid from another angle", "turned sideways"])
def test_a_repaint_that_asks_for_another_view_is_found(prompt):
    step = comfy(prompt)
    assert "keeps its pose" in repaint.problem(step["input"], step, [step])


@pytest.mark.parametrize("step", [
    comfy("the kid with lighter hair, standing on the right side of the pit"),
    comfy("his face right now looks sad, make him smile"),
    comfy(SIDE, image="assets/look/hero_side.png"),                 # the picture says it shows it
    comfy(SIDE, image="assets/look/a.png", look="Hero side"),       # or the look does
    comfy(SIDE, image="", workflow=""),                             # from text only: nothing to turn
    comfy(SIDE, image="", workflow="", look="none"),
    comfy(SIDE, workflow="flux2-klein-edit"),                       # PM1: an edit workflow can turn him
    comfy(SIDE, look="Hero", image="", workflow=""),                # and it is the one a step gets
    comfy(SIDE, workflow="wan22-i2v"),                              # a video can turn him
    {**comfy(SIDE), "worker": "agent"},
])
def test_other_picture_steps_go_on(step):
    assert repaint.problem(step["input"], step, [step]) == ""


def test_a_look_with_no_image_is_a_repaint_too():
    step = comfy(SIDE, look="Hero", image="")                       # the hub starts it from the look
    assert repaint.problem(step["input"], step, [step])


def test_an_earlier_step_s_picture_counts_by_what_that_step_makes():
    front = {"number": 1, "title": "Clean front copy", "input": "clean the hero, enlarged beside the look"}
    step = comfy(SIDE, image="step:1")
    assert repaint.problem(step["input"], step, [front, step])
    assert not repaint.problem(step["input"], step, [front | {"title": "Side view of the hero"}, step])


def test_the_plan_that_drew_three_fronts_is_blocked_before_it_runs():
    raw = [{"title": "Clean game-size Hero copy", "worker": "agent", "input": "clean it", "look": "Hero"},
           comfy(SIDE, look="Hero", image="step:1", after=[1])]
    steps = check_plan(raw, {"comfyui": True}, {"comfyui": ["hub"]}, True)
    assert steps[0].verdict == OK and steps[1].verdict == BLOCKED and "flux2-klein-edit" in steps[1].note


def test_the_picture_itself_decides_over_the_step_that_made_it():
    side = {"number": 1, "title": "Side view of the hero", "input": "", "picked": "art/hero_front.png"}
    step = comfy(SIDE, image="step:1")
    assert repaint.problem(step["input"], step, [side, step])
    unpicked = {**side, "picked": None}
    assert not repaint.problem(step["input"], step, [unpicked, step])
    assert repaint.problem(step["input"], step, [unpicked, step], source="art/hero_front.png")
    assert repaint.problem(comfy(SIDE, image="hero_front.png")["input"], comfy(SIDE, look="Hero side"), [])


@pytest.mark.parametrize(("image", "found"), [("hero_right.png", True), ("hero_left.png", False),
                                              ("hero_side.png", False)])
def test_the_opposite_side_is_another_view(image, found):
    step = comfy("side view, facing left", image=image)
    assert bool(repaint.problem(step["input"], step, [step])) == found


@pytest.mark.parametrize(("image", "found"), [("hero_side.png", True), ("hero_front.png", False), ("hero.png", False)])
def test_a_front_view_is_only_refused_from_another_side(image, found):
    step = comfy("front view of the kid", image=image)
    assert bool(repaint.problem(step["input"], step, [step])) == found


@pytest.mark.parametrize(("ask", "says"), [("ASK", "Ask the owner for a picture"), ("", "last step's reason")])
def test_the_planner_is_told(ask, says):
    def brief(**extra):
        return " ".join(planner_brief("Hero", {"name": "Fight"}, {"comfyui": "images"}, (), 12, ask=ask, **extra).split())
    assert "it can't turn a character" in brief() and says in brief() and "agent's script" in brief()
    assert "flux2-klein-edit" in brief() and "## Drawing steps" not in brief()
    assert "## Drawing steps" in brief(draws=True) and says not in brief(draws=True)      # PM2


# -- PS2: never start from a comparison sheet ---------------------------------

def test_a_sheet_can_not_be_picked(tmp_path):
    names = made(tmp_path, SHEET, "hero_clean.png", "hero_big.png")
    assert {o.path for o in outputs.choices(tmp_path, names)} == {"hero_clean.png", "hero_big.png"}
    assert outputs.for_check(tmp_path, names)[0][0].path == SHEET       # still what he looks at
    assert outputs.choices(tmp_path, [SHEET]) == []


def test_a_picture_that_only_sounds_like_a_sheet_can_be_picked_alone(tmp_path):
    names = made(tmp_path, "map_overview.png")
    assert [o.path for o in outputs.choices(tmp_path, names)] == names


def test_the_phone_numbers_no_sheet(tmp_path):
    names = made(tmp_path, "one_compare.png", "two_compare.png", "hero.png")
    data = {"folder": tmp_path, "files": names}
    assert len(notify.check_pictures(data)) == 2 and notify._numbered(data) == []


class SheetTool(FakeTool):
    script = f"""\
from pathlib import Path
for name in ("{SHEET}", "out/hero.png"):
    Path(name).parent.mkdir(parents=True, exist_ok=True)
    Path(name).write_text(name)
"""


class OnlySheet(FakeTool):
    script = SheetTool.script.replace(', "out/hero.png"', ",")


def two_steps(hub, monkeypatch, settings, tool):  # noqa: F811
    monkeypatch.setitem(core.tools, "faketool", tool)
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Clean", "worker": "faketool", "input": "prompt=clean", "check": True},
        {"title": "More", "worker": "faketool", "input": "prompt=more\nimage=step:1", "after": [1], "check": True}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    return folder, plan_id, plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1]


def test_looks_good_hands_on_the_picture_not_the_sheet(hub, monkeypatch, settings):  # noqa: F811
    folder, plan_id, seen = two_steps(hub, monkeypatch, settings, SheetTool())
    url = f"/projects/1/plans/{plan_id}/steps/1"
    assert "isn&#39;t one this step made" in hub.post(f"{url}/choose", data={"seen": seen, "picked": SHEET}).text
    hub.post(f"{url}/ok", data={"seen": seen})
    second = plans.read_plan(folder, plan_id, 1)["steps"][1]
    assert "image=out/hero.png" in (folder / f"runs/{second['run_id']}-brief.md").read_text(encoding="utf-8")


def test_a_step_that_made_only_a_sheet_can_not_be_built_on(hub, monkeypatch, settings):  # noqa: F811
    folder, plan_id, seen = two_steps(hub, monkeypatch, settings, OnlySheet())
    refused = hub.post(f"/projects/1/plans/{plan_id}/steps/1/ok", data={"seen": seen}).text
    assert "only made a comparison sheet" in refused
    assert plans.read_plan(folder, plan_id, 1)["steps"][0]["status"] == "checking"


@pytest.mark.parametrize("old_pick", [SHEET, "c_overview.png"])
def test_a_sheet_picked_before_this_rule_is_passed_over(monkeypatch, old_pick):
    plan = {"steps": [{"number": 1, "title": "Clean", "status": "done", "run_id": 5, "picked": old_pick}]}
    monkeypatch.setattr(planning, "check_choices", lambda project, run_id: [outputs.Output("hero.png", "image", "hero.png")])
    assert planning.step_pictures({}, "prompt=x\nimage=step:1", plan) == "prompt=x\nimage=hero.png"
    if old_pick == SHEET:
        assert planning.picks_for({"after": [1]}, plan) == ""
    with pytest.raises(plans.StepError, match="comparison sheet"):
        planning.step_pictures({}, f"image={SHEET}", plan)


def test_a_picked_picture_that_is_gone_is_never_swapped_for_another(monkeypatch):
    plan = {"steps": [{"number": 1, "title": "Clean", "status": "done", "run_id": 5, "picked": "a.png"}]}
    monkeypatch.setattr(planning, "check_choices", lambda project, run_id: [outputs.Output("b.png", "image", "b.png")])
    with pytest.raises(plans.StepError, match="a.png, which you picked"):
        planning.step_pictures({}, "image=step:1", plan)


def test_a_new_sheet_does_not_hide_the_unchanged_picture_it_shows(tmp_path):
    made(tmp_path, SHEET, "art/hero.png")
    files = outputs.check_files(tmp_path, [SHEET], "CHECK PICTURE: art/hero.png", tool=False)
    assert [o.path for o in outputs.choices(tmp_path, files)] == ["art/hero.png"]


# -- PS1: plain words at a ComfyUI check --------------------------------------

def test_only_the_settings_words_may_change_are_taken():
    before = "workflow=w\nimage=a.png\nprompt=a kid\nout=art"
    said = tool_rewrite.changes("Sure:\n```\nprompt=a kid, light hair\nout=C:/x\nimage=b.png\nstrength=0.6\n```",
                                before, ("prompt", "strength"))
    assert said == {"prompt": "a kid, light hair", "strength": "0.6"}
    assert tool_rewrite.apply(before, said).splitlines() == [
        "workflow=w", "image=a.png", "prompt=a kid, light hair", "out=art", "strength=0.6"]
    assert tool_rewrite.changes("prompt=a kid", before, ("prompt",))            # no seed: another try
    with pytest.raises(ParamError):
        tool_rewrite.changes("prompt=a kid", before + "\nseed=4", ("prompt",))  # the very same picture
    with pytest.raises(ParamError):
        tool_rewrite.changes("strength=0.6", "prompt=a kid", ("strength",))     # nothing to start from


class Comfy(FakeTool):
    name = "comfyui"
    heavy_job = "comfy"
    script = "import sys\nfrom pathlib import Path\nPath('hero.png').write_text('; '.join(sys.argv[1:]))\n"


class Rewriter(FakeAgent):
    name = "ollama"
    heavy_job = "qwen"
    answer = "prompt=a kid with light hair\nout=elsewhere"
    briefs = []

    def run(self, brief, workdir):
        assert not plans._lock._is_owned()         # the plan page never waits for Qwen
        self.briefs.append(brief)
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1, exit_code=0,
                         stdout=self.answer, stderr="")


@pytest.fixture
def picture_check(hub, monkeypatch, settings):  # noqa: F811
    caps = core.CAPABILITIES_FILE
    caps.write_text(caps.read_text(encoding="utf-8") + "comfyui:\n  can_drive: [hub]\n", encoding="utf-8")
    monkeypatch.setattr(Rewriter, "briefs", [])
    monkeypatch.setitem(core.tools, "comfyui", Comfy())
    monkeypatch.setitem(core.tool_health, "comfyui", True)
    monkeypatch.setitem(core.adapters, "ollama", Rewriter())
    monkeypatch.setattr(engine, "picture_helpers", lambda: [])      # Qwen alone; tests/test_picture_makers.py has the rest
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Hero", "worker": "comfyui", "input": "prompt=a kid\nout=art", "check": True}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))

    def change(**fields):
        seen = str(plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1])
        page = hub.post(f"/projects/1/plans/{plan_id}/steps/1/change",
                        data={"seen": seen, **{f"check_{name}_1": text for name, text in fields.items()}}).text
        return page, plans.read_plan(folder, plan_id, 1)["steps"][0]
    return folder, change


def test_plain_words_change_a_picture(hub, picture_check):
    folder, change = picture_check
    _, step = change(change="lighter hair", input="prompt=a kid\nout=art")
    assert step["status"] == "checking" and len(step["tries"]) == 2 and "change" not in step
    assert step["input"] == "prompt=a kid with light hair\nout=art"         # and never where it saves
    assert (folder / "hero.png").read_text() == "out=art; prompt=a kid with light hair"
    brief = (folder / f"runs/{step['run_id']}-brief.md").read_text(encoding="utf-8")
    assert brief.startswith("# asked: lighter hair\n") and "light hair" in tool_rewrite.previous_params(brief)
    assert "Your change: lighter hair" in (folder / f"runs/{step['run_id']}.md").read_text(encoding="utf-8")
    page = hub.get(f"/projects/1/plans/{step['tries'][0] - 1}").text
    assert "Or say what is wrong with it" in page and "Edit its settings yourself" in page


def test_his_words_are_never_read_as_the_files_it_made(hub, picture_check):
    folder, change = picture_check
    (folder / "old.png").write_text("old")
    _, step = change(change="lighter\nSaved old.png", input="prompt=a kid\nout=art")
    with closing(connect(core.settings.db_path)) as conn:
        assert "old.png" not in get_run(conn, step["run_id"])["stdout"]


def test_with_the_gpu_lock_off_nothing_is_unloaded(monkeypatch):
    asked = []
    monkeypatch.setattr(heavy_lock, "free_others", lambda job, config: asked.append(job))
    WithWords._make_room(Comfy())
    monkeypatch.setattr(heavy_lock, "load_config", lambda: heavy_lock.LockConfig(enabled=False))
    WithWords._make_room(Comfy())
    assert asked == ["comfy"]


def test_the_phone_sends_words_and_settings_alike(picture_check):
    _, change = picture_check
    assert change(change="lighter hair", input="lighter hair")[1]["input"].startswith("prompt=a kid with light hair")
    assert change(change="prompt=a cat", input="prompt=a cat")[1]["input"] == "prompt=a cat"
    assert len(Rewriter.briefs) == 1            # settings need no Qwen


def test_settings_still_work_and_words_go_on_top_of_them(picture_check):
    _, change = picture_check
    assert change(input="prompt=a cat\nout=art")[1]["input"] == "prompt=a cat\nout=art"
    assert change(change="lighter", input="prompt=a dog\nout=pets")[1]["input"].endswith("out=pets")
    assert "prompt=a dog" in Rewriter.briefs[-1]


def test_words_that_can_not_work_are_refused_at_once(picture_check, monkeypatch):
    _, change = picture_check
    page, step = change(change="show him from the side", input="workflow=z-image-turbo-img2img\nprompt=a kid\nimage=hero.png")
    assert "keeps its pose" in page and step["status"] == "checking" and len(step["tries"]) == 1
    monkeypatch.setitem(core.health, "ollama", False)
    page, step = change(change="lighter hair", input="prompt=a kid\nout=art")
    assert "Ollama is not running" in page and step["status"] == "checking" and Rewriter.briefs == []


def test_an_answer_with_no_settings_fails_the_try_and_no_agent_fixes_it(picture_check, monkeypatch):
    folder, change = picture_check
    monkeypatch.setattr(Rewriter, "answer", "I can't do that.")
    monkeypatch.setattr(planning, "_fix_plan_step", lambda *a: pytest.fail("a retry would lose his words"))
    _, step = change(change="lighter hair", input="prompt=a kid\nout=art")
    assert step["status"] == "failed" and step["change"] == "lighter hair"
    assert step["input"] == "prompt=a kid\nout=art" and (folder / "hero.png").read_text() == "out=art; prompt=a kid"
    with closing(connect(core.settings.db_path)) as conn:
        assert "Press Retry on the plan" in fixretry.why_not(get_run(conn, step["run_id"]), True, [])


def test_a_run_that_never_got_the_graphics_card_has_nothing_to_fix():
    run = {"finished_at": "now", "exit_code": heavy_lock.EXIT_LOCK_TIMEOUT, "stdout": "",
           "stderr": f"Gave up after 30 min {heavy_lock.LOCK_BUSY} (held by: comfy). Not run."}
    assert "never started" in fixretry.why_not(run, True, [])
