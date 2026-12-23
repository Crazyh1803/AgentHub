"""AC2: the locked look (.ai/plans/answerable-checks.md)."""
import json
from pathlib import Path

import pytest

from app import core, look, outputs, packer, planner, plans
from app.phone import notify
from app.routes import planning
from conftest import FakeAgent
from tests.test_answerable_checks import made, run, step
from tests.test_plans import PictureTool, Planner, hub, make_plan  # noqa: F401


def picture(folder, rel="art/hero.png", data=b"hero"):
    (folder / rel).parent.mkdir(parents=True, exist_ok=True)
    (folder / rel).write_bytes(data)
    return rel


def test_a_locked_look_is_a_copy_that_work_on_the_original_cant_change(tmp_path):
    kept, replaced = look.lock(tmp_path, picture(tmp_path), " Hero ")
    (tmp_path / "art/hero.png").write_bytes(b"ruined")
    assert (kept.name, kept.path, replaced) == ("Hero", "assets/look/hero.png", False)
    assert (tmp_path / kept.path).read_bytes() == b"hero"
    assert [one.name for one in look.looks(tmp_path)] == ["Hero"]


def test_the_same_name_replaces_and_another_name_never_overwrites(tmp_path):
    look.lock(tmp_path, picture(tmp_path), "Hero")
    _, replaced = look.lock(tmp_path, picture(tmp_path, "b.jpg", b"new"), "hero")
    look.lock(tmp_path, picture(tmp_path, "c.jpg", b"other"), "Hero!")       # the same file name, were it not taken
    found = {one.name: (tmp_path / one.path).read_bytes() for one in look.looks(tmp_path)}
    assert replaced and found == {"hero": b"new", "Hero!": b"other"}
    look.unlock(tmp_path, "HERO")
    assert [one.name for one in look.looks(tmp_path)] == ["Hero!"]


@pytest.mark.parametrize(("rel", "name"), [
    ("../out.png", "Hero"), ("art/none.png", "Hero"), ("art/hero.gif", "Hero"), ("art/hero.png", "  "),
    ("art/hero.png", "none"), ("art/hero.png", "x" * 41), ("", "Hero"), ("art/hero.png", "!!"),
])
def test_what_cant_be_locked_says_why(tmp_path, rel, name):
    folder = tmp_path / "game"
    picture(folder), picture(folder, "art/hero.gif"), picture(tmp_path, "out.png")
    with pytest.raises(look.LookError):
        look.lock(folder, rel, name)
    assert look.looks(folder) == []


@pytest.mark.parametrize("text", ["", "{", "{}", "[1]", '[{"name": "Hero", "file": "../../art/hero.png"}]',
                                  '[{"name": 3, "file": "hero.png"}]', '[{"name": "Hero", "file": "gone.png"}]'])
def test_a_broken_list_is_no_look(tmp_path, text):
    picture(tmp_path), picture(tmp_path, "assets/look/hero.png")
    (tmp_path / "assets/look/look.json").write_text(text)
    assert look.looks(tmp_path) == []


def test_a_step_matches_the_look_it_names_or_mentions_or_all(tmp_path):
    for name in ("Hero", "Gym"):
        look.lock(tmp_path, picture(tmp_path), name)

    def names(**extra):
        return [one.name for one in look.for_step(tmp_path, step(**({"title": "Ball"} | extra)))]
    assert names(look="hero") == ["Hero"] and names(look="None") == []
    assert names(title="Gym at night") == ["Gym"] and names(input="image=assets/look/hero.png") == ["Hero"]
    assert names(title="Heroic gymnast") == ["Gym", "Hero"] == names(look="Deleted look")


def test_a_run_that_changes_the_look_has_it_put_back(tmp_path):
    kept, _ = look.lock(tmp_path, picture(tmp_path), "Hero")
    look.hold(tmp_path)
    assert look.release(tmp_path) is False
    look.hold(tmp_path)
    (tmp_path / kept.path).write_bytes(b"redrawn")
    (tmp_path / "assets/look/look.json").unlink()
    assert look.release(tmp_path) is True
    assert (tmp_path / look.looks(tmp_path)[0].path).read_bytes() == b"hero"


