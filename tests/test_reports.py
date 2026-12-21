"""Report style and Ask first (R1); the summary a run ends with (R2)."""

from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone

import pytest
from conftest import FakeAgent, link, uid

from app import crumbs, main, planner, plans, reports
from app import phone_view
from app.routes import planning as planning_routes
from app import engine
from app import core
from app.adapters.base import RunResult
from app.db import connect
from app.phone import notify
from app.runs import get_run

CONFIG = """\
# keep me
style: detailed   # a comment that stays
ask_first: off
"""


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "reports.yaml"
    path.write_text(CONFIG, encoding="utf-8")
    return path


def test_defaults_for_a_missing_broken_or_odd_file(tmp_path):
    assert reports.load(tmp_path / "nope.yaml") == reports.Reports("detailed", "off")
    broken = tmp_path / "broken.yaml"
    broken.write_text("style: [unclosed", encoding="utf-8")
    assert reports.load(broken) == reports.Reports("detailed", "off")
    odd = tmp_path / "odd.yaml"
    odd.write_text("style: loud\nask_first: always\n", encoding="utf-8")
    assert reports.load(odd) == reports.Reports("detailed", "off")


def test_a_bare_off_reads_as_off(config):
    assert reports.load(config).ask_first == "off"


def test_save_leaves_the_tracked_file_alone(config):
    reports.save("style", "summary", config)
    reports.save("ask_first", "when_unclear", config)
    assert config.read_text(encoding="utf-8") == CONFIG
    assert reports.load(config) == reports.Reports("summary", "when_unclear")


def test_save_works_with_no_tracked_file_and_refuses_unknowns(tmp_path):
    path = tmp_path / "reports.yaml"
    reports.save("ask_first", "when_unclear", path)
    assert reports.load(path).ask_first == "when_unclear"
    with pytest.raises(ValueError):
        reports.save("style", "loud", path)
    with pytest.raises(ValueError):
        reports.save("colour", "summary", path)


def test_save_wins_over_a_bad_tracked_value(tmp_path):
    path = tmp_path / "reports.yaml"
    path.write_text('style: "needs review"   # note\nask_first: "off"\n', encoding="utf-8")
    reports.save("style", "summary", path)
    assert reports.load(path) == reports.Reports("summary", "off")


