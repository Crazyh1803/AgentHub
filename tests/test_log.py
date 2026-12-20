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
    yield db, lambda: (hub_log.folder_for(db) / hub_log.FILE).read_text(encoding="utf-8")
    hub_log.stop()


def test_a_message_goes_to_the_console_and_the_file_with_its_run(logged, capsys):
    _, text = logged
    with about_run(12):
        log.warning("half é done: 100%")
    log.info("quiet")
    assert capsys.readouterr().err == "Agent Hub: half é done: 100%\n"
    first, second = text().splitlines()
    assert first.endswith(" WARNING [run 12] half é done: 100%") and second.endswith(" INFO quiet")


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
    assert len(list(hub_log.folder_for(db).iterdir())) == 3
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
    assert f"ERROR [run {number}] the hub's own part" in logged[1]() and "ValueError: a bug" in logged[1]()


def test_the_diagnostics_page_reports_without_names_secrets_or_addresses(client, settings, logged, monkeypatch):
    client.post("/projects", data={"name": "Secret Farm", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        run_id = start_run(conn, create_task(conn, 1, "Private task", "", "code", "codex"), "codex")
        conn.execute("UPDATE runs SET exit_code = 3, finished_at = 'then' WHERE id = ?", (run_id,))
        conn.commit()
    log.warning(f"secret farm: can't open {Path.home()}\\x.txt on my-pc.tail12.ts.net (100.101.1.2) token=abc123def")
    # The client's hub has its database elsewhere than this log.
    monkeypatch.setattr(diagnostics.log, "folder_for", lambda db: hub_log.Path(logged[0]).parent / "logs")
    page = client.get("/settings?tab=diagnostics").text
    assert 'data-copy="#diagnostics-report"' in page and f"run {run_id}: codex, exit code 3, then" in page
    report = page.split('id="diagnostics-report">', 1)[1].split("</pre>", 1)[0]
    assert "[project]: can" in report and "~\\x.txt" in report
    for hidden in ("Secret Farm", "secret farm", "Private task", str(Path.home()), "ts.net", "100.101", "abc123def"):
        assert hidden not in report


def test_the_hub_logs_from_its_start_to_its_stop(client, settings):
    with TestClient(main.app):
        pass
    text = (hub_log.folder_for(settings.db_path) / hub_log.FILE).read_text(encoding="utf-8")
    assert " INFO started: " in text and text.rstrip().endswith("INFO stopped")
    assert hub_log._file is None