def test_a_run_cant_lock_a_look_itself_but_dan_can_meanwhile(tmp_path):
    look.hold(tmp_path)
    picture(tmp_path, "assets/look/x.png")
    (tmp_path / "assets/look/look.json").write_text('[{"name": "Mine", "file": "x.png"}]')
    assert look.release(tmp_path) is True and look.looks(tmp_path) == []
    look.hold(tmp_path)
    look.lock(tmp_path, picture(tmp_path), "Hero")
    assert look.release(tmp_path) is False and [one.name for one in look.looks(tmp_path)] == ["Hero"]


def test_every_agent_s_brief_names_the_look_even_over_budget(tmp_path):
    assert "Approved look" not in packer.build_brief("Hat", "", tmp_path, []).text
    look.lock(tmp_path, picture(tmp_path), "Hero")
    text = packer.build_brief("Hat", "", tmp_path, [], budget=10).text
    assert "- Hero: assets/look/hero.png" in text and "never redraw it from memory" in text
    assert "Approved look" not in packer.build_brief("Hat", "", tmp_path, [], with_look=False).text


def test_the_planner_is_told_the_looks_and_answers_with_one():
    brief = planner.planner_brief("More poses", {}, {"comfyui": "draws"}, [], 5, looks=[("Hero", "assets/look/hero.png")])
    assert "- Hero: assets/look/hero.png" in brief and "Approved looks" in brief
    assert "Approved looks" not in planner.planner_brief("More poses", {}, {}, [], 5)
    steps = planner.check_plan([{"title": "Pose", "worker": "agent", "look": " Hero "}], {}, {}, True)
    assert steps[0].look == "Hero"


def test_art_that_must_match_a_look_stops_for_dan_before_more_is_built_on_it():
    steps = planner.check_plan([
        {"title": "Pose", "worker": "agent", "task_type": "other", "look": "Hero"},
        {"title": "Bind", "worker": "agent", "task_type": "code", "look": "Hero", "after": [1]},
        {"title": "Sky", "worker": "agent", "task_type": "other", "look": "none", "after": [2]}], {}, {}, True)
    plans.mark_checks(steps, lambda worker, text: False)
    assert [(s.check, s.shows) for s in steps[:3]] == [(True, "picture"), (False, ""), (False, "")]


def test_the_check_asks_whether_it_still_matches(tmp_path):
    new = made(tmp_path, "new.png")
    shown = step(shows="picture", look_for="Is the hat red?")
    assert plans.check_question(shown, tmp_path, run(new)) == "Is the hat red?"
    look.lock(tmp_path, picture(tmp_path), "Hero")
    assert plans.check_question(shown, tmp_path, run(new)).startswith("Is the hat red? Does it still match your approved")
    assert plans.check_question(step(shows="picture"), tmp_path, run(new)).startswith("Does this match your approved")
    assert "match your" not in plans.check_question(shown | {"look": "none"}, tmp_path, run(new))


def test_the_phone_sends_the_look_last_and_its_numbers_stay(tmp_path):
    names = made(tmp_path, "a.png", "b.png")
    kept, _ = look.lock(tmp_path, picture(tmp_path), "Hero")
    data = {"folder": tmp_path, "files": names, "plan_id": 7, "step": 1, "run_id": 12, "looks": [("Hero", kept.path)]}
    assert [path.name for path in notify.photos("step_checking", data)] == ["a.png", "b.png"]
    assert notify._numbered(data) == names
    sent = []

    class Client:
        def send(self, *args):
            return 1

        def send_photo(self, chat_id, path, caption=""):
            sent.append((path.name, caption))
    phone = notify.Notifier.__new__(notify.Notifier)
    phone._client, phone._chat_id, phone._offer, phone._bind, phone._release, phone._retry_s = Client(), 1, None, None, None, 0
    phone.send_one("check", None, notify.photos("step_checking", data), notify._looks(data))
    assert sent == [("a.png", "1"), ("b.png", "2"), ("hero.png", "Your approved look: Hero")]
    assert "last picture is your approved look (Hero)" in notify.check_message(data, "")[1]
    assert notify._looks(data | {"files": []}) == []       # nothing new to compare


def test_an_agent_is_asked_to_put_the_look_in_its_overview(tmp_path):
    look.lock(tmp_path, picture(tmp_path), "Hero")
    asked = planning._overview_request(step(check=True, shows="picture", look="Hero"), 7, tmp_path)
    assert "(assets/look/hero.png) beside it" in asked


