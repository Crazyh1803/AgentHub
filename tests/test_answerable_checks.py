"""AC1: checks Dan can answer (.ai/plans/answerable-checks.md)."""
import json
import threading
from contextlib import closing

import pytest

from app import core, engine, outputs, plans
from app.db import connect
from app.phone import notify
from app.phone.chat import Chat
from app.planner import check_plan
from app.routes import planning
from tests.test_plans import PictureTool, Planner, hub, make_plan  # noqa: F401


def made(folder, *names):
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x")
    return list(names)


def run(changed=(), stdout=""):
    return {"id": 12, "files_changed": json.dumps(list(changed)), "stdout": stdout}


def step(**extra):
    return {"number": 1, "title": "Hero", "worker": "agent", "task_type": "other", **extra}


@pytest.mark.parametrize(("extra", "names", "status"), [
    ({"task_type": "code"}, ["rig.gd"], "done"),                            # code: never Dan's to review
    ({"task_type": "code"}, [], "done"),
    ({"task_type": "other"}, ["tool.py", "STATE.md"], "done"),
    ({"task_type": "code"}, ["rig.gd", "hero.png"], "checking"),            # code that made a picture
    ({"task_type": "docs"}, ["posts/script.yaml"], "checking"),             # text he can read
    ({"task_type": "docs"}, [], "checking"),                                # its answer is the report
    ({"shows": "picture"}, [], "failed"),
    ({"shows": "picture", "task_type": "code"}, ["rig.gd"], "failed"),
    ({"shows": "picture", "worker": "blender_script"}, ["rig.blend"], "done"),
    ({"shows": "picture", "worker": "comfyui"}, ["hero.png"], "checking"),
    ({"worker": "dan_voice"}, ["voice.wav"], "checking"),
    ({"shows": "picture"}, ["voice.wav"], "failed"),                        # a sound is not a picture
])
def test_a_checked_step_stops_only_for_something_dan_can_judge(tmp_path, extra, names, status):
    assert plans.after_check(step(**extra), tmp_path, run(made(tmp_path, *names), "Done."))[0] == status


def test_a_picture_the_run_deleted_is_not_something_to_check(tmp_path):
    assert plans.after_check(step(shows="picture"), tmp_path, run(["gone.png"]))[0] == "failed"


@pytest.mark.parametrize(("worker", "status"), [("agent", "failed"), ("ollama", "failed"), ("faketool", "done")])
def test_a_blank_report_is_never_a_check(tmp_path, worker, status):
    assert plans.after_check(step(worker=worker), tmp_path, run(stdout=" \n"))[0] == status


def test_an_agent_must_declare_an_unchanged_picture_not_just_mention_it(tmp_path):
    made(tmp_path, "art/hero compare.png")
    picture = step(shows="picture")
    blocked = "Blocked: the last try left `art/hero compare.png`.\nSaved art/hero compare.png"
    assert plans.after_check(picture, tmp_path, run(stdout=blocked))[0] == "failed"
    for line in ("CHECK PICTURE: art/hero compare.png", "- **CHECK PICTURE:** `art/hero compare.png`"):
        assert plans.result_files(picture, tmp_path, run(stdout="Same as before.\n" + line)) == ["art/hero compare.png"]


def test_a_tool_that_made_the_same_picture_again_still_has_a_check(tmp_path):
    made(tmp_path, "art/my hat_1.png", "in.png")
    tool = step(worker="blender_script", shows="picture")
    full = json.dumps({"image": str(tmp_path / "in.png"), "out": str(tmp_path / "art" / "my hat_1.png")})
    for report in ("Saved art/my hat_1.png\n", f"AK: {full}"):
        assert plans.result_files(tool, tmp_path, run(stdout=report)) == ["art/my hat_1.png"]
        assert plans.after_check(tool, tmp_path, run(stdout=report))[0] == "checking"


def test_a_report_can_not_name_a_picture_outside_the_project(tmp_path):
    made(tmp_path, "secret.png", "game/a.txt")
    assert outputs.check_files(tmp_path / "game", [], "CHECK PICTURE: ../secret.png", tool=False) == []


def test_the_comparison_comes_first_and_the_rest_are_working_files(tmp_path):
    names = made(tmp_path, *(f"layers/part_{n:02}.png" for n in range(50)), "zz_hero_compare.png", "a_preview.png")
    main_files, rest = outputs.for_check(tmp_path, names)
    assert [o.path for o in main_files] == ["zz_hero_compare.png"]
    assert len(rest.files) + rest.more == 51
    assert "zz_hero_compare.png" not in [o.path for o in outputs.choices(tmp_path, names)]     # PS2: only to look at


