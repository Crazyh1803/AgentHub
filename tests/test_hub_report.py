"""M5: a failure that is the hub's own goes to Hub Maintenance, written up, never sent by itself."""

from contextlib import closing

import pytest
from test_hub_project import hub_client, hub_repo  # noqa: F401 (fixtures)

from app import hub_report, main
from app.routes import planning as planning_routes
from app import engine
from app.db import connect, save_texts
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
        conn.execute("UPDATE runs SET finished_at = '2026-12-13T10:00:00', exit_code = ?, "
                     "command = ?, duration_s = 1.0 WHERE id = ?", (exit_code, command, run_id))
        save_texts(conn, run_id, stdout="", stderr=stderr)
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
    monkeypatch.setattr(engine, "_is_tool", lambda run: True)
    monkeypatch.setattr(engine, "_saved_params", lambda run: "")
    monkeypatch.setattr(planning_routes.fixretry, "load_config", lambda: planning_routes.fixretry.Config(auto=True, max_attempts=2))
    monkeypatch.setattr(engine, "fix_run", lambda *a: pytest.fail("sent to the project's agent"))
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
    assert "report it to Hub Maintenance" in engine._fix_why_not(run, True)
    engine._auto_fix(run_id)


class Raising:
    """A hub tool with a bug: it raises instead of returning a result."""
    name = "android_build"

    def run(self, brief, workdir):
        raise KeyError("sdk")


def test_a_tool_that_raises_is_a_finished_hub_failure_with_its_traceback(hub_client, settings):
    from app.runs import EXIT_HUB_ERROR, execute_run
    with closing(connect(settings.db_path)) as conn:
        folder = create_project(conn, settings.projects_root, load_types(ROOT / "types")["utility"], "Tool")
        project_id = conn.execute("SELECT id FROM projects WHERE name = 'Tool'").fetchone()[0]
        task_id = create_task(conn, project_id, "Build it", "", "code", "auto")
        run_id = start_run(conn, task_id, "android_build")
    execute_run(settings.db_path, run_id, Raising(), "", folder)
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
        status = conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()[0]
    assert run["finished_at"] is not None and run["exit_code"] == EXIT_HUB_ERROR and status != "running"
    assert "Traceback (most recent call last)" in run["stderr"] and "KeyError" in run["stderr"]
    assert "Report to Hub Maintenance" in hub_client.get(f"/runs/{run_id}").text


class FailsThenHubFails:
    name = "android_build"

    def run(self, brief, workdir):
        from datetime import datetime, timezone

        from app.adapters.base import RunResult
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1.0,
                         exit_code=1, stdout="BUILD FAILED", stderr="")


def test_a_hub_failure_after_a_failed_tool_reads_as_the_hubs(hub_client, settings, monkeypatch):
    from app import runs
    from app.runs import EXIT_HUB_ERROR, execute_run

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(runs, "_update_state", broken)
    with closing(connect(settings.db_path)) as conn:
        folder = create_project(conn, settings.projects_root, load_types(ROOT / "types")["utility"], "Tool")
        project_id = conn.execute("SELECT id FROM projects WHERE name = 'Tool'").fetchone()[0]
        run_id = start_run(conn, create_task(conn, project_id, "Build it", "", "code", "auto"), "android_build")
    execute_run(settings.db_path, run_id, FailsThenHubFails(), "", folder)
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, run_id)
    assert run["exit_code"] == EXIT_HUB_ERROR
    assert "Hub error (the run itself exited 1): disk full" in run["stderr"]
    assert hub_report.is_hub_side(run)


def test_a_hub_path_quoted_after_a_project_traceback_is_not_a_hub_frame():
    text = PROJECT_TRACEBACK + f'note: see File "{ROOT / "app" / "main.py"}", line 3 for the setting\n'
    assert not hub_report.is_hub_side(fake_run(stderr=text))


@pytest.mark.parametrize("path, expected", [
    (ROOT / "app" / ".." / "app" / "runs.py", True),
    (ROOT / "app" / ".." / "tests" / "conftest.py", False),
    (ROOT / "application" / "x.py", False),
])
def test_frame_paths_are_normalized(path, expected):
    text = f'Traceback (most recent call last):\n  File "{path}", line 1, in f\nValueError: x\n'
    assert hub_report.is_hub_side(fake_run(stderr=text)) is expected


