from contextlib import closing

import pytest
from conftest import FakeTool

from app import main, pipeline
from app import core
from app.db import connect, init_db
from app.projects import create_project, load_types
from app.runs import followed_by, get_run, list_runs
from app.settings import ROOT

TYPES = load_types(ROOT / "types")


class Model(FakeTool):
    name = "openscad"


class Slicer(FakeTool):
    name = "creality_print"


class BrokenSlicer(Slicer):
    script = "import sys; print('slicing failed'); sys.exit(3)"


def test_steps_are_ready_missing_or_blocked():
    tools = {"openscad": Model(), "creality_print": Slicer()}
    steps = pipeline.load_steps(
        TYPES["3d-print"], tools, {"openscad": True, "creality_print": False}, lambda tool: ["hub"])

    assert [(s.tool, s.state) for s in steps] == [
        ("openscad", "ready"), ("creality_print", "blocked"), ("printer", "missing")]
    assert "unavailable" in steps[1].reason
    assert steps[0].note == "scad/*.scad -> stl/"


def test_a_type_without_a_pipeline_has_no_steps():
    assert pipeline.load_steps(TYPES["game"], {}, {}, lambda tool: []) == []


@pytest.fixture
def conn(settings, git_identity):
    settings.projects_root.mkdir()
    with closing(connect(settings.db_path)) as conn:
        init_db(conn)
        yield conn


def run_all(conn, settings, folder, tools, steps):
    first = pipeline.start(conn, 1, "Bracket", steps)
    assert pipeline.is_active(1)
    pipeline.finish(settings.db_path, 1, folder, "Bracket", steps, first,
                    lambda name: tools[name], lambda: None)
    assert not pipeline.is_active(1)
    return first


def test_each_step_is_a_tool_run_following_the_one_before(conn, settings):
    folder = create_project(conn, settings.projects_root, TYPES["3d-print"], "Bracket")
    tools = {"openscad": Model(), "creality_print": Slicer()}

    first = run_all(conn, settings, folder, tools, [("openscad", "width=50"), ("creality_print", "")])

    runs = list_runs(conn, 1)
    assert len(runs) == 2
    second = followed_by(conn, first)[0]["id"]
    assert get_run(conn, second)["follows_run_id"] == first
    assert get_run(conn, first)["title"] == "Bracket: step 1 of 2, openscad"
    assert get_run(conn, second)["agent"] == "creality_print"
    assert all(run["exit_code"] == 0 for run in runs)


def test_the_pipeline_stops_at_the_first_failure(conn, settings):
    folder = create_project(conn, settings.projects_root, TYPES["3d-print"], "Bracket")
    tools = {"openscad": Model(), "creality_print": BrokenSlicer(), "third": Model()}

    first = run_all(conn, settings, folder, tools,
                    [("openscad", ""), ("creality_print", ""), ("third", "")])

    runs = list_runs(conn, 1)
    assert len(runs) == 2                       # the third step never started
    second = followed_by(conn, first)[0]["id"]
    assert get_run(conn, second)["exit_code"] == 3
    assert followed_by(conn, second) == []


def test_the_project_is_free_again_even_if_a_step_crashes(conn, settings):
    folder = create_project(conn, settings.projects_root, TYPES["3d-print"], "Bracket")
    first = pipeline.start(conn, 1, "Bracket", [("openscad", "")])

    def explode(name):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        pipeline.finish(settings.db_path, 1, folder, "Bracket", [("openscad", "")], first, explode, lambda: None)
    assert not pipeline.is_active(1)


# The pipeline from the project page.

@pytest.fixture
def print_project(client, monkeypatch, tmp_path):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("openscad:\n  can_drive: [hub]\ncreality_print:\n  can_drive: [hub]\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(core, "tools", {"openscad": Model(), "creality_print": Slicer()})
    monkeypatch.setattr(core, "tool_health", {"openscad": True, "creality_print": True})
    client.post("/projects", data={"name": "Bracket", "type": "3d-print"})
    return caps


def test_a_print_project_shows_the_pipeline_and_others_do_not(client, print_project):
    page = client.get("/projects/1").text
    assert "Run pipeline" in page
    assert 'name="params_openscad"' in page
    assert "Not built yet: skipped." in page        # printer

    client.post("/projects", data={"name": "Game", "type": "game"})
    assert "Run pipeline" not in client.get("/projects/2").text


def test_running_the_pipeline_from_the_page(client, print_project, settings):
    response = client.post("/projects/1/pipeline", data={
        "title": "Wider", "params_openscad": "width=50", "params_creality_print": ""})
    assert response.headers["HX-Redirect"] == "/runs/1"

    # TestClient finishes the background pipeline before it returns.
    first = client.get("/runs/1").text
    assert "Wider: step 1 of 2, openscad" in first
    assert 'href="/runs/2"' in first                 # the next step is linked
    assert 'hx-get="/runs/1/status"' not in first   # finished: no more polling
    second = client.get("/runs/2").text
    assert "done" in second
    assert "step 2 of 2 of the pipeline" in (
        next(settings.projects_root.glob("*/runs/2.md")).read_text(encoding="utf-8"))


def test_the_pipeline_is_refused_when_a_step_cannot_run(client, print_project, monkeypatch):
    monkeypatch.setattr(core, "tool_health", {"openscad": True, "creality_print": False})
    response = client.post("/projects/1/pipeline", data={"title": "Wider"})
    assert "HX-Redirect" not in response.headers
    assert "creality_print:" in response.text and "unavailable" in response.text
    assert client.get("/runs/1").status_code == 404


def test_bad_step_parameters_are_refused_before_anything_runs(client, print_project):
    response = client.post("/projects/1/pipeline", data={"params_creality_print": "not a parameter"})
    assert "creality_print: Line 1 is not name=value" in response.text
    assert client.get("/runs/1").status_code == 404


def test_a_task_cannot_start_while_a_pipeline_is_between_steps(client, print_project, monkeypatch):
    monkeypatch.setattr(pipeline, "_active", {1})
    task = client.post("/projects/1/tasks", data={"title": "Sneak in", "type": "code"})
    assert "already has a run in progress" in task.text
    again = client.post("/projects/1/pipeline", data={})
    assert "already has a run in progress" in again.text
