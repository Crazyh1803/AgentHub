"""RV14: the hub's log file and the Diagnostics report."""

import logging
from contextlib import closing
from pathlib import Path

import pytest
from conftest import FakeAgent
from fastapi.testclient import TestClient

from app import diagnostics, log as hub_log, main
from app.db import connect
from app.log import about_run, log
from app.runs import create_task, execute_run, start_run


@pytest.fixture
def logged(tmp_path):
    """(database path, the log file's text now)"""
    db = tmp_path / "data" / "hub.db"
    hub_log.start(db)
    yield db, lambda: hub_log.path_for(db).read_text(encoding="utf-8")
    hub_log.stop()


def test_a_message_goes_to_the_console_and_the_file_with_its_run(logged, capsys):
    _, text = logged
    with about_run(12):
        log.warning("half é done: 100%")
    log.info("quiet")
    assert capsys.readouterr().err == "Agent Hub: half é done: 100%\n"
    first, second = text().splitlines()
    assert first.endswith(" [run 12] half é done: 100%") and second.endswith(" quiet") and " INFO test_log:" in second


def test_a_failed_page_and_a_modules_own_logger_are_in_the_file(logged):
    logging.getLogger("uvicorn.error").error("Exception in ASGI application")
    logging.getLogger("app.tools.recipe").warning("a bad recipe")
    assert "Exception in ASGI" in logged[1]() and "a bad recipe" in logged[1]()


def test_the_file_rotates_and_the_tail_reads_across(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_log, "MAX_BYTES", 300)
    monkeypatch.setattr(hub_log, "KEEP", 2)
    db = tmp_path / "hub.db"
    hub_log.start(db)
    try:
        for n in range(40):
            log.info(f"line {n}")
    finally:
        hub_log.stop()
    assert len(list(hub_log.path_for(db).parent.iterdir())) == 3
    assert [line.rsplit(" ", 1)[1] for line in hub_log.tail(db, 7)] == [str(n) for n in range(33, 40)]
    assert hub_log.tail(tmp_path / "none" / "hub.db", 5) == []


def test_a_log_that_cannot_be_written_stops_nothing(tmp_path, capsys):
    (tmp_path / "logs").write_text("a file in the way", encoding="utf-8")
    hub_log.start(tmp_path / "hub.db")
    log.warning("still here")
    assert "no log file" in capsys.readouterr().err


def test_a_run_logs_its_start_and_end_and_a_hub_failure_its_traceback(client, settings, logged, monkeypatch):
    client.post("/projects", data={"name": "Secret Farm", "type": "game"})

    def run(title):
        with closing(connect(settings.db_path)) as conn:
            run_id = start_run(conn, create_task(conn, 1, title, "", "code", "codex"), "claude_code")
        execute_run(settings.db_path, run_id, FakeAgent(), "b", settings.projects_root / "Secret Farm")
        return run_id

    number = run("My private plan")
    assert f"[run {number}] started: claude_code" in logged[1]() and f"[run {number}] ended: exit code 0" in logged[1]()
    assert "private" not in logged[1]() and "Secret" not in logged[1]()

    def broken(*args):
        raise ValueError("a bug")
    monkeypatch.setattr("app.runs._stage", broken)
    number = run("Another")
    assert f"[run {number}] the hub's own part" in logged[1]() and "ValueError: a bug" in logged[1]()


def test_the_report_to_copy_holds_no_names_messages_or_secrets(client, settings, logged, monkeypatch):
    """The repository is public: only listed fields, whatever a message quotes."""
    client.post("/projects", data={"name": "Token", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        run_id = start_run(conn, create_task(conn, 1, "Private task", "", "code", "codex"), "codex")
        conn.execute("UPDATE runs SET exit_code = 3, finished_at = 'then' WHERE id = ?", (run_id,))
        conn.commit()
    log.warning(f"Token=hunter2 {Path.home()} my-pc.tail12.ts.net\nPrivate line two")

    def broken(*args):
        raise ValueError("git said: Private task, hunter2\nError: hunter2")
    monkeypatch.setattr("app.runs._stage", broken)
    with closing(connect(settings.db_path)) as conn:
        failed = start_run(conn, create_task(conn, 1, "Private too", "", "code", "codex"), "codex")
    execute_run(settings.db_path, failed, FakeAgent(), "b", settings.projects_root / "Token")
    monkeypatch.setattr(diagnostics.log, "path_for", lambda db, path=hub_log.path_for(logged[0]): path)
    page = client.get("/settings?tab=diagnostics").text
    report = page.split('id="diagnostics-report">', 1)[1].split("</pre>", 1)[0]
    assert f"run {run_id}: codex, exit code 3, then" in report and 'data-copy="#diagnostics-report"' in page
    assert "ERROR runs:" in report and f"[run {failed}] the hub&#39;s own part of the run failed" in report
    assert "  @ app/runs.py:" in report and "\n  = ValueError\n" in report and "(message in the log)" in report
    for hidden in ("Token", "hunter2", "Private", Path.home().name, "ts.net", "git said"):
        assert hidden not in report


def test_no_message_can_pass_for_a_trusted_line(logged):
    """A message or error of several lines may look like a traceback, or like the log's own marks."""
    fake = ("first\nPrivateError: hunter2\n  File \"C:\\x\\app\\secret.py\", line 3, in hunter2\n"
            "  @ app/hunter2.py:1 in x\n  = hunter2Error\r\n2026-12-20 10:00:00 INFO hunter2:1 stopped")
    log.warning(fake)
    try:
        raise ValueError(fake)
    except ValueError:
        log.exception(fake)
    assert "hunter2" in logged[1]()
    found = diagnostics.safe_lines(hub_log.tail(logged[0], 500))
    assert len(found) == 3 and found[2] == "  = ValueError" and "hunter2" not in "".join(found)


def test_one_huge_entry_is_cut_to_its_end(logged):
    log.warning("start\n" + "x" * 50 + "\n" + "line\n" * 100_000 + "the end")
    text = logged[1]()
    assert len(text) < 2 * hub_log.LONGEST and text.rstrip().endswith("    | the end") and "    | (cut)" in text


def test_a_start_that_fails_closes_the_log(client, settings, monkeypatch):
    def broken(*args):
        raise RuntimeError("no health")
    monkeypatch.setattr(main, "check_health", broken)
    with pytest.raises(RuntimeError), TestClient(main.app):
        pass
    assert hub_log._file is None and not logging.getLogger("app").handlers
    assert "  = RuntimeError" in hub_log.path_for(settings.db_path).read_text(encoding="utf-8")


def test_the_hub_logs_from_its_start_to_its_stop(client, settings):
    with TestClient(main.app):
        pass
    text = hub_log.path_for(settings.db_path).read_text(encoding="utf-8")
    assert " INFO main:" in text and "started: " in text and text.rstrip().endswith(" stopped")
    assert hub_log._file is None