def test_save_refuses_a_broken_file_and_leaves_it(tmp_path):
    path = tmp_path / "reports.yaml"
    path.write_text("style: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="fix it by hand"):
        reports.save("ask_first", "when_unclear", path)
    assert path.read_text(encoding="utf-8") == "style: [unclosed\n"
    with pytest.raises(ValueError, match="fix it by hand"):     # a default value too
        reports.save("ask_first", "off", path)
    assert path.read_text(encoding="utf-8") == "style: [unclosed\n"


def test_the_settings_page_says_when_the_disk_refuses(client, tmp_path, monkeypatch):
    def refuse(*args):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(core, "REPORTS_FILE", tmp_path / "reports.yaml")
    monkeypatch.setattr(reports, "save", refuse)
    answer = client.post("/settings/reports", data={"key": "style", "value": "summary"})
    assert answer.status_code == 200 and "Not saved: Access is denied" in answer.text


def test_the_settings_page_says_when_it_could_not_save(client, tmp_path, monkeypatch):
    path = tmp_path / "reports.yaml"
    path.write_text("style: [unclosed\n", encoding="utf-8")
    monkeypatch.setattr(core, "REPORTS_FILE", path)
    answer = client.post("/settings/reports", data={"key": "ask_first", "value": "when_unclear"})
    assert answer.status_code == 200 and "Not saved" in answer.text


def test_the_settings_page_saves_both(client, config, monkeypatch):
    monkeypatch.setattr(core, "REPORTS_FILE", config)
    page = client.get("/settings").text
    assert 'hx-post="/settings/reports"' in page
    assert client.post("/settings/reports", data={"key": "style", "value": "summary"}).status_code == 200
    assert client.post("/settings/reports", data={"key": "ask_first", "value": "when_unclear"}).status_code == 200
    assert reports.load(config) == reports.Reports("summary", "when_unclear")
    assert client.post("/settings/reports", data={"key": "style", "value": "loud"}).status_code == 400
    page = client.get("/settings").text
    assert '<option value="summary" selected>' in page
    assert '<option value="when_unclear" selected>' in page


# The summary a run ends with (R2).
AGENT_REPLY = """\
I raised the jump.

## Summary
- **Done:** the jump is higher
  and a little faster.
- **Needs you**: try it on the phone
Next: add a jump sound
END SUMMARY
"""


def test_parse_summary_reads_the_three_parts_through_markdown():
    assert reports.parse_summary(AGENT_REPLY) == {
        "Done": "the jump is higher and a little faster.",
        "Needs you": "try it on the phone",
        "Next": "add a jump sound"}


def test_parse_summary_takes_the_last_block_and_fills_missing_parts():
    text = "SUMMARY\nDone: old\nEND SUMMARY\nmore work\n```\nSUMMARY\nDone: new\nEND SUMMARY\n```\n"
    assert reports.parse_summary(text) == {"Done": "new", "Needs you": "", "Next": ""}


def test_parse_summary_skips_a_block_cut_off_before_its_end():
    text = "SUMMARY\nDone: whole\nEND SUMMARY\nSUMMARY\nDone: cut off\nand then the log"
    assert reports.parse_summary(text)["Done"] == "whole"
    assert reports.parse_summary("SUMMARY\nDone: cut off") is None


def test_parse_summary_needs_a_block_with_labels():
    assert reports.parse_summary(None) is None
    assert reports.parse_summary("all done") is None
    assert reports.parse_summary("## Summary\nI changed two files.") is None


def test_with_summary_adds_the_block_to_the_rules():
    rules = reports.with_summary("- Finish with a short report.\n")
    assert rules.startswith("- Finish with a short report.\n- Then end your reply")
    assert "SUMMARY\n" in rules and rules.endswith("END SUMMARY")


class SummaryAgent(FakeAgent):
    def run(self, brief, workdir):
        type(self).last_brief = brief
        now = datetime.now(timezone.utc)
        return RunResult(agent="claude_code", started_at=now, finished_at=now, duration_s=1.0,
                         exit_code=0, stdout=AGENT_REPLY, stderr="")


@pytest.fixture
def summary_hub(client, config, monkeypatch):
    monkeypatch.setattr(core, "REPORTS_FILE", config)
    monkeypatch.setattr(core, "adapters", {"claude_code": SummaryAgent(), "codex": SummaryAgent()})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    return client


def send(client):
    return client.post("/projects/1/tasks", data={"title": "Jump higher", "description": "",
                                                  "type": "code", "agent": "claude_code"})


def test_detailed_style_asks_for_no_summary_and_shows_the_full_page(summary_hub):
    send(summary_hub)
    assert "END SUMMARY" not in SummaryAgent.last_brief
    page = summary_hub.get("/runs/1").text     # the output has a block, but Detailed wins
    assert "Run #1: Jump higher" in page and 'class="chat-output"' in page
    assert 'class="chat-summary"' not in page and "<h2>Output</h2>" not in summary_hub.get("/runs/1/record").text


def test_a_tool_run_never_gets_the_summary_layout(client, config, monkeypatch):
    reports.save("style", "summary", config)
    monkeypatch.setattr(core, "REPORTS_FILE", config)
    monkeypatch.setattr(core, "tools", {"faketool": object()})
    run = {"id": 1, "finished_at": "now", "command": "faketool x", "agent": "faketool",
           "stdout": AGENT_REPLY, "project_path": "nowhere", "project_id": 1, "files_changed": "[]",
           "task_status": "done", "exit_code": 0,
           "title": "Render", "follows_run_id": None}
    monkeypatch.setattr(engine, "get_run", lambda conn, run_id, **kw: run)
    monkeypatch.setattr(engine, "followed_by", lambda conn, run_id: [])
    assert engine._run_context(1)["summary"] is None


def test_summary_style_asks_for_the_block_and_puts_it_on_top(summary_hub, config):
    reports.save("style", "summary", config)
    send(summary_hub)
    assert "END SUMMARY" in SummaryAgent.last_brief
    page = summary_hub.get("/runs/1").text
    assert page.index('class="chat-summary"') < page.index('id="run-details"') < page.index("/runs/1/record")
    assert "<h2>Output</h2>" in summary_hub.get("/runs/1/record").text
    assert "Needs you</dt><dd>try it on the phone" in page
    assert 'hx-post="/runs/1/reply"' in page


def test_a_run_without_a_block_keeps_the_old_page(client, config, monkeypatch):
    reports.save("style", "summary", config)
    monkeypatch.setattr(core, "REPORTS_FILE", config)
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    send(client)
    page = client.get("/runs/1").text
    assert 'class="chat-summary"' not in page
    assert 'class="chat-output"' in page


def test_parse_summary_never_borrows_a_later_end_or_takes_an_empty_block():
    assert reports.parse_summary("SUMMARY\nDone: unfinished\nSUMMARY\nEND SUMMARY") is None
    assert reports.parse_summary("SUMMARY\nDone:\nNeeds you:\nNext:\nEND SUMMARY") is None


def test_a_file_with_bad_bytes_reads_as_the_defaults(tmp_path):
    path = tmp_path / "reports.yaml"
    path.write_bytes(b"style: \xff\xfe summary\n")
    assert reports.load(path) == reports.Reports("detailed", "off")


# Questions before a task starts (R3).

ASKING_REPLY = """\
Before I start:

QUESTIONS
1. **Which level** gets the new enemy?
2) Keep the old
   sprite?
- Should it shoot?
4. A fourth one
END QUESTIONS
"""


def test_parse_questions_reads_numbered_bulleted_and_wrapped_items_up_to_three():
    assert reports.parse_questions(ASKING_REPLY) == [
        "Which level gets the new enemy?", "Keep the old sprite?", "Should it shoot?"]


def test_parse_questions_needs_a_closed_block():
    assert reports.parse_questions(None) is None
    assert reports.parse_questions("QUESTIONS\n1. cut off") is None
    assert reports.parse_questions("QUESTIONS\n1. a\nQUESTIONS\nEND QUESTIONS") is None
    assert reports.parse_questions("QUESTIONS\nEND QUESTIONS") is None


def test_answered_puts_the_questions_and_answers_in_the_description():
    text = reports.answered("Add an enemy", ["Which level?"], " 1. level 2 \n")
    assert text.startswith("Add an enemy\n\n## You asked, before starting\n1. Which level?")
    assert "## Answers\n1. level 2\n" in text and text.endswith("go ahead with the work.")


class AskingAgent(FakeAgent):
    """Asks when its brief lets it, else does the work."""
    briefs = []

    def run(self, brief, workdir):
        type(self).briefs.append(brief)
        asking = reports.ASK_MARK in brief
        if not asking:
            (workdir / "src" / "enemy.txt").write_text("enemy\n", encoding="utf-8")
        now = datetime.now(timezone.utc)
        return RunResult(agent="claude_code", started_at=now, finished_at=now, duration_s=1.0,
                         exit_code=0, stdout=ASKING_REPLY if asking else "Added it.", stderr="")


@pytest.fixture
def asking_hub(client, config, monkeypatch):
    AskingAgent.briefs = []
    monkeypatch.setattr(core, "REPORTS_FILE", config)
    monkeypatch.setattr(core, "adapters", {"claude_code": AskingAgent(), "codex": AskingAgent()})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    return client


def test_ask_first_off_never_lets_it_ask(asking_hub):
    send(asking_hub)
    assert reports.ASK_MARK not in AskingAgent.briefs[0]
    assert "it asks:" not in asking_hub.get("/runs/1").text


def test_questions_then_answers_start_the_task_once_more_without_asking(asking_hub, config):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    assert reports.ASK_MARK in AskingAgent.briefs[0]
    with closing(connect(core.settings.db_path)) as conn:
        assert get_run(conn, 1)["task_status"] == "questions"
    page = asking_hub.get("/runs/1").text
    assert "it asks:" in page and "<li>Keep the old sprite?</li>" in page
    assert 'placeholder="Answer the questions…"' in page
    assert "has questions" in asking_hub.get(f"{link(1)}/runs").text      # the project's run log

    assert "Write your answers" in asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": " "}).text
    answer = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. level 2\n2. yes\n3. no"})
    assert answer.headers["HX-Redirect"] == "/runs/2"
    brief = AskingAgent.briefs[1]
    assert reports.ASK_MARK not in brief                       # it asks once
    assert "## Answers\n1. level 2" in brief
    page = asking_hub.get("/runs/2").text      # C1: the thread, questions then your answers
    assert page.count("it asks:") == 1 and "src/enemy.txt" in page
    assert page.index("it asks:") < page.index("Your answers") < page.index("1. level 2\n2. yes\n3. no</div>")
    assert 'placeholder="Answer the questions' not in page and 'hx-post="/runs/2/reply"' in page

    first = asking_hub.get("/runs/1").text                     # answered: a link, no second form
    assert 'You answered in <a href="/runs/2">' in first and 'class="chat-bar"' not in first

    again = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. level 3"})   # a stale page
    assert again.headers["HX-Redirect"] == "/runs/2" and len(AskingAgent.briefs) == 2


def test_an_answer_that_could_not_start_keeps_the_form(asking_hub, config, monkeypatch):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    monkeypatch.setattr(engine, "_start_task", lambda *args, **kwargs: (None, {"error": "No agent is available."}))
    answer = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. level 2"})
    assert "No agent is available." in answer.text
    assert 'placeholder="Answer the questions…"' in asking_hub.get("/runs/1").text


def test_ask_words_in_the_task_text_never_count_as_leave_to_ask(asking_hub):
    asking_hub.post("/projects/1/tasks", data={"title": "Odd", "description": reports.ASK_RULE,
                                               "type": "code", "agent": "claude_code"})
    with closing(connect(core.settings.db_path)) as conn:
        assert get_run(conn, 1)["task_status"] == "done"
    assert "it asks:" not in asking_hub.get("/runs/1").text


def test_a_reply_block_without_leave_to_ask_is_just_output(asking_hub, config, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": SummaryAgent(), "codex": SummaryAgent()})
    monkeypatch.setattr(SummaryAgent, "run", lambda self, brief, workdir: RunResult(
        agent="claude_code", started_at=datetime.now(timezone.utc), finished_at=datetime.now(timezone.utc),
        duration_s=1.0, exit_code=0, stdout=ASKING_REPLY, stderr=""))
    send(asking_hub)
    assert "it asks:" not in asking_hub.get("/runs/1").text
    assert "no questions" in asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "x"}).text


