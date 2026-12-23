"""AC3: better replies (.ai/plans/answerable-checks.md)."""
import json
import subprocess
import time
from contextlib import closing

import pytest

from app import art_reply, core, engine, look, phone_view, plans, reports
from app.db import connect
from app.phone import chat as phone_chat
from app.routes import planning
from conftest import FakeAgent
from tests.test_chat import reply, run_row
from tests.test_plans import PictureTool, Planner, hub, make_plan  # noqa: F401
from tests.test_reports import config, run_plan  # noqa: F401


class Painter(FakeAgent):
    """Paints hat.png, with a new colour each time; records its brief and model."""
    name = "claude_code"
    briefs, models, paints = [], [], True

    def run(self, brief, workdir):
        cls = type(self)
        cls.briefs.append(brief)
        cls.models.append(self.model)
        if cls.paints:
            (workdir / "art").mkdir(exist_ok=True)
            (workdir / "art" / "hat.png").write_bytes(b"\x89PNG hat %d" % len(cls.briefs))
        return super().run(brief, workdir)


@pytest.fixture
def studio(client, monkeypatch, tmp_path, settings):
    Painter.briefs, Painter.models, Painter.paints = [], [], True
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("claude_code:\n  models: [opus, sonnet, haiku]\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(core, "adapters", {"claude_code": Painter()})
    monkeypatch.setattr(core, "health", {"claude_code": True})
    client.post("/projects", data={"name": "Hats", "type": "game"})
    client.folder = next(settings.projects_root.glob("*"))
    return client


def task(client, title="Paint a hat", model="haiku"):
    client.post("/projects/1/tasks", data={"title": title, "description": "", "type": "other",
                                           "agent": "claude_code", "model": model})


def test_a_reply_about_art_goes_to_the_best_model_and_asks_for_a_before_and_after(studio):
    task(studio)
    page = studio.get("/runs/1").text
    assert 'name="art" value="1" checked' in page and "ticked: opus" in page and "not: haiku" in page
    assert art_reply.HEADING not in Painter.briefs[0]
    reply(studio, 1, "Make it red")
    assert run_row(2)["model"] == Painter.models[-1] == "opus"
    assert art_reply.HEADING in Painter.briefs[-1] and "reply_1_" in Painter.briefs[-1]
    assert run_row(2)["description"] == "Make it red"           # what you said stays yours


def test_unticked_it_is_an_ordinary_reply(studio):
    task(studio)
    studio.post("/runs/1/reply", data={"project": run_row(1)["project_uid"], "message": "Which file is it?", "art_shown": "1"})
    assert run_row(2)["model"] == "haiku" and art_reply.HEADING not in Painter.briefs[-1]
    assert "before-after" not in studio.get("/runs/2").text


def test_a_conversation_without_art_starts_unticked(studio):
    Painter.paints = False
    task(studio)
    page = studio.get("/runs/1").text
    assert 'name="art" value="1"' in page and 'name="art" value="1" checked' not in page
    reply(studio, 1, "Go on")
    assert run_row(2)["model"] == "haiku"


@pytest.mark.parametrize(("title", "model"), [
    ("Plan 1130: summary", "sonnet"), ("Follow-up: Plan 1130: summary", "sonnet"), ("Plan: Paint", "sonnet"),
    ("Plan 1130, step 2: Paint", "haiku"), ("Planet", "haiku")])
def test_a_plain_reply_never_goes_on_with_the_planning_model(studio, title, model):
    Painter.paints = False
    task(studio, title)
    reply(studio, 1, "Go on")
    assert run_row(2)["model"] == model


def test_the_page_shows_the_picture_before_and_after_from_the_hub_s_own_snapshot(studio):
    task(studio)
    look.lock(studio.folder, "art/hat.png", "Hat")
    reply(studio, 1, "Make it red")
    assert 'hx-get="/runs/2/before-after"' in studio.get("/runs/2").text
    panel = studio.get("/runs/2/before-after").text
    assert "/runs/2/before?path=art/hat.png" in panel and "still match your approved look" in panel
    assert panel.index("Your approved look: Hat") < panel.index(">Before<") < panel.index(">After<")
    was = studio.get("/runs/2/before?path=art/hat.png")
    assert was.content == b"\x89PNG hat 1" and was.headers["content-type"] == "image/png"
    assert (studio.folder / "art/hat.png").read_bytes() == b"\x89PNG hat 2"
    assert studio.get("/runs/1/before?path=art/hat.png").status_code == 404        # it was new then


def test_a_reply_that_changed_no_picture_says_so(studio):
    task(studio)
    Painter.paints = False
    reply(studio, 1, "Make it red")
    assert "changed no picture" in studio.get("/runs/2/before-after").text


@pytest.mark.parametrize("path", ["", "../x.png", "runs/1-brief.md", "runs/x.png", "src/hello.txt", ":/art/hat.png",
                                  "art/*.png", "C:/x.png", "--help.png", "a\0.png"])
def test_only_a_picture_of_the_project_is_served(studio, path):
    task(studio)
    reply(studio, 1, "Make it red")
    assert studio.get("/runs/2/before", params={"path": path}).status_code == 404
    assert studio.get("/runs/2/after", params={"path": path}).status_code == 404


def test_run_12_is_not_taken_for_run_1(tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    for number, data in ((1, b"one"), (12, b"twelve")):
        (tmp_path / "a.png").write_bytes(data)
        git("add", "-A")
        git("commit", "-qm", f"hub: snapshot before run {number}")
    assert art_reply.picture(tmp_path, 1, "a.png", False) == b"one" and art_reply.picture(tmp_path, 12, "a.png", False) == b"twelve"
    assert art_reply.picture(tmp_path, 2, "a.png", False) is None


def test_later_work_never_alters_an_older_reply(studio):
    task(studio)
    reply(studio, 1, "Make it red")
    before = studio.get("/runs/2/before-after").text
    reply(studio, 2, "Make it blue")
    (studio.folder / "art/hat.png").unlink()
    assert studio.get("/runs/2/before-after").text == before
    assert studio.get("/runs/2/after?path=art/hat.png").content == b"\x89PNG hat 2"
    assert studio.get("/runs/3/before?path=art/hat.png").content == b"\x89PNG hat 2"


def test_only_the_asked_for_file_is_the_comparison(studio, monkeypatch):
    other = "assets/previews/reply_1_101112_compare.png"            # named like one, but not asked for
    made = []

    def run(self, brief, workdir):
        asked = art_reply.ASKED_FOR.search(brief)
        made[:] = [asked[1]] if asked else []
        for rel in (*made, other):
            (workdir / rel).parent.mkdir(parents=True, exist_ok=True)
            (workdir / rel).write_bytes(b"x%d" % len(brief))
        done = FakeAgent.run(self, brief, workdir)
        done.stdout = "CHECK PICTURE: art/unchanged.png"
        return done
    (studio.folder / "art").mkdir(exist_ok=True)
    (studio.folder / "art/unchanged.png").write_bytes(b"old")
    monkeypatch.setattr(Painter, "run", run)
    task(studio)
    shown = art_reply.shown(studio.folder, run_row(1), engine._brief_text(run_row(1)))
    assert (shown.comparison, shown.new) == (None, [other])
    reply(studio, 1, "Make it red")
    shown = art_reply.shown(studio.folder, run_row(2), engine._brief_text(run_row(2)))
    assert (shown.comparison, shown.pairs, shown.new, shown.more) == (made[0], [other], [], 0)
    assert "Before and after, side by side" in studio.get("/runs/2/before-after").text
    assert studio.get(f"/runs/2/after?path={made[0]}").status_code == 200
    gone = {"id": 99, "files_changed": '["art/hat.png"]'}
    assert art_reply.shown(studio.folder, gone).lost


def test_a_removed_picture_is_shown_as_removed(studio, monkeypatch):
    task(studio)

    def run(self, brief, workdir):
        (workdir / "art/hat.png").unlink()
        return FakeAgent.run(self, brief, workdir)
    monkeypatch.setattr(Painter, "run", run)
    reply(studio, 1, "Drop the hat")
    page = studio.get("/runs/2/before-after").text
    assert "Removed: art/hat.png" in page and "/runs/2/before?path=art/hat.png" in page and "changed no picture" not in page


def test_an_answer_to_its_questions_is_still_about_looks(studio, config, monkeypatch):  # noqa: F811
    monkeypatch.setattr(core, "REPORTS_FILE", config)
    reports.save("ask_first", "when_unclear", config)
    task(studio)
    real = Painter.run

    def run(self, brief, workdir):
        asks = "Which red?" not in brief
        done = (FakeAgent.run if asks else real)(self, brief, workdir)      # one that asks changes nothing
        if asks:
            done.stdout = "QUESTIONS\n1. Which red?\nEND QUESTIONS"
        return done
    monkeypatch.setattr(Painter, "run", run)
    studio.post("/projects/1/tasks", data={"title": "Red", "type": "other", "follows_run_id": "1", "art": "1", "quality": "best"})
    assert run_row(2)["task_status"] == "questions" and "/before-after" not in studio.get("/runs/2").text
    reply(studio, 2, "Dark red")
    assert run_row(3)["model"] == "opus" and art_reply.HEADING in Painter.briefs[-1]


def test_fast_still_never_answers_with_the_summary_s_model(studio, monkeypatch, tmp_path):
    fast = tmp_path / "quality.yaml"
    fast.write_text(core.QUALITY_FILE.read_text(encoding="utf-8").replace("default: balanced", "default: fast"), encoding="utf-8")
    assert "default: fast" in fast.read_text(encoding="utf-8")
    monkeypatch.setattr(core, "QUALITY_FILE", fast)
    Painter.paints = False
    for number, title in enumerate(("Plan 7: summary", "Follow-up: Plan 7: summary"), 1):
        task(studio, title)
        assert engine._usual_model(run_row(number)) == "sonnet"
    phone = phone_view.phone_hub()
    form = phone.task_form("Which file?", "", type="other", agent="claude_code", follows="1")
    with closing(connect(core.settings.db_path)) as conn:
        plan = engine._plan_task(conn, core.project_or_404(conn, 1), form)
    assert plan["model"] == "sonnet"
    task(studio, "Follow-up: Plan 7: summary", "opus")         # one already lifted keeps its model
    assert engine._usual_model(run_row(3)) == "opus"


def test_the_phone_does_the_same_and_says_so_before_start(studio, monkeypatch):
    task(studio)
    phone = phone_view.phone_hub()
    project = phone.projects()[0]
    form = phone.task_form("Make it red", "", type="other", agent="auto", follows="1")
    assert phone.preview_task(project, form) == ("claude_code", None) and form["art"] == "1"
    chat = object.__new__(phone_chat.Chat)
    chat._hub, chat._hub_url = phone, lambda: ""
    pending = phone_chat.Pending("task", project, "Make it red", "", {"type": "other"}, follows=1)
    assert "About looks: uses the agent's best model" in chat._preview(pending)[0]
    assert "Started run 2" in chat._start(pending)
    for _ in range(100):                    # it runs on a thread of its own
        if run_row(2)["finished_at"]:
            break
        time.sleep(0.1)
    assert Painter.models[-1] == "opus" and art_reply.HEADING in Painter.briefs[-1]
    monkeypatch.setattr(core, "adapters", {"ollama": Painter()})        # Ollama only writes text
    monkeypatch.setattr(core, "health", {"ollama": True})
    form = phone.task_form("Make it red", "", type="other", agent="ollama", follows="1")
    agent, _ = phone.preview_task(project, form)
    assert agent == "ollama" and "art" not in form
    pending.overrides["agent"] = "ollama"
    assert "About looks" not in chat._preview(pending)[0]
    form = phone.task_form("New hat", "", type="other")
    phone.preview_task(project, form)
    assert "art" not in form


def test_a_plan_s_reply_bar_names_the_model(studio, monkeypatch, config, settings):  # noqa: F811
    monkeypatch.setattr(core, "REPORTS_FILE", config)
    monkeypatch.setattr(Painter, "run", lambda self, brief, workdir: FakeAgent.run(self, brief, workdir))
    task(studio)
    with closing(connect(core.settings.db_path)) as conn:
        conn.execute("UPDATE tasks SET title = 'Plan 1: summary'")
        conn.commit()
    assert engine._reply_context(run_row(1)) == {"reply_art": {"ticked": False, "best": "opus", "usual": "sonnet"}}
    assert engine._reply_context(None) == {"reply_art": None}


def test_a_change_to_a_checked_picture_gets_the_best_model():
    step = {"shows": "picture", "change": "Redder", "redo_of": 5}
    assert planning._art_change(step) and "plain to see" in planning._change_request(step)
    assert not planning._art_change({"shows": "picture"}) and not planning._art_change({"change": "Shorter"})


def test_the_change_runs_on_the_best_model(hub, monkeypatch, settings, tmp_path):  # noqa: F811
    class Artist(Planner):
        """Plans, then paints: the model of each paint job."""
        used = []

        def run(self, brief, workdir):
            if "CHECK PICTURE" not in brief:
                return super().run(brief, workdir)
            self.used.append(self.model)
            (workdir / "hero.png").write_bytes(b"hero %d" % len(self.used))
            return FakeAgent.run(self, brief, workdir)
    caps = tmp_path / "caps.yaml"
    caps.write_text("claude_code:\n  models: [haiku, sonnet, opus]\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(core, "adapters", {"claude_code": Artist()})
    monkeypatch.setattr(core, "health", {"claude_code": True})
    monkeypatch.setattr(Artist, "answer", json.dumps([
        {"title": "Hero", "worker": "agent", "task_type": "code", "input": "Paint him", "check": True, "shows": "picture"}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/change", data={"seen": step["run_id"], "check_change_1": "Wider shoulders"})
    assert Artist.used == ["sonnet", "opus"]


def test_the_next_check_shows_what_he_checked_before(hub, monkeypatch, settings):  # noqa: F811
    monkeypatch.setitem(core.tools, "faketool", PictureTool())
    monkeypatch.setattr(Planner, "answer", json.dumps([
        {"title": "Crops", "worker": "faketool", "input": "prompt=single", "check": True}]))
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    step = plans.read_plan(folder, plan_id, 1)["steps"][0]
    assert "Before (what you checked last)" not in hub.get(f"/runs/{step['run_id']}/outputs?plan={plan_id}&step=1").text
    hub.post(f"/projects/1/plans/{plan_id}/steps/1/change", data={"seen": step["run_id"], "input": "prompt=other"})
    again = plans.read_plan(folder, plan_id, 1)["steps"][0]
    page = hub.get(f"/runs/{again['run_id']}/outputs?plan={plan_id}&step=1").text
    assert len(again["tries"]) == 2 and page.index("Before (what you checked last)") < page.index("<strong>After</strong>")
    assert hub.get(f"/runs/{step['run_id']}/after?path=out/carrot.png").content == b"prompt=single"
    after = f"/runs/{again['run_id']}/after?path=out/carrot.png"
    (folder / "out/carrot.png").write_text("edited since")
    assert after in page and hub.get(after).content == b"prompt=other"
