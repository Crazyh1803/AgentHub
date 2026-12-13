"""M5: a failure that is the hub's own goes to Hub Maintenance, written up, never sent by itself."""

from contextlib import closing

import pytest
from test_hub_project import hub_client, hub_repo  # noqa: F401 (fixtures)

from app import hub_report, main
from app.db import connect
from app.projects import create_project, load_types
from app.runs import create_task, get_run, start_run
from app.settings import ROOT

HUB_TRACEBACK = (
    "Traceback (most recent call last):\n"
    f'  File "{ROOT / "app" / "tools" / "android_build.py"}", line 12, in run\n'
    "    raise KeyError('sdk')\n"
    "KeyError: 'sdk'\n"
)
PROJECT_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "C:\\Users\\dan\\Projects\\Game\\app\\main.py", line 3, in <module>\n'
    "ValueError: bad level\n"
)


def fake_run(**fields):
    run = {"id": 7, "finished_at": "2026-12-13T10:00:00", "exit_code": 1, "stdout": "", "stderr": "",
           "command": "", "agent": "android_build", "title": "Build the APK", "project_name": "Game"}
    return run | fields


@pytest.mark.parametrize("fields, expected", [
    ({"exit_code": 125, "stderr": "Hub error: git failed"}, True),
    ({"stderr": HUB_TRACEBACK}, True),
    ({"stdout": HUB_TRACEBACK.replace(str(ROOT), str(ROOT).replace("\\", "/").upper())}, True),  # slash, case
    ({"stderr": PROJECT_TRACEBACK}, False),                           # the project's own app/
    ({"stderr": f"see {ROOT / 'app' / 'main.py'}"}, False),           # a path, but no traceback
    ({"exit_code": 0, "stderr": HUB_TRACEBACK}, False),
    ({"finished_at": None, "exit_code": None, "stderr": HUB_TRACEBACK}, False),
])
def test_which_failures_are_the_hubs(fields, expected):
    assert hub_report.is_hub_side(fake_run(**fields)) is expected


def test_the_report_says_what_failed_and_hides_secrets():
    run = fake_run(command="gradlew assembleRelease --password=hunter2secret",
                   stderr=HUB_TRACEBACK + "\napi_key = sk-abcdefghijklmnop1234\n")
    text = hub_report.description(run)
    assert "Run #7" in text and "\"Game\"" in text and "android_build" in text and "KeyError" in text
    assert "hunter2secret" not in text and "sk-abcdefghijklmnop1234" not in text
    assert "add a test" in text
    assert hub_report.title(run) == "Hub error: run #7 in Game failed in the hub"


def failed_run(settings, exit_code=125, stderr="Hub error: git failed", command="gradlew build"):
    with closing(connect(settings.db_path)) as conn:
        create_project(conn, settings.projects_root, load_types(ROOT / "types")["utility"], "Tool")
        project = conn.execute("SELECT id, uid FROM projects WHERE name = 'Tool'").fetchone()
        run_id = start_run(conn, create_task(conn, project["id"], "Build it", "", "code", "auto"), "android_build")
        conn.execute("UPDATE runs SET finished_at = '2026-12-13T10:00:00', exit_code = ?, stderr = ?, "
                     "command = ?, stdout = '', duration_s = 1.0 WHERE id = ?", (exit_code, stderr, command, run_id))
        conn.commit()
        hub = conn.execute("SELECT uid FROM projects WHERE type = 'hub'").fetchone()[0]
    return run_id, hub


def test_a_hub_side_failure_links_to_hub_maintenance(hub_client, settings):
    run_id, hub = failed_run(settings)
    page = hub_client.get(f"/runs/{run_id}").text
    assert f"/projects/{hub}?report={run_id}" in page and "Report to Hub Maintenance" in page


def test_an_ordinary_failure_has_no_report_link(hub_client, settings):
    run_id, _ = failed_run(settings, exit_code=1, stderr="BUILD FAILED: missing semicolon")
    assert "Report to Hub Maintenance" not in hub_client.get(f"/runs/{run_id}").text


def test_the_link_opens_the_task_form_written_and_unsent(hub_client, settings):
    run_id, hub = failed_run(settings, exit_code=1, stderr=HUB_TRACEBACK)
    with closing(connect(settings.db_path)) as conn:
        runs_before = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    page = hub_client.get(f"/projects/{hub}?report={run_id}").text
    assert f"Hub error: run #{run_id} in Tool failed in the hub" in page
    assert "KeyError" in page and "android_build.py" in page
    assert 'data-tab="task" aria-selected="true"' in page              # One task is the open tab
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == runs_before     # nothing sent


def test_report_is_ignored_off_hub_maintenance_or_for_an_ordinary_failure(hub_client, settings):
    run_id, hub = failed_run(settings, exit_code=1, stderr="BUILD FAILED")
    assert "Hub error: run" not in hub_client.get(f"/projects/{hub}?report={run_id}").text
    with closing(connect(settings.db_path)) as conn:
        conn.execute("UPDATE runs SET exit_code = 125 WHERE id = ?", (run_id,))
        conn.commit()
        tool = conn.execute("SELECT uid FROM projects WHERE name = 'Tool'").fetchone()[0]
    assert "Hub error: run" not in hub_client.get(f"/projects/{tool}?report={run_id}").text
    assert "Hub error: run" in hub_client.get(f"/projects/{hub}?report={run_id}").text


def test_a_hub_traceback_is_never_fixed_by_the_projects_agent(hub_client, settings, monkeypatch):
    run_id, _ = failed_run(settings, exit_code=1, stderr=HUB_TRACEBACK)
    monkeypatch.setattr(main, "_is_tool", lambda run: True)
    monkeypatch.setattr(main, "_saved_params", lambda run: "")
    monkeypatch.setattr(main.fixretry, "load_config", lambda: main.fixretry.Config(auto=True, max_attempts=2))
    monkeypatch.setattr(main, "fix_run", lambda *a: pytest.fail("sent to the project's agent"))
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
    assert "report it to Hub Maintenance" in main._fix_why_not(run, True)
    main._auto_fix(run_id)
