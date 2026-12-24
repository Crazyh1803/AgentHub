"""Plans (v0.4 steps 3-5): the plan file, running it, and the plan pages."""

import json
import os
import re
import threading
from contextlib import closing
from datetime import datetime, timezone
from html import unescape

import pytest
import yaml
from conftest import FakeAgent, FakeTool, link

from app import events, limits, main, outputs, planner, plans
from app import phone_view
from app.routes import planning as planning_routes
from app.routes import hub_settings as hub_settings_routes
from app import engine
from app import core
from app.phone import notify
from app.adapters.base import RunResult
from app.db import connect
from app.runs import get_run


def result(stdout="", exit_code=0):
    now = datetime.now(timezone.utc)
    return RunResult(agent="x", started_at=now, finished_at=now, duration_s=0,
                     exit_code=exit_code, stdout=stdout, stderr="")


def check(raw):
    return planner.check_plan(raw, {"faketool": True}, {"faketool": ["hub"]}, True)


# --- pure parts ----------------------------------------------------------------

def test_renumber_drops_deleted_rows_and_follows_their_numbers():
    rows = [
        {"number": 1, "title": "A", "after": []},
        {"number": 2, "title": "B", "after": [1], "delete": True},
        {"number": 3, "title": "C", "after": [1, 2]},
        {"number": None, "title": "New", "after": [3]},
    ]
    assert planner.renumber(rows) == [
        {"title": "A", "after": []},
        {"title": "C", "after": [1]},
        {"title": "New", "after": [2]},
    ]


def test_the_planner_brief_names_the_workers_rules_limit_and_format():
    brief = planner.planner_brief(
        "A farming game", {"name": "Farm", "goal": "Relax", "type": "game"},
        {"comfyui": "Makes images.\n  Parameters: prompt=..."},
        [planner.Rule("comfyui", ("sprite",))], 12, ["src/main.py"])
    assert "at most 12 steps" in brief
    assert "do not create, edit or run anything" in brief
    assert "- comfyui: Makes images. Parameters: prompt=..." in brief
    assert "- sprite: comfyui" in brief
    assert "- src/main.py" in brief
    assert "## Project goal\nRelax" in brief
    assert '"worker"' in brief
    assert "## Stops for the owner's check" in brief and '"check":     true' in brief


def test_the_format_s_example_marks_its_first_step_for_a_check():
    example = planner.PLAN_FORMAT.split("Example:\n", 1)[1]
    first, second = check(json.loads(example, strict=False))[:2]     # its inputs hold raw newlines
    assert (first.check, second.check) == (True, False)


def test_parse_plan_finds_the_json_inside_a_sentence():
    assert planner.parse_plan('Here you go:\n[{"title": "A"}]\nGood luck!') == [{"title": "A"}]


def test_unfence_takes_the_text_out_of_one_fence():
    assert plans.unfence("```markdown\n# Items\n- hoe\n```") == "# Items\n- hoe"
    assert plans.unfence("plain text") == "plain text"


def test_save_new_plan_writes_the_checked_plan(tmp_path):
    answer = result('[{"title": "Sprites", "worker": "faketool", "input": "x=1"}, {"title": "Code", "after": [1]}]')
    plans.save_new_plan(answer, tmp_path, 7, "A game", {"agent": "claude_code", "model": "haiku", "run_id": 7}, check)
    plan = plans.read_plan(tmp_path, 7)
    assert plan["status"] == "draft"
    assert plan["planned_by"]["model"] == "haiku"
    assert [(s["number"], s["worker"], s["status"], s["after"]) for s in plan["steps"]] == [
        (1, "faketool", "pending", []), (2, "agent", "pending", [1]), (3, "agent", "pending", [2])]
    assert plan["steps"][2]["final"]                    # the hub's independent review
    assert plans.list_plans(tmp_path) == [(7, plan)]


def test_a_new_plan_marks_picture_steps_that_later_steps_use(tmp_path):
    # IP3: the planner didn't mark them; a looked-at tool with dependants stops anyway.
    answer = result(json.dumps([
        {"title": "Concept", "worker": "faketool", "input": "x=1"},
        {"title": "Sheet", "worker": "faketool", "input": "x=2", "after": [1]},
        {"title": "Loose art", "worker": "faketool", "input": "x=3"},
        {"title": "Notes", "worker": "ollama", "input": "x"},
        {"title": "Code", "after": [2, 4]},
    ]))
    plans.save_new_plan(answer, tmp_path, 7, "A game", {}, check, looked_at=lambda worker, text: worker == "faketool")
    marked = {s["title"]: s["check"] for s in plans.read_plan(tmp_path, 7)["steps"]}
    assert marked["Concept"] and marked["Sheet"]           # later steps build on them
    assert not marked["Loose art"]                          # nothing waits for it
    assert not marked["Notes"] and not marked["Code"]       # not pictures


def test_plans_without_a_looked_at_tool_mark_nothing(tmp_path):
    answer = result('[{"title": "Sprites", "worker": "faketool", "input": "x=1"}, {"title": "Code", "after": [1]}]')
    plans.save_new_plan(answer, tmp_path, 7, "A game", {}, check)
    assert [s["check"] for s in plans.read_plan(tmp_path, 7)["steps"]] == [False, False, False]


def test_the_hub_marks_steps_of_its_picture_tools(hub, monkeypatch, settings):
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Crop sprites", "worker": "faketool", "input": "prompt=crops"},
        {"title": "Item names", "worker": "ollama", "after": [1]},
    ]))
    monkeypatch.setattr(core.tools["faketool"], "looked_at", True, raising=False)
    plan_id = make_plan(hub)
    steps = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)["steps"]
    assert [s["check"] for s in steps[:2]] == [True, False]
    # Dan unticks it; an edit keeps his choice.
    form = {"title_1": "Crop sprites", "worker_1": "faketool", "input_1": "prompt=crops",
            "title_2": "Item names", "worker_2": "ollama", "input_2": "x", "after_2": "1"}
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    steps = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)["steps"]
    assert steps[0]["check"] is False


def test_every_picture_and_model_tool_is_looked_at():
    from app.tools import (blender, blender_make, blender_script, comfyui, hullyeah, mesh_finish, model3d, openscad,
                           sculta, sprites)
    from app.tools.base import Tool
    looked = [comfyui.ComfyUI, model3d.Model3D, blender.Blender, blender_make.BlenderMake, blender_script.BlenderScript,
              sprites.Sprites, sculta.Sculta, openscad.OpenSCAD, mesh_finish.MeshFinish, hullyeah.Hullyeah]
    assert all(tool.looked_at for tool in looked) and not Tool.looked_at


def test_a_blender_step_that_only_reports_numbers_is_not_marked():
    from app.tools.blender import Blender
    assert not Blender().makes_pictures({"do": "info"})
    assert Blender().makes_pictures({"do": "info,preview"}) and Blender().makes_pictures({})
    assert engine._makes_pictures("blender", "do=preview") and not engine._makes_pictures("blender", "do=info")
    assert not engine._makes_pictures("no such tool", "x=1")


def test_a_dropped_step_keeps_the_later_steps_waiting_for_the_right_ones():
    # IP3 review: a dropped row shifted the numbers, and a wait was lost.
    steps = check([{"title": "A", "worker": "ollama", "input": "a"}, {"title": "B", "worker": "faketool", "input": "b=1"},
                   {"title": "C", "worker": "faketool", "input": "c=1", "after": [1]},
                   {"title": "D", "worker": "ollama", "input": "d", "after": [2, 3]}])
    plan = plans.new_plan("x", steps, {})
    plan["steps"][1]["status"] = plans.DROPPED
    again = check(plans.raw_steps(plan))
    assert [(s.title, s.after) for s in again][:3] == [("A", ()), ("C", (1,)), ("D", (2,))]


def test_an_unusable_answer_fails_the_planner_run(tmp_path):
    answer = result("Sorry, I can't plan that.")
    plans.save_new_plan(answer, tmp_path, 7, "A game", {}, check)
    assert answer.exit_code == 1
    assert "Plan error: The plan is not valid JSON" in answer.stderr
    assert plans.read_plan(tmp_path, 7) is None


def test_write_answer_writes_a_qwen_step_s_file(tmp_path):
    plans.write_answer("notes/items.md")(result("```\n- hoe\n- seeds\n```"), tmp_path)
    assert (tmp_path / "notes" / "items.md").read_text(encoding="utf-8") == "- hoe\n- seeds\n"
    plans.write_answer("notes/nope.md")(result("x", exit_code=1), tmp_path)
    assert not (tmp_path / "notes" / "nope.md").exists()


def test_next_step_waits_for_finished_steps_and_settle_sums_up():
    plan = {"status": "running", "steps": [
        {"number": 1, "after": [], "status": "failed"},
        {"number": 2, "after": [1], "status": "pending"},
        {"number": 3, "after": [], "status": "pending"},
    ]}
    assert plans.next_step(plan)["number"] == 3
    plan["steps"][2]["status"] = "done"
    assert plans.next_step(plan) is None
    assert plans.waiting_on(plan, plan["steps"][1]) == [1]
    plans.settle(plan)
    assert plan["status"] == "attention"
    plan["steps"][0]["status"] = "skipped"
    assert plans.next_step(plan)["number"] == 2


@pytest.mark.parametrize(("statuses", "expected"), [
    (("checking", "done"), "checking"),
    (("checking", "failed"), "attention"),
    (("done", "done"), "done"),
])
def test_settle_counts_steps_waiting_for_a_check(statuses, expected):
    plan = {"status": "running", "steps": [{"status": status} for status in statuses]}
    plans.settle(plan)
    assert plan["status"] == expected


@pytest.mark.parametrize(("status", "step_status", "seen_run", "message"), [
    ("checking", "checking", 11, "ran again"),
    ("checking", "done", 12, "isn't waiting"),
    ("stopped", "checking", 12, "isn't waiting"),
])
def test_answer_check_refuses_an_answer_that_no_longer_applies(tmp_path, status, step_status, seen_run, message):
    plan = {"status": status, "steps": [{"number": 1, "status": step_status, "tries": [11, 12]}]}
    plans.write_plan(tmp_path, 7, plan)

    error, saved = plans.answer_check(tmp_path, 7, 1, 1, seen_run)

    assert saved is None and message in error
    assert plans.read_plan(tmp_path, 7) == plan


def test_answer_check_accepts_the_latest_try(tmp_path):
    plans.write_plan(tmp_path, 7, {"status": "checking", "steps": [
        {"number": 1, "status": "checking", "tries": [11, 12]},
    ]})

    error, saved = plans.answer_check(tmp_path, 7, 1, 1, 12)

    assert error is None
    assert saved["steps"][0]["status"] == "done"
    assert plans.read_plan(tmp_path, 7) == saved


@pytest.mark.parametrize("worker", ["agent", "ollama", "faketool"])
def test_answer_check_requires_the_right_change_for_the_worker(tmp_path, worker):
    step = {"number": 1, "status": "checking", "worker": worker, "input": "prompt=old", "tries": [12]}
    plan = {"status": "checking", "steps": [step]}
    plans.write_plan(tmp_path, 7, plan)

    if worker == "faketool":
        refused = [{"change": "make it larger"}, {"new_input": " prompt=old "}]
        accepted = {"new_input": " prompt=new "}
        expected = {"input": "prompt=new"}
    else:
        refused = [{"change": " ", "new_input": "prompt=new"}, {"change": " "}, {"change": ""}]
        accepted = {"change": " make it larger "}
        expected = {"input": "prompt=old", "change": "make it larger"}

    for answer in refused:
        error, saved = plans.answer_check(tmp_path, 7, 1, 1, 12, **answer)
        assert error and saved is None
        assert plans.read_plan(tmp_path, 7) == plan

    error, saved = plans.answer_check(tmp_path, 7, 1, 1, 12, **accepted)
    assert error is None
    changed = saved["steps"][0]
    assert (changed["status"], changed["redo_of"], changed["tries"]) == ("pending", 12, [12])
    assert changed["input"] == expected["input"]
    assert changed.get("change") == expected.get("change")
    assert plans.read_plan(tmp_path, 7) == saved


def test_recheck_keeps_a_step_waiting_for_a_check_and_its_redo_details():
    step = plans.step_dict(check([{"title": "Items", "worker": "ollama", "check": True}])[0], "checking", 12)
    details = {"tries": [11, 12], "change": "make it larger", "redo_of": 11,
               "note": "waiting for your check (run #12)"}
    step.update(details)
    plan = {"status": "checking", "steps": [step]}

    plans.recheck(plan, plans.raw_steps(plan), check)

    saved = plan["steps"][0]
    assert (saved["status"], saved["run_id"], saved["check"]) == ("checking", 12, True)
    assert {key: saved[key] for key in details} == details


def test_a_plan_left_running_by_a_restart_reads_as_needing_attention(tmp_path):
    plans.write_plan(tmp_path, 3, {"status": "running", "steps": [{"number": 1, "status": "running", "note": ""}]})
    plan = plans.read_plan(tmp_path, 3, project_id=99)
    assert plan["status"] == "attention"
    assert plan["steps"][0]["status"] == "failed"
    assert "the hub stopped" in plan["steps"][0]["note"]


# --- through the web pages ------------------------------------------------------

class Planner(FakeAgent):
    """An agent that answers with a plan (and records the brief it got)."""

    answer = json.dumps([
        {"title": "Crop sprites", "worker": "faketool", "input": "prompt=crops", "reason": "free"},
        {"title": "Item names", "worker": "ollama", "input": "Five crop names", "file": "notes/items.md"},
        {"title": "Inventory code", "worker": "agent", "task_type": "code", "after": [1, 2]},
    ])

    def run(self, brief, workdir):
        type(self).last_brief = brief
        type(self).last_model = self.model
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1,
                         exit_code=0, stdout=self.answer, stderr="")


DEFAULT_ANSWER = Planner.answer

class Qwen(FakeAgent):
    name = "ollama"

    def run(self, brief, workdir):
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1,
                         exit_code=0, stdout="- wheat\n- corn", stderr="")


class BrokenTool(FakeTool):
    script = "import sys; sys.exit(3)"


