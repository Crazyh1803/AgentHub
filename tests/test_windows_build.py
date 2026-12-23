"""T2 (Dan 2026-12-10): Build Windows app with the project's own packager."""

import json
import os
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from app import launch
from app.tools import windows_build
from app.tools.base import EXIT_BAD_INPUT
from app.tools.windows_build import WindowsBuild, kind_of

BUILDER = "electron-builder.cmd" if os.name == "nt" else "electron-builder"


def _electron(folder, scripts=None, builder=True, installed=True):
    folder.mkdir(parents=True, exist_ok=True)
    dev = {"electron": "1.0.0", **({"electron-builder": "26"} if builder else {})}
    package = {"name": "x", "devDependencies": dev, "scripts": scripts or {}}
    (folder / "package.json").write_text(json.dumps(package), encoding="utf-8")
    if installed:
        (folder / "node_modules" / ".bin").mkdir(parents=True, exist_ok=True)
        if builder:
            (folder / "node_modules" / ".bin" / BUILDER).write_text("", encoding="utf-8")


def _godot(folder, export_path="build/win/game.exe", platform="Windows Desktop"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "project.godot").write_text("", encoding="utf-8")
    (folder / "export_presets.cfg").write_text(
        '[preset.0]\n\nname="Web"\nplatform="Web"\nexport_path="web/index.html"\n\n'
        f'[preset.1]\n\nname="Windows Desktop"\nplatform="{platform}"\nexport_path="{export_path}"\n\n'
        "[preset.1.options]\n\ncustom_template/debug=\"\"\n", encoding="utf-8")


@pytest.fixture
def runner(monkeypatch):
    runner = Mock(return_value=windows_build.make_result(
        "windows_build", datetime.now(timezone.utc), 0, "done\n", ""))
    monkeypatch.setattr(windows_build, "run_command", runner)
    return runner


def test_what_kind_of_windows_build_a_project_has(tmp_path):
    _electron(tmp_path / "e")
    _godot(tmp_path / "g")
    (tmp_path / "f" / "windows").mkdir(parents=True)
    (tmp_path / "f" / "lib").mkdir()
    (tmp_path / "f" / "lib" / "main.dart").write_text("", encoding="utf-8")
    (tmp_path / "f" / "pubspec.yaml").write_text("name: f\nflutter:\n  uses-material-design: true\n",
                                                  encoding="utf-8")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("", encoding="utf-8")
    _godot(tmp_path / "web-only-godot", platform="Web")
    assert [kind_of(tmp_path / n) for n in ("e", "g", "f", "web", "web-only-godot")] == [
        "electron", "godot", "flutter", None, None]