@pytest.fixture
def look_plan(hub, monkeypatch, settings):  # noqa: F811
    """A project with Hero locked, and a plan whose picture step waits for Dan's check."""
    folder = next(settings.projects_root.glob("*"))
    look.lock(folder, picture(folder), "Hero")
    monkeypatch.setitem(core.tools, "faketool", PictureTool())
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Crops", "worker": "faketool", "input": "prompt=crops", "check": True, "look": "Hero"},
        {"title": "Use them", "worker": "agent", "task_type": "code", "after": [1]}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    return folder, plan_id


def test_a_check_shows_the_look_first_and_can_lock_what_it_made(hub, look_plan):  # noqa: F811
    folder, plan_id = look_plan
    assert "- Hero: assets/look/hero.png" in Planner.last_brief
    waiting = plans.read_plan(folder, plan_id, 1)["steps"][0]
    page = hub.get(f"/runs/{waiting['tries'][-1]}/outputs?plan={plan_id}&step=1").text
    assert page.index("Your approved look: Hero") < page.index("out/carrot.png")
    assert page.count("<summary>Lock as approved look</summary>") == 2 and 'value="out/carrot.png"' in page
    locked = hub.post("/projects/1/look", data={"path": "out/carrot.png", "name": "Carrot"})
    assert "Locked as your approved look: Carrot" in locked.text and locked.headers["HX-Trigger"] == "look-changed"
    assert plans.read_plan(folder, plan_id, 1)["steps"][0]["status"] == "checking"      # locking isn't his answer
    assert {one.name for one in look.looks(folder)} == {"Hero", "Carrot"}


def test_the_assets_tab_lists_locks_and_removes_looks(hub, look_plan):  # noqa: F811
    assert "/look" in hub.get("/projects/1/assets").text
    hub.post("/projects/1/rescan")
    files = hub.get("/projects/1/assets/folder?path=art").text
    assert "Lock as approved look" in files and 'value="art/hero.png"' in files
    assert "Lock as approved look" not in hub.get("/projects/1/assets/folder?path=assets/look").text
    assert "Hero" in hub.get("/projects/1/look").text
    refused = hub.post("/projects/1/look", data={"path": "../x.png", "name": "<b>"})
    assert 'role="alert"' in refused.text and "&lt;b&gt;" in refused.text and "HX-Trigger" not in refused.headers
    assert "None yet" in hub.post("/projects/1/look/remove", data={"name": "Hero"}).text


def test_the_look_a_step_must_match_survives_an_edit(hub, monkeypatch, settings):  # noqa: F811
    folder = next(settings.projects_root.glob("*"))
    look.lock(folder, picture(folder), "Hero")
    monkeypatch.setattr(Planner, "answer", json.dumps([{"title": "Pose", "worker": "agent", "look": "Hero"}]))
    plan_id = make_plan(hub)
    assert '<option value="Hero" selected>' in hub.get(f"/projects/1/plans/{plan_id}").text
    form = {"title_1": "Pose", "worker_1": "agent", "input_1": "Draw", "task_type_1": "other"}
    hub.post(f"/projects/1/plans/{plan_id}/save", data=form | {"look_1": "none"})
    assert plans.read_plan(folder, plan_id, 1)["steps"][0]["look"] == "none"
    hub.post(f"/projects/1/plans/{plan_id}/recheck")
    assert plans.read_plan(folder, plan_id, 1)["steps"][0]["look"] == "none"