def test_without_an_overview_the_first_six_pictures_are_the_main_ones(tmp_path):
    main_files, rest = outputs.for_check(tmp_path, made(tmp_path, *(f"take_{n}.png" for n in range(8))))
    assert len(main_files) == 6 and len(rest.files) == 2


def test_the_question_is_the_planner_s_or_a_plain_one(tmp_path):
    pair = run(made(tmp_path, "a.png", "b.png"))
    assert plans.check_question(step(look_for="Is the hat red?"), tmp_path, pair) == "Is the hat red?"
    assert plans.check_question(step(worker="comfyui"), tmp_path, pair).startswith("Which one")
    assert plans.check_question(step(), tmp_path, pair).startswith("Does this look like")
    assert plans.check_question(step(), tmp_path, run()) == "Is this what you wanted?"


def test_a_new_plan_drops_code_checks_and_marks_picture_steps():
    steps = check_plan([
        {"title": "Rig", "worker": "agent", "task_type": "code", "check": True},
        {"title": "Layers", "worker": "agent", "task_type": "code", "check": True, "shows": "picture",
         "look_for": "Do the\nshoulders match?"},
        {"title": "Art", "worker": "faketool", "input": "prompt=x"},
        {"title": "Use it", "worker": "agent", "task_type": "code", "after": [3]},
    ], {"faketool": True}, {"faketool": ["hub"]}, True)
    plans.mark_checks(steps, lambda worker, text: worker == "faketool")
    assert [s.check for s in steps[:4]] == [False, True, True, False]
    assert steps[1].look_for == "Do the shoulders match?" and steps[2].shows == "picture"
    kept = plans.raw_steps(plans.new_plan("x", steps, {}))
    assert kept[1]["look_for"] == "Do the shoulders match?" and kept[1]["shows"] == "picture"


def test_an_agent_whose_check_needs_a_picture_is_asked_for_one_of_its_own():
    picture = step(check=True, shows="picture", look_for="Is the hat red?")
    asked = planning._overview_request(picture, 7)
    assert "CHECK PICTURE: assets/previews/plan_7_step_1_try_1_overview.png" in asked and "Is the hat red?" in asked
    assert "plan_8_step_1_try_1" in planning._overview_request(picture, 8)          # another plan's same step
    assert "try_3" in planning._overview_request(picture | {"tries": [4, 5]}, 7)
    assert planning._overview_request(step(check=True), 7) == "" == planning._overview_request(step(shows="picture"), 7)


@pytest.mark.parametrize(("line", "found"), [
    ("HUB preview: assets/previews/rig.png", "assets/previews/rig.png"),
    ("HUB glb: assets/models/rig.glb (12 KB)", "assets/models/rig.glb"),
    ("Preview drawn by the hub: assets/previews/rig.png", "assets/previews/rig.png"),
    ("Saved by the hub: assets/models/rig.glb, assets/previews/rig.png", "assets/previews/rig.png"),
    ("HUB sprites: 8 x 64px in assets/sprites/rig", "assets/sprites/rig/e.png"),
])
def test_the_hub_s_own_tools_say_what_they_made(tmp_path, line, found):
    made(tmp_path, "assets/previews/rig.png", "assets/models/rig.glb", "assets/sprites/rig/e.png")
    tool = step(worker="blender", shows="picture")
    assert found in plans.result_files(tool, tmp_path, run(stdout=line))
    assert plans.after_check(tool, tmp_path, run(stdout=line))[0] == "checking"


def test_the_phone_asks_the_question():
    data = {"plan_id": 7, "step": 1, "title": "Hero", "project_name": "Farm", "run_id": 12, "files": [],
            "ask": "Is the hat red?"}
    assert "Look for: Is the hat red?" in notify.check_message(data, "")[1]


def test_the_phone_sends_the_main_picture_not_the_working_files(tmp_path):
    names = made(tmp_path, "layer_1.png", "layer_2.png", "hero_overview.png")
    data = {"folder": tmp_path, "files": names}
    assert [pick for _, pick in notify.check_pictures(data)] == ["hero_overview.png"]