def test_an_electron_app_runs_its_own_windows_script_first(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(windows_build.shutil, "which", lambda name: f"C:/node/{name}.cmd")
    _electron(tmp_path, scripts={"start": "electron .", "dist:win": "electron-builder --win", "build": "x"})
    tool = WindowsBuild()
    assert tool.problem(tmp_path) == ""
    (tmp_path / "dist").mkdir()

    def made(*args, **kwargs):
        (tmp_path / "dist" / "App Setup 1.0.exe").write_bytes(b"MZ")
        return runner.return_value
    runner.side_effect = made
    result = tool.run("", tmp_path)
    program, args = runner.call_args.args[1:3]
    assert (program, args) == ("C:/node/npm.cmd", ["run", "dist:win"])
    assert result.exit_code == 0 and "Made dist/App Setup 1.0.exe" in result.stdout


def test_electron_builder_beats_a_generic_build_script_and_no_app_is_a_failure(tmp_path, runner):
    _electron(tmp_path, scripts={"build": "vite build"})
    (tmp_path / "electron-builder.yml").write_text('directories:\n  output: "Windows Releases"\n',
                                                   encoding="utf-8")
    result = WindowsBuild().run("", tmp_path)
    program, args = runner.call_args.args[1:3]
    assert program.endswith(BUILDER) and args == ["--win", "--publish", "never"]
    assert result.exit_code == 1
    assert "made no new Windows app in Windows Releases" in result.stderr


def test_a_generic_build_script_that_makes_no_app_fails(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(windows_build.shutil, "which", lambda name: f"C:/node/{name}.cmd")
    _electron(tmp_path, scripts={"build": "vite build"}, builder=False)
    (tmp_path / "electron-builder.yml").write_text("appId: x\n", encoding="utf-8")     # set up, via its config
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "old.exe").write_bytes(b"MZ")          # from an earlier build: not counted
    result = WindowsBuild().run("", tmp_path)
    assert runner.call_args.args[2] == ["run", "build"]
    assert result.exit_code == 1 and "Made" not in result.stdout


def test_an_unreadable_builder_config_is_a_menu_problem(tmp_path):
    _electron(tmp_path)
    (tmp_path / "electron-builder.yml").write_bytes(b"directories:\n  output: \xff\xfe\n")
    assert "electron-builder.yml can't be read" in WindowsBuild().problem(tmp_path)


def test_a_flutter_build_reports_the_runner_exe_not_a_helper(tmp_path, runner, monkeypatch):
    (tmp_path / "windows").mkdir()
    (tmp_path / "pubspec.yaml").write_text("name: f\nflutter:\n", encoding="utf-8")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "main.dart").write_text("", encoding="utf-8")
    monkeypatch.setattr(windows_build.shutil, "which", lambda name: "C:/flutter/bin/flutter.bat")

    def made(*args, **kwargs):
        release = tmp_path / "build" / "windows" / "arm64" / "runner" / "Release"     # an ARM64 PC
        release.mkdir(parents=True)
        (release / "f.exe").write_bytes(b"MZ")
        probe = tmp_path / "build" / "windows" / "x64" / "CMakeFiles" / "3.29" / "CompilerIdC"
        probe.mkdir(parents=True)
        (probe / "CompilerIdC.exe").write_bytes(b"MZ")
        return runner.return_value
    runner.side_effect = made
    result = WindowsBuild().run("", tmp_path)
    assert runner.call_args.args[2] == ["build", "windows", "--release"]
    assert "Made build/windows/arm64/runner/Release/f.exe" in result.stdout


def test_an_electron_app_that_is_not_installed_says_so_and_runs_nothing(tmp_path, runner):
    _electron(tmp_path, installed=False)
    assert "npm install" in WindowsBuild().problem(tmp_path)
    result = WindowsBuild().run("", tmp_path)
    assert result.exit_code == EXIT_BAD_INPUT and not runner.called


def test_a_godot_game_exports_its_windows_preset_inside_the_project(tmp_path, runner, monkeypatch):
    _godot(tmp_path)
    tool = WindowsBuild()
    tool.godot = str(tmp_path / "godot.exe")
    (tmp_path / "godot.exe").write_bytes(b"")
    assert tool.problem(tmp_path) == "" and not (tmp_path / "build").exists()   # the menu writes nothing
    tool.run("", tmp_path)
    program, args = runner.call_args.args[1:3]
    assert program == tool.godot
    assert args[:5] == ["--headless", "--path", str(tmp_path.resolve()), "--export-release", "Windows Desktop"]
    assert args[5] == str(tmp_path.resolve() / "build" / "win" / "game.exe")


@pytest.mark.parametrize("export_path, problem", [
    ("", "has no export path"), ("../outside.exe", "outside the project"),
])
def test_a_godot_preset_that_cannot_be_used_says_why(tmp_path, export_path, problem):
    _godot(tmp_path, export_path=export_path)
    tool = WindowsBuild()
    tool.godot = str(tmp_path / "godot.exe")
    (tmp_path / "godot.exe").write_bytes(b"")
    assert problem in tool.problem(tmp_path)


def test_a_project_with_no_windows_build_gets_no_menu_item(tmp_path):
    assert WindowsBuild().problem(tmp_path) is None
    assert launch.choices(tmp_path, "u", None, windows_problem=None) == []
    found = launch.choices(tmp_path, "u", None, windows_problem="run npm install first")
    assert [(c.key, c.label, c.problem) for c in found] == [
        ("windows:build", "Build Windows app", "run npm install first")]
    assert launch.is_build("windows:build")
    task = launch.windows_task("electron")
    assert (task["agent"], task["title"], task["description"]) == (
        "windows_build", "Build Windows app", "kind=electron")