def test_an_answer_from_another_project_s_page_is_refused(asking_hub, config):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    answer = asking_hub.post("/runs/1/answer", data={"project": "someone-else", "answers": "1. x"})
    assert "out of date" in answer.text and len(AskingAgent.briefs) == 1


def test_a_run_that_asked_but_changed_files_fails_and_says_why(asking_hub, config, monkeypatch):
    reports.save("ask_first", "when_unclear", config)

    def ask_and_work(self, brief, workdir):
        (workdir / "src" / "enemy.txt").write_text("enemy\n", encoding="utf-8")
        now = datetime.now(timezone.utc)
        return RunResult(agent="claude_code", started_at=now, finished_at=now, duration_s=1.0,
                         exit_code=0, stdout=ASKING_REPLY, stderr="")
    monkeypatch.setattr(AskingAgent, "run", ask_and_work)
    send(asking_hub)
    with closing(connect(core.settings.db_path)) as conn:
        run = get_run(conn, 1)
    assert run["task_status"] == "failed" and run["exit_code"] == 1
    page = asking_hub.get("/runs/1").text
    assert "it asks:" not in page
    assert "asked questions but also changed files" in asking_hub.get("/runs/1/record").text


def test_an_ordinary_follow_up_is_not_an_answer(asking_hub, config):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    asking_hub.post("/projects/1/tasks", data={"title": "Something else", "description": "",
                                               "type": "code", "agent": "claude_code", "follows_run_id": "1"})
    page = asking_hub.get("/runs/1").text
    assert 'placeholder="Answer the questions…"' in page and "You answered in" not in page