@pytest.fixture
def hub(client, monkeypatch, tmp_path):
    """A game project, a fake tool, Qwen and two agents: claude_code plans,
    codex does the agent steps."""
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("faketool:\n  can_drive: [hub]\nclaude_code:\n  models: [haiku, opus]\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool()})
    monkeypatch.setattr(core, "tool_health", {"faketool": True})
    monkeypatch.setattr(core, "adapters", {"claude_code": Planner(), "codex": FakeAgent(), "ollama": Qwen()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True, "ollama": True})
    client.post("/projects", data={"name": "Farm", "type": "game"})
    return client


def make_plan(client):
    response = client.post("/projects/1/plans", data={"description": "A farming game\nwith crops"})
    return int(response.headers["HX-Redirect"].rsplit("/", 1)[1])


def test_a_plan_is_saved_while_a_page_reads_it(tmp_path, monkeypatch):
    """Windows refuses to replace an open file: the plan's thread died of it,
    and the plan stayed running (found by CI, RV4)."""
    plans.write_plan(tmp_path, 1, {"status": "running"})
    reading = plans.plan_path(tmp_path, 1).open(encoding="utf-8")
    threading.Timer(0.3, reading.close).start()
    plans.write_plan(tmp_path, 1, {"status": "done"})
    assert plans.read_plan(tmp_path, 1) == {"status": "done"}

    real, tries = os.replace, []

    def refuse(*args):
        tries.append(args)
        raise PermissionError("in use")
    monkeypatch.setattr(plans.os, "replace", refuse)
    monkeypatch.setattr(plans, "SWAP_S", 0.1)
    with pytest.raises(PermissionError):            # not forever
        plans.write_plan(tmp_path, 1, {"status": "draft"})
    assert len(tries) > 1

    answers = iter([PermissionError("in use")])

    def refuse_once(*args):
        for error in answers:
            raise error
        real(*args)
    monkeypatch.setattr(plans.os, "replace", refuse_once)
    plans.write_plan(tmp_path, 1, {"status": "draft"})
    assert plans.read_plan(tmp_path, 1) == {"status": "draft"}


def test_a_start_that_cannot_be_saved_leaves_the_project_free(tmp_path, monkeypatch):
    plan = {"status": "draft", "steps": []}
    plans.write_plan(tmp_path, 1, plan)
    real = plans.write_plan
    assert plans.claim(77)
    monkeypatch.setattr(plans, "write_plan", lambda *a: (_ for _ in ()).throw(PermissionError("in use")))
    with pytest.raises(PermissionError):
        plans.start_unchanged(tmp_path, 1, 77, plan)
    monkeypatch.setattr(plans, "write_plan", real)
    assert plans.claim(77)                          # free to start again
    assert plans.start_unchanged(tmp_path, 1, 77, plan)
    plans._active.discard(77)


def test_make_plan_runs_a_cheap_agent_and_links_the_plan(hub, settings):
    plan_id = make_plan(hub)
    assert Planner.last_model == "haiku"
    assert "Split the work below into at most 12 steps" in Planner.last_brief
    run_page = hub.get(f"/runs/{plan_id}").text
    assert f"Open plan #{plan_id}" in run_page
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    assert "Planned by</dt><dd>claude_code · haiku" in page
    assert 'value="Crop sprites"' in page
    assert "uses tokens:" in page and "no tokens" in page
    assert "Approve and run" in page
    # RV24: the decision sits by the status, above the steps; Save and check stays below them.
    assert page.index("Approve and run") < page.index("<h2>Steps</h2>") < page.index("Save and check</button>")
    assert page.count("Approve and run</button>") == 1
    assert f'href="{link(1)}/plans/{plan_id}"' in hub.get("/projects/1").text
    with closing(connect(settings.db_path)) as conn:
        assert get_run(conn, plan_id)["title"] == "Plan: A farming game"


def test_make_plan_needs_a_description(hub):
    response = hub.post("/projects/1/plans", data={"description": "  "})
    assert "Describe what to build first." in response.text


def test_saving_edits_renumbers_and_rechecks(hub):
    plan_id = make_plan(hub)
    form = {
        "title_1": "Crop sprites", "worker_1": "faketool", "input_1": "prompt=crops", "after_1": "",
        "title_2": "Item names", "worker_2": "ollama", "input_2": "x", "after_2": "", "delete_2": "1",
        "title_3": "Inventory code", "worker_3": "agent", "input_3": "", "after_3": "1, 2", "task_type_3": "code",
        "title_new": "Shop screen", "worker_new": "maya", "input_new": "", "after_new": "3",
    }
    page = hub.post(f"/projects/1/plans/{plan_id}/save", data=form).text
    plan = plans.read_plan(next(core.settings.projects_root.glob("*")), plan_id)
    assert [(s["number"], s["title"], s["after"]) for s in plan["steps"]] == [
        (1, "Crop sprites", []), (2, "Inventory code", [1]), (3, "Shop screen", [2]),
        (4, "Independent review", [2, 3])]
    assert plan["steps"][2]["verdict"] == "moved to agent"
    assert "moved to an agent: suggested maya" in page


def test_a_blocked_step_stops_approval_until_given_to_an_agent(hub, monkeypatch):
    plan_id = make_plan(hub)
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True, "ollama": False})
    page = hub.post(f"/projects/1/plans/{plan_id}/run").text
    assert "Some steps can&#39;t run now: step 2: Ollama is not running" in page
    page = hub.post(f"/projects/1/plans/{plan_id}/steps/2/agent").text
    assert "given to an agent on the plan page (uses tokens)" in page
    page = hub.post(f"/projects/1/plans/{plan_id}/run").text        # rechecks, and keeps the note
    assert 'role="alert"' not in page, page
    plan = plans.read_plan(next(core.settings.projects_root.glob("*")), plan_id, 1)
    assert plan["steps"][1]["note"] == "given to an agent on the plan page (uses tokens)"
    assert plan["steps"][1]["status"] == "done"


def test_approving_runs_every_step_in_order_with_the_right_worker(hub, settings):
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "done"
    assert [s["status"] for s in plan["steps"]] == ["done", "done", "done", "done"]
    assert (folder / "notes" / "items.md").read_text(encoding="utf-8") == "- wheat\n- corn\n"
    with closing(connect(settings.db_path)) as conn:
        runs = [get_run(conn, s["run_id"]) for s in plan["steps"]]
    assert [r["agent"] for r in runs] == ["faketool", "ollama", "codex", "claude_code"]   # the review: not codex
    assert runs[1]["follows_run_id"] == runs[0]["id"]
    assert runs[2]["follows_run_id"] == runs[1]["id"]
    assert runs[2]["title"] == f"Plan {plan_id}, step 3: Inventory code"
    assert "notes/items.md" in json.loads(runs[1]["files_changed"])     # in Qwen's own run commit
    assert "Approve and run" not in page


def test_a_failed_step_holds_its_dependants_and_the_rest_keep_going(hub, monkeypatch, settings):
    monkeypatch.setattr(core, "tools", {"faketool": BrokenTool()})
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    page = hub.get(f"/projects/1/plans/{plan_id}").text      # after the background run
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "attention"
    assert [s["status"] for s in plan["steps"]] == ["failed", "done", "pending", "pending"]
    assert "waiting for step 1" in page
    assert "Retry step 1" in page

    hub.post(f"/projects/1/plans/{plan_id}/steps/1/skip")
    plan = plans.read_plan(folder, plan_id, 1)
    assert [s["status"] for s in plan["steps"]] == ["skipped", "done", "done", "done"]
    assert plan["status"] == "done"


class StoppedTool(FakeTool):
    """Dan presses Stop now on the plan page while it runs (RV7)."""
    page, press = "", None

    def run(self, text, workdir):
        type(self).press()
        return super().run(text, workdir)       # its program: never started


def stop_now(hub, plan_id):
    """What the plan page's Stop now button sends; keeps the page it was on."""
    def press():
        StoppedTool.page = hub.get(f"/projects/1/plans/{plan_id}/status").text
        run_id = int(StoppedTool.page.split('hx-post="/runs/')[1].split("/stop")[0])
        hub.post(f"/runs/{run_id}/stop", data={"project": project_uid()})
    return staticmethod(press)


def project_uid():
    with closing(connect(core.settings.db_path)) as conn:
        return conn.execute("SELECT uid FROM projects WHERE id = 1").fetchone()["uid"]


@pytest.mark.parametrize("style", ["detailed", "summary"])
def test_stopping_a_step_pauses_the_plan_until_dan_goes_on(hub, monkeypatch, settings, style, tmp_path):
    """No other step, automatic fix or summary starts after Stop now."""
    from app import fixretry, reports
    monkeypatch.setattr(core, "REPORTS_FILE", tmp_path / "reports.yaml")
    reports.save("style", style, tmp_path / "reports.yaml")
    summaries = []
    monkeypatch.setattr(planning_routes, "_summarize_plan", lambda *args: summaries.append(args))
    monkeypatch.setattr(fixretry, "load_config", lambda *a, **k: fixretry.Config(auto=True))
    monkeypatch.setattr(core, "tools", {"faketool": StoppedTool()})
    plan_id = make_plan(hub)
    monkeypatch.setattr(StoppedTool, "press", stop_now(hub, plan_id))
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    assert "Stop now" in StoppedTool.page
    assert plan["status"] == "attention" and not plans.is_active(1) and not plans._paused
    assert [s["status"] for s in plan["steps"]] == ["failed", "pending", "pending", "pending"]
    assert plan["steps"][0]["note"] == f"you stopped it (run #{plan['steps'][0]['run_id']})"
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT count(*) AS n FROM runs").fetchone()["n"] == 2      # the planner's and the step's
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    assert "Carry on" in page and "Retry step 1" in page and "Stop now" not in page
    assert "you stopped a step" in page and "a step failed" not in page and summaries == []

    monkeypatch.setattr(core, "tools", {"faketool": FakeTool()})
    hub.post(f"/projects/1/plans/{plan_id}/carry-on")
    assert [s["status"] for s in plans.read_plan(folder, plan_id, 1)["steps"]] == ["failed", "done", "pending", "pending"]
    assert len(summaries) == 1          # it settled by itself this time


def test_a_stop_pauses_nothing_without_a_running_plan():
    assert plans.stop_run(987_654, 900_001, lambda: True)
    assert not plans._is_paused(987_654)


@pytest.fixture
def plan_waiting_for_check(hub, monkeypatch, settings):
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Item names", "worker": "ollama", "file": "notes/items.md", "check": True},
        {"title": "Labels", "worker": "ollama", "file": "notes/labels.md", "after": [1]},
        {"title": "Crop sprites", "worker": "faketool", "input": "prompt=crops"},
    ]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    return next(settings.projects_root.glob("*")), plan_id


def test_a_step_waiting_for_a_check_holds_only_its_dependants(plan_waiting_for_check):
    folder, plan_id = plan_waiting_for_check
    plan = plans.read_plan(folder, plan_id, 1)
    checked, dependent, independent = plan["steps"]
    assert plan["status"] == checked["status"] == "checking"
    assert checked["run_id"] is not None
    assert checked["tries"] == [checked["run_id"]]
    assert "waiting for your check" in checked["note"]
    assert (dependent["status"], dependent["run_id"]) == ("pending", None)
    assert independent["status"] == "done" and independent["run_id"] is not None


def test_a_successful_redo_waits_for_another_check(plan_waiting_for_check, settings):
    folder, plan_id = plan_waiting_for_check
    first_run = plans.read_plan(folder, plan_id, 1)["steps"][0]["run_id"]
    error, plan = plans.answer_check(folder, plan_id, 1, 1, first_run, change="Add a crop")
    assert error is None
    plan["status"] = "running"
    plans.write_plan(folder, plan_id, plan)
    assert plans.claim(1)
    plans.finish(settings.db_path, 1, folder, plan_id,
                 lambda step, plan: (Qwen(), step["input"], "ollama", "ollama", None, ""),
                 lambda: None)

    plan = plans.read_plan(folder, plan_id, 1)
    step = plan["steps"][0]
    assert plan["status"] == step["status"] == "checking"
    assert step["run_id"] != first_run
    assert step["tries"] == [first_run, step["run_id"]]
    assert "change" not in step and "redo_of" not in step


def test_looks_good_lets_the_dependants_run_and_the_plan_finish(plan_waiting_for_check, settings):
    folder, plan_id = plan_waiting_for_check
    seen = plans.read_plan(folder, plan_id, 1)["steps"][0]["run_id"]
    error, plan = plans.answer_check(folder, plan_id, 1, 1, seen)
    assert error is None and plan["status"] == "checking"
    plan["status"] = "running"
    plans.write_plan(folder, plan_id, plan)
    assert plans.claim(1)
    plans.finish(settings.db_path, 1, folder, plan_id,
                 lambda step, plan: (Qwen(), step["input"], "ollama", "ollama", None, ""),
                 lambda: None)
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "done"
    assert [s["status"] for s in plan["steps"]] == ["done", "done", "done"]


def test_ok_route_lets_the_dependant_run(hub, plan_waiting_for_check):
    folder, plan_id = plan_waiting_for_check
    before = plans.read_plan(folder, plan_id, 1)
    seen = before["steps"][0]["tries"][-1]
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/ok", data={"seen": seen})
    assert "You accepted this result" in hub.get(f"/runs/{seen}").text      # RV9

    plan = plans.read_plan(folder, plan_id, 1)
    checked, dependant, _ = plan["steps"]
    assert plan["status"] == checked["status"] == dependant["status"] == "done"
    assert checked["tries"] == [seen]
    assert dependant["run_id"] is not None


@pytest.mark.parametrize("form", [
    pytest.param({}, id="missing"),
    pytest.param({"seen": "not-a-run"}, id="non-digit"),
    pytest.param({"seen": "\u00b2"}, id="non-decimal-digit"),
])
def test_ok_route_requires_a_run_id(hub, plan_waiting_for_check, form):
    folder, plan_id = plan_waiting_for_check
    before = plans.read_plan(folder, plan_id, 1)
    page = hub.post(f"/projects/1/plans/{plan_id}/steps/1/ok", data=form).text
    assert "Which try did you look at? Reload the page." in page
    assert plans.read_plan(folder, plan_id, 1) == before


def test_ok_route_refuses_an_older_try(hub, plan_waiting_for_check):
    folder, plan_id = plan_waiting_for_check
    url = f"/projects/1/plans/{plan_id}/steps/1"
    seen = plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1]
    hub.post(f"{url}/change", data={"seen": seen, "change": "Add a crop"})

    before = plans.read_plan(folder, plan_id, 1)
    assert before["steps"][0]["tries"][-1] != seen
    page = hub.post(f"{url}/ok", data={"seen": seen}).text
    assert "That step ran again meanwhile. Look at its latest try." in page
    assert plans.read_plan(folder, plan_id, 1) == before


class PictureTool(FakeTool):
    script = """\
import sys
from pathlib import Path

prompt = sys.argv[1]
out = Path("out")
out.mkdir(exist_ok=True)
(out / "carrot.png").write_text(prompt)
if prompt != "prompt=single":
    (out / "turnip.png").write_text(prompt)
(out / "params.txt").write_text(prompt)
"""


@pytest.fixture
def plan_waiting_for_picture_check(hub, monkeypatch, settings):
    monkeypatch.setitem(core.tools, "faketool", PictureTool())
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Crop sprites", "worker": "faketool", "input": "prompt=crops", "check": True},
        {"title": "Add the sprite to inventory", "worker": "agent", "task_type": "code", "after": [1]},
    ]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    return next(settings.projects_root.glob("*")), plan_id


