"""Report style and Ask first (R1); the summary a run ends with (R2)."""

import sqlite3
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone

import pytest
from conftest import FakeAgent, link, uid

from app import main, reports
from app.adapters.base import RunResult
from app.db import connect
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


def test_save_keeps_comments_and_other_lines(config):
    reports.save("style", "summary", config)
    reports.save("ask_first", "when_unclear", config)
    text = config.read_text(encoding="utf-8")
    assert text == "# keep me\nstyle: summary   # a comment that stays\nask_first: when_unclear\n"
    assert reports.load(config) == reports.Reports("summary", "when_unclear")


def test_save_adds_a_missing_line_and_refuses_unknowns(tmp_path):
    path = tmp_path / "reports.yaml"
    reports.save("ask_first", "when_unclear", path)
    assert reports.load(path).ask_first == "when_unclear"
    with pytest.raises(ValueError):
        reports.save("style", "loud", path)
    with pytest.raises(ValueError):
        reports.save("colour", "summary", path)


def test_save_replaces_a_quoted_value_whole(tmp_path):
    path = tmp_path / "reports.yaml"
    path.write_text('style: "needs review"   # note\nask_first: "off"\n', encoding="utf-8")
    reports.save("style", "summary", path)
    assert path.read_text(encoding="utf-8") == 'style: summary   # note\nask_first: "off"\n'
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
    monkeypatch.setattr(main, "REPORTS_FILE", tmp_path / "reports.yaml")
    monkeypatch.setattr(reports, "save", refuse)
    answer = client.post("/settings/reports", data={"key": "style", "value": "summary"})
    assert answer.status_code == 200 and "Not saved: Access is denied" in answer.text


def test_the_settings_page_says_when_it_could_not_save(client, tmp_path, monkeypatch):
    path = tmp_path / "reports.yaml"
    path.write_text("style: [unclosed\n", encoding="utf-8")
    monkeypatch.setattr(main, "REPORTS_FILE", path)
    answer = client.post("/settings/reports", data={"key": "ask_first", "value": "when_unclear"})
    assert answer.status_code == 200 and "Not saved" in answer.text


def test_the_settings_page_saves_both(client, config, monkeypatch):
    monkeypatch.setattr(main, "REPORTS_FILE", config)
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
    monkeypatch.setattr(main, "REPORTS_FILE", config)
    monkeypatch.setattr(main, "adapters", {"claude_code": SummaryAgent(), "codex": SummaryAgent()})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    return client


def send(client):
    return client.post("/projects/1/tasks", data={"title": "Jump higher", "description": "",
                                                  "type": "code", "agent": "claude_code"})


def test_detailed_style_asks_for_no_summary_and_shows_the_full_page(summary_hub):
    send(summary_hub)
    assert "END SUMMARY" not in SummaryAgent.last_brief
    page = summary_hub.get("/runs/1").text     # the output has a block, but Detailed wins
    assert "Run #1: Jump higher" in page and "<h2>Output</h2>" in page
    assert "run-summary" not in page and 'id="run-details"' not in page


def test_a_tool_run_never_gets_the_summary_layout(client, config, monkeypatch):
    reports.save("style", "summary", config)
    monkeypatch.setattr(main, "REPORTS_FILE", config)
    monkeypatch.setattr(main, "tools", {"faketool": object()})
    run = {"id": 1, "finished_at": "now", "command": "faketool x", "agent": "faketool",
           "stdout": AGENT_REPLY, "project_path": "nowhere", "project_id": 1, "files_changed": "[]",
           "task_status": "done", "answered_by": None}
    monkeypatch.setattr(main, "get_run", lambda conn, run_id: run)
    monkeypatch.setattr(main, "followed_by", lambda conn, run_id: [])
    assert main._run_context(1)["summary"] is None