def test_an_answer_sent_again_while_it_runs_goes_to_it(asking_hub, config, settings):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    with closing(connect(settings.db_path)) as conn:      # an answer that is still running
        task = conn.execute("INSERT INTO tasks (project_id, title, description, type, agent, follows_run_id, "
                            "created_at) VALUES (1, 'Jump higher', '', 'code', 'claude_code', 1, 'now')").lastrowid
        conn.execute("INSERT INTO runs (task_id, agent, started_at, answers) VALUES (?, 'claude_code', 'now', 1)",
                     (task,))
        conn.commit()
    again = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. x"})
    assert again.headers["HX-Redirect"] == "/runs/2" and len(AskingAgent.briefs) == 1


def test_an_answer_whose_run_never_started_doesn_t_count(asking_hub, config, monkeypatch):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    monkeypatch.setattr(engine, "_schedule", lambda background, run_id, *args: planning_routes.fail_run(
        connect(core.settings.db_path), run_id, "no thread") or "The run could not be started (no thread)")
    assert "could not be started" in asking_hub.post(
        "/runs/1/answer", data={"project": uid(1), "answers": "1. x"}).text
    assert 'placeholder="Answer the questions…"' in asking_hub.get("/runs/1").text


def test_an_answer_for_a_project_that_was_replaced_is_refused(asking_hub, config, monkeypatch):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    real = core.project_or_404
    monkeypatch.setattr(core, "project_or_404", lambda conn, pid: dict(real(conn, pid)) | {"uid": "new"})
    answer = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. x"})
    assert "out of date" in answer.text and len(AskingAgent.briefs) == 1


def test_a_run_whose_brief_is_gone_is_not_answered(asking_hub, config, settings):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    with closing(connect(settings.db_path)) as conn:
        folder = get_run(conn, 1)["project_path"]
    (Path(folder) / "runs" / "1-brief.md").unlink()
    answer = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. x"})
    assert "be read, so it can" in answer.text and len(AskingAgent.briefs) == 1


# The planner asks before it plans (R4).

PLAN_JSON = '[{"title": "Enemy code", "worker": "agent", "task_type": "code"}]'


class AskingPlanner(FakeAgent):
    """Asks when its brief lets it, else answers with a one-step plan."""
    briefs = []

    def run(self, brief, workdir):
        type(self).briefs.append(brief)
        now = datetime.now(timezone.utc)
        stdout = ASKING_REPLY if reports.ASK_MARK in brief else PLAN_JSON
        return RunResult(agent="claude_code", started_at=now, finished_at=now, duration_s=1.0,
                         exit_code=0, stdout=stdout, stderr="")


@pytest.fixture
def planning_hub(client, config, monkeypatch):
    AskingPlanner.briefs = []
    monkeypatch.setattr(core, "REPORTS_FILE", config)
    monkeypatch.setattr(core, "adapters", {"claude_code": AskingPlanner(), "codex": FakeAgent()})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    return client


def make_plan(client):
    response = client.post("/projects/1/plans", data={"description": "Add an enemy\nthat chases you"})
    return int(response.headers["HX-Redirect"].rsplit("/", 1)[1])


def test_planner_ask_first_off_plans_at_once(planning_hub):
    run_id = make_plan(planning_hub)
    assert reports.ASK_MARK not in AskingPlanner.briefs[0]
    assert f"Open plan #{run_id}" in planning_hub.get(f"/runs/{run_id}").text