def test_choose_route_saves_the_pick_and_passes_it_to_the_agent(hub, plan_waiting_for_picture_check):
    folder, plan_id = plan_waiting_for_picture_check
    before = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert before["status"] == "checking"
    seen = before["tries"][-1]
    picked = "out/turnip.png"

    hub.post(f"/projects/1/plans/{plan_id}/steps/1/choose", data={"seen": seen, "picked": picked})

    plan = plans.read_plan(folder, plan_id, 1)
    checked, agent = plan["steps"][:2]
    assert checked["status"] == agent["status"] == "done"
    assert checked["picked"] == picked
    assert checked["note"] == f"checked: picked turnip.png (run #{seen})"
    brief = (folder / "runs" / f"{agent['run_id']}-brief.md").read_text(encoding="utf-8")
    assert f"- step 1 (Crop sprites): {picked}" in brief
    assert "Use the one he picked, not the others" in brief
    done_outputs = hub.get(f"/runs/{seen}/outputs?plan={plan_id}&step=1").text
    assert "out/carrot.png" in done_outputs and picked in done_outputs
    assert "Use this one" not in done_outputs

    plans.recheck(plan, plans.raw_steps(plan), check)
    assert plan["steps"][0]["picked"] == picked
    assert plan["steps"][0]["note"] == checked["note"]


@pytest.mark.parametrize("picked", ["out/unrelated.png", "out/params.txt"])
def test_choose_route_only_accepts_a_picture_the_try_made(hub, plan_waiting_for_picture_check, picked):
    folder, plan_id = plan_waiting_for_picture_check
    (folder / "out" / "unrelated.png").touch()
    before = plans.read_plan(folder, plan_id, 1)
    assert before["steps"][0]["status"] == "checking"
    seen = before["steps"][0]["tries"][-1]
    page = hub.post(f"/projects/1/plans/{plan_id}/steps/1/choose",
                    data={"seen": seen, "picked": picked}).text

    assert "That file isn't one this step made." in unescape(page)
    assert plans.read_plan(folder, plan_id, 1) == before


class VideoTool(FakeTool):
    script = """\
import sys
from pathlib import Path

out = Path("out")
out.mkdir(exist_ok=True)
(out / "walk.mp4").write_text(sys.argv[1])
if sys.argv[1] != "prompt=single":
    (out / "run.webm").write_text(sys.argv[1])
(out / "params.txt").write_text(sys.argv[1])
"""


@pytest.fixture
def plan_waiting_for_video_check(hub, monkeypatch, settings):
    monkeypatch.setitem(core.tools, "faketool", VideoTool())
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Animate", "worker": "faketool", "input": "prompt=walk", "check": True},
        {"title": "Use the clip", "worker": "agent", "task_type": "code", "after": [1]},
    ]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    return next(settings.projects_root.glob("*")), plan_id


def test_a_video_plays_and_is_picked_at_a_check(hub, plan_waiting_for_video_check):
    folder, plan_id = plan_waiting_for_video_check
    url = f"/projects/1/plans/{plan_id}/steps/1"
    before = plans.read_plan(folder, plan_id, 1)
    seen = before["steps"][0]["tries"][-1]
    page = hub.get(f"/runs/{seen}/outputs?plan={plan_id}&step=1").text
    for name in ("walk.mp4", "run.webm"):
        assert f'<video controls preload="metadata" src="{link(1)}/play/out/{name}"' in page
    assert page.count("Use this one") == 2
    assert "Use this one" not in hub.get(f"/runs/{seen}/outputs").text      # not at a check

    (folder / "out" / "other.mp4").touch()
    refused = hub.post(f"{url}/choose", data={"seen": seen, "picked": "out/other.mp4"}).text
    assert "That file isn't one this step made." in unescape(refused)
    assert plans.read_plan(folder, plan_id, 1) == before

    hub.post(f"{url}/choose", data={"seen": seen, "picked": "out/walk.mp4"})
    checked, agent = plans.read_plan(folder, plan_id, 1)["steps"][:2]
    assert (checked["status"], checked["picked"]) == ("done", "out/walk.mp4")
    assert checked["note"] == f"checked: picked walk.mp4 (run #{seen})"
    brief = (folder / "runs" / f"{agent['run_id']}-brief.md").read_text(encoding="utf-8")
    assert "- step 1 (Animate): out/walk.mp4" in brief
    done = hub.get(f"/runs/{seen}/outputs?plan={plan_id}&step=1").text
    assert "<video" in done and "Use this one" not in done


def test_a_single_video_has_nothing_to_pick(hub, plan_waiting_for_video_check):
    folder, plan_id = plan_waiting_for_video_check
    first = plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1]
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/change", data={"seen": first, "input": "prompt=single"})
    latest = plans.read_plan(folder, plan_id, 1)["steps"][0]["run_id"]
    page = hub.get(f"/runs/{latest}/outputs?plan={plan_id}&step=1").text
    assert latest != first and "<video" in page and "Use this one" not in page


@pytest.mark.parametrize("picked, made, problem", [
    ("out/walk.mp4", [], r"out/walk.mp4, picked at step 2, is a video, and image= needs a picture"),
    (None, ["out/walk.mp4"], "step 2 made video, not a picture"),
])
def test_step_pictures_never_passes_a_video_as_a_picture(monkeypatch, picked, made, problem):
    plan = {"steps": [{"number": 2, "status": "done", "run_id": 17, "picked": picked}]}
    monkeypatch.setattr(planning_routes, "check_choices", lambda project, run_id: [outputs.Output(p, "video") for p in made])
    with pytest.raises(plans.StepError, match=problem):
        planning_routes.step_pictures({}, "image=step:2", plan)


def test_new_picture_try_drops_the_pick_and_refuses_a_stale_choose(hub, plan_waiting_for_picture_check):
    folder, plan_id = plan_waiting_for_picture_check
    url = f"/projects/1/plans/{plan_id}/steps/1"
    plan = plans.read_plan(folder, plan_id, 1)
    step = plan["steps"][0]
    first = step["tries"][-1]
    step["picked"] = "out/turnip.png"
    plans.write_plan(folder, plan_id, plan)

    hub.post(f"{url}/change", data={"seen": first, "input": "prompt=more crops"})

    before = plans.read_plan(folder, plan_id, 1)
    checked = before["steps"][0]
    latest = checked["run_id"]
    assert checked["status"] == "checking" and latest != first
    assert checked["tries"] == [first, latest]
    assert "picked" not in checked
    page = hub.post(f"{url}/choose", data={"seen": first, "picked": "out/turnip.png"}).text
    assert "That step ran again meanwhile. Look at its latest try." in page
    assert plans.read_plan(folder, plan_id, 1) == before


def test_looks_good_clears_an_old_pick(tmp_path):
    plans.write_plan(tmp_path, 7, {"status": "checking", "steps": [
        {"number": 1, "status": "checking", "tries": [11, 12], "picked": "out/turnip.png"},
    ]})

    error, saved = plans.answer_check(tmp_path, 7, 1, 1, 12)

    assert error is None
    step = saved["steps"][0]
    assert step["status"] == "done" and "picked" not in step
    assert step["note"] == "checked: looks good (run #12)"
    assert plans.read_plan(tmp_path, 7) == saved


def test_picture_choices_are_only_shown_for_the_latest_check_with_multiple_pictures(
    hub, plan_waiting_for_picture_check,
):
    folder, plan_id = plan_waiting_for_picture_check
    url = f"/projects/1/plans/{plan_id}/steps/1"
    query = f"?plan={plan_id}&step=1"
    first = plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1]
    page = hub.get(f"/runs/{first}/outputs{query}").text
    assert page.count("Use this one") == 2
    assert page.count(f'hx-post="{link(1)}/plans/{plan_id}/steps/1/choose"') == 2
    forms = [json.loads(value) for value in re.findall(r"hx-vals='([^']+)'", page)]
    assert forms == [
        {"seen": str(first), "picked": "out/carrot.png"},
        {"seen": str(first), "picked": "out/turnip.png"},
    ]

    hub.post(f"{url}/change", data={"seen": first, "input": "prompt=single"})

    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert step["status"] == "checking" and step["run_id"] != first
    older = hub.get(f"/runs/{first}/outputs{query}").text
    assert "out/carrot.png" in older and "out/turnip.png" in older
    assert "Use this one" not in older
    latest = hub.get(f"/runs/{step['run_id']}/outputs{query}").text
    # AC3: the first try's pictures are the Before; only the carrot is this try's own.
    assert latest.count("Before (what you checked last)") == 2
    assert f"/runs/{step['run_id']}/after?path=out/carrot.png" in latest
    assert latest.count("turnip.png") == latest.count(f"/runs/{first}/after?path=out/turnip.png") + 1      # its alt text
    assert "Use this one" not in latest


def test_choices_include_images_and_models_with_previews(tmp_path):
    for name in ("notes.txt", "carrot.png", "turnip.glb", "turnip.png", "farm.glb"):
        (tmp_path / name).touch()
    changed = ["notes.txt", "turnip.glb", "turnip.png", "carrot.png", "farm.glb", "missing.png"]

    assert [(item.path, item.picture) for item in outputs.choices(tmp_path, changed)] == [
        ("carrot.png", "carrot.png"),
        ("turnip.glb", "turnip.png"),
    ]


def test_picks_for_includes_only_direct_and_indirect_dependencies():
    plan = {"steps": [
        {"number": 1, "title": "Concept", "picked": "out/concept.png"},
        {"number": 2, "title": "Unused crop", "picked": "out/carrot.png"},
        {"number": 3, "title": "Sprite", "after": [1], "picked": "out/turnip.png"},
        {"number": 4, "title": "Labels", "after": [1]},
        {"number": 5, "title": "Inventory", "after": [3, 4]},
    ]}

    brief = planning_routes.picks_for(plan["steps"][4], plan)

    assert [line for line in brief.splitlines() if line.startswith("- step ")] == [
        "- step 1 (Concept): out/concept.png",
        "- step 3 (Sprite): out/turnip.png",
    ]
    assert planning_routes.picks_for(plan["steps"][0], plan) == ""


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_step_pictures_uses_the_pick_and_preserves_surrounding_lines(newline, monkeypatch):
    monkeypatch.setattr(planning_routes, "check_choices", lambda project, run_id: [
        outputs.Output(f"out/{name}.png", "image", picture=f"out/{name}.png") for name in ("carrot", "turnip")])
    plan = {"steps": [{"number": 2, "status": "done", "run_id": 17, "picked": "out/turnip.png"}]}
    text = newline.join(["prompt=Draw image=step:2", "", "image=step:2", "", "strength=0.5", ""])
    expected = newline.join(["prompt=Draw image=step:2", "", "image=out/turnip.png", "", "strength=0.5", ""])

    assert planning_routes.step_pictures({}, text, plan) == expected


def test_step_pictures_leaves_other_image_values_alone():
    text = "prompt=Draw a turnip\nimage=references/turnip.png\nstrength=0.5\n"

    assert planning_routes.step_pictures({}, text, {"steps": []}) == text


def test_step_pictures_uses_the_only_image_from_the_source_run(monkeypatch):
    project = {"id": 1}
    plan = {"steps": [
        {"number": 1, "status": "done", "run_id": 11},
        {"number": 2, "status": "done", "run_id": 17},
    ]}

    def choices(source_project, run_id):
        assert source_project == project
        assert run_id == 17
        return [outputs.Output("out/turnip.png", "image"), outputs.Output("out/model.glb", "model")]

    monkeypatch.setattr(planning_routes, "check_choices", choices)

    assert planning_routes.step_pictures(project, "image=step:2", plan) == "image=out/turnip.png"


@pytest.mark.parametrize("status, pictures, problem", [
    ("checking", ["out/turnip.png"], "step 2 hasn't made its picture yet"),
    ("done", ["out/carrot.png", "out/turnip.png"], "made 2 pictures and none was picked"),
    ("done", [], "made no pictures and none was picked"),
])
def test_step_pictures_refuses_an_unusable_source(monkeypatch, status, pictures, problem):
    plan = {"steps": [{"number": 2, "status": status, "run_id": 17}]}
    monkeypatch.setattr(planning_routes, "check_choices", lambda project, run_id: [
        outputs.Output(path, "image") for path in pictures
    ])

    with pytest.raises(plans.StepError, match=problem):
        planning_routes.step_pictures({}, "image=step:2", plan)


def test_change_route_sends_qwen_the_notes_and_previous_answer(hub, plan_waiting_for_check, settings):
    folder, plan_id = plan_waiting_for_check
    before = plans.read_plan(folder, plan_id, 1)
    seen = before["steps"][0]["tries"][-1]
    assert before["last_run_id"] != seen
    notes = "Add barley and keep the other crops"
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/change", data={"seen": seen, "change": notes})

    plan = plans.read_plan(folder, plan_id, 1)
    step = plan["steps"][0]
    redo = step["run_id"]
    assert plan["status"] == step["status"] == "checking"
    assert redo != seen and step["tries"] == [seen, redo]
    with closing(connect(settings.db_path)) as conn:
        previous = get_run(conn, seen)
        run = get_run(conn, redo)
    assert run["follows_run_id"] == seen
    brief = (folder / run["brief_path"]).read_text(encoding="utf-8")
    assert notes in brief and previous["stdout"] in brief


def test_change_route_requires_notes_for_qwen(hub, plan_waiting_for_check):
    folder, plan_id = plan_waiting_for_check
    before = plans.read_plan(folder, plan_id, 1)
    seen = before["steps"][0]["tries"][-1]
    page = hub.post(f"/projects/1/plans/{plan_id}/steps/1/change", data={"seen": seen, "change": ""}).text
    assert "Say what to change." in page
    assert plans.read_plan(folder, plan_id, 1) == before


def test_change_route_validates_and_runs_new_tool_input(hub, monkeypatch, settings):
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Crop sprites", "worker": "faketool", "input": "prompt=crops", "check": True},
    ]))
    plan_id = make_plan(hub)
    url = f"/projects/1/plans/{plan_id}"
    hub.post(f"{url}/run")
    folder = next(settings.projects_root.glob("*"))
    before = plans.read_plan(folder, plan_id, 1)
    seen = before["steps"][0]["tries"][-1]
    params = folder / "out" / "params.txt"

    page = hub.post(f"{url}/steps/1/change", data={"seen": seen, "input": "grow corn"}).text
    assert "Line 1 is not name=value: grow corn" in page
    assert plans.read_plan(folder, plan_id, 1) == before
    assert params.read_text() == "prompt=crops"

    hub.post(f"{url}/steps/1/change", data={"seen": seen, "input": "prompt=corn\nseed=7"})
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert step["status"] == "checking" and step["run_id"] != seen
    assert params.read_text() == "prompt=corn seed=7"


