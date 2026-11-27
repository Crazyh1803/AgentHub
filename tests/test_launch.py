"""v0.4 L2: the project's Play menu. Nothing real is started."""
from app import launch, main


def keys(found):
    return [(c.key, bool(c.problem)) for c in found]


def test_an_empty_folder_offers_nothing(tmp_path):
    assert launch.choices(tmp_path, 1, "godot.exe") == []


def test_a_web_game_opens_in_the_browser(tmp_path):
    (tmp_path / "index.html").write_text("hi", encoding="utf-8")
    (choice,) = launch.choices(tmp_path, 3, None)
    assert (choice.key, choice.url) == ("browser", "/projects/3/play/")


def test_a_godot_project_runs_in_godot_or_its_editor(tmp_path):
    (tmp_path / "project.godot").write_text("", encoding="utf-8")
    assert keys(launch.choices(tmp_path, 1, "C:/godot.exe")) == [("godot", False), ("godot_editor", False)]
    assert launch.command(tmp_path, "godot", "C:/godot.exe") == ["C:/godot.exe", "--path", str(tmp_path)]
    assert launch.command(tmp_path, "godot_editor", "C:/godot.exe") == ["C:/godot.exe", "-e", "--path", str(tmp_path)]


def test_without_godot_the_menu_says_how_to_fix_it(tmp_path):
    (tmp_path / "project.godot").write_text("", encoding="utf-8")
    found = launch.choices(tmp_path, 1, None)
    assert keys(found) == [("godot", True), ("godot_editor", True)]
    assert "godot.executable" in found[0].problem
    assert launch.command(tmp_path, "godot", None) is None


def test_builds_come_from_export_presets_and_the_build_folder(tmp_path):
    (tmp_path / "export_presets.cfg").write_text(
        '[preset.0]\nexport_path="out/Game.exe"\n[preset.1]\nexport_path="build/web/index.html"\n'
        '[preset.2]\nexport_path="build/android/Game.apk"\n[preset.3]\nexport_path="../outside.exe"\n',
        encoding="utf-8")
    for rel in ("out/Game.exe", "build/web/index.html", "build/android/Game.apk", "build/win/Other.exe"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x", encoding="utf-8")
    (tmp_path.parent / "outside.exe").write_text("x", encoding="utf-8")
    found = launch.choices(tmp_path, 1, None)
    assert [c.key for c in found] == ["build:out/Game.exe", "build:build/web/index.html", "build:build/win/Other.exe"]
    assert found[1].url == "/projects/1/play/build/web/index.html"
    assert launch.command(tmp_path, "build:out/Game.exe", None) == [str(tmp_path.resolve() / "out/Game.exe")]
    assert launch.command(tmp_path, "build:../outside.exe", None) is None
    assert launch.command(tmp_path, "build:build/web/index.html", None) is None    # a link, not a program


def test_godot_program_uses_the_configured_path_only_if_it_exists(tmp_path):
    exe = tmp_path / "Godot.exe"
    caps = tmp_path / "capabilities.yaml"
    caps.write_text(f"godot:\n  executable: {exe.as_posix()}\n", encoding="utf-8")
    assert launch.godot_program(caps) is None
    exe.write_text("x", encoding="utf-8")
    assert launch.godot_program(caps) == str(exe)


def test_the_launch_route_starts_only_what_the_menu_offers(client, settings, monkeypatch, tmp_path):
    exe = tmp_path / "Godot.exe"
    exe.write_text("x", encoding="utf-8")
    caps = tmp_path / "capabilities.yaml"
    caps.write_text(f"godot:\n  executable: {exe.as_posix()}\n", encoding="utf-8")
    monkeypatch.setattr(main, "CAPABILITIES_FILE", caps)
    started = []
    monkeypatch.setattr(launch, "start", lambda args, cwd: started.append((args, cwd)))
    client.post("/projects", data={"name": "Sloth", "type": "game"})
    folder = settings.projects_root / "Sloth"
    (folder / "project.godot").write_text("", encoding="utf-8")

    page = client.get("/projects/1").text
    assert "Run in Godot" in page and "Open in the Godot editor" in page
    response = client.post("/projects/1/launch", data={"key": "godot_editor"})
    assert "Started: Open in the Godot editor" in response.text
    assert started == [([str(exe), "-e", "--path", str(folder)], folder)]

    for key in ("build:../../evil.exe", "browser", "nonsense"):
        assert "can&#39;t be started now" in client.post("/projects/1/launch", data={"key": key}).text
    assert len(started) == 1