def test_the_launch_route_starts_a_windows_build_run(client, settings, monkeypatch, tmp_path):
    from contextlib import closing
    from app import main
    from app import core
    from app.db import connect
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("windows_build:\n  can_drive: [hub]\n  run_timeout_minutes: 2\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    tool = WindowsBuild()
    monkeypatch.setattr(tool, "run", lambda text, workdir: windows_build.make_result(
        "windows_build", datetime.now(timezone.utc), 0, "", ""))
    monkeypatch.setattr(core, "tools", {"windows_build": tool})
    monkeypatch.setattr(core, "tool_health", {"windows_build": True})
    client.post("/projects", data={"name": "Seesaw", "type": "utility"})
    folder = settings.projects_root / "Seesaw"
    _electron(folder, installed=False)
    assert "Build Windows app: The project&#39;s packages" in client.get("/projects/1").text
    assert "can&#39;t be started now" in client.post("/projects/1/launch", data={"key": "windows:build"}).text
    _electron(folder)
    response = client.post("/projects/1/launch", data={"key": "windows:build"})
    assert response.headers["HX-Redirect"] == "/runs/1"
    with closing(connect(settings.db_path)) as conn:
        task = conn.execute("SELECT title, description FROM tasks").fetchone()
        run = conn.execute("SELECT agent FROM runs").fetchone()
    assert (task["title"], task["description"], run["agent"]) == ("Build Windows app", "kind=electron",
                                                                 "windows_build")


def test_a_zipped_web_build_is_not_a_windows_app(tmp_path, runner, monkeypatch):
    import zipfile
    monkeypatch.setattr(windows_build.shutil, "which", lambda name: f"C:/node/{name}.cmd")
    _electron(tmp_path, scripts={"build": "zip web"}, builder=False)
    (tmp_path / "electron-builder.yml").write_text("appId: x\n", encoding="utf-8")
    (tmp_path / "dist").mkdir()

    def made(*args, **kwargs):
        with zipfile.ZipFile(tmp_path / "dist" / "web.zip", "w") as archive:
            archive.writestr("index.html", "")
        return runner.return_value
    runner.side_effect = made
    assert WindowsBuild().run("", tmp_path).exit_code == 1


def test_a_godot_export_with_brackets_in_its_name_is_found(tmp_path, runner):
    _godot(tmp_path, export_path="build/Game [Demo].exe")
    tool = WindowsBuild()
    tool.godot = str(tmp_path / "godot.exe")
    (tmp_path / "godot.exe").write_bytes(b"")

    def made(*args, **kwargs):
        (tmp_path / "build" / "Game [Demo].exe").write_bytes(b"MZ")
        return runner.return_value
    runner.side_effect = made
    result = tool.run("", tmp_path)
    assert result.exit_code == 0 and "Made build/Game [Demo].exe" in result.stdout


def test_an_electron_app_with_no_windows_build_is_one_to_make(tmp_path):
    _electron(tmp_path, scripts={"start": "electron ."}, builder=False)
    assert kind_of(tmp_path) is None and WindowsBuild().problem(tmp_path) is None
    found = launch.choices(tmp_path, "u", None, windows_problem=None, windows_tool=True)
    assert [c.key for c in found if launch.is_build(c.key)] == ["windows:make"]


def test_a_tauri_app_builds_its_bundle(tmp_path, runner):
    (tmp_path / "src-tauri").mkdir()
    (tmp_path / "src-tauri" / "tauri.conf.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"devDependencies": {"@tauri-apps/cli": "2"}}', encoding="utf-8")
    cli = tmp_path / "node_modules" / ".bin" / ("tauri.cmd" if os.name == "nt" else "tauri")
    cli.parent.mkdir(parents=True)
    cli.write_text("", encoding="utf-8")
    assert kind_of(tmp_path) == "tauri" and WindowsBuild().problem(tmp_path) == ""
    bundle = tmp_path / "src-tauri" / "target" / "release" / "bundle" / "nsis"

    def made(*args, **kwargs):
        bundle.mkdir(parents=True)
        (bundle / "App_1.0_x64-setup.exe").write_bytes(b"MZ")
        return runner.return_value
    runner.side_effect = made
    result = WindowsBuild().run("", tmp_path)
    assert runner.call_args.args[2] == ["build"]
    assert "Made src-tauri/target/release/bundle/nsis/App_1.0_x64-setup.exe" in result.stdout


def test_a_dist_script_that_packages_keeps_its_build_button(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(windows_build.shutil, "which", lambda name: f"C:/node/{name}.cmd")
    _electron(tmp_path, scripts={"dist": "electron-forge make"}, builder=False)
    assert kind_of(tmp_path) == "electron" and WindowsBuild().problem(tmp_path) == ""
    WindowsBuild().run("", tmp_path)
    assert runner.call_args.args[2] == ["run", "dist"]


def test_a_tauri_build_win_script_for_a_target_triple_is_found(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(windows_build.shutil, "which", lambda name: f"C:/node/{name}.cmd")
    (tmp_path / "src-tauri").mkdir()
    (tmp_path / "src-tauri" / "tauri.conf.json").write_text("{}", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"scripts": {"build:win": "tauri build"}}', encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    bundle = tmp_path / "src-tauri" / "target" / "x86_64-pc-windows-msvc" / "release" / "bundle" / "msi"

    def made(*args, **kwargs):
        bundle.mkdir(parents=True)
        (bundle / "App_1.0_x64.msi").write_bytes(b"x")
        return runner.return_value
    runner.side_effect = made
    result = WindowsBuild().run("", tmp_path)
    assert runner.call_args.args[2] == ["run", "build:win"]
    assert "x86_64-pc-windows-msvc/release/bundle/msi/App_1.0_x64.msi" in result.stdout


def test_the_packaging_script_that_shows_the_button_is_the_one_run(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(windows_build.shutil, "which", lambda name: f"C:/node/{name}.cmd")
    _electron(tmp_path, scripts={"dist": "vite build", "build": "electron-builder --win"}, builder=False)
    assert kind_of(tmp_path) == "electron"
    WindowsBuild().run("", tmp_path)
    assert runner.call_args.args[2] == ["run", "build"]


def test_an_electron_forge_build_is_found_in_out_make(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(windows_build.shutil, "which", lambda name: f"C:/node/{name}.cmd")
    _electron(tmp_path, scripts={"make": "x", "dist": "electron-forge make"}, builder=False)
    squirrel = tmp_path / "out" / "make" / "squirrel.windows" / "x64"

    def made(*args, **kwargs):
        squirrel.mkdir(parents=True)
        (squirrel / "App-1.0 Setup.exe").write_bytes(b"MZ")
        return runner.return_value
    runner.side_effect = made
    result = WindowsBuild().run("", tmp_path)
    assert result.exit_code == 0
    assert "Made out/make/squirrel.windows/x64/App-1.0 Setup.exe" in result.stdout


def test_forge_as_a_step_before_electron_builder_looks_in_dist(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(windows_build.shutil, "which", lambda name: f"C:/node/{name}.cmd")
    _electron(tmp_path, scripts={"dist": "electron-forge package && electron-builder --win"}, builder=False)
    (tmp_path / "dist").mkdir()

    def made(*args, **kwargs):
        (tmp_path / "dist" / "App Setup.exe").write_bytes(b"MZ")
        return runner.return_value
    runner.side_effect = made
    assert WindowsBuild().run("", tmp_path).exit_code == 0


def test_a_forge_out_dir_from_package_json_is_used_and_kept_inside(tmp_path, runner, monkeypatch):
    monkeypatch.setattr(windows_build.shutil, "which", lambda name: f"C:/node/{name}.cmd")
    _electron(tmp_path, scripts={"dist": "electron-forge make"}, builder=False)
    package = json.loads((tmp_path / "package.json").read_text(encoding="utf-8"))
    package["config"] = {"forge": {"outDir": "release"}}
    (tmp_path / "package.json").write_text(json.dumps(package), encoding="utf-8")
    wix = tmp_path / "release" / "make" / "wix" / "x64"

    def made(*args, **kwargs):
        wix.mkdir(parents=True)
        (wix / "App.msi").write_bytes(b"x")
        return runner.return_value
    runner.side_effect = made
    assert "Made release/make/wix/x64/App.msi" in WindowsBuild().run("", tmp_path).stdout
    package["config"] = {"forge": {"outDir": "../elsewhere"}}
    (tmp_path / "package.json").write_text(json.dumps(package), encoding="utf-8")
    assert "outside the project" in WindowsBuild().problem(tmp_path)