def test_answer_routes_keep_a_draft_as_a_draft(hub, monkeypatch, settings):
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Item names", "worker": "ollama", "check": True},
        {"title": "Labels", "worker": "ollama", "after": [1]},
    ]))
    plan_id = make_plan(hub)
    url = f"/projects/1/plans/{plan_id}/steps/1"
    folder = next(settings.projects_root.glob("*"))
    hub.post(f"{url}/run")
    before = plans.read_plan(folder, plan_id, 1)
    first = before["steps"][0]["tries"][-1]
    assert before["status"] == "draft"

    hub.post(f"{url}/change", data={"seen": first, "change": "Add barley"})
    plan = plans.read_plan(folder, plan_id, 1)
    checked, dependant = plan["steps"]
    redo = checked["run_id"]
    assert plan["status"] == "draft" and checked["status"] == "checking"
    assert redo != first and checked["tries"] == [first, redo]
    assert dependant == before["steps"][1]

    hub.post(f"{url}/ok", data={"seen": redo})
    plan = plans.read_plan(folder, plan_id, 1)
    checked, dependant = plan["steps"]
    assert plan["status"] == "draft" and checked["status"] == "done"
    assert checked["tries"] == [first, redo]
    assert dependant == before["steps"][1]


@pytest.mark.parametrize("state", [{"status": "checking"}, {"status": "running", "single": 2}],
                         ids=["settled-plan", "single-step"])
def test_answer_check_refuses_while_the_project_is_finishing_a_step(tmp_path, monkeypatch, state):
    monkeypatch.setattr(plans, "_active", set())
    plan = state | {"steps": [{"number": 1, "status": "checking", "tries": [12]}]}
    if "single" in plan:
        plan["steps"].append({"number": 2, "status": "running"})
    plans.write_plan(tmp_path, 7, plan)
    assert plans.claim(1)

    error, updated = plans.answer_check(tmp_path, 7, 1, 1, 12)
    assert error == "The plan is busy finishing a step; try again in a moment."
    assert updated is None
    assert plans.read_plan(tmp_path, 7, 1) == plan


def test_change_route_gives_an_agent_dan_s_notes_after_the_try_it_checked(hub, monkeypatch, settings):
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Crop code", "worker": "agent", "task_type": "docs", "check": True},
    ]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    seen = plan["steps"][0]["tries"][-1]
    assert plan["status"] == "checking" and plan["steps"][1]["status"] == "pending"   # the final review waits

    hub.post(f"/projects/1/plans/{plan_id}/steps/1/change", data={"seen": seen, "change": "Water the crops too"})
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, step["run_id"])
    brief = (folder / run["brief_path"]).read_text(encoding="utf-8")
    assert run["follows_run_id"] == seen and step["tries"] == [seen, run["id"]]
    assert "Water the crops too" in brief and f"run #{seen}" in brief


def test_looks_good_on_a_plan_that_needs_attention_runs_what_waited(hub, monkeypatch, settings):
    monkeypatch.setattr(core, "tools", {"faketool": BrokenTool()})
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Item names", "worker": "ollama", "check": True},
        {"title": "Crop sprites", "worker": "faketool", "input": "prompt=crops"},
        {"title": "Labels", "worker": "ollama", "after": [1]},
    ]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "attention"
    seen = plan["steps"][0]["tries"][-1]

    hub.post(f"/projects/1/plans/{plan_id}/steps/1/ok", data={"seen": seen})
    plan = plans.read_plan(folder, plan_id, 1)
    assert [s["status"] for s in plan["steps"]] == ["done", "failed", "done"]
    assert plan["status"] == "attention"


def test_the_draft_s_check_box_is_saved_with_the_step(hub):
    plan_id = make_plan(hub)
    form = {"title_1": "Crop sprites", "worker_1": "faketool", "input_1": "prompt=crops", "check_1": "1",
            "title_2": "Item names", "worker_2": "ollama", "input_2": "x"}
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    plan = plans.read_plan(next(core.settings.projects_root.glob("*")), plan_id)
    assert [s.get("check") for s in plan["steps"]] == [True, False]
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    assert 'name="check_1" value="1" checked' in page and 'name="check_2" value="1" >' in page


def test_a_checked_tool_step_keeps_its_note_when_the_draft_is_saved(hub, settings):
    # IP1: approving a draft after a check used to wipe a tool step's note.
    plan_id = make_plan(hub)
    form = {"title_1": "Crop sprites", "worker_1": "faketool", "input_1": "prompt=crops", "check_1": "1",
            "title_2": "Item names", "worker_2": "ollama", "input_2": "x"}
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/run")
    folder = next(settings.projects_root.glob("*"))
    seen = plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1]
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/ok", data={"seen": seen})
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert (step["status"], step["note"]) == ("done", f"checked: looks good (run #{seen})")


def test_the_page_offers_the_check_and_lists_earlier_tries(hub, plan_waiting_for_check):
    folder, plan_id = plan_waiting_for_check
    seen = plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1]
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/change", data={"seen": seen, "change": "Add barley"})
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    assert "Step 1 is waiting for your check" in page and "Looks good" in page
    assert 'name="check_change_1"' in page and "data-autoshow" in page
    assert f'Earlier tries: <a href="/runs/{seen}">#{seen}</a>' in page
    assert "Carry on" not in page


def test_each_checking_step_in_a_draft_reads_its_own_change(hub, monkeypatch, settings):
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Item names", "worker": "ollama", "check": True},
        {"title": "Crop sprites", "worker": "faketool", "input": "prompt=crops", "check": True},
    ]))
    plan_id = make_plan(hub)
    url = f"/projects/1/plans/{plan_id}/steps"
    hub.post(f"{url}/1/run")
    hub.post(f"{url}/2/run")
    folder = next(settings.projects_root.glob("*"))
    first, second = plans.read_plan(folder, plan_id, 1)["steps"]
    form = {"seen": first["tries"][-1], "check_change_1": "Add barley", "check_input_2": "prompt=corn"}
    hub.post(f"{url}/1/change", data=form)       # a draft's form posts both rows' fields
    first, second = plans.read_plan(folder, plan_id, 1)["steps"]
    assert first["status"] == "checking" and len(first["tries"]) == 2
    assert (second["status"], second["input"]) == ("checking", "prompt=crops")


def test_looks_good_on_the_last_check_finishes_the_plan(hub, monkeypatch, settings):
    monkeypatch.setattr(Planner, "answer", json.dumps([{"title": "Item names", "worker": "ollama", "check": True}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    seen = plans.read_plan(folder, plan_id, 1)["steps"][0]["tries"][-1]
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/ok", data={"seen": seen})
    assert plans.read_plan(folder, plan_id, 1)["status"] == "done"


def test_carry_on_settles_a_checking_plan_with_no_check_left():
    plan = {"status": "checking", "steps": [{"number": 1, "status": "done", "after": []}]}
    assert plans.can_carry_on(plan)
    plan["steps"].append({"number": 2, "status": "checking", "after": []})
    assert not plans.can_carry_on(plan)


def test_recheck_keeps_a_draft_redo_that_has_not_run_yet():
    step = plans.step_dict(check([{"title": "Items", "worker": "ollama", "check": True}])[0], "pending", 12)
    step.update({"tries": [12], "change": "Add barley", "redo_of": 12, "note": "to change (run #12): Add barley"})
    plan = {"status": "draft", "steps": [step]}
    plans.recheck(plan, plans.raw_steps(plan), check)
    saved = plan["steps"][0]
    assert (saved["status"], saved["change"], saved["redo_of"], saved["tries"]) == ("pending", "Add barley", 12, [12])
    assert saved["note"].startswith("to change")


def test_carry_on_runs_a_step_left_waiting_to_start(hub, plan_waiting_for_check):
    folder, plan_id = plan_waiting_for_check
    plan = plans.read_plan(folder, plan_id, 1)
    plan["steps"][0]["status"] = "done"     # an answer saved while the plan couldn't start again
    plans.write_plan(folder, plan_id, plan)
    assert "Carry on" in hub.get(f"/projects/1/plans/{plan_id}").text
    hub.post(f"/projects/1/plans/{plan_id}/carry-on")
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "done" and plan["steps"][1]["status"] == "done"
    page = hub.post(f"/projects/1/plans/{plan_id}/carry-on").text
    assert "Nothing in this plan can run now." in page


def test_a_redo_of_a_step_run_by_an_installed_option_keeps_dan_s_input(tmp_path):
    plans.write_plan(tmp_path, 7, {"status": "checking", "steps": [
        {"number": 1, "status": "checking", "worker": "comfyui", "uses": "wan", "given_input": "prompt=a",
         "input": "steps=20\nprompt=a", "tries": [12]}]})
    error, plan = plans.answer_check(tmp_path, 7, 1, 1, 12, new_input="steps=20\nprompt=b")
    assert error is None and plan["steps"][0]["given_input"] == "steps=20\nprompt=b"
    assert plans.raw_steps(plan)[0]["input"] == "steps=20\nprompt=b"


def test_a_tool_s_new_input_from_a_form_counts_without_its_crlf(tmp_path):
    plans.write_plan(tmp_path, 7, {"status": "checking", "steps": [
        {"number": 1, "status": "checking", "worker": "faketool", "input": "prompt=a\nseed=1", "tries": [12]}]})
    error, _ = plans.answer_check(tmp_path, 7, 1, 1, 12, new_input="prompt=a\r\nseed=1")
    assert error and "can't read notes" in error
    error, plan = plans.answer_check(tmp_path, 7, 1, 1, 12, new_input="prompt=a\r\nseed=2")
    assert error is None and plan["steps"][0]["input"] == "prompt=a\nseed=2"


def test_stop_keeps_a_step_waiting_for_a_check_and_cancels_its_dependants(plan_waiting_for_check):
    folder, plan_id = plan_waiting_for_check
    plans.stop(folder, plan_id)
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "stopped"
    assert [s["status"] for s in plan["steps"]] == ["checking", "cancelled", "done"]


def test_stop_cancels_what_has_not_run(hub, monkeypatch, settings):
    monkeypatch.setattr(core, "tools", {"faketool": BrokenTool()})
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    hub.post(f"/projects/1/plans/{plan_id}/stop")
    plan = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)
    assert plan["status"] == "stopped"
    assert [s["status"] for s in plan["steps"]] == ["cancelled", "done", "cancelled", "cancelled"]


def test_a_review_step_never_goes_to_the_agent_that_wrote_the_change(hub, settings):
    Planner.answer = json.dumps([
        {"title": "Inventory code", "worker": "agent", "task_type": "code"},
        {"title": "Review the inventory", "worker": "agent", "task_type": "review", "after": [1]},
    ])
    try:
        plan_id = make_plan(hub)
        hub.post(f"/projects/1/plans/{plan_id}/run")
    finally:
        Planner.answer = DEFAULT_ANSWER
    plan = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)
    with closing(connect(settings.db_path)) as conn:
        code, review = (get_run(conn, s["run_id"]) for s in plan["steps"])
    assert code["agent"] == "codex"
    assert review["agent"] == "claude_code"     # the game type's review default anyway, but never codex
    assert plan["steps"][1]["final"]            # it waits for every agent step, so it is the plan's review
    log = next(settings.projects_root.glob(f"*/runs/{review['id']}.md")).read_text(encoding="utf-8")
    assert "not codex: they worked on this plan" in log
    brief = next(settings.projects_root.glob(f"*/runs/{review['id']}-brief.md")).read_text(encoding="utf-8")
    assert "1. Inventory code (agent, run" in brief


def test_a_plan_spreads_its_agent_steps_across_agents(hub, settings, monkeypatch):
    """v0.4 W1: with nothing else to tell them apart, each step an agent
    already has in the plan counts against it."""
    monkeypatch.setattr(engine, "_quota", lambda: {})
    Planner.answer = json.dumps([
        {"title": "Crops", "worker": "agent", "task_type": "code"},
        {"title": "Shop", "worker": "agent", "task_type": "code", "after": [1]},
        {"title": "Clock", "worker": "agent", "task_type": "code", "after": [2]},
    ])
    try:
        plan_id = make_plan(hub)
        page = hub.get(f"/projects/1/plans/{plan_id}").text
        hub.post(f"/projects/1/plans/{plan_id}/run")
    finally:
        Planner.answer = DEFAULT_ANSWER
    assert "uses tokens: codex" in page and "uses tokens: claude_code" in page     # the preview spreads too
    plan = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)
    with closing(connect(settings.db_path)) as conn:
        agents = [get_run(conn, s["run_id"])["agent"] for s in plan["steps"][:3]]
    assert agents == ["codex", "claude_code", "codex"]
    log = next(settings.projects_root.glob(f"*/runs/{plan['steps'][1]['run_id']}.md")).read_text(encoding="utf-8")
    assert "most quota left: claude_code ~50% (unknown), codex ~50% (unknown) +1 step in this plan" in log


def test_with_no_agent_left_the_review_stops_and_asks_who_reviews(hub, settings, monkeypatch):
    """v0.4 W2: both agents wrote code, so the final review has nobody
    independent; the page warns before Approve and the step asks."""
    monkeypatch.setattr(engine, "_quota", lambda: {})
    Planner.answer = json.dumps([
        {"title": "Crops", "worker": "agent", "task_type": "code"},
        {"title": "Shop", "worker": "agent", "task_type": "code", "after": [1]},
    ])
    try:
        plan_id = make_plan(hub)
        draft = hub.get(f"/projects/1/plans/{plan_id}").text
        hub.post(f"/projects/1/plans/{plan_id}/run")
    finally:
        Planner.answer = DEFAULT_ANSWER
    assert "it will stop and ask you who reviews it" in draft
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "attention"
    assert [s["status"] for s in plan["steps"]] == ["done", "done", "failed"]
    assert plan["steps"][2]["note"].startswith(planning_routes.NO_REVIEWER)
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    assert "Review with codex" in page and "Review with claude_code" in page
    assert "not available" in hub.post(f"/projects/1/plans/{plan_id}/steps/3/reviewer", data={"agent": "gemini"}).text
    assert plans.read_plan(folder, plan_id, 1)["steps"][2]["status"] == "failed"   # not available
    hub.post(f"/projects/1/plans/{plan_id}/steps/3/reviewer", data={"agent": "codex"})
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "done"
    with closing(connect(settings.db_path)) as conn:
        review = get_run(conn, plan["steps"][2]["run_id"])
    assert review["agent"] == "codex"
    log = (folder / "runs" / f"{review['id']}.md").read_text(encoding="utf-8")
    assert "reviewer picked on the plan page" in log


def test_the_warning_shows_when_fewer_than_two_agents_are_up(hub, monkeypatch):
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": False, "ollama": True})
    plan_id = make_plan(hub)
    assert "Fewer than two agents are available" in hub.get(f"/projects/1/plans/{plan_id}").text


# --- one table, one step at a time (v0.4 W4) -------------------------------------

def test_one_step_of_a_draft_runs_alone_and_the_plan_stays_a_draft(hub, settings):
    plan_id = make_plan(hub)
    folder = next(settings.projects_root.glob("*"))
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    assert f'/plans/{plan_id}/steps/1/run"' in page
    assert "waits for 1, 2" in page                      # step 3's Run says what it waits for

    page = hub.post(f"/projects/1/plans/{plan_id}/steps/3/run").text
    assert "Step 3 waits for step 1, 2. Run that first." in page
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/run")
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "draft" and "single" not in plan
    assert [s["status"] for s in plan["steps"]] == ["done", "pending", "pending", "pending"]
    assert plan["steps"][0]["run_id"]


