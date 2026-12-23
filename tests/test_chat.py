"""The run page as a chat (C1): the thread, and the bar that replies."""

from contextlib import closing
from datetime import datetime, timedelta, timezone

from conftest import link, uid
from test_reports import (ASKING_REPLY, AskingAgent, asking_hub, config, make_plan, plan_hub,  # noqa: F401
                          run_plan, send, summary_hub)

from app import chat, main, reports
from app import phone_view
from app.routes import project_pages as project_pages_routes
from app.routes import planning as planning_routes
from app import core
from app.db import connect
from app.runs import create_task, get_run, start_run


def run_row(run_id):
    with closing(connect(core.settings.db_path)) as conn:
        return get_run(conn, run_id)


def reply(client, run_id, message, project=None):
    return client.post(f"/runs/{run_id}/reply", data={"project": project or uid(1), "message": message})


def test_send_starts_a_follow_up_with_the_same_agent_and_model(summary_hub):
    summary_hub.post("/projects/1/tasks", data={"title": "Jump higher", "description": "", "type": "code",
                                                "agent": "claude_code", "model": "haiku"})
    assert run_row(1)["model"] == "haiku"
    sent = reply(summary_hub, 1, "Make it twice as high")
    assert sent.headers["HX-Redirect"] == "/runs/2"
    run = run_row(2)
    assert (run["follows_run_id"], run["agent"], run["asked_agent"]) == (1, "claude_code", "claude_code")
    assert run["model"] == "haiku"
    assert (run["title"], run["description"]) == ("Follow-up: Jump higher", "Make it twice as high")
    reply(summary_hub, 2, "And faster")
    assert run_row(3)["title"] == "Follow-up: Jump higher"         # no "Follow-up: Follow-up:"


def test_the_page_shows_the_whole_thread_oldest_first_with_a_bar(summary_hub, config):
    reports.save("style", "summary", config)
    send(summary_hub)
    reply(summary_hub, 1, "Make it twice as high")
    page = summary_hub.get("/runs/2").text
    first, second = page.index(">Jump higher</div>"), page.index(">Make it twice as high</div>")
    assert first < second and page.count('class="chat-summary"') == 2
    assert page.index('href="/runs/1">run #1</a>') < second            # run 1's answer, linked
    assert 'class="chat-bar" hx-post="/runs/2/reply"' in page and 'placeholder="Reply to claude_code…"' in page
    old = summary_hub.get("/runs/1").text
    assert "This conversation goes on in" in old and '<a href="/runs/2">run #2</a>' in old


def test_detailed_style_puts_the_full_output_in_the_bubble(summary_hub):
    send(summary_hub)
    page = summary_hub.get("/runs/1").text
    assert 'class="chat-output"' in page and 'class="chat-summary"' not in page
    assert "<h2>Output</h2>" not in summary_hub.get("/runs/1/record").text                              # not twice


def test_a_run_s_videos_play_in_its_bubble(summary_hub, settings):
    send(summary_hub)
    folder = next(settings.projects_root.glob("*"))
    (folder / "walk.mp4").write_bytes(b"video")
    with closing(connect(settings.db_path)) as conn, conn:
        conn.execute("UPDATE runs SET files_changed = ? WHERE id = 1", ('["walk.mp4", "gone.mp4", "notes.txt"]',))
    page = summary_hub.get("/runs/1").text
    assert page.count("<video controls") == 1 and f'src="{link(1)}/play/walk.mp4"' in page
    assert 'id="turn-videos-1" hx-preserve="true"' in page      # a refresh keeps it playing


def test_an_empty_or_stale_reply_starts_nothing(summary_hub):
    send(summary_hub)
    assert "Write a message first." in reply(summary_hub, 1, "  ").text
    assert "out of date" in reply(summary_hub, 1, "hi", project="someone-else").text
    assert run_row(2) is None


def test_a_run_still_going_has_no_bar_and_takes_no_reply(summary_hub):
    with closing(connect(core.settings.db_path)) as conn:
        start_run(conn, create_task(conn, 1, "Slow", "", "code", "claude_code"), "claude_code")
        conn.commit()
    page = summary_hub.get("/runs/1").text
    assert "working…" in page and 'class="chat-bar"' not in page
    assert "still going" in reply(summary_hub, 1, "hurry").text