def test_planner_asks_then_plans_with_the_answers(planning_hub, config, settings):
    reports.save("ask_first", "when_unclear", config)
    run_id = make_plan(planning_hub)
    brief = AskingPlanner.briefs[0]
    assert brief.index("## Before you plan") < brief.index("## Answer format")
    assert "no other text (or, if you ask, only the QUESTIONS block above)." in brief
    page = planning_hub.get(f"/runs/{run_id}").text
    assert "Before it writes the plan" in page and "The plan is written with your answers" in page
    assert "Open plan" not in page and "Plan error" not in page
    with closing(connect(settings.db_path)) as conn:
        asked = get_run(conn, run_id)
    assert asked["task_status"] == "questions" and asked["exit_code"] == 0

    answer = planning_hub.post(f"/runs/{run_id}/answer", data={"project": uid(1), "answers": "1. level 2"})
    new_id = int(answer.headers["HX-Redirect"].rsplit("/", 1)[1])
    second = AskingPlanner.briefs[1]
    assert reports.ASK_MARK not in second                     # it asks once
    assert "## Answers\n1. level 2" in second
    with closing(connect(settings.db_path)) as conn:
        planned = get_run(conn, new_id)
    assert planned["title"] == "Plan: Add an enemy" and planned["follows_run_id"] == run_id
    assert f"Open plan #{new_id}" in planning_hub.get(f"/runs/{new_id}").text
    assert 'You answered in <a href="/runs/' in planning_hub.get(f"/runs/{run_id}").text


def test_a_planner_that_was_not_let_ask_still_fails_on_questions(planning_hub, monkeypatch):
    monkeypatch.setattr(AskingPlanner, "run", lambda self, brief, workdir: RunResult(
        agent="claude_code", started_at=datetime.now(timezone.utc), finished_at=datetime.now(timezone.utc),
        duration_s=1.0, exit_code=0, stdout=ASKING_REPLY, stderr=""))
    run_id = make_plan(planning_hub)
    page = planning_hub.get(f"/runs/{run_id}").text
    assert "Plan error" in planning_hub.get(f"/runs/{run_id}/record").text and "it asks:" not in page


def test_a_planner_that_asked_but_changed_files_fails(planning_hub, config, settings, monkeypatch):
    reports.save("ask_first", "when_unclear", config)

    def ask_and_edit(self, brief, workdir):
        (workdir / "src" / "oops.txt").write_text("oops\n", encoding="utf-8")
        now = datetime.now(timezone.utc)
        return RunResult(agent="claude_code", started_at=now, finished_at=now, duration_s=1.0,
                         exit_code=0, stdout=ASKING_REPLY, stderr="")
    monkeypatch.setattr(AskingPlanner, "run", ask_and_edit)
    run_id = make_plan(planning_hub)
    with closing(connect(settings.db_path)) as conn:
        assert get_run(conn, run_id)["task_status"] == "failed"
    assert "asked questions but also changed files" in planning_hub.get(f"/runs/{run_id}/record").text


# One summary for a whole plan (R5).

STEP_REPLY = "Wrote the enemy.\n\nSUMMARY\nDone: an enemy that chases you\nNeeds you: nothing\nNext: tune its speed\nEND SUMMARY\n"
PLAN_SUMMARY = "SUMMARY\nDone: the enemy is in\nNeeds you: play it once\nNext: add a second enemy\nEND SUMMARY\n"


class AllRounder(FakeAgent):
    """Plans, works on a step, or sums up a plan, by what its brief asks."""
    briefs = []
    read_only_args = ["--read-only"]
    summary_args = None

    def run(self, brief, workdir):
        type(self).briefs.append(brief)
        if brief.startswith(planner.HEADING):
            stdout = PLAN_JSON
        elif brief.startswith("# Sum up a finished plan"):
            type(self).summary_args = list(self.run_args)
            stdout = PLAN_SUMMARY
        else:
            (workdir / "src" / f"step{len(type(self).briefs)}.txt").write_text("x\n", encoding="utf-8")
            stdout = STEP_REPLY
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1.0,
                         exit_code=0, stdout=stdout, stderr="")