def test_secrets_in_options_and_long_blocks_are_hidden():
    pem = "-----BEGIN PRIVATE KEY-----\n" + "\n".join(f"KEYLINE{n:03d}" for n in range(200)) + \
          "\n-----END PRIVATE KEY-----\n"
    run = fake_run(exit_code=125, command='apksigner --ks-pass pass:abc --password "short secret" app.apk',
                   stdout=pem + "done\n")
    text = hub_report.description(run)
    assert "short secret" not in text and "pass:abc" not in text
    assert "KEYLINE" not in text                   # the block began above the last 80 lines


def test_an_out_of_range_report_id_is_ignored(hub_client, settings):
    with closing(connect(settings.db_path)) as conn:
        hub = conn.execute("SELECT uid FROM projects WHERE type = 'hub'").fetchone()[0]
    for value in (2**63, 2**70, -1, 0):
        answer = hub_client.get(f"/projects/{hub}?report={value}")
        assert answer.status_code == 200 and "Hub error: run" not in answer.text


def test_dashed_and_equals_signed_passwords_are_hidden_in_the_report():
    run = fake_run(exit_code=125, command="apksigner sign --ks-pass=pass:abc123 app.apk",
                   stderr="keytool -storepass -mysecret -keypass -other\n")
    text = hub_report.description(run)
    assert "abc123" not in text and "-mysecret" not in text and "-other" not in text


def test_a_quoted_traceback_in_a_diagnostic_is_not_a_hub_frame():
    quoted = (PROJECT_TRACEBACK
              + "log: earlier we saw Traceback (most recent call last):\n"
              + f'    File "{ROOT / "app" / "main.py"}", line 3, in f\n')
    assert not hub_report.is_hub_side(fake_run(stderr=quoted))
    real = f'Hub error: Traceback (most recent call last):\n  File "{ROOT / "app" / "runs.py"}", line 9, in g\nKeyError: 1\n'
    assert hub_report.is_hub_side(fake_run(stderr=real))


def test_a_failed_final_commit_rewrites_the_run_report_and_state(hub_client, settings, monkeypatch):
    from app import runs
    from app.runs import EXIT_HUB_ERROR, RunError, execute_run
    real_commit = runs._commit

    def commit(git, folder, message):
        if message.startswith("hub: run "):
            raise RunError("commit refused")
        return real_commit(git, folder, message)

    monkeypatch.setattr(runs, "_commit", commit)
    with closing(connect(settings.db_path)) as conn:
        folder = create_project(conn, settings.projects_root, load_types(ROOT / "types")["utility"], "Tool")
        project_id = conn.execute("SELECT id FROM projects WHERE name = 'Tool'").fetchone()[0]
        run_id = start_run(conn, create_task(conn, project_id, "Build it", "", "code", "auto"), "android_build")
    execute_run(settings.db_path, run_id, FailsThenHubFails(), "", folder)
    report = (folder / "runs" / f"{run_id}.md").read_text(encoding="utf-8")
    assert f"Exit code: {EXIT_HUB_ERROR}" in report and "commit refused" in report
    assert f"Exit code: 1\n" not in report            # not the tool's own code any more


def test_a_hub_side_plan_step_is_never_fixed_by_the_projects_agent(hub_client, settings, monkeypatch):
    run_id, _ = failed_run(settings, exit_code=1, stderr=HUB_TRACEBACK)
    monkeypatch.setattr(engine, "_is_tool", lambda run: True)
    monkeypatch.setattr(engine, "_saved_params", lambda run: "")
    monkeypatch.setattr(planning_routes.fixretry, "load_config", lambda: planning_routes.fixretry.Config(auto=True, max_attempts=2))
    monkeypatch.setattr(engine, "_start_task", lambda *a, **k: pytest.fail("sent to the project's agent"))
    with closing(connect(settings.db_path)) as conn:
        project = conn.execute("SELECT * FROM projects WHERE name = 'Tool'").fetchone()
    assert planning_routes._fix_plan_step(project, run_id, lambda: True, False) == (None, [])