def test_a_resting_agent_leaves_the_follow_up_to_routing(summary_hub, monkeypatch):
    send(summary_hub)
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    monkeypatch.setattr(project_pages_routes.limits, "resting", lambda: {"claude_code": later})
    answer = reply(summary_hub, 1, "again")      # routing passes the resting agent over
    assert "usage limit" in answer.text and run_row(2) is None


def test_the_bar_answers_waiting_questions(asking_hub, config):
    reports.save("ask_first", "when_unclear", config)
    asking_hub.post("/projects/1/tasks", data={"title": "Add an enemy", "description": "", "type": "code",
                                               "agent": "claude_code"})
    assert 'placeholder="Answer the questions…"' in asking_hub.get("/runs/1").text
    assert reply(asking_hub, 1, "1. level 2").headers["HX-Redirect"] == "/runs/2"
    assert run_row(2)["answers"] == 1 and "## Answers\n1. level 2" in AskingAgent.briefs[1]
    page = asking_hub.get("/runs/2").text
    assert '<span class="who">Your answers</span>' in page and ">1. level 2</div>" in page


def test_you_said_is_the_answers_for_an_answering_run():
    description = reports.answered("Add an enemy", ["Which level?"], "Level 2")
    assert chat.you_said({"description": description, "answers": 1, "title": "x"}) == ("Level 2", True)
    assert chat.you_said({"description": "", "answers": None, "title": "Jump"}) == ("Jump", False)


def test_a_long_thread_links_to_its_earlier_part(summary_hub, monkeypatch):
    send(summary_hub)
    reply(summary_hub, 1, "more")
    reply(summary_hub, 2, "even more")
    monkeypatch.setattr(chat, "MAX_TURNS", 2)
    page = summary_hub.get("/runs/3").text
    assert '<a href="/runs/1">Earlier in this conversation</a>' in page and ">more</div>" in page
    assert ">Jump higher</div>" not in page


def test_answers_keep_a_heading_of_their_own(asking_hub, config):
    reports.save("ask_first", "when_unclear", config)
    asking_hub.post("/projects/1/tasks", data={"title": "Add an enemy", "description": "", "type": "code",
                                               "agent": "claude_code"})
    answers = "Some notes first\n\n## Answers\n1. level 2"
    reply(asking_hub, 1, answers)
    with closing(connect(core.settings.db_path)) as conn:
        turns, _ = chat.thread(conn, 2, "summary", lambda run: False)
    assert (turns[-1].you, turns[-1].answered) == (answers, True)


def test_a_captured_idea_takes_no_reply(summary_hub):
    with closing(connect(core.settings.db_path)) as conn:
        run_id = start_run(conn, create_task(conn, 1, "An idea", "Grow plants", "docs", "note"), "note")
        conn.execute("UPDATE runs SET finished_at = started_at, exit_code = 0, duration_s = 0 WHERE id = ?",
                     (run_id,))
        conn.commit()
    assert 'class="chat-bar"' not in summary_hub.get(f"/runs/{run_id}").text
    assert "Give to agent" in reply(summary_hub, run_id, "do it").text
    assert run_row(run_id + 1) is None


def test_a_reply_never_goes_to_another_agent_quietly(summary_hub, monkeypatch):
    send(summary_hub)
    monkeypatch.setattr(core, "adapters", {"codex": core.adapters["codex"]})   # claude_code gone
    answer = reply(summary_hub, 1, "again")
    assert run_row(2) is None and answer.text



# --- plan pages (C2) ------------------------------------------------------------

def plan_page(client, plan_id):
    return client.get(f"/projects/1/plans/{plan_id}").text


def test_a_draft_plan_shows_your_goal_and_its_answer_without_a_bar(plan_hub):
    plan_id = make_plan(plan_hub)
    page = plan_page(plan_hub, plan_id)
    assert '<div class="said copyable">Add an enemy\nthat chases you</div>' in page
    assert "Here is the plan:" in page and 'class="chat-bar"' not in page
    assert "You can reply here once the plan has finished." in page


def test_a_settled_plan_lists_its_steps_and_replies_to_its_last_run(plan_hub, settings):
    plan_id, plan = run_plan(plan_hub, settings)
    last = max((s for s in plan["steps"] if s.get("run_id")), key=lambda s: s["number"])["run_id"]
    page = plan_page(plan_hub, plan_id)
    assert "Every step is done." in page and 'class="chat-steps"' in page
    assert f'class="chat-bar" hx-post="/runs/{last}/reply"' in page
    sent = reply(plan_hub, last, "Make it faster")
    new_id = int(sent.headers["HX-Redirect"].rsplit("/", 1)[1])
    assert run_row(new_id)["follows_run_id"] == last
    assert f'This conversation goes on in <a href="/runs/{new_id}">' in plan_page(plan_hub, plan_id)