def test_a_draft_loads_what_a_step_made_into_its_own_row(hub, settings):
    # The draft's table sits in a form that targets #plan; the output
    # loader must not inherit that, or the pictures replace the whole plan.
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/run")
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    assert 'class="plan-form"' in page
    loader = re.search(r'<div [^>]*class="output-loader"[^>]*>', page).group()
    assert 'hx-target="this"' in loader
    # Not "once": a failed load must be able to run again.
    assert 'hx-trigger="show-output" hx-sync="this:drop"' in loader
    # Plan 766: the 2 s refresh must keep what loaded, or the pictures
    # reload and the page jumps while Dan picks one.
    run_id = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)["steps"][0]["run_id"]
    assert f'<div id="plan-out-1-{run_id}-done" hx-preserve="true">' in page


def test_edits_keep_a_step_that_ran_and_approve_runs_only_the_rest(hub, settings):
    plan_id = make_plan(hub)
    folder = next(settings.projects_root.glob("*"))
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/run")
    first_run = plans.read_plan(folder, plan_id, 1)["steps"][0]["run_id"]
    form = {
        "title_1": "Crop sprites", "worker_1": "faketool", "input_1": "prompt=crops", "after_1": "",
        "title_2": "Item names", "worker_2": "ollama", "input_2": "Six crop names", "after_2": "",
        "file_2": "notes/items.md",
        "title_3": "Inventory code", "worker_3": "agent", "input_3": "", "after_3": "1, 2", "task_type_3": "code",
    }
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    plan = plans.read_plan(folder, plan_id, 1)
    assert (plan["steps"][0]["status"], plan["steps"][0]["run_id"]) == ("done", first_run)

    hub.post(f"/projects/1/plans/{plan_id}/run")
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "done"
    assert plan["steps"][0]["run_id"] == first_run           # not run again
    assert [s["status"] for s in plan["steps"]] == ["done", "done", "done", "done"]


def test_a_step_run_alone_that_fails_stays_in_the_draft_and_can_run_again(hub, monkeypatch, settings):
    monkeypatch.setattr(core, "tools", {"faketool": BrokenTool()})
    plan_id = make_plan(hub)
    folder = next(settings.projects_root.glob("*"))
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/run")
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "draft"
    assert plan["steps"][0]["status"] == "failed"
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool()})
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/run")
    assert plans.read_plan(folder, plan_id, 1)["steps"][0]["status"] == "done"


def test_a_draft_left_running_one_step_by_a_restart_reads_as_a_draft(tmp_path):
    plans.write_plan(tmp_path, 3, {"status": "running", "single": 1,
                                   "steps": [{"number": 1, "status": "running", "note": ""}]})
    plan = plans.read_plan(tmp_path, 3, project_id=99)
    assert plan["status"] == "draft" and "single" not in plan
    assert plan["steps"][0]["status"] == "failed"


# --- the plan page opens on its steps (v0.4 L5) ------------------------------------

def test_summary_is_the_first_line_cut_to_80_characters():
    assert plans.summary({"description": "\n  # A farming game  \nwith crops"}) == "A farming game"
    long = plans.summary({"description": "x" * 120})
    assert len(long) == 80 and long.endswith("…")
    assert plans.summary({"description": ""}) == ""


def test_the_plan_page_shows_its_one_line_and_folds_the_details(hub):
    plan_id = make_plan(hub)
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    assert f"<h2>Plan #{plan_id}: A farming game</h2>" in page
    assert f"<title>Plan #{plan_id}: A farming game · Farm" in page
    assert '<details id="plan-details">' in page                  # closed
    assert page.index('id="plan-details"') < page.index("Planned by")
    assert f'>#{plan_id}</a></td>\n        <td>A farming game</td>' in hub.get("/projects/1").text


def test_a_step_that_ran_can_show_what_it_made(hub, settings):
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    qwen_run = plan["steps"][1]["run_id"]
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    assert f'hx-get="/runs/{qwen_run}/outputs"' in page
    assert 'class="quiet show-toggle"' in page
    shown = hub.get(f"/runs/{qwen_run}/outputs").text
    assert "notes/items.md" in shown and "- wheat" in shown
    assert f'href="{link(1)}/play/notes/items.md"' in shown
    assert "runs/" not in shown.replace(f"/runs/{qwen_run}", "")     # its run record isn't listed
    assert hub.get("/runs/999/outputs").status_code == 404


# --- usage limits: fall back, or pick the agent (v0.4, Dan 2026-11-29) --------------------

class OutOfUsage(FakeAgent):
    """claude_code with its 5-hour limit used up."""

    def run(self, brief, workdir):
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1, exit_code=1,
                         stdout="You've hit your 5-hour limit · resets 2:40pm · out of usage credits\n",
                         stderr="")


def _agent_runs(settings, plan):
    with closing(connect(settings.db_path)) as conn:
        return [get_run(conn, s["run_id"])["agent"] if s.get("run_id") else None for s in plan["steps"]]


def test_a_step_whose_agent_is_out_of_usage_goes_to_another_agent(hub, settings, monkeypatch):
    """Super Sammy, plan 94: claude_code was out, codex had quota left."""
    monkeypatch.setattr(engine, "_quota", lambda: {})
    monkeypatch.setattr(core, "adapters", {"claude_code": OutOfUsage(), "codex": FakeAgent(), "ollama": Qwen()})
    Planner.answer = json.dumps([{"title": "Crops", "worker": "agent", "task_type": "code", "agent": "claude_code"}])
    monkeypatch.setattr(core, "adapters", {"claude_code": Planner(), "codex": FakeAgent(), "ollama": Qwen()})
    try:
        plan_id = make_plan(hub)
    finally:
        Planner.answer = DEFAULT_ANSWER
    monkeypatch.setattr(core, "adapters", {"claude_code": OutOfUsage(), "codex": FakeAgent(), "ollama": Qwen()})
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    crops = plan["steps"][0]
    assert crops["status"] == "done"
    assert "claude_code hit its usage limit" in crops["note"]
    assert crops["agent"] == ""                      # the pick that couldn't run is dropped
    assert "claude_code" in limits.resting()
    with closing(connect(settings.db_path)) as conn:
        agents = [r["agent"] for r in conn.execute("SELECT agent FROM runs ORDER BY id")]
    assert agents == ["claude_code", "claude_code", "codex"]   # the planner, out of usage, then codex
    review = plan["steps"][1]                       # codex wrote the step and claude_code rests
    assert review["status"] == "failed" and "usage limit" in review["note"]
    assert "Retry with claude_code" in hub.get(f"/projects/1/plans/{plan_id}").text


def test_when_every_agent_is_out_the_step_fails_and_offers_retry_with(hub, settings, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": OutOfUsage(), "codex": OutOfUsage(), "ollama": Qwen()})
    Planner.answer = json.dumps([{"title": "Crops", "worker": "agent", "task_type": "code"}])
    monkeypatch.setattr(core, "adapters", {"claude_code": Planner(), "codex": FakeAgent(), "ollama": Qwen()})
    try:
        plan_id = make_plan(hub)
    finally:
        Planner.answer = DEFAULT_ANSWER
    monkeypatch.setattr(core, "adapters", {"claude_code": OutOfUsage(), "codex": OutOfUsage(), "ollama": Qwen()})
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "attention"
    assert plan["steps"][0]["status"] == "failed"
    assert "usage limit" in plan["steps"][0]["note"]
    page = hub.get(f"/projects/1/plans/{plan_id}").text
    assert "Retry with codex" in page and "Retry with claude_code" in page

    # codex has quota again: you pick it, though it is still resting
    monkeypatch.setattr(core, "adapters", {"claude_code": OutOfUsage(), "codex": FakeAgent(), "ollama": Qwen()})
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/retry", data={"agent": "codex"})
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["steps"][0]["status"] == "done"
    assert _agent_runs(settings, plan)[0] == "codex"


def test_you_can_pick_a_pending_step_s_agent(hub, settings, monkeypatch):
    monkeypatch.setattr(engine, "_quota", lambda: {})
    plan_id = make_plan(hub)                                   # step 3 is an agent step, codex by default
    folder = next(settings.projects_root.glob("*"))
    page = hub.post(f"/projects/1/plans/{plan_id}/steps/3/pick", data={"agent_3": "claude_code"}).text
    assert plans.read_plan(folder, plan_id, 1)["steps"][2]["agent"] == "claude_code"
    assert "uses tokens: claude_code (haiku), picked" in page or "claude_code" in page
    assert "not available" in hub.post(f"/projects/1/plans/{plan_id}/steps/3/pick", data={"agent_3": "gemini"}).text
    assert "be changed now" in hub.post(f"/projects/1/plans/{plan_id}/steps/1/pick", data={"agent_1": "codex"}).text
    hub.post(f"/projects/1/plans/{plan_id}/run")
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["steps"][2]["agent"] == "claude_code"          # kept through Approve's recheck
    runs = _agent_runs(settings, plan)
    assert runs[2] == "claude_code"
    assert runs[3] == "codex"                                  # the review: not who wrote it


def test_an_agent_step_s_brief_carries_the_plan_s_last_two_runs(hub, settings):
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    code = plan["steps"][2]                                     # after the tool and Qwen steps
    brief = (folder / "runs" / f"{code['run_id']}-brief.md").read_text(encoding="utf-8")
    assert "## Earlier in this thread" in brief
    assert f"### Run {plan['steps'][0]['run_id']}: Plan {plan_id}, step 1: Crop sprites" in brief
    assert f"### Run {plan['steps'][1]['run_id']}: Plan {plan_id}, step 2: Item names" in brief
    assert "notes/items.md" in brief                            # what step 2 changed


def test_a_needs_step_stops_approval_and_finds_a_tool_once_there_is_one(hub, monkeypatch):
    monkeypatch.setattr(main.toolfinder, "machine", lambda folder: main.toolfinder.Machine(8, 16, 500))
    plan_id = make_plan(hub)
    form = {"title_1": "Trailer", "worker_1": "none", "needs_1": "video_generation", "input_1": "", "after_1": ""}
    page = hub.post(f"/projects/1/plans/{plan_id}/save", data=form).text
    assert "needs a tool for video_generation, and nothing here can do it" in page
    assert 'name="needs_1" value="video_generation"' in page
    assert "no worker yet" in page
    assert "Some steps can&#39;t run now: step 1: needs a tool" in hub.post(f"/projects/1/plans/{plan_id}/run").text
    assert "Step 1 can&#39;t run now: needs a tool" in hub.post(f"/projects/1/plans/{plan_id}/steps/1/run").text

    config = phone_view.planner.load_config()
    config.capabilities["video_generation"] = ("faketool",)
    monkeypatch.setattr(phone_view.planner, "load_config", lambda: config)
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    plan = plans.read_plan(next(core.settings.projects_root.glob("*")), plan_id)
    assert (plan["steps"][0]["worker"], plan["steps"][0]["verdict"]) == ("faketool", "ok")


def test_a_needs_step_with_prose_for_its_tool_blocks_both_run_paths(hub, monkeypatch):
    config = phone_view.planner.load_config()
    config.capabilities["video_generation"] = ("faketool",)
    monkeypatch.setattr(phone_view.planner, "load_config", lambda: config)
    plan_id = make_plan(hub)
    form = {"title_1": "Trailer", "worker_1": "none", "needs_1": "video_generation",
            "input_1": "a short trailer", "after_1": ""}
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    plan = plans.read_plan(next(core.settings.projects_root.glob("*")), plan_id)
    assert (plan["steps"][0]["worker"], plan["steps"][0]["verdict"]) == ("faketool", "blocked")
    assert "Step 1 can&#39;t run now: bad input" in hub.post(f"/projects/1/plans/{plan_id}/steps/1/run").text
    assert "Some steps can&#39;t run now: step 1: bad input" in hub.post(f"/projects/1/plans/{plan_id}/run").text


def test_a_needs_step_that_ran_keeps_its_run_when_its_tool_goes_down(hub, monkeypatch, settings):
    config = phone_view.planner.load_config()
    config.capabilities["video_generation"] = ("faketool",)
    monkeypatch.setattr(phone_view.planner, "load_config", lambda: config)
    plan_id = make_plan(hub)
    folder = next(settings.projects_root.glob("*"))
    form = {"title_1": "Trailer", "worker_1": "none", "needs_1": "video_generation",
            "input_1": "prompt=trailer", "after_1": ""}
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/run")
    first = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert (first["worker"], first["status"]) == ("faketool", "done")
    monkeypatch.setattr(core, "tool_health", {"faketool": False})
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form | {"worker_1": "faketool"})
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert (step["worker"], step["status"], step["run_id"]) == ("faketool", "done", first["run_id"])


def test_a_needs_step_shows_what_the_catalog_offers(hub, monkeypatch, tmp_path):
    monkeypatch.setattr(main.toolfinder, "load_settings",
                        lambda: main.toolfinder.Settings(comfyui_models=tmp_path / "models"))
    monkeypatch.setattr(main.toolfinder, "machine", lambda folder: main.toolfinder.Machine(8, 16, 500))
    plan_id = make_plan(hub)
    form = {"title_1": "Trailer", "worker_1": "none", "needs_1": "video_generation", "input_1": "", "after_1": "",
            "title_2": "Jingle", "worker_2": "none", "needs_2": "speech_to_text", "input_2": "", "after_2": ""}
    page = hub.post(f"/projects/1/plans/{plan_id}/save", data=form).text
    assert "Catalog: free option: wan21-t2v-1.3b" in page
    assert "Catalog: no free option for speech_to_text" in page
    monkeypatch.setattr(main.toolfinder, "machine", lambda folder: main.toolfinder.Machine(4, 16, 500))
    page = hub.post(f"/projects/1/plans/{plan_id}/save", data=form).text
    assert "free options don&#39;t fit this machine: wan21-t2v-1.3b: needs 8 GB of GPU memory" in page
    assert "Paid: sora-api" in page


class FakeInstaller(FakeTool):
    name = "installer"
    hub_only = True
    in_plans = False


@pytest.fixture
def installer_hub(hub, monkeypatch, tmp_path):
    """The hub with a stand-in installer (nothing is downloaded) and a
    catalog option that fits."""
    caps = tmp_path / "capabilities.yaml"
    caps.write_text(caps.read_text(encoding="utf-8") + "installer:\n  can_drive: [hub]\n", encoding="utf-8")
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool(), "installer": FakeInstaller()})
    monkeypatch.setattr(core, "tool_health", {"faketool": True, "installer": True})
    monkeypatch.setattr(main.toolfinder, "load_settings",
                        lambda: main.toolfinder.Settings(comfyui_models=tmp_path / "models", tools_root=tmp_path / "t"))
    monkeypatch.setattr(main.toolfinder, "machine", lambda folder: main.toolfinder.Machine(8, 16, 500))
    return hub


