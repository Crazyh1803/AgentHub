"""The speed/quality setting (v0.4 step 6b)."""

import json

import pytest
from conftest import FakeAgent, FakeTool

from app import main, plans, quality
from app import core
from app.settings import ROOT

CONFIG = """\
# keep me
default: balanced
positions:
  fast:
    models: {claude_code: haiku}
    tools:
      faketool: {res: "512", size: "64"}
  balanced:
    tools:
      faketool: {res: "1024"}
  best:
    models: {claude_code: opus, codex: not-in-its-list}
    tools:
      faketool: {res: "1536"}
"""


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "quality.yaml"
    path.write_text(CONFIG, encoding="utf-8")
    return path


def test_tool_params_add_the_position_s_values_but_the_task_s_win(config):
    q = quality.load(config)
    assert q.tool_params("faketool", "prompt=x", "fast") == "prompt=x\nres=512\nsize=64"
    assert q.tool_params("faketool", "res=2048", "fast") == "res=2048\nsize=64"
    assert q.tool_params("faketool", "", "best") == "res=1536"
    assert q.tool_params("othertool", "a=1", "best") == "a=1"


def test_pick_and_model(config):
    q = quality.load(config)
    assert (q.pick(None), q.pick("best"), q.pick("silly")) == ("balanced", "best", "balanced")
    assert q.model("claude_code", "fast") == "haiku"
    assert q.model("claude_code", "balanced") is None


def test_save_default_is_local_and_refuses_unknown(config):
    quality.save_default("best", config)
    assert config.read_text(encoding="utf-8") == CONFIG
    assert quality.load(config).default == "best"
    assert quality.load(config).model("claude_code", "fast") == "haiku"     # positions still the shipped ones
    with pytest.raises(ValueError):
        quality.save_default("turbo", config)


def test_a_missing_or_broken_file_gives_balanced(tmp_path):
    assert quality.load(tmp_path / "nope.yaml").default == "balanced"
    bad = tmp_path / "bad.yaml"
    bad.write_text("default: turbo\npositions: [1]\n", encoding="utf-8")
    assert quality.load(bad).default == "balanced"


def test_the_shipped_file_loads():
    q = quality.load(ROOT / "config" / "quality.yaml")
    assert set(q.positions) == {"fast", "balanced", "best"}
    assert q.tool_params("mesh_finish", "", "best") == "tris=15000\ntex=2048\nvoxels=300"


# --- through the hub ----------------------------------------------------------------------

@pytest.fixture
def hub(client, monkeypatch, tmp_path, config):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("faketool:\n  can_drive: [hub]\nclaude_code:\n  models: [haiku, sonnet, opus]\n",
                    encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(core, "QUALITY_FILE", config)
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool()})
    monkeypatch.setattr(core, "tool_health", {"faketool": True})
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    client.post("/projects", data={"name": "Farm", "type": "game"})
    return client


def test_the_settings_picker_saves_the_default(hub, config):
    assert 'hx-post="/settings/quality"' in hub.get("/settings").text
    assert hub.post("/settings/quality", data={"position": "fast"}).status_code == 204
    assert quality.load(config).default == "fast"
    assert hub.post("/settings/quality", data={"position": "turbo"}).status_code == 400
    assert '<option value="fast" selected>fast</option>' in hub.get("/settings").text


def test_a_tool_task_gets_the_position_s_parameters(hub):
    data = {"title": "Render", "description": "x=1", "type": "other", "agent": "faketool", "quality": "best"}
    assert "res=1536" in hub.post("/projects/1/brief", data=data).text
    hub.post("/projects/1/tasks", data=data)
    page = hub.get("/runs/1").text
    assert "res=1536" in page               # the parameters the tool ran with
    log = next(core.settings.projects_root.glob("*/runs/1.md")).read_text(encoding="utf-8")
    assert "quality: best" in log


def test_an_agent_task_with_no_model_gets_the_position_s_model(hub):
    data = {"title": "Docs", "type": "docs", "agent": "claude_code", "quality": "fast"}
    assert "using <strong>haiku</strong>" in hub.post("/projects/1/brief", data=data).text
    data["model"] = "sonnet"
    assert "using <strong>sonnet</strong>" in hub.post("/projects/1/brief", data=data).text     # a pick wins


def test_a_plan_runs_at_its_own_quality(hub, settings, monkeypatch):
    class Planner(FakeAgent):
        def run(self, brief, workdir):
            result = super().run(brief, workdir)
            result.stdout = json.dumps([
                {"title": "Model", "worker": "faketool", "input": "x=1"},
                {"title": "Docs", "worker": "agent", "task_type": "docs"},
            ])
            return result
    monkeypatch.setattr(core, "adapters", {"claude_code": Planner(), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": False})
    plan_id = int(hub.post("/projects/1/plans", data={"description": "x"}).headers["HX-Redirect"].rsplit("/", 1)[1])
    page = hub.post(f"/projects/1/plans/{plan_id}/save", data={
        "quality": "best", "title_1": "Model", "worker_1": "faketool", "input_1": "x=1",
        "title_2": "Docs", "worker_2": "agent", "task_type_2": "docs"}).text
    assert "uses tokens: claude_code (opus)" in page
    hub.post(f"/projects/1/plans/{plan_id}/run")
    folder = next(settings.projects_root.glob("*"))
    plan = plans.read_plan(folder, plan_id, 1)
    assert plan["quality"] == "best"
    assert [s["status"] for s in plan["steps"]] == ["done", "done", "failed"]   # one agent: no independent reviewer
    tool_brief = (folder / "runs" / f"{plan['steps'][0]['run_id']}-brief.md").read_text(encoding="utf-8")
    assert tool_brief == "x=1\nres=1536"
    assert "quality: best" in (folder / "runs" / f"{plan['steps'][1]['run_id']}.md").read_text(encoding="utf-8")