def test_in_summary_style_a_reply_follows_the_plan_s_summary(plan_hub, config, settings):
    reports.save("style", "summary", config)
    plan_id, plan = run_plan(plan_hub, settings)
    page = plan_page(plan_hub, plan_id)
    assert page.index('class="bubble you"') < page.index('class="chat-summary"')
    assert "Starts a follow-up of the plan&#39;s summary." in page
    sent = reply(plan_hub, plan["summary_run"], "Add a second enemy")
    new_id = int(sent.headers["HX-Redirect"].rsplit("/", 1)[1])
    assert run_row(new_id)["follows_run_id"] == plan["summary_run"]


def test_request_only_leaves_out_the_planner_s_questions():
    description = reports.answered("Add an enemy", ["Which level?"], "Level 2")
    assert chat.request_only(description) == "Add an enemy"
    assert chat.request_only("Just a goal") == "Just a goal"


def test_a_plan_replies_to_the_step_that_ran_last_and_hides_its_summary_run(summary_hub):
    send(summary_hub)                           # run 1
    send(summary_hub)                           # run 2
    send(summary_hub)                           # run 3
    reply(summary_hub, 3, "x")                  # run 4 follows 3: stands in for a summary run that failed
    with closing(connect(core.settings.db_path)) as conn:
        conn.execute("UPDATE runs SET exit_code = 1 WHERE id = 4")
        conn.commit()
        project = phone_view.get_project(conn, 1)
    steps = [{"number": 1, "run_id": 3, "status": "done"}, {"number": 2, "run_id": 2, "status": "done"}]
    plan = {"status": "done", "steps": steps, "summary_run": 4}
    target, after = planning_routes._plan_reply_target(project, plan, 99)
    assert target["id"] == 3 and after == []     # step 1 ran last; the failed summary is no reply
    with closing(connect(core.settings.db_path)) as conn:   # stopped, but step 2 is still finishing
        going = start_run(conn, create_task(conn, 1, "Step 2", "", "code", "claude_code"), "claude_code")
        conn.commit()
    steps[1].update(status="running", run_id=going)
    assert planning_routes._plan_reply_target(project, plan | {"status": "stopped"}, 99) == (None, [])



def test_a_stopped_step_whose_run_ended_no_longer_blocks_the_reply(summary_hub):
    send(summary_hub)
    with closing(connect(core.settings.db_path)) as conn:
        project = phone_view.get_project(conn, 1)
    plan = {"status": "stopped", "steps": [{"number": 1, "run_id": 1, "status": "running"}]}
    assert planning_routes._plan_reply_target(project, plan, 99)[0]["id"] == 1      # e.g. after a restart


def test_a_plan_with_no_step_run_replies_to_its_planner_and_hides_summaries(summary_hub):
    send(summary_hub)                                       # run 1: stands in for the planner
    reply(summary_hub, 1, "x")                              # run 2 follows it
    with closing(connect(core.settings.db_path)) as conn:
        conn.execute("UPDATE tasks SET title = 'Plan 1: summary' WHERE id = 2")
        conn.commit()
        project = phone_view.get_project(conn, 1)
    plan = {"status": "attention", "steps": [{"number": 1, "status": "failed"}]}
    target, after = planning_routes._plan_reply_target(project, plan, 1)
    assert target["id"] == 1 and after == []


def test_a_plan_never_replies_to_a_tool_step(summary_hub):
    send(summary_hub)                                       # run 1: an agent step
    send(summary_hub)                                       # run 2: made a tool step below
    with closing(connect(core.settings.db_path)) as conn:
        conn.execute("UPDATE runs SET command = 'gradlew assembleDebug' WHERE id = 2")
        conn.commit()
        project = phone_view.get_project(conn, 1)
    plan = {"status": "done", "steps": [{"number": 1, "run_id": 1, "status": "done"},
                                        {"number": 2, "run_id": 2, "status": "done"}]}
    assert planning_routes._plan_reply_target(project, plan, 99)[0]["id"] == 1
    assert 'class="chat-bar"' not in summary_hub.get("/runs/2").text