def _needs_plan(client):
    plan_id = make_plan(client)
    form = {"title_1": "Trailer", "worker_1": "none", "needs_1": "video_generation", "input_1": "", "after_1": ""}
    return plan_id, client.post(f"/projects/1/plans/{plan_id}/save", data=form).text


def test_a_needs_step_with_a_free_fit_gets_an_install_button_and_why_not_automatic(installer_hub):
    plan_id, page = _needs_plan(installer_hub)
    assert f'hx-post="{link(1)}/plans/{plan_id}/install/wan21-t2v-1.3b"' in page
    assert "Install wan21-t2v-1.3b (free, 10 GB, Apache-2.0)" in page
    assert "Not automatic: automatic installs are off" in page
    assert "its catalog entry isn&#39;t checked yet" in page


def test_the_install_button_starts_an_installer_run(installer_hub, settings):
    plan_id, _ = _needs_plan(installer_hub)
    assert installer_hub.post(f"/projects/1/plans/{plan_id}/install/wan21-t2v-1.3b").status_code == 403
    response = installer_hub.post(f"/projects/1/plans/{plan_id}/install/wan21-t2v-1.3b",
                                  headers={"HX-Request": "true"})
    run_id = int(response.headers["HX-Redirect"].rsplit("/", 1)[1])
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
    assert (run["agent"], run["title"]) == ("installer", "Install wan21-t2v-1.3b")
    folder = next(settings.projects_root.glob("*"))
    assert (folder / "out" / "params.txt").read_text() == "id=wan21-t2v-1.3b"


def test_only_an_offered_option_can_be_installed(installer_hub):
    plan_id, _ = _needs_plan(installer_hub)
    page = installer_hub.post(f"/projects/1/plans/{plan_id}/install/stable-audio-open-1.0",
                              headers={"HX-Request": "true"}).text
    assert "stable-audio-open-1.0 isn&#39;t offered for this plan now" in page


def test_the_installer_is_never_a_plan_worker(installer_hub):
    plan_id, page = _needs_plan(installer_hub)
    assert '<option value="installer"' not in page
    form = {"title_1": "Sneaky", "worker_1": "installer", "input_1": "id=wan21-t2v-1.3b", "after_1": ""}
    installer_hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    plan = plans.read_plan(next(core.settings.projects_root.glob("*")), plan_id)
    assert plan["steps"][0]["verdict"] == "blocked"
    assert "- installer:" not in Planner.last_brief


def test_the_installer_cant_be_started_by_a_plain_form_post(installer_hub):
    data = {"title": "Install", "description": "id=wan21-t2v-1.3b", "type": "other", "agent": "installer"}
    assert installer_hub.post("/projects/1/tasks", data=data).status_code == 403
    assert installer_hub.post("/projects/1/tasks", data=data, headers={"HX-Request": "true"}).headers["HX-Redirect"]



# ---------- Tools & disk (G7) ----------

@pytest.fixture
def tools_hub(installer_hub, monkeypatch, tmp_path, settings):
    """The installer hub with one hub-installed model logged by this project
    and one model put in ComfyUI's folder by hand."""
    folder = next(settings.projects_root.glob("*"))
    models = tmp_path / "models" / "diffusion_models"
    models.mkdir(parents=True)
    (models / "wan.safetensors").write_bytes(b"w" * 100)
    with open(models / "byhand.safetensors", "wb") as big:     # 150 MB, not written out
        big.truncate(150 * 1024 * 1024)
    (tmp_path / "t").mkdir()
    entry = {"time": "2026-10-01T00:00:00+00:00", "action": "install", "id": "wan21-t2v-1.3b",
             "project": str(folder), "files": [{"file": str(models / "wan.safetensors"), "sha256": "ab"}]}
    (tmp_path / "t" / "installs.jsonl").write_text(json.dumps(entry) + chr(10), encoding="utf-8")
    monkeypatch.setattr(hub_settings_routes.inventory, "ollama_list", lambda: [])
    monkeypatch.setattr(hub_settings_routes, "_tool_sources", lambda: {})       # the fakes live in this file
    return installer_hub


def test_the_tools_tab_scans_and_lists_what_is_installed(tools_hub):
    assert tools_hub.post("/settings/tools/scan").status_code == 403
    page = tools_hub.post("/settings/tools/scan", headers={"HX-Request": "true"}).text
    assert "wan21-t2v-1.3b" in page and "installed by the hub" in page
    assert 'hx-post="/settings/tools/remove/wan21-t2v-1.3b"' in page
    assert "diffusion_models/byhand.safetensors" in page and "orphan" in page
    assert "free to reinstall: 10 GB" in page
    full = tools_hub.get("/settings?tab=tools").text
    assert "Tools &amp; disk" in full and "Last scan:" in full


def test_remove_starts_an_uninstall_run_in_the_installing_project(tools_hub, settings):
    page = tools_hub.post("/settings/tools/scan", headers={"HX-Request": "true"}).text
    token = page.split('"files": "', 1)[1].split('"', 1)[0]
    assert tools_hub.post("/settings/tools/remove/wan21-t2v-1.3b").status_code == 403
    stale = tools_hub.post("/settings/tools/remove/wan21-t2v-1.3b", data={"files": "0" * 64},
                           headers={"HX-Request": "true"}).text
    assert "changed since this page was shown" in stale
    empty = tools_hub.post("/settings/tools/remove/wan21-t2v-1.3b", headers={"HX-Request": "true"}).text
    assert "changed since this page was shown" in empty                      # no token: refused
    response = tools_hub.post("/settings/tools/remove/wan21-t2v-1.3b", data={"files": token},
                              headers={"HX-Request": "true"})
    run_id = int(response.headers["HX-Redirect"].rsplit("/", 1)[1])
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
    assert (run["agent"], run["title"]) == ("installer", "Remove wan21-t2v-1.3b")
    folder = next(settings.projects_root.glob("*"))
    assert (folder / "out" / "params.txt").read_text() == f"action=uninstall expect={token} id=wan21-t2v-1.3b"


def test_nothing_is_removed_while_comfyui_runs_or_for_a_hand_installed_file(tools_hub, settings):
    tools_hub.post("/settings/tools/scan", headers={"HX-Request": "true"})
    page = tools_hub.post("/settings/tools/remove/byhand", headers={"HX-Request": "true"}).text
    assert "isn&#39;t a tool the hub installed" in page
    with closing(connect(settings.db_path)) as conn:
        conn.execute("INSERT INTO tasks (project_id, title, type, created_at) VALUES (1, 't', 'other', 'x')")
        conn.execute("INSERT INTO runs (task_id, agent, started_at) VALUES (last_insert_rowid(), 'comfyui', 'x')")
        conn.commit()
    page = tools_hub.post("/settings/tools/remove/wan21-t2v-1.3b", headers={"HX-Request": "true"}).text
    assert "Not now: a comfyui run is in progress" in page
    assert "Remove: not while a comfyui run is in progress" in tools_hub.get("/settings?tab=tools").text


def test_low_disk_shows_in_the_header(tools_hub, monkeypatch):
    monkeypatch.setattr(hub_settings_routes.installer_cli, "_free_gb", lambda folder: 12.0)
    page = tools_hub.get("/").text
    assert "Disk low: 12 GB free at ComfyUI models, under the 30 GB kept free." in page


def test_a_step_that_doesnt_fit_for_disk_says_what_cleanup_would_free(tools_hub, monkeypatch):
    tools_hub.post("/settings/tools/scan", headers={"HX-Request": "true"})    # byhand: an orphan
    monkeypatch.setattr(main.toolfinder, "machine", lambda folder: main.toolfinder.Machine(8, 16, 35))
    _, page = _needs_plan(tools_hub)
    assert "would free 0.1 GB" in page and "Tools &amp; disk" in page


def test_a_cache_time_without_a_timezone_still_triggers_a_rescan(tools_hub, monkeypatch, settings, tmp_path):
    cache = settings.db_path.parent / "inventory.json"
    cache.write_text(json.dumps({"version": hub_settings_routes.inventory.CACHE_VERSION, "scanned_at": "2026-01-01T00:00:00", "items": []}), encoding="utf-8")
    scans = []
    monkeypatch.setattr(hub_settings_routes, "refresh_inventory", lambda: scans.append(1))
    hub_settings_routes._scan_if_stale()                                         # the install log is newer: no TypeError
    assert scans == [1]


def test_cleanup_advice_uses_the_option_that_ran_short_of_disk(tmp_path, monkeypatch):
    tf = main.toolfinder
    gpu_hungry = tf.Option(id="big", what="", free=True, method="comfy_models", needs={"vram_gb": 24})
    tool = tf.Option(id="tool", what="", free=True, method="winget", needs={"disk_gb": 20})
    finder = tf.Settings(comfyui_models=tmp_path / "models", tools_root=tmp_path / "tools", min_free_gb=30)
    monkeypatch.setattr(tf, "machine", lambda folder: tf.Machine(8, 16, 40))
    found = tf.Resolution(kind=tf.NO_FIT)
    assert engine._disk_short_target(found, [gpu_hungry, tool], finder) == tmp_path / "tools"
    assert engine._disk_short_target(found, [gpu_hungry], finder) is None



# ---------- automatic installs (G3b) ----------

HX = {"HX-Request": "true"}


class AutoInstaller(FakeInstaller):
    """Stands in for app/install.py: puts the model file in place (or not)."""
    target = None
    seen: list = []

    def command_args(self, params, workdir):
        AutoInstaller.seen.append(dict(params))
        script = (f"import pathlib; p = pathlib.Path(r'{self.target}'); "
                  "p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b'model')") if self.target else "pass"
        return ["-c", script]


READY = """
video_generation:
  free:
    - id: vid
      what: a video model
      method: comfy_models
      files: [{url: "https://x/v.bin", to: diffusion_models/v.safetensors, size_gb: 1, sha256: "%s"}]
      licence: MIT
      checked: true
      becomes: faketool mode=video
""" % ("a" * 64)


@pytest.fixture
def auto_hub(installer_hub, monkeypatch, tmp_path):
    catalog = tmp_path / "ready-catalog.yaml"
    catalog.write_text(READY, encoding="utf-8")
    real_load = main.toolfinder.load_catalog
    monkeypatch.setattr(main.toolfinder, "load_catalog", lambda path=catalog: real_load(catalog))
    monkeypatch.setattr(main.toolfinder, "load_auto_rules",
                        lambda path=None: main.toolfinder.AutoRules(enabled=True))
    AutoInstaller.target = tmp_path / "models" / "diffusion_models" / "v.safetensors"
    AutoInstaller.seen = []
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool(), "installer": AutoInstaller()})
    return installer_hub


def _video_plan(client, text="Trailer"):
    plan_id = make_plan(client)
    form = {"title_1": text, "worker_1": "none", "needs_1": "video_generation", "input_1": "clip=5", "after_1": ""}
    return plan_id, client.post(f"/projects/1/plans/{plan_id}/save", data=form).text


def test_an_allowed_install_is_promised_then_runs_before_its_step(auto_hub, settings):
    plan_id, page = _video_plan(auto_hub)
    assert "will install vid first (free), then no tokens" in page
    assert "installs it by itself when the step runs" in page
    auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX)
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    step = plan["steps"][0]
    assert (step["status"], step["worker"], step["verdict"]) == ("done", "faketool", "ok")
    assert step["input"] == "mode=video" + chr(10) + "clip=5"
    with closing(connect(settings.db_path)) as conn:
        titles = [r["title"] for r in conn.execute("SELECT t.title FROM runs r JOIN tasks t ON t.id = r.task_id "
                                                   "ORDER BY r.id")]
    assert [t for t in titles if t.startswith(f"Plan {plan_id}, step")] == [
        f"Plan {plan_id}, step 1: install vid", f"Plan {plan_id}, step 1: Trailer"]
    assert (folder / "out" / "params.txt").read_text() == "clip=5 mode=video"
    assert AutoInstaller.seen == [{"id": "vid", "action": "auto"}]     # the installer checks the rules again


def test_an_installed_option_makes_the_step_its_tools_step(auto_hub, settings):
    AutoInstaller.target.parent.mkdir(parents=True)
    AutoInstaller.target.write_bytes(b"model")
    plan_id, page = _video_plan(auto_hub)
    assert "will install" not in page and "no worker yet" not in page
    step = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)["steps"][0]
    assert (step["worker"], step["verdict"], step["uses"]) == ("faketool", "ok", "vid")
    assert step["input"] == "mode=video" + chr(10) + "clip=5" and step["given_input"] == "clip=5"


def test_an_install_that_leaves_no_worker_fails_the_step(auto_hub, settings):
    AutoInstaller.target = None                                   # the run "succeeds" but puts nothing there
    plan_id, _ = _video_plan(auto_hub)
    auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX)
    plan = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)
    assert plan["steps"][0]["status"] == "failed"
    assert "vid was installed, but this step still has no worker" in plan["steps"][0]["note"]


def test_a_failed_install_fails_the_step(auto_hub, monkeypatch, settings):
    class Broken(AutoInstaller):
        def command_args(self, params, workdir):
            return ["-c", "import sys; sys.exit(1)"]
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool(), "installer": Broken()})
    plan_id, _ = _video_plan(auto_hub)
    auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX)
    plan = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)
    assert plan["steps"][0]["status"] == "failed" and "installing vid failed" in plan["steps"][0]["note"]


def test_with_the_rules_off_the_step_still_blocks_approval(auto_hub, monkeypatch):
    monkeypatch.setattr(main.toolfinder, "load_auto_rules", lambda path=None: main.toolfinder.AutoRules())
    plan_id, page = _video_plan(auto_hub)
    assert "no worker yet" in page and "Not automatic: automatic installs are off" in page
    assert "Some steps can&#39;t run now" in auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX).text


def test_the_rules_are_checked_again_when_the_step_runs(auto_hub, monkeypatch, settings):
    plan_id, _ = _video_plan(auto_hub)
    real = main.plans.finish

    def rules_off_then_finish(*args, **kwargs):
        monkeypatch.setattr(main.toolfinder, "load_auto_rules", lambda path=None: main.toolfinder.AutoRules())
        return real(*args, **kwargs)
    monkeypatch.setattr(main.plans, "finish", rules_off_then_finish)
    auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX)
    plan = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)
    assert plan["steps"][0]["status"] == "failed"
    assert "can&#39;t be installed by itself now" in auto_hub.get(f"/projects/1/plans/{plan_id}").text
    assert not AutoInstaller.target.exists()


def test_a_plan_that_installs_by_itself_starts_only_from_the_plan_page(auto_hub):
    plan_id, _ = _video_plan(auto_hub)
    assert "start it from the plan page" in auto_hub.post(f"/projects/1/plans/{plan_id}/run").text
    assert "start it from the plan page" in auto_hub.post(f"/projects/1/plans/{plan_id}/steps/1/run").text
    assert not AutoInstaller.target.exists()


