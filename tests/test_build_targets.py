"""T4 (Dan 2026-12-10): Make it an Android / Windows app."""

from datetime import datetime, timezone

import pytest

from app import build_targets, main
from app import engine
from app import core
from app.routes import make as make_routes
from app.adapters.base import make_result
from app.build_targets import Way, read_pick
from app.tools.windows_build import WindowsBuild

WAYS = [Way("electron", "Electron", "big", "Use Electron."), Way("tauri", "Tauri", "small", "Use Tauri.")]


def test_the_shipped_recipes_cover_every_kind_the_menu_offers():
    from app import launch
    for target, kinds in (("android", launch.ANDROID_WAY), ("windows", launch.WINDOWS_WAY)):
        for kind in kinds:
            assert build_targets.ways(target, kind), (target, kind)
    assert [w.id for w in build_targets.ways("windows", "web")] == ["electron", "tauri"]
    assert build_targets.ways("windows", "android") == [] and build_targets.ways("linux", "web") == []


def test_an_unreadable_recipe_file_offers_nothing(tmp_path):
    bad = tmp_path / "build_targets.yaml"
    bad.write_text("windows: [", encoding="utf-8")
    assert build_targets.ways("windows", "web", bad) == []
    bad.write_text("windows:\n  web:\n    x: {label: X}\n", encoding="utf-8")      # no brief
    assert build_targets.ways("windows", "web", bad) == []


@pytest.mark.parametrize("answer, way, reason", [
    ("tauri - it is a small offline page", "tauri", "it is a small offline page"),
    ("**Electron**: uses Node APIs\nmore text", "electron", "uses Node APIs"),
    ("`tauri` — tiny", "tauri", "tiny"),
    ("Sure! Here you go:\ntauri - x", "tauri", "x"),
    ("Waited 12 s for the GPU (comfyui was running).\n\nelectron - uses Node", "electron", "uses Node"),
])
def test_qwens_pick_is_read_from_its_first_line(answer, way, reason):
    pick = read_pick(answer, WAYS)
    assert (pick.way, pick.reason, pick.by_qwen) == (way, reason, True)


@pytest.mark.parametrize("answer", ["", "I think flutter - fast", "tauri"])
def test_an_unclear_answer_is_no_pick(answer):
    assert read_pick(answer, WAYS) is None


def test_the_question_names_the_ways_and_the_project(tmp_path):
    (tmp_path / "index.html").write_text("", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "package.json").write_text('{"dependencies": {"three": "1"}}', encoding="utf-8")
    text = build_targets.question("windows", "web", WAYS, tmp_path)
    assert "should also run on Windows" in text and "- tauri: Tauri. small" in text
    assert "index.html" in text and "node_modules" not in text and "dependencies: three" in text


def test_the_task_is_an_agent_task_with_the_ways_brief():
    form = build_targets.task("android", Way("capacitor", "Capacitor", "", "Wrap it."))
    assert form["title"] == "Make it an Android app (Capacitor)"
    assert form["description"].startswith("Wrap it.") and "Don't sign anything" in form["description"]
    assert (form["agent"], form["type"]) == ("auto", "code")


@pytest.fixture
def web_project(client, settings, monkeypatch):
    monkeypatch.setattr(core, "tools", {"windows_build": WindowsBuild()})
    client.post("/projects", data={"name": "Seesaw", "type": "website"})
    (settings.projects_root / "Seesaw" / "index.html").write_text("", encoding="utf-8")
    started = []

    def fake_start(background, project, form, **kwargs):
        started.append(form)
        return 9, {}
    monkeypatch.setattr(engine, "_start_task", fake_start)
    return started


def test_make_it_is_a_button_that_opens_the_confirm(client, web_project, monkeypatch):
    page = client.get("/projects/1").text
    assert "/make/windows/ask" in page and "Make it a Windows app&hellip;" in page
    monkeypatch.setattr(engine, "_qwen_up", lambda: False)
    panel = client.post("/projects/1/make/windows/ask").text
    assert "This uses agent tokens" in panel
    assert 'value="electron" checked' in panel and "Qwen isn&#39;t running" in panel


def test_qwens_pick_is_chosen_in_the_confirm(client, web_project, monkeypatch):
    asked = []
    monkeypatch.setattr(engine, "_qwen_up", lambda: True)
    monkeypatch.setattr(engine, "_ask_qwen", lambda brief, folder: asked.append(brief) or make_result(
        "ollama", datetime.now(timezone.utc), 0, "tauri - a small offline page", ""))
    panel = client.post("/projects/1/make/windows/ask").text
    assert "Qwen suggests <strong>Tauri</strong>: a small offline page" in panel
    assert 'value="tauri" checked' in panel and "Which way suits it best" in asked[0]


def test_confirming_starts_the_agent_task_and_nothing_else_does(client, web_project):
    response = client.post("/projects/1/make/windows", data={"way": "tauri"})
    assert response.headers["HX-Redirect"] == "/runs/9"
    assert web_project[0]["title"] == "Make it a Windows app (Tauri)"
    assert "can&#39;t be started now" in client.post("/projects/1/make/windows", data={"way": "nope"}).text
    assert "can&#39;t be" in client.post("/projects/1/make/android", data={"way": "capacitor"}).text  # no tool
    assert "can&#39;t be" in client.post("/projects/1/make/linux/ask").text
    assert "can&#39;t be started now" in client.post("/projects/1/launch", data={"key": "windows:make"}).text
    assert len(web_project) == 1


def test_a_recipe_file_that_is_not_a_mapping_offers_nothing(tmp_path):
    bad = tmp_path / "build_targets.yaml"
    for text in ("- windows\n", "just text\n", "windows: [web]\n"):
        bad.write_text(text, encoding="utf-8")
        assert build_targets.ways("windows", "web", bad) == []


def test_a_recipe_can_say_what_happens_after_it():
    godot = build_targets.ways("android", "godot")[0]
    assert "doesn't run Godot's Android export yet" in build_targets.task("android", godot)["description"]
    web = build_targets.ways("windows", "web")[0]
    assert build_targets.DONE in build_targets.task("windows", web)["description"]


def test_without_the_module_make_it_stays_greyed(client, web_project, monkeypatch):
    monkeypatch.setattr(make_routes, "build_targets", None)
    assert "/make/windows" not in client.get("/projects/1").text
    assert "can&#39;t be offered" in client.post("/projects/1/make/windows/ask").text


def test_asking_qwen_is_never_a_get(client, web_project):
    assert client.get("/projects/1/make/windows/ask").status_code == 405