@pytest.fixture
def plan_hub(client, config, monkeypatch):
    AllRounder.briefs = []
    AllRounder.summary_args = None
    monkeypatch.setattr(core, "REPORTS_FILE", config)
    monkeypatch.setattr(core, "adapters", {"claude_code": AllRounder(), "codex": AllRounder()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    return client


def run_plan(client, settings):
    plan_id = make_plan(client)
    client.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    return plan_id, plans.read_plan(folder, plan_id, 1)


def test_detailed_style_writes_no_plan_summary(plan_hub, settings):
    plan_id, plan = run_plan(plan_hub, settings)
    assert plan["status"] == "done" and "summary_run" not in plan
    assert not any(b.startswith("# Sum up") for b in AllRounder.briefs)
    assert 'class="chat-summary"' not in plan_hub.get(f"/projects/1/plans/{plan_id}").text


def test_summary_style_sums_up_the_settled_plan_once(plan_hub, config, settings):
    reports.save("style", "summary", config)
    plan_id, plan = run_plan(plan_hub, settings)
    assert plan["status"] == "done" and plan["summary_run"]
    step_briefs = [b for b in AllRounder.briefs if not b.startswith((planner.HEADING, "# Sum up"))]
    assert step_briefs and all("END SUMMARY" in b for b in step_briefs)   # each step sums itself up
    summary_briefs = [b for b in AllRounder.briefs if b.startswith("# Sum up")]
    assert len(summary_briefs) == 1
    assert "Done: an enemy that chases you" in summary_briefs[0]          # the steps' own summaries
    assert AllRounder.summary_args == ["--read-only"]       # it can't change anything
    assert "summarizing" not in plan
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, plan["summary_run"])
    assert run["title"] == f"Plan {plan_id}: summary" and run["follows_run_id"] == plan["last_run_id"]
    page = plan_hub.get(f"/projects/1/plans/{plan_id}").text
    assert page.index('class="chat-summary"') < page.index('class="panel plan-head"')
    assert "Needs you</dt><dd>play it once" in page
    assert f'class="chat-bar" hx-post="/runs/{plan["summary_run"]}/reply"' in page


def test_a_summary_that_fails_never_stops_the_plan_settling(plan_hub, config, settings, monkeypatch):
    reports.save("style", "summary", config)
    seen = []
    monkeypatch.setattr(plans, "_announce", lambda db, pid, folder, plan_id, plan: seen.append(plan["status"]))

    def broken(*args):
        raise RuntimeError("brief broke")
    monkeypatch.setattr(reports, "plan_summary_brief", broken)
    plan_id, plan = run_plan(plan_hub, settings)
    assert plan["status"] == "done" and "summary_run" not in plan and seen == ["done"]
    assert 'class="chat-summary"' not in plan_hub.get(f"/projects/1/plans/{plan_id}").text


def test_step_report_prefers_the_step_s_summary():
    assert reports.step_report(STEP_REPLY) == "Done: an enemy that chases you\nNeeds you: nothing\nNext: tune its speed"
    assert reports.step_report("x" * 2000) == "…" + "x" * reports.STEP_REPORT_CHARS


def test_no_agent_with_a_read_only_mode_means_no_summary(plan_hub, config, settings, monkeypatch):
    reports.save("style", "summary", config)
    monkeypatch.setattr(AllRounder, "read_only_args", None)
    plan_id, plan = run_plan(plan_hub, settings)
    assert plan["status"] == "done" and "summary_run" not in plan
    assert not any(b.startswith("# Sum up") for b in AllRounder.briefs)


def test_a_summary_that_fails_after_its_run_began_leaves_nothing_busy(plan_hub, config, settings, monkeypatch):
    reports.save("style", "summary", config)

    def broken(*args, **kwargs):
        raise RuntimeError("the run broke")
    real = planning_routes.execute_run
    monkeypatch.setattr(planning_routes, "execute_run", lambda db, run_id, adapter, brief, *a, **k: (
        broken() if brief.startswith("# Sum up") else real(db, run_id, adapter, brief, *a, **k)))
    plan_id, plan = run_plan(plan_hub, settings)
    assert plan["status"] == "done" and "summary_run" not in plan and "summarizing" not in plan
    with closing(connect(settings.db_path)) as conn:
        summary = conn.execute("SELECT runs.* FROM runs JOIN tasks ON tasks.id = runs.task_id "
                               "WHERE tasks.title = ?", (f"Plan {plan_id}: summary",)).fetchone()
        assert summary["finished_at"] is not None and summary["exit_code"] == 125
        assert not planning_routes.project_is_busy(conn, 1)


def test_running_a_plan_again_drops_its_old_summary(plan_hub, config, settings, monkeypatch):
    reports.save("style", "summary", config)
    plan_id, plan = run_plan(plan_hub, settings)
    folder = next(settings.projects_root.glob("*"))
    plan["status"] = plans.ATTENTION
    plan["steps"][0]["status"] = plans.FAILED
    plans.write_plan(folder, plan_id, plan)
    monkeypatch.setattr(planning_routes, "_summarize_plan", lambda *args: None)     # the new summary fails
    plan_hub.post(f"/projects/1/plans/{plan_id}/steps/1/retry")
    again = plans.read_plan(folder, plan_id, 1)
    assert again["status"] == "done" and "summary_run" not in again
    assert 'class="chat-summary"' not in plan_hub.get(f"/projects/1/plans/{plan_id}").text


def test_the_plan_page_polls_while_its_summary_is_written(plan_hub, settings, monkeypatch):
    plan_id, plan = run_plan(plan_hub, settings)
    folder = next(settings.projects_root.glob("*"))
    plan["summarizing"] = True
    plans.write_plan(folder, plan_id, plan)
    page = plan_hub.get(f"/projects/1/plans/{plan_id}").text      # the hub restarted mid-summary
    assert "writing its summary" not in page and f"plans/{plan_id}/status" not in page
    monkeypatch.setattr(plans, "_active", {1})       # the summary is being written
    page = plan_hub.get(f"/projects/1/plans/{plan_id}").text
    assert "writing its summary" in page and 'hx-trigger="every 2s"' in page


def test_read_only_runs_have_no_tools_and_no_mcp_servers():
    from app.adapters.claude_code import ClaudeCode
    from app.adapters.codex import Codex
    assert ClaudeCode.read_only_args[-2:] == ["--tools", ""] and "--strict-mcp-config" in ClaudeCode.read_only_args
    assert Codex.read_only_args is None         # its read-only sandbox still loads MCP servers


# Phone messages and the breadcrumb (R6).
SECRET_REPLY = ("Done.\n\nSUMMARY\nDone: wired the store with API_KEY=abc123def456 and "
                "https://bob:hunter2@db.example.com/x\nNeeds you: rotate sk-ant-api03-abcdefghijklmnopqrst\n"
                "Next: " + "word " * 100 + "\nEND SUMMARY\n")


@pytest.fixture
def summary_style(tmp_path, monkeypatch):
    path = tmp_path / "reports.yaml"
    path.write_text("style: summary\n", encoding="utf-8")
    monkeypatch.setattr(reports, "CONFIG_FILE", path)
    return path


def finished(stdout, **extra):
    return {"id": 12, "title": "Add a store", "agent": "claude_code", "exit_code": 0,
            "project_name": "Shop", "project_id": 1, "project_uid": "u1", "files_changed": "[]",
            "stdout": stdout, "task_status": "done", "description": ""} | extra


def test_redact_hides_secret_shapes_and_keeps_ordinary_words():
    text = reports.redact("API_KEY=abc123 password: \"a b\" https://u:p@h.io sk-ant-abcdefghijklmn "
                          "AKIAABCDEFGHIJKLMNOP 3f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a the auth flow works")
    assert text == ("API_KEY=[hidden] password: [hidden] https://[hidden]@h.io [hidden] "
                    "[hidden] [hidden] the auth flow works")
    assert reports.redact("-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY----- ok") == "[hidden] ok"
    assert reports.redact("see src/game/enemy_controller_with_long_name.gd") == \
        "see src/game/enemy_controller_with_long_name.gd"


def test_a_finished_run_s_phone_message_has_its_summary_made_safe(summary_style):
    kind, text = notify.run_message(finished(SECRET_REPLY), None, "https://hub")
    assert kind == notify.RUN_DONE and text.startswith("Run 12 finished: Add a store")
    assert "Done: wired the store with API_KEY=[hidden] and https://[hidden]@db.example.com/x" in text
    assert "Needs you: rotate [hidden]" in text
    next_line = next(line for line in text.splitlines() if line.startswith("Next: "))
    assert len(next_line) <= len("Next: ") + reports.PHONE_LINE_CHARS and next_line.endswith("…")
    assert "abc123def456" not in text and "hunter2" not in text


def test_detailed_style_keeps_phone_messages_as_they_were(summary_style):
    summary_style.write_text("style: detailed\n", encoding="utf-8")
    _, text = notify.run_message(finished(SECRET_REPLY), None, "https://hub")
    assert "Done:" not in text and "abc123" not in text


def test_redact_hides_json_credentials_and_authorization_headers():
    assert reports.redact('{"password":"short-secret", "api_key": "k"}') ==         '{"password":[hidden], "api_key": [hidden]}'
    assert reports.redact("Authorization: Bearer short-token") == "Authorization: [hidden] [hidden]"
    assert reports.redact("curl -H 'Basic dXNlcjpwYXNz'") == "curl -H 'Basic [hidden]'"
    assert reports.redact("the token generator works") == "the token generator works"


def test_redact_hides_credentials_given_as_command_line_arguments():
    hidden = {
        "curl -u bob:hunter2 http://x": "curl -u [hidden] http://x",
        "curl -s -ubob:hunter2 x": "curl -s -u[hidden] x",
        "curl -u 'bob:two words' x": "curl -u [hidden] x",
        "curl -u bob:two\\ words x": "curl -u [hidden] x",
        "curl -u bob:first x --next -u alice:second y": "curl -u [hidden] x --next -u [hidden] y",
        "curl --user bob:hunter2 x": "curl --user [hidden] x",
        "wget --user=bob:hunter2 x": "wget --user=[hidden] x",
        "mysql -u root -pSECRET shop": "mysql -u root -p[hidden] shop",
        "mysqldump -p'two words' shop": "mysqldump -p[hidden] shop",
        "mysql -p'first part'second shop": "mysql -p[hidden] shop",
        "curl -sSLu bob:secret x": "curl -sSLu [hidden] x",
        "curl x \\\n  -u bob:secret": "curl x \\\n  -u [hidden]",
        "mysql shop \\\n  -pSECRET": "mysql shop \\\n  -p[hidden]",
        'mysql "-psecret with spaces" shop': 'mysql "-p[hidden]" shop',
        "x --password hunter2": "x --password [hidden]",
        "git clone https://bob:tok@github.com/a.git": "git clone https://[hidden]@github.com/a.git",
        "x --token abc --api-key def --secret ghi": "x --token [hidden] --api-key [hidden] --secret [hidden]",
    }
    for text, expected in hidden.items():
        assert reports.redact(text) == expected


def test_redact_keeps_ordinary_flags_and_short_options():
    for text in ["python -m pytest -q", "mysql -u root -p shop", "mkdir -p a/b", "tar -pxf a.tar",
                 "git log -p", "ssh -p 22 host", "docker run -u 1000:1000 img", "curl -u bob x",
                 "pip install --user requests", "curl -X POST http://a:8080/x",
                 "curl x && docker run -u 1000:1000 img", "mysql shop; tar -pxf a.tar"]:
        assert reports.redact(text) == text


def test_a_tool_run_s_log_never_reaches_the_phone_or_the_breadcrumb(summary_style):
    tool = finished(SECRET_REPLY, agent="faketool", command="faketool --x")
    _, text = notify.run_message(tool, None, "https://hub")
    assert "Done:" not in text
    assert "Done:" not in crumbs.run_text(tool, datetime(2026, 12, 9))


def test_a_run_with_questions_tells_the_phone_and_asks_for_a_reply():
    run = finished(ASKING_REPLY, task_status="questions")
    kind, text = notify.run_message(run, None, "https://hub")
    assert kind == notify.APPROVAL
    assert text.splitlines()[0] == "Run 12 has questions: Add a store"
    assert "1. Which level gets the new enemy?" in text and notify.QUESTIONS_HINT in text


def test_a_settled_plan_s_phone_message_and_breadcrumb_carry_its_summary(summary_style):
    report = {"Done": "the enemy is in", "Needs you": "token: abc123xyz", "Next": "a second enemy"}
    data = {"plan_id": 8, "status": "done", "summary": "Add an enemy", "project_name": "MyGame",
            "project_id": 1, "project_uid": "u1", "report": report}
    _, text = notify.plan_message(data, "https://hub")
    assert "Done: the enemy is in" in text and "Needs you: token: [hidden]" in text
    crumb = crumbs.plan_text(data, datetime(2026, 12, 9))
    assert crumb.startswith("9 Dec, plan 8 done: Add an enemy\nDone: the enemy is in")
    assert crumb.endswith("Next: a second enemy")


def test_the_breadcrumb_has_the_summary_or_the_questions(summary_style):
    crumb = crumbs.run_text(finished(STEP_REPLY), datetime(2026, 12, 9))
    assert crumb == ("9 Dec, run 12: Add a store (claude_code, done).\nDone: an enemy that chases you"
                     "\nNeeds you: nothing\nNext: tune its speed")
    asked = crumbs.run_text(finished(ASKING_REPLY, task_status="questions"), datetime(2026, 12, 9))
    assert asked.startswith("9 Dec, run 12: Add a store (claude_code, has questions).\n1. Which level")
    summary_style.write_text("style: detailed\n", encoding="utf-8")
    assert crumbs.run_text(finished(STEP_REPLY), datetime(2026, 12, 9)) == \
        "9 Dec, run 12: Add a store (claude_code, done)."


class InPlace:
    """`add_task()` that runs the job at once, so a test sees its result."""

    def add_task(self, fn, *args):
        fn(*args)


def test_answers_from_the_phone_start_the_answering_run(asking_hub, config, monkeypatch):
    monkeypatch.setattr(engine, "_Threads", InPlace)
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    hub = phone_view.phone_hub()
    shown = next(p for p in hub.projects() if p.id == 1)
    new_id, error = hub.answer(shown, 1, "1. level 2")
    assert (new_id, error) == (2, None) and "## Answers\n1. level 2" in AskingAgent.briefs[1]
    assert hub.answer(shown, 1, "1. level 3") == (2, None)          # sent again: the same run


def test_a_settled_plan_s_event_carries_its_summary_to_phone_and_breadcrumb(plan_hub, config, settings,
                                                                          monkeypatch):
    reports.save("style", "summary", config)
    monkeypatch.setattr(reports, "CONFIG_FILE", config)
    seen = []
    monkeypatch.setattr(plans.events, "emit", lambda event, **data: seen.append((event, data)))
    plan_id, plan = run_plan(plan_hub, settings)
    settled = [data for event, data in seen if event == "plan_settled"]
    assert len(settled) == 1 and settled[0]["report"]["Needs you"] == "play it once"
    _, text = notify.plan_message(settled[0], "https://hub")
    assert "Needs you: play it once" in text
    assert "Next: add a second enemy" in crumbs.plan_text(settled[0], datetime(2026, 12, 9))


def test_markdown_and_escaped_json_credentials_never_reach_the_phone(summary_style):
    reply = ('SUMMARY\nDone: set `API_KEY` = short-secret\nNeeds you: check {"password": "a\\"b c"}\n'
             'Next: nothing\nEND SUMMARY\n')
    _, text = notify.run_message(finished(reply), None, "https://hub")
    assert "Done: set `API_KEY` = [hidden]" in text and 'Needs you: check {"password": [hidden]}' in text
    assert "short-secret" not in text and "b c" not in text