def test_no_install_is_promised_when_the_tool_it_becomes_is_down(auto_hub, monkeypatch):
    monkeypatch.setattr(core, "tool_health", {"faketool": False, "installer": True})
    _, page = _video_plan(auto_hub)
    assert "will install" not in page and "installs vid by itself" not in page


def test_retry_after_a_failed_install_installs_again(auto_hub, monkeypatch, settings):
    class Broken(AutoInstaller):
        def command_args(self, params, workdir):
            return ["-c", "import sys; sys.exit(1)"]
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool(), "installer": Broken()})
    plan_id, _ = _video_plan(auto_hub)
    auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX)
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool(), "installer": AutoInstaller()})
    auto_hub.post(f"/projects/1/plans/{plan_id}/steps/1/retry", headers=HX)
    plan = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)
    assert plan["steps"][0]["status"] == "done" and AutoInstaller.target.exists()


def test_stopping_during_an_install_cancels_the_step(auto_hub, monkeypatch, settings):
    plan_id, _ = _video_plan(auto_hub)
    folder = next(settings.projects_root.glob("*"))
    real = plans.execute_run

    def stop_then_run(*args, **kwargs):
        plans.stop(folder, plan_id)
        return real(*args, **kwargs)
    monkeypatch.setattr(plans, "execute_run", stop_then_run)
    auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX)
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert step["status"] == "cancelled" and "stopped before the step ran" in step["note"]
    assert not (folder / "out" / "params.txt").exists()


def test_a_removed_model_is_offered_again_not_kept_as_the_steps_worker(auto_hub, settings):
    AutoInstaller.target.parent.mkdir(parents=True)
    AutoInstaller.target.write_bytes(b"model")
    plan_id, _ = _video_plan(auto_hub)
    folder = next(settings.projects_root.glob("*"))
    raw = plans.raw_steps(plans.read_plan(folder, plan_id, 1))
    assert (raw[0]["worker"], raw[0]["input"]) == ("", "clip=5")      # what was asked, not the routing
    AutoInstaller.target.unlink()
    auto_hub.post(f"/projects/1/plans/{plan_id}/steps/1/run", headers=HX)
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert step["status"] == "done" and AutoInstaller.target.exists()
    assert step["input"] == "mode=video" + chr(10) + "clip=5"


def _installed_video_plan(client):
    AutoInstaller.target.parent.mkdir(parents=True)
    AutoInstaller.target.write_bytes(b"model")
    return _video_plan(client)


def test_a_done_routed_step_stays_done_when_its_model_is_removed(auto_hub, settings, monkeypatch):
    plan_id, _ = _installed_video_plan(auto_hub)
    spaced = {"title_1": "Trailer", "worker_1": "none", "needs_1": "video_generation", "input_1": "clip=5  ",
              "after_1": ""}
    auto_hub.post(f"/projects/1/plans/{plan_id}/save", data=spaced)     # saved and run with trailing spaces
    auto_hub.post(f"/projects/1/plans/{plan_id}/steps/1/run", headers=HX)
    folder = next(settings.projects_root.glob("*"))
    run_id = plans.read_plan(folder, plan_id, 1)["steps"][0]["run_id"]
    assert run_id
    AutoInstaller.target.unlink()
    monkeypatch.setattr(main.toolfinder, "load_auto_rules", lambda path=None: main.toolfinder.AutoRules())
    form = {"title_1": "Trailer", "worker_1": "none", "needs_1": "video_generation", "input_1": "clip=5  ",
            "after_1": "", "title_2": "Notes", "worker_2": "faketool", "input_2": "mode=x", "after_2": "1"}
    auto_hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    steps = plans.read_plan(folder, plan_id, 1)["steps"]
    assert (steps[0]["status"], steps[0]["run_id"]) == ("done", run_id)
    page = auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX).text     # the done step doesn't block
    assert "Some steps can&#39;t run now" not in page
    assert plans.read_plan(folder, plan_id, 1)["steps"][1]["status"] == "done"


def test_the_draft_form_posts_what_was_asked_for_a_routed_step(auto_hub, settings):
    plan_id, page = _installed_video_plan(auto_hub)
    assert 'name="input_1" rows="4">clip=5</textarea>' in page
    assert '<option value="none" selected>none</option>' in page


def test_giving_a_routed_step_to_an_agent_drops_the_routing(auto_hub, settings):
    plan_id, _ = _installed_video_plan(auto_hub)
    auto_hub.post(f"/projects/1/plans/{plan_id}/steps/1/agent", headers=HX)
    step = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)["steps"][0]
    assert (step["worker"], step["input"], step.get("uses", "")) == ("agent", "clip=5", "")


def test_stopping_during_an_install_that_fails_still_cancels_the_step(auto_hub, monkeypatch, settings):
    class Broken(AutoInstaller):
        def command_args(self, params, workdir):
            return ["-c", "import sys; sys.exit(1)"]
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool(), "installer": Broken()})
    plan_id, _ = _video_plan(auto_hub)
    folder = next(settings.projects_root.glob("*"))
    real = plans.execute_run

    def stop_then_run(*args, **kwargs):
        plans.stop(folder, plan_id)
        return real(*args, **kwargs)
    monkeypatch.setattr(plans, "execute_run", stop_then_run)
    auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX)
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert step["status"] == "cancelled" and "installing vid failed" in step["note"]


def test_a_step_that_ran_is_matched_with_what_it_needs(auto_hub, settings):
    plan_id, _ = _installed_video_plan(auto_hub)
    auto_hub.post(f"/projects/1/plans/{plan_id}/steps/1/run", headers=HX)
    form = {"title_1": "Trailer", "worker_1": "none", "needs_1": "video_generation", "input_1": "clip=5", "after_1": "",
            "title_2": "Trailer", "worker_2": "none", "needs_2": "image_generation", "input_2": "clip=5", "after_2": ""}
    auto_hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    steps = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)["steps"]
    assert [s["status"] for s in steps] == ["done", "pending"]


# ---------- tool research (G4) ----------

SHA = "b" * 64
REPLY = f"""Here is what I found.

```yaml
id: vidgen-2
what: a small video model
source: https://huggingface.co/org/vidgen-2
licence: Apache-2.0
method: comfy_models
files:
  - url: https://huggingface.co/org/vidgen-2/resolve/main/v.safetensors
    to: diffusion_models/vidgen-2.safetensors
    size_gb: 2
    sha256: {SHA}
becomes: faketool mode=video
```

```yaml
id: nohash
what: missing its hash
source: https://example.org/nohash
licence: MIT
method: comfy_models
files:
  - url: https://example.org/n.bin
    to: diffusion_models/n.bin
    size_gb: 1
```
"""

PAID_ONLY = """
video_generation:
  paid:
    - {id: cloudvid, what: a cloud video service, cost: per second}
"""


class Researcher(FakeAgent):
    """Claude Code answering a G4 research brief."""

    def run(self, brief, workdir):
        type(self).last_brief, type(self).last_args = brief, list(self.run_args)
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1,
                         exit_code=0, stdout=REPLY, stderr="")


@pytest.fixture
def research_hub(installer_hub, monkeypatch, tmp_path):
    catalog, accepted = tmp_path / "paid-catalog.yaml", tmp_path / "accepted.yaml"
    catalog.write_text(PAID_ONLY, encoding="utf-8")
    real_load = main.toolfinder.load_catalog
    monkeypatch.setattr(main.toolfinder, "load_catalog", lambda path=None, accepted=accepted: real_load(catalog, accepted))
    monkeypatch.setattr(main.toolfinder, "ACCEPTED_FILE", accepted)

    def researcher(adapter, model, timeout_s):
        agent = Researcher()
        agent.model, agent.run_args = model, list(planning_routes.research.RUN_ARGS)
        Researcher.model = model
        return agent
    monkeypatch.setattr(planning_routes.research, "adapter_for", researcher)
    return installer_hub


def test_a_needs_step_with_no_free_tool_offers_research_and_lists_proposals(research_hub, settings, tmp_path):
    plan_id, page = _needs_plan(research_hub)
    assert "Look for a free tool (uses tokens)" in page
    response = research_hub.post(f"/projects/1/plans/{plan_id}/research/1", headers=HX)
    assert response.headers["HX-Redirect"].startswith("/runs/")
    assert "Find at most 3 free, locally run tools for this capability: video_generation" in Researcher.last_brief
    assert "cloudvid" in Researcher.last_brief and "MIT, Apache-2.0" in Researcher.last_brief
    assert Researcher.model == "sonnet"
    notes = (next(settings.projects_root.glob("*")) / "notes" / "tool-proposals.md").read_text(encoding="utf-8")
    assert "vidgen-2" in notes and "nohash" in notes
    page = research_hub.get(f"/projects/1/plans/{plan_id}").text
    assert "Accept vidgen-2" in page and "Accept nohash<" not in page
    assert "Can't accept: File 1 sha256 must have 64 hexadecimal characters.<" in page


def test_accepting_a_proposal_adds_it_unchecked_and_offers_its_install(research_hub, settings, tmp_path):
    plan_id, _ = _needs_plan(research_hub)
    research_hub.post(f"/projects/1/plans/{plan_id}/research/1", headers=HX)
    page = research_hub.get(f"/projects/1/plans/{plan_id}").text
    key = re.search(r'/proposals/([^"]+)"', page).group(1)
    page = research_hub.post(f"/projects/1/plans/{plan_id}/proposals/{key}", headers=HX).text
    accepted = yaml.safe_load((tmp_path / "accepted.yaml").read_text(encoding="utf-8"))
    entry = accepted["video_generation"]["free"][0]
    assert entry["id"] == "vidgen-2" and entry["checked"] is False
    assert "Install vidgen-2 (free, 2 GB, Apache-2.0)" in page
    assert "Not automatic:" in page and "Accept vidgen-2" not in page


def test_research_and_accept_only_from_the_plan_page(research_hub):
    plan_id, _ = _needs_plan(research_hub)
    assert research_hub.post(f"/projects/1/plans/{plan_id}/research/1").status_code == 403
    assert research_hub.post(f"/projects/1/plans/{plan_id}/proposals/1-1-vidgen-2").status_code == 403


def test_a_proposal_with_problems_is_refused(research_hub):
    plan_id, _ = _needs_plan(research_hub)
    research_hub.post(f"/projects/1/plans/{plan_id}/research/1", headers=HX)
    page = research_hub.get(f"/projects/1/plans/{plan_id}").text
    run_id = re.search(r'/proposals/(\d+)-', page).group(1)
    page = research_hub.post(f"/projects/1/plans/{plan_id}/proposals/{run_id}-2-nohash", headers=HX).text
    assert "nohash can&#39;t be accepted" in page


def test_no_research_offer_without_claude_code(research_hub, monkeypatch):
    monkeypatch.setattr(core, "health", {"claude_code": False, "codex": True, "ollama": True})
    _, page = _needs_plan(research_hub)
    assert "Look for a free tool" not in page


def test_the_research_run_can_only_search_and_fetch():
    from app import research
    args = research.RUN_ARGS
    assert args[args.index("--permission-mode") + 1] == "default" and "--restricted" in args
    assert args[args.index("--tools") + 1] == "WebSearch,WebFetch" and "--strict-mcp-config" in args
    assert args[args.index("--allowedTools") + 1] == "WebSearch,WebFetch"
    original = FakeAgent()
    original.run_args = ["-p", "--permission-mode", "acceptEdits"]
    copy_ = research.adapter_for(original, "sonnet", 60)
    assert copy_.run_args == args and copy_.model == "sonnet" and original.run_args[-1] == "acceptEdits"


def test_research_settings_fall_back_to_sonnet(tmp_path):
    from app import research
    path = tmp_path / "settings.yaml"
    assert research.load_settings(path).model == "sonnet"                  # missing file
    path.write_text("tool_research: [oops", encoding="utf-8")
    assert research.load_settings(path).model == "sonnet"                  # bad yaml
    path.write_text("tool_research:\n  model: haiku\n", encoding="utf-8")
    assert research.load_settings(path).model == "haiku"
    path.write_text("tool_research:\n  model:\n", encoding="utf-8")
    assert research.load_settings(path).model is None                      # the CLI's default


def test_a_failed_research_run_writes_no_notes(research_hub, monkeypatch, settings):
    class Failing(Researcher):
        def run(self, brief, workdir):
            result = super().run(brief, workdir)
            result.exit_code = 1
            return result
    monkeypatch.setattr(planning_routes.research, "adapter_for", lambda adapter, model, timeout_s: Failing())
    plan_id, _ = _needs_plan(research_hub)
    research_hub.post(f"/projects/1/plans/{plan_id}/research/1", headers=HX)
    assert not (next(settings.projects_root.glob("*")) / "notes" / "tool-proposals.md").exists()


def test_research_is_only_for_a_draft(research_hub, settings):
    plan_id, _ = _needs_plan(research_hub)
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    plan["status"] = plans.STOPPED
    plans.write_plan(folder, plan_id, plan)
    page = research_hub.post(f"/projects/1/plans/{plan_id}/research/1", headers=HX).text
    assert "has nothing to look for now" in page


# ---------- no free way: paid-service advice (G5) ----------

def test_paid_advice_names_the_options_and_recommends_the_first():
    tf = main.toolfinder
    a = tf.Option(id="a-api", what="A's model", free=False, cost="per second", integration="an API key")
    b = tf.Option(id="b-api", what="B's model", free=False)
    text = tf.paid_advice("video_generation", tf.Resolution(tf.NONE, paid=[a, b]))
    assert text.startswith("needs paid service: there is no free option for video_generation")
    assert "a-api (A's model; per second; takes an API key); b-api (B's model; cost not listed" in text
    assert "Recommended: a-api (first in the catalog)" in text and "Nothing was signed up for" in text
    no_fit = tf.Resolution(tf.NO_FIT, why_not=["big: needs 24 GB GPU memory"], paid=[a])
    assert "the free options don't fit this machine: big: needs 24 GB GPU memory" in tf.paid_advice("v", no_fit)
    assert "you chose to go on without" in tf.paid_advice("v", tf.Resolution(tf.FREE_FIT, paid=[a]), True)
    assert "lists no paid service for v either" in tf.paid_advice("v", tf.Resolution(tf.NONE))


def _mixed_plan(client):
    plan_id = make_plan(client)
    form = {"title_1": "Trailer", "worker_1": "none", "needs_1": "video_generation", "input_1": "", "after_1": "",
            "title_2": "Sprites", "worker_2": "faketool", "input_2": "mode=x", "after_2": "",
            "title_3": "Cut", "worker_3": "faketool", "input_3": "mode=y", "after_3": "1"}
    return plan_id, client.post(f"/projects/1/plans/{plan_id}/save", data=form).text