def test_a_real_run_can_t_keep_a_changed_look(hub, monkeypatch, settings):  # noqa: F811
    folder = next(settings.projects_root.glob("*"))
    kept, _ = look.lock(folder, picture(folder), "Hero")

    class Vandal(FakeAgent):
        def run(self, brief, workdir):
            (Path(workdir) / kept.path).write_bytes(b"redrawn")
            return super().run(brief, workdir)
    monkeypatch.setitem(core.adapters, "codex", Vandal())
    monkeypatch.setattr(Planner, "answer", json.dumps([{"title": "Pose", "worker": "agent", "agent": "codex"}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    ran = plans.read_plan(folder, plan_id, 1)["steps"][0]["run_id"]
    assert (folder / kept.path).read_bytes() == b"hero"
    assert "changed the approved look" in (folder / "runs" / f"{ran}.md").read_text(encoding="utf-8")
    assert outputs.describe(folder, kept.path).kind == "image"


def test_locking_or_removing_during_a_run_keeps_nothing_the_run_changed(tmp_path):
    kept, _ = look.lock(tmp_path, picture(tmp_path), "Hero")
    look.lock(tmp_path, picture(tmp_path, "gym.png", b"gym"), "Gym")
    for change in (lambda: look.lock(tmp_path, picture(tmp_path, "ball.png", b"ball"), "Ball"),
                   lambda: look.unlock(tmp_path, "Gym")):
        look.hold(tmp_path)
        (tmp_path / kept.path).write_bytes(b"redrawn")
        (tmp_path / "assets/look/look.json").write_text("[]")
        change()
        assert look.release(tmp_path) is True
        assert (tmp_path / look.named(tmp_path, "Hero").path).read_bytes() == b"hero"
    assert [one.name for one in look.looks(tmp_path)] == ["Ball", "Hero"]


def test_a_look_folder_that_leads_elsewhere_is_never_written_through(tmp_path):
    import subprocess
    import sys
    outside, folder = tmp_path / "outside", tmp_path / "game"
    outside.mkdir()
    kept, _ = look.lock(folder, picture(folder), "Hero")

    def link():
        if sys.platform == "win32":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(folder / "assets" / "look"), str(outside)],
                           check=True, capture_output=True)
        else:
            (folder / "assets/look").symlink_to(outside, target_is_directory=True)
    look.hold(folder)
    (folder / "assets/look").rename(folder / "moved")
    link()
    assert look.release(folder) is True         # the link is dropped, the look is back
    assert (folder / kept.path).read_bytes() == b"hero" and list(outside.iterdir()) == []
    (folder / "assets/look").rename(folder / "moved2")
    link()
    with pytest.raises(look.LookError):
        look.lock(folder, "art/hero.png", "Hero")
    assert look.looks(folder) == [] and list(outside.iterdir()) == []


def test_a_check_shows_the_look_its_try_was_made_from(hub, look_plan):  # noqa: F811
    folder, plan_id = look_plan
    waiting = plans.read_plan(folder, plan_id, 1)["steps"][0]
    first = look.named(folder, "Hero").path
    look.lock(folder, picture(folder, "new.png", b"new"), "Hero")
    page = hub.get(f"/runs/{waiting['tries'][-1]}/outputs?plan={plan_id}&step=1").text
    assert first in page and look.named(folder, "Hero").path not in page
    assert (folder / first).read_bytes() == b"hero"


def test_an_image_in_the_look_folder_follows_what_the_step_must_match(tmp_path):
    hero, _ = look.lock(tmp_path, picture(tmp_path), "Hero")
    gym, _ = look.lock(tmp_path, picture(tmp_path, "gym.png", b"gym"), "Gym")
    text = f"prompt=x\nimage={hero.path}\ncount=2"
    assert look.with_current(tmp_path, text, gym) == f"prompt=x\nimage={gym.path}\ncount=2"
    assert look.with_current(tmp_path, "image=art/pose.png", gym) == "image=art/pose.png"      # made from it: kept
    newer, _ = look.lock(tmp_path, picture(tmp_path, "new.png", b"new"), "Hero")
    assert look.with_current(tmp_path, text, None) == f"prompt=x\nimage={newer.path}\ncount=2"


def test_a_step_that_cant_start_from_its_look_fails_and_says_so(hub, monkeypatch, settings):  # noqa: F811
    folder = next(settings.projects_root.glob("*"))
    look.lock(folder, picture(folder), "Hero")

    class TextOnly(PictureTool):
        def with_look(self, text, path, workdir):
            raise planning.ParamError("it draws from text only")
    monkeypatch.setitem(core.tools, "faketool", TextOnly())
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Pose", "worker": "faketool", "input": "prompt=x", "look": "Hero"}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    ran = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert ran["status"] == "failed" and "approved look Hero, but it draws from text only" in ran["note"]


def test_a_model_that_must_match_a_look_needs_a_preview(tmp_path):
    look.lock(tmp_path, picture(tmp_path), "Hero")
    rig = made(tmp_path, "rig.glb")
    assert plans.after_check(step(shows="picture", look="Hero"), tmp_path, run(rig, "Done."))[0] == "failed"
    assert plans.after_check(step(shows="picture"), tmp_path, run(rig, "Done."))[0] == "done"
    waiting = {"status": "running", "steps": [step(status="failed", after=[]), step(number=2, status="pending", after=[1])]}
    assert plans.next_step(waiting) is None


def test_a_look_that_cant_be_put_back_fails_the_run_and_is_put_back_before_the_next(hub, monkeypatch, settings):  # noqa: F811
    folder = next(settings.projects_root.glob("*"))
    kept, _ = look.lock(folder, picture(folder), "Hero")
    write = look._write

    class Vandal(FakeAgent):
        def run(self, brief, workdir):
            (Path(workdir) / kept.path).write_bytes(b"redrawn")
            monkeypatch.setattr(look, "_write", refuse)
            return super().run(brief, workdir)

    def refuse(path, data):
        raise PermissionError("in use")
    monkeypatch.setitem(core.adapters, "codex", Vandal())
    monkeypatch.setattr(Planner, "answer", json.dumps([{"title": "Pose", "worker": "agent", "agent": "codex"}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    ran = plans.read_plan(folder, plan_id, 1)["steps"][0]
    with planning.closing(planning.connect(core.settings.db_path)) as conn:
        assert "couldn't put it back" in planning.get_run(conn, ran["run_id"])["stderr"]
    assert ran["status"] == "failed"
    with pytest.raises(look.LookError):
        look.hold(folder)                       # still in use: no run starts from a spoiled look
    monkeypatch.setattr(look, "_write", write)
    look.hold(folder)
    assert (folder / kept.path).read_bytes() == b"hero" and look.release(folder) is False


def test_a_look_is_never_a_run_s_own_result(tmp_path):
    kept, _ = look.lock(tmp_path, picture(tmp_path), "Hero")
    wanted = step(shows="picture")
    for ran in (run([kept.path]), run([], f"CHECK PICTURE: {kept.path}"), run(["Assets/Look/hero.png"])):
        assert plans.after_check(wanted, tmp_path, ran)[0] == "failed"


def test_what_dan_locks_during_a_run_is_not_in_its_files(hub, monkeypatch, settings):  # noqa: F811
    folder = next(settings.projects_root.glob("*"))

    class Slow(FakeAgent):
        def run(self, brief, workdir):
            look.lock(folder, picture(folder), "Hero")
            return super().run(brief, workdir)
    monkeypatch.setitem(core.adapters, "codex", Slow())
    monkeypatch.setattr(Planner, "answer", json.dumps([{"title": "Pose", "worker": "agent", "agent": "codex"}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    ran = plans.read_plan(folder, plan_id, 1)["steps"][0]["run_id"]
    with planning.closing(planning.connect(core.settings.db_path)) as conn:
        assert "assets/look" not in planning.get_run(conn, ran)["files_changed"]
    assert look.named(folder, "Hero")


def test_a_step_whose_look_was_removed_never_runs_without_it(hub, monkeypatch, settings):  # noqa: F811
    folder = next(settings.projects_root.glob("*"))
    look.lock(folder, picture(folder), "Hero")
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Pose", "worker": "faketool", "input": "prompt=x", "look": "Hero"},
        {"title": "Sky", "worker": "faketool", "input": "prompt=y", "look": "Made up"}]))
    plan_id = make_plan(hub)
    look.unlock(folder, "Hero")
    assert "Hero (not locked any more)" in hub.get(f"/projects/1/plans/{plan_id}").text
    hub.post(f"/projects/1/plans/{plan_id}/run")
    pose, sky = plans.read_plan(folder, plan_id, 1)["steps"][:2]
    assert pose["status"] == "failed" and "lock a picture as Hero" in pose["note"] and not pose["run_id"]
    assert sky["status"] == "done" and sky["look"] == ""


def test_an_agent_is_told_what_its_step_must_match_without_a_check(tmp_path):
    assert planning._look_request(step(look="none"), tmp_path) == ""
    look.lock(tmp_path, picture(tmp_path), "Hero")
    assert "must match the approved look Hero: open assets/look/hero.png" in planning._look_request(step(look="Hero"), tmp_path)
    assert "none of the approved looks" in planning._look_request(step(look="none"), tmp_path)
    assert planning._look_request(step(), tmp_path) == ""


def test_a_look_no_longer_used_is_still_guarded(tmp_path):
    kept, _ = look.lock(tmp_path, picture(tmp_path), "Hero")
    look.unlock(tmp_path, "Hero")
    look.hold(tmp_path)
    (tmp_path / kept.path).write_bytes(b"redrawn")      # a waiting check may still show it
    assert look.release(tmp_path) is True and (tmp_path / kept.path).read_bytes() == b"hero"