def test_summary_style_asks_for_the_block_and_puts_it_on_top(summary_hub, config):
    reports.save("style", "summary", config)
    send(summary_hub)
    assert "END SUMMARY" in SummaryAgent.last_brief
    page = summary_hub.get("/runs/1").text
    assert page.index('class="panel run-summary"') < page.index('id="run-details"') < page.index("<h2>Output</h2>")
    assert "Needs you</dt><dd>try it on the phone" in page
    assert "?follow=1#task\">Reply</a>" in page


def test_a_run_without_a_block_keeps_the_old_page(client, config, monkeypatch):
    reports.save("style", "summary", config)
    monkeypatch.setattr(main, "REPORTS_FILE", config)
    monkeypatch.setattr(main, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    send(client)
    page = client.get("/runs/1").text
    assert "run-summary" not in page and 'id="run-details"' not in page
    assert "<h2>Output</h2>" in page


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
    monkeypatch.setattr(main, "REPORTS_FILE", config)
    monkeypatch.setattr(main, "adapters", {"claude_code": AskingAgent(), "codex": AskingAgent()})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    return client


def test_ask_first_off_never_lets_it_ask(asking_hub):
    send(asking_hub)
    assert reports.ASK_MARK not in AskingAgent.briefs[0]
    assert "run-questions" not in asking_hub.get("/runs/1").text


def test_questions_then_answers_start_the_task_once_more_without_asking(asking_hub, config):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    assert reports.ASK_MARK in AskingAgent.briefs[0]
    with closing(connect(main.settings.db_path)) as conn:
        assert get_run(conn, 1)["task_status"] == "questions"
    page = asking_hub.get("/runs/1").text
    assert 'class="panel run-questions"' in page and "<li>Keep the old sprite?</li>" in page
    assert "Nothing was changed." in page and 'hx-post="/runs/1/answer"' in page
    assert "has questions" in asking_hub.get(link(1)).text      # the project's run log

    assert "Write your answers" in asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": " "}).text
    answer = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. level 2\n2. yes\n3. no"})
    assert answer.headers["HX-Redirect"] == "/runs/2"
    brief = AskingAgent.briefs[1]
    assert reports.ASK_MARK not in brief                       # it asks once
    assert "## Answers\n1. level 2" in brief
    page = asking_hub.get("/runs/2").text
    assert "run-questions" not in page and "src/enemy.txt" in page

    first = asking_hub.get("/runs/1").text                     # answered: a link, no second form
    assert 'Answered: <a href="/runs/2">' in first and 'hx-post="/runs/1/answer"' not in first

    again = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. level 3"})   # a stale page
    assert again.headers["HX-Redirect"] == "/runs/2" and len(AskingAgent.briefs) == 2


def test_an_answer_that_could_not_start_keeps_the_form(asking_hub, config, monkeypatch):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    monkeypatch.setattr(main, "_start_task", lambda *args, **kwargs: (None, {"error": "No agent is available."}))
    answer = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. level 2"})
    assert "No agent is available." in answer.text
    assert 'hx-post="/runs/1/answer"' in asking_hub.get("/runs/1").text


def test_ask_words_in_the_task_text_never_count_as_leave_to_ask(asking_hub):
    asking_hub.post("/projects/1/tasks", data={"title": "Odd", "description": reports.ASK_RULE,
                                               "type": "code", "agent": "claude_code"})
    with closing(connect(main.settings.db_path)) as conn:
        assert get_run(conn, 1)["task_status"] == "done"
    assert "run-questions" not in asking_hub.get("/runs/1").text


def test_a_reply_block_without_leave_to_ask_is_just_output(asking_hub, config, monkeypatch):
    monkeypatch.setattr(main, "adapters", {"claude_code": SummaryAgent(), "codex": SummaryAgent()})
    monkeypatch.setattr(SummaryAgent, "run", lambda self, brief, workdir: RunResult(
        agent="claude_code", started_at=datetime.now(timezone.utc), finished_at=datetime.now(timezone.utc),
        duration_s=1.0, exit_code=0, stdout=ASKING_REPLY, stderr=""))
    send(asking_hub)
    assert "run-questions" not in asking_hub.get("/runs/1").text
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
    with closing(connect(main.settings.db_path)) as conn:
        run = get_run(conn, 1)
    assert run["task_status"] == "failed" and run["exit_code"] == 1
    page = asking_hub.get("/runs/1").text
    assert "run-questions" not in page and "asked questions but also changed files" in page


def test_a_failed_link_write_still_starts_the_answer(asking_hub, config, monkeypatch):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    real_connect = main.connect

    class Refusing:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, sql, *args):
            if sql.startswith("UPDATE runs SET answered_by"):
                raise sqlite3.OperationalError("database is locked")
            return self.conn.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self.conn, name)

    monkeypatch.setattr(main, "connect", lambda path: Refusing(real_connect(path)))
    answer = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. level 2"})
    assert answer.headers["HX-Redirect"] == "/runs/2"
    with closing(real_connect(main.settings.db_path)) as conn:
        assert get_run(conn, 2)["finished_at"] is not None       # it ran: the project isn't left busy
        assert get_run(conn, 1)["answered_by"] is None
    again = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. level 3"})
    assert again.headers["HX-Redirect"] == "/runs/2" and len(AskingAgent.briefs) == 2
    assert 'Answered: <a href="/runs/2">' in asking_hub.get("/runs/1").text