@pytest.fixture
def picture_plan(hub, monkeypatch, settings):  # noqa: F811
    monkeypatch.setitem(core.tools, "faketool", PictureTool())
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Crops", "worker": "faketool", "input": "prompt=crops", "check": True, "look_for": "Which carrot?"},
        {"title": "More", "worker": "faketool", "input": "prompt=single\nimage=step:1", "after": [1]},
    ]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    return next(settings.projects_root.glob("*")), plan_id


def test_looks_good_is_refused_until_a_picture_a_later_step_needs_is_picked(hub, picture_plan):  # noqa: F811
    folder, plan_id = picture_plan
    seen = plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1]
    page = hub.get(f"/runs/{seen}/outputs?plan={plan_id}&step=1").text
    assert "Which carrot?" in page and "step 2 starts from it" in page and page.count("Use this one</button>") == 2
    refused = hub.post(f"/projects/1/plans/{plan_id}/steps/1/ok", data={"seen": seen}).text
    assert "Pick one picture" in refused
    assert plans.read_plan(folder, plan_id, 1)["steps"][0]["status"] == "checking"
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/choose", data={"seen": seen, "picked": "out/carrot.png"})
    assert plans.read_plan(folder, plan_id, 1)["steps"][0]["picked"] == "out/carrot.png"


def test_a_redo_that_makes_no_picture_fails_and_keeps_dan_s_notes(hub, monkeypatch, settings):  # noqa: F811
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Hero", "worker": "agent", "task_type": "docs", "check": True}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    seen = plan["steps"][0]["tries"][-1]
    plan["steps"][0]["shows"] = "picture"
    plans.write_plan(folder, plan_id, plan)
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/change", data={"seen": seen, "check_change_1": "wider chin"})
    redone = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert redone["status"] == "failed" and redone["run_id"] != seen
    assert redone["change"] == "wider chin" and redone["redo_of"] == seen


def test_a_video_can_not_be_picked_for_a_step_that_starts_from_a_picture(hub, picture_plan, monkeypatch):  # noqa: F811
    folder, plan_id = picture_plan
    seen = plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1]
    monkeypatch.setattr(planning, "check_choices", lambda project, run_id: [
        outputs.Output("out/a.png", "image", picture="out/a.png"), outputs.Output("out/b.mp4", "video")])
    refused = hub.post(f"/projects/1/plans/{plan_id}/steps/1/choose", data={"seen": seen, "picked": "out/b.mp4"}).text
    assert "Pick one picture" in refused
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/ok", data={"seen": seen})     # one image: no pick needed
    assert plans.read_plan(folder, plan_id, 1)["steps"][0]["status"] == "done"


def test_the_phone_numbers_the_pictures_a_later_step_needs(tmp_path):
    names = made(tmp_path, "a.png", "b.png", "c_overview.png", "d.mp4")
    data = {"folder": tmp_path, "files": names, "pick_for": [2], "plan_id": 7, "step": 1, "run_id": 12}
    assert sorted(pick for _, pick in notify.check_pictures(data)) == ["a.png", "b.png"]     # PS2: never the sheet
    assert "Step 2 starts from one of these pictures" in notify.check_message(data, "")[1]


def test_the_phone_keeps_a_check_open_when_a_picture_must_be_picked(monkeypatch):
    from types import SimpleNamespace
    chat = Chat.__new__(Chat)
    chat._hub = SimpleNamespace(plan_check=lambda *args: f"{plans.PICK_FIRST}: step 2 starts from it.")
    chat._hub_url, chat._lock, chat._pending = (lambda: ""), threading.Lock(), {}
    pending = SimpleNamespace(kind="check", project=SimpleNamespace(uid="x"), plan_id=7, step=1, check_run=12)
    assert "Pick one picture" in chat._check_answer("ok", pending, "", "tok")
    assert chat._pending == {"tok": pending}


def test_a_step_edited_to_only_report_no_longer_needs_a_picture(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine, "_makes_pictures", lambda worker, text: "info" not in text)
    hub_step = {"number": 1, "title": "Rig", "worker": "faketool", "input": "do=info", "shows": "picture"}
    with closing(connect(core.settings.db_path)) as conn:
        project = conn.execute("SELECT * FROM projects WHERE id = 1").fetchone()
    planning._prepare_step(project, hub_step, {"steps": [hub_step]})
    assert hub_step["shows"] == ""
    planning._prepare_step(project, hub_step | {"input": "do=preview"}, {"steps": [hub_step]})
