"""AC1: checks Dan can answer (.ai/plans/answerable-checks.md)."""
import json

import pytest

from app import main, outputs, plans
from app.phone import notify
from app.planner import check_plan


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
])
def test_a_checked_step_stops_only_for_something_dan_can_judge(tmp_path, extra, names, status):
    assert plans.after_check(step(**extra), tmp_path, run(made(tmp_path, *names)))[0] == status


def test_a_picture_the_run_deleted_is_not_something_to_check(tmp_path):
    assert plans.after_check(step(shows="picture"), tmp_path, run(["gone.png"]))[0] == "failed"


def test_an_unchanged_overview_named_in_the_report_counts_but_source_art_does_not(tmp_path):
    made(tmp_path, "art/hero.png", "art/hero_compare.png")
    picture = step(shows="picture")
    assert plans.after_check(picture, tmp_path, run(stdout="Blocked: only `art/hero.png` is here."))[0] == "failed"
    full = str(tmp_path / "art" / "hero_compare.png")
    for report in ("See [it](art/hero_compare.png).", json.dumps({"preview": full}), f"Saved {full}"):
        assert outputs.check_files(tmp_path, [], report) == ["art/hero_compare.png"]
        assert plans.after_check(picture, tmp_path, run(stdout=report))[0] == "checking"


def test_a_report_can_not_name_a_picture_outside_the_project(tmp_path):
    made(tmp_path, "secret_preview.png", "game/a.txt")
    assert outputs.check_files(tmp_path / "game", [], "../secret_preview.png") == []


def test_the_comparison_comes_first_and_the_rest_are_working_files(tmp_path):
    names = made(tmp_path, *(f"layers/part_{n:02}.png" for n in range(50)), "zz_hero_compare.png", "a_preview.png")
    main_files, rest = outputs.for_check(tmp_path, names)
    assert [o.path for o in main_files] == ["zz_hero_compare.png"]
    assert len(rest.files) + rest.more == 51
    assert outputs.choices(tmp_path, names)[0].path == "zz_hero_compare.png"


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


def test_an_agent_whose_check_needs_a_picture_is_asked_for_one():
    asked = main._overview_request(step(check=True, shows="picture", look_for="Is the hat red?"))
    assert "step_1_overview.png" in asked and "Is the hat red?" in asked
    assert main._overview_request(step(check=True)) == "" == main._overview_request(step(shows="picture"))


def test_the_phone_asks_the_question():
    data = {"plan_id": 7, "step": 1, "title": "Hero", "project_name": "Farm", "run_id": 12, "files": [],
            "ask": "Is the hat red?"}
    assert "Look for: Is the hat red?" in notify.check_message(data, "")[1]