def test_an_answer_whose_run_never_started_doesn_t_count(asking_hub, config, monkeypatch):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    monkeypatch.setattr(main, "_schedule", lambda background, run_id, *args: main.fail_run(
        connect(main.settings.db_path), run_id, "no thread") or "The run could not be started (no thread)")
    assert "could not be started" in asking_hub.post(
        "/runs/1/answer", data={"project": uid(1), "answers": "1. x"}).text
    assert 'hx-post="/runs/1/answer"' in asking_hub.get("/runs/1").text


def test_an_answer_for_a_project_that_was_replaced_is_refused(asking_hub, config, monkeypatch):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    real = main._project_or_404
    monkeypatch.setattr(main, "_project_or_404", lambda conn, pid: dict(real(conn, pid)) | {"uid": "new"})
    answer = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. x"})
    assert "out of date" in answer.text and len(AskingAgent.briefs) == 1


def test_a_run_whose_brief_is_gone_is_not_answered(asking_hub, config, settings):
    reports.save("ask_first", "when_unclear", config)
    send(asking_hub)
    with closing(connect(settings.db_path)) as conn:
        folder = get_run(conn, 1)["project_path"]
    (Path(folder) / "runs" / "1-brief.md").unlink()
    answer = asking_hub.post("/runs/1/answer", data={"project": uid(1), "answers": "1. x"})
    assert "can't be read" in answer.text and len(AskingAgent.briefs) == 1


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
    monkeypatch.setattr(main, "REPORTS_FILE", config)
    monkeypatch.setattr(main, "adapters", {"claude_code": AskingPlanner(), "codex": FakeAgent()})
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
    assert "before it writes the plan" in page and "Answer and plan" in page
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
    assert 'Answered: <a href="/runs/' in planning_hub.get(f"/runs/{run_id}").text


def test_a_planner_that_was_not_let_ask_still_fails_on_questions(planning_hub, monkeypatch):
    monkeypatch.setattr(AskingPlanner, "run", lambda self, brief, workdir: RunResult(
        agent="claude_code", started_at=datetime.now(timezone.utc), finished_at=datetime.now(timezone.utc),
        duration_s=1.0, exit_code=0, stdout=ASKING_REPLY, stderr=""))
    run_id = make_plan(planning_hub)
    page = planning_hub.get(f"/runs/{run_id}").text
    assert "Plan error" in page and "run-questions" not in page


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
    assert "asked questions but also changed files" in planning_hub.get(f"/runs/{run_id}").text