def test_a_step_with_no_free_way_fails_with_advice_and_the_rest_runs(research_hub, settings):
    plan_id, page = _mixed_plan(research_hub)
    assert "no free tool: fails with paid-service advice (no tokens)" in page
    assert "you can approve the plan anyway" in page
    page = research_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX).text
    assert "Some steps can&#39;t run now" not in page
    plan = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)
    assert [s["status"] for s in plan["steps"]] == ["failed", "done", "pending"]
    assert plan["steps"][0]["note"].startswith("needs paid service: there is no free option for video_generation")
    assert "Recommended: cloudvid" in plan["steps"][0]["note"]
    assert plan["status"] == plans.ATTENTION


def test_declining_a_free_tool_lets_the_plan_go_on_without_it(auto_hub, settings):
    plan_id, page = _video_plan(auto_hub)
    assert "Go on without it" in page
    assert auto_hub.post(f"/projects/1/plans/{plan_id}/decline", data={"capability": "video_generation"}).status_code == 403
    page = auto_hub.post(f"/projects/1/plans/{plan_id}/decline", data={"capability": "video_generation"}, headers=HX).text
    assert "You chose to go on without a free tool" in page and "Go on without it" not in page
    assert "no free tool: fails with paid-service advice" in page
    page = auto_hub.post(f"/projects/1/plans/{plan_id}/undecline", data={"capability": "video_generation"}, headers=HX).text
    assert "Go on without it" in page and "You chose to go on" not in page
    auto_hub.post(f"/projects/1/plans/{plan_id}/decline", data={"capability": "video_generation"}, headers=HX)
    auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX)
    step = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)["steps"][0]
    assert step["status"] == "failed" and "you chose to go on without the free option" in step["note"]
    assert not AutoInstaller.target.exists()                   # declined: never installed by itself


def test_a_free_tool_not_installed_by_itself_still_blocks_until_declined(auto_hub, monkeypatch):
    monkeypatch.setattr(main.toolfinder, "load_auto_rules", lambda path=None: main.toolfinder.AutoRules())
    plan_id, _ = _video_plan(auto_hub)
    assert "Some steps can&#39;t run now" in auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX).text
    auto_hub.post(f"/projects/1/plans/{plan_id}/decline", data={"capability": "video_generation"}, headers=HX)
    assert "Some steps can&#39;t run now" not in auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX).text


def test_only_a_capability_the_plan_needs_can_be_declined(auto_hub):
    plan_id, _ = _video_plan(auto_hub)
    page = auto_hub.post(f"/projects/1/plans/{plan_id}/decline", data={"capability": "music"}, headers=HX).text
    assert "No step of this plan needs music now" in page


def test_go_on_without_it_shows_with_the_installer_down(auto_hub, monkeypatch, settings):
    monkeypatch.setattr(core, "tool_health", {"faketool": True, "installer": False})
    plan_id, page = _video_plan(auto_hub)
    assert "Go on without it" in page and "Install vid" not in page
    auto_hub.post(f"/projects/1/plans/{plan_id}/decline", data={"capability": "video_generation"}, headers=HX)
    assert "Some steps can&#39;t run now" not in auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX).text


def test_a_decline_never_writes_over_an_approved_plan(auto_hub, settings):
    plan_id, _ = _video_plan(auto_hub)
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    plan["status"] = plans.RUNNING
    plans.write_plan(folder, plan_id, plan)
    assert plans.set_declined(folder, plan_id, 1, "video_generation", True) == "Only a draft plan can change that."
    after = plans.read_plan(folder, plan_id, 1)        # (read_plan settles a plan no runner holds)
    assert after["status"] != plans.DRAFT and "declined" not in after


def test_an_installed_but_unusable_tool_keeps_the_paid_advice(tmp_path):
    tf = main.toolfinder
    free = tf.Option(id="vid", what="", free=True, method="comfy_models",
                     files=[{"url": "https://x", "to": "m.bin", "size_gb": 1}], becomes="comfyui workflow=w")
    paid = tf.Option(id="cloud", what="a cloud", free=False)
    (tmp_path / "m.bin").write_bytes(b"x")
    found = tf.resolve("video", {"video": [free, paid]}, tf.Settings(comfyui_models=tmp_path),
                       lambda folder: tf.Machine(8, 16, 500), lambda name: False)
    assert found.kind == tf.INSTALLED and found.missing_workflow == "w"
    assert "Recommended: cloud" in tf.paid_advice("video", found, declined=True)


def test_an_approval_never_writes_over_a_decline_made_meanwhile(auto_hub, monkeypatch, settings):
    plan_id, _ = _video_plan(auto_hub)
    folder = next(settings.projects_root.glob("*"))
    real = main.plans.recheck

    def decline_during_approval(plan, raw, check):
        real(plan, raw, check)
        assert plans.set_declined(folder, plan_id, 1, "video_generation", True) is None
    monkeypatch.setattr(main.plans, "recheck", decline_during_approval)
    page = auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX).text
    assert "The plan changed meanwhile" in page
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == plans.DRAFT and plan["declined"] == ["video_generation"]
    assert not AutoInstaller.target.exists() and not plans.is_active(1)


def test_undo_shows_on_a_declined_step_that_failed_alone(auto_hub, settings):
    plan_id, _ = _video_plan(auto_hub)
    auto_hub.post(f"/projects/1/plans/{plan_id}/decline", data={"capability": "video_generation"}, headers=HX)
    page = auto_hub.post(f"/projects/1/plans/{plan_id}/steps/1/run", headers=HX).text
    page = auto_hub.get(f"/projects/1/plans/{plan_id}").text
    assert plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)["steps"][0]["status"] == "failed"
    assert "Undo: use the free tool after all" in page


def test_a_failed_approval_keeps_a_decline_made_meanwhile(auto_hub, monkeypatch, settings):
    monkeypatch.setattr(main.toolfinder, "load_auto_rules", lambda path=None: main.toolfinder.AutoRules())
    plan_id, _ = _video_plan(auto_hub)                                # blocks: a free fit, not automatic
    folder = next(settings.projects_root.glob("*"))
    real = main.plans.recheck

    def decline_during_approval(plan, raw, check):
        real(plan, raw, check)
        plans.set_declined(folder, plan_id, 1, "video_generation", True)
    monkeypatch.setattr(main.plans, "recheck", decline_during_approval)
    assert "Some steps can&#39;t run now" in auto_hub.post(f"/projects/1/plans/{plan_id}/run", headers=HX).text
    assert plans.read_plan(folder, plan_id, 1)["declined"] == ["video_generation"]


def test_a_step_with_no_free_way_can_run_alone_for_its_advice(research_hub, settings):
    plan_id, page = _needs_plan(research_hub)
    research_hub.post(f"/projects/1/plans/{plan_id}/steps/1/run", headers=HX)
    step = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)["steps"][0]
    assert step["status"] == "failed" and step["note"].startswith("needs paid service")


def test_a_needs_step_in_words_becomes_the_prompt_of_its_tool():
    assert engine._with_params("workflow=w", "A fox runs.\nIn snow.") == "workflow=w\nprompt=A fox runs. In snow."
    assert engine._with_params("workflow=w", "prompt=x\nseed=1") == "workflow=w\nprompt=x\nseed=1"
    assert engine._with_params("workflow=w", "") == "workflow=w"


def test_a_param_name_with_digits_is_not_taken_for_words():
    assert engine._with_params("workflow=w", "width2=832") == "workflow=w\nwidth2=832"


def test_a_codex_planner_prompt_says_only_not_to_start_a_browser(client, monkeypatch):
    from app.adapters.codex import NO_BROWSER, Codex

    class CodexPlanner(Codex):         # the real adapter; only the CLI call is stubbed
        def run(self, brief, workdir):
            type(self).last_brief = brief
            now = datetime.now(timezone.utc)
            return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1,
                             exit_code=0, stdout=Planner.answer, stderr="")

    monkeypatch.setattr(core, "adapters", {"codex": CodexPlanner()})
    monkeypatch.setattr(core, "health", {"codex": True})
    client.post("/projects", data={"name": "Farm", "type": "game"})
    make_plan(client)
    assert CodexPlanner.last_brief.rstrip().endswith(NO_BROWSER)
    assert "say in your report" not in CodexPlanner.last_brief     # it answers with JSON only


def test_a_plan_announces_its_draft_and_its_end_but_not_each_step(hub, settings):
    """PA4: the phone hears of the draft (the planner's run) and of the plan's
    end, once; the steps in between stay quiet."""
    heard = []      # the message is built when the event comes, as the notifier does
    events.subscribe(lambda event, data: event != "run_started"
                     and heard.append((event, data, notify.message(event, data, ""))))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    assert [event for event, _, _ in heard] == ["run_finished", "plan_settled"]
    assert heard[0][1]["run"]["id"] == plan_id
    assert heard[0][2][0] == notify.APPROVAL       # the draft was on disk
    assert {k: heard[1][1][k] for k in ("plan_id", "status", "project_name")} == {
        "plan_id": plan_id, "status": "done", "project_name": "Farm"}


def test_a_plan_that_needs_attention_says_so(hub, monkeypatch, settings):
    monkeypatch.setattr(core, "tools", {"faketool": BrokenTool()})
    heard = []
    events.subscribe(lambda event, data: heard.append((event, data)))
    hub.post(f"/projects/1/plans/{make_plan(hub)}/run")
    assert notify.message(*heard[-1], "")[0] == notify.APPROVAL
    assert heard[-1][1]["status"] == "attention"


@pytest.mark.parametrize("single", [False, True], ids=["whole-plan", "single-draft-step"])
def test_only_a_whole_plan_announces_a_step_waiting_for_a_check(hub, monkeypatch, settings, single):
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Item names", "worker": "ollama", "file": "notes/items.md", "check": True},
    ]))
    plan_id = make_plan(hub)
    heard = []
    monkeypatch.setattr(events, "_listeners", [])      # this test's listener goes with it
    events.subscribe(lambda event, data: heard.append((event, data)))
    route = "steps/1/run" if single else "run"
    hub.post(f"/projects/1/plans/{plan_id}/{route}")

    folder = next(settings.projects_root.glob("*"))
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert step["status"] == "checking" and step["run_id"]
    checks = [data for event, data in heard if event == "step_checking"]
    if single:
        assert checks == []
        assert any(event == "run_finished" and data["run"]["id"] == step["run_id"]
                   for event, data in heard)
    else:
        check, = checks
        assert (check["plan_id"], check["step"], check["run_id"]) == (plan_id, 1, step["run_id"])
        assert "notes/items.md" in check["files"]


# --- M2: a failed tool step fixes itself before the plan needs attention ----------

class FailsUntilFixed(FakeTool):
    script = ("import pathlib, sys; ok = pathlib.Path('fixed.txt').exists(); "
              "print('rendered' if ok else 'error: one bad line'); sys.exit(0 if ok else 1)")


class Fixer(FakeAgent):
    def run(self, brief, workdir):
        (workdir / "fixed.txt").write_text("fixed\n", encoding="utf-8")
        return super().run(brief, workdir)


def test_a_failed_tool_step_is_fixed_and_run_again_before_attention(hub, monkeypatch, settings):
    from app import fixretry
    monkeypatch.setattr(fixretry, "load_config", lambda *a, **k: fixretry.Config(True, 2))
    monkeypatch.setattr(core, "tools", {"faketool": FailsUntilFixed()})
    core.adapters["codex"] = Fixer()
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True, "ollama": True})
    plan_id = make_plan(hub)
    heard = []
    events.subscribe(lambda event, data: event != "run_started" and heard.append(event))     # PA7's, not the phone's
    hub.post(f"/projects/1/plans/{plan_id}/run")
    assert heard == ["plan_settled"]        # the fix and the retry stay quiet, like the steps
    plan = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)
    first = plan["steps"][0]
    assert first["status"] == "done"
    # The fixer worked on the plan too: with codex fixing and claude_code on
    # step 3, no agent is left for the final review (W2 + M2).
    assert "Every available agent worked on this plan" in plan["steps"][-1]["note"]
    assert "fixed and run again" in first["note"]
    with closing(connect(settings.db_path)) as conn:
        retry = get_run(conn, first["run_id"])
        fix = get_run(conn, retry["follows_run_id"])
    assert retry["title"].startswith("Retry: Plan") and retry["exit_code"] == 0
    assert fix["title"].startswith("Fix: Plan") and fix["agent"] == "codex"
    assert first["fixed_by"] == ["codex"]
    with closing(connect(settings.db_path)) as conn:
        assert planning_routes._plan_agents(conn, {"steps": [{"fixed_by": ["codex"]}]}) == {"codex": 1}


def test_stopping_a_plan_during_a_fix_starts_no_retry(hub, monkeypatch, settings):
    from app import fixretry
    monkeypatch.setattr(fixretry, "load_config", lambda *a, **k: fixretry.Config(True, 2))
    monkeypatch.setattr(core, "tools", {"faketool": FailsUntilFixed()})
    folder = next(settings.projects_root.glob("*"))

    class StopsThePlan(Fixer):
        def run(self, brief, workdir):
            plans.stop(folder, plan_id)          # Dan presses Stop while the fix runs
            return super().run(brief, workdir)
    core.adapters["codex"] = StopsThePlan()
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True, "ollama": True})
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["status"] == "stopped" and plan["steps"][0]["status"] == "failed"
    with closing(connect(settings.db_path)) as conn:
        titles = [row["title"] for row in conn.execute("SELECT title FROM tasks ORDER BY id")]
    assert any(t.startswith("Fix: Plan") for t in titles)
    assert not any(t.startswith("Retry: Plan") for t in titles)


def test_with_auto_off_a_failed_tool_step_still_needs_attention(hub, monkeypatch, settings):
    monkeypatch.setattr(core, "tools", {"faketool": FailsUntilFixed()})
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    plan = plans.read_plan(next(settings.projects_root.glob("*")), plan_id, 1)
    assert plan["status"] == "attention" and plan["steps"][0]["status"] == "failed"


def test_a_fixed_step_run_alone_keeps_its_fixers_through_an_edit(hub, monkeypatch, settings):
    from app import fixretry
    monkeypatch.setattr(fixretry, "load_config", lambda *a, **k: fixretry.Config(True, 2))
    monkeypatch.setattr(core, "tools", {"faketool": FailsUntilFixed()})
    core.adapters["codex"] = Fixer()
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True, "ollama": True})
    plan_id = make_plan(hub)
    folder = next(settings.projects_root.glob("*"))
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/run")
    assert plans.read_plan(folder, plan_id, 1)["steps"][0]["fixed_by"] == ["codex"]
    form = {
        "title_1": "Crop sprites", "worker_1": "faketool", "input_1": "prompt=crops", "after_1": "",
        "title_2": "Item names", "worker_2": "ollama", "input_2": "Six crop names", "after_2": "",
        "file_2": "notes/items.md",
        "title_3": "Inventory code", "worker_3": "agent", "input_3": "", "after_3": "1, 2", "task_type_3": "code",
    }
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form)
    first = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert (first["status"], first["fixed_by"]) == ("done", ["codex"])
