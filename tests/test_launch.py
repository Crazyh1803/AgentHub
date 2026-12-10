"""v0.4 L2: the project's Play menu. Nothing real is started."""
import os
from contextlib import closing

from app import launch, main
from app.db import connect
from conftest import FakeTool

UID = "ab" * 16      # project links name the uid (app/uid_paths.py)


def keys(found):
    return [(c.key, bool(c.problem)) for c in found]


def test_an_empty_folder_offers_nothing(tmp_path):
    assert launch.choices(tmp_path, 1, "godot.exe") == []


def test_a_web_game_opens_in_the_browser(tmp_path):
    (tmp_path / "index.html").write_text("hi", encoding="utf-8")
    (choice,) = launch.choices(tmp_path, UID, None)
    assert (choice.key, choice.url) == ("browser", f"/projects/{UID}/play/")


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
    found = launch.choices(tmp_path, UID, None)
    assert [c.key for c in found] == ["build:out/Game.exe", "build:build/web/index.html", "build:build/win/Other.exe"]
    assert found[1].url == f"/projects/{UID}/play/build/web/index.html"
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


# Android builds: menu choices that start an android_build tool task.

WRAPPER = "gradlew.bat" if os.name == "nt" else "gradlew"


def _wrap(base):
    """A Gradle wrapper as the hub checks it: the launcher and its jar."""
    (base / "gradle" / "wrapper").mkdir(parents=True, exist_ok=True)
    (base / "gradle" / "wrapper" / "gradle-wrapper.jar").write_bytes(b"jar")
    (base / "gradle" / "wrapper" / "gradle-wrapper.properties").write_text("", encoding="utf-8")
    (base / WRAPPER).write_text("", encoding="utf-8")


def _android(folder):
    (folder / "android").mkdir(parents=True, exist_ok=True)
    _wrap(folder / "android")


def test_an_android_project_offers_both_builds_only_with_the_tool(tmp_path):
    _android(tmp_path)
    assert launch.choices(tmp_path, 1, None) == []            # tool not loaded
    found = launch.choices(tmp_path, 1, None, android_tool=True, aab_problem="No signing file")
    assert keys(found) == [("android:debug", False), ("android:aab", True)]
    assert found[1].problem == "No signing file"
    assert launch.choices(tmp_path.parent, 1, None, android_tool=True) == []   # no wrapper


def test_an_android_choice_becomes_a_tool_task(tmp_path):
    task = launch.build_task("android:aab")
    assert (task["agent"], task["title"], task["type"]) == ("android_build", "Build signed AAB", "other")
    assert task["description"] == "kind=aab\ndir=android"
    assert launch.build_task("android:debug")["description"] == "kind=debug\ndir=android"
    assert launch.build_task("godot") is None
    assert launch.command(tmp_path, "android:debug", "godot.exe") is None    # never started directly


class FakeAndroid(FakeTool):
    """Stands in for android_build: records the parameters, signs nothing."""
    name = "android_build"
    problem = ""

    def signing_problem(self, workdir):
        return self.problem


def test_the_launch_route_starts_an_android_build_run(client, settings, monkeypatch, tmp_path):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("android_build:\n  can_drive: [hub]\n  run_timeout_minutes: 2\n", encoding="utf-8")
    monkeypatch.setattr(main, "CAPABILITIES_FILE", caps)
    android = FakeAndroid()
    android.problem = "No Android signing file"
    monkeypatch.setattr(main, "tools", {"android_build": android})
    monkeypatch.setattr(main, "tool_health", {"android_build": True})
    client.post("/projects", data={"name": "Seesaw", "type": "game"})
    _android(settings.projects_root / "Seesaw")

    page = client.get("/projects/1").text
    assert "Build debug APK" in page
    assert "Build</summary>" in page and "Play</summary>" not in page   # their own menu
    assert "Build signed AAB: No Android signing file" in page
    refused = client.post("/projects/1/launch", data={"key": "android:aab"})
    assert "can&#39;t be started now" in refused.text

    response = client.post("/projects/1/launch", data={"key": "android:debug"})
    assert response.headers["HX-Redirect"] == "/runs/1"
    with closing(connect(settings.db_path)) as conn:
        run = conn.execute("SELECT agent, command FROM runs").fetchone()
        task = conn.execute("SELECT title, description FROM tasks").fetchone()
    assert run["agent"] == "android_build"
    assert "kind=debug" in run["command"]
    assert (task["title"], task["description"]) == ("Build debug APK", "kind=debug\ndir=android")

    android.problem = ""                     # signing set up: the AAB item is a button
    response = client.post("/projects/1/launch", data={"key": "android:aab"})
    assert response.headers["HX-Redirect"] == "/runs/2"
    with closing(connect(settings.db_path)) as conn:
        run = conn.execute("SELECT agent, command FROM runs WHERE id = 2").fetchone()
    assert run["agent"] == "android_build"
    assert "kind=aab" in run["command"]


def test_a_recipe_named_android_build_offers_no_builds(client, settings, monkeypatch):
    monkeypatch.setattr(main, "tools", {"android_build": FakeTool()})   # no signing_problem()
    client.post("/projects", data={"name": "Seesaw", "type": "game"})
    _android(settings.projects_root / "Seesaw")
    assert "Build debug APK" not in client.get("/projects/1").text
    assert "can&#39;t be started now" in client.post("/projects/1/launch", data={"key": "android:debug"}).text


def test_the_real_tool_reports_signing_problems_for_the_menu(tmp_path, monkeypatch):
    from app.tools import android_build
    monkeypatch.setattr(android_build, "ROOT", tmp_path)
    monkeypatch.setattr(android_build, "SIGNING_WORKS", True)
    tool = android_build.AndroidBuild()
    tool.configure({"signing_file": "missing.yaml"})
    assert "No Android signing file" in tool.signing_problem(tmp_path)
    (tmp_path / "key.jks").write_text("x", encoding="utf-8")
    (tmp_path / "ok.yaml").write_text('default:\n  keystore: key.jks\n  store_password: "pw"\n  alias: up\n',
                                      encoding="utf-8")
    tool.configure({"signing_file": "ok.yaml"})
    assert tool.signing_problem(tmp_path) == ""


def test_a_flutter_app_counts_as_android(tmp_path):
    (tmp_path / "android").mkdir()
    (tmp_path / "pubspec.yaml").write_text("name: app\nflutter:\n", encoding="utf-8")
    assert launch.has_android(tmp_path)
    (tmp_path / "pubspec.yaml").write_text("name: a_dart_package\n", encoding="utf-8")
    assert not launch.has_android(tmp_path)


def test_the_version_line_and_set_form(client, settings, monkeypatch, tmp_path):
    from app import android_version
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("android_build:\n  can_drive: [hub]\n", encoding="utf-8")
    monkeypatch.setattr(main, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(main, "tools", {"android_build": FakeAndroid()})
    client.post("/projects", data={"name": "Seesaw", "type": "game"})
    folder = settings.projects_root / "Seesaw"
    _android(folder)
    gradle = folder / "android/app/build.gradle"
    gradle.parent.mkdir(parents=True)
    gradle.write_text("android {\n    defaultConfig {\n        versionCode 1\n        versionName '1.0'\n    }\n}\n",
                      encoding="utf-8")

    page = client.get("/projects/1").text
    assert "Android version 1.0 (code 1)" in page and "Set version" in page

    response = client.post("/projects/1/android-version", data={"code": "41", "name": "2.3"})
    assert "Saved." in response.text and "Android version 2.3 (code 41)" in response.text
    assert android_version.read(folder).code == 41

    bad = client.post("/projects/1/android-version", data={"code": "abc", "name": "2.3"})
    assert "whole number" in bad.text
    assert android_version.read(folder).code == 41


def test_set_version_is_refused_while_busy_or_without_a_version(client, settings, monkeypatch, tmp_path):
    from app import android_version
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("android_build:\n  can_drive: [hub]\n", encoding="utf-8")
    monkeypatch.setattr(main, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(main, "tools", {"android_build": FakeAndroid()})
    client.post("/projects", data={"name": "Seesaw", "type": "game"})
    folder = settings.projects_root / "Seesaw"
    _android(folder)

    assert "no Android version" in client.post("/projects/1/android-version", data={"code": "2", "name": "1"}).text

    gradle = folder / "android/app/build.gradle"
    gradle.parent.mkdir(parents=True)
    gradle.write_text("versionCode 1\nversionName '1.0'\n", encoding="utf-8")
    monkeypatch.setattr(main, "_busy", lambda conn, project_id: True)
    assert "Wait for the running task" in client.post("/projects/1/android-version",
                                                     data={"code": "2", "name": "1.1"}).text
    monkeypatch.setattr(main, "_busy", lambda conn, project_id: False)
    for name in ("1\\0", "1\x00", "${evil}"):
        refused = client.post("/projects/1/android-version", data={"code": "2", "name": name}).text
        assert "may only use letters, digits" in refused
    assert android_version.read(folder).code == 1


# A Gradle Android app at the top of the folder, as an agent may make it (Dan, 2026-12-10).

APP_GRADLE = "plugins {\n    alias(libs.plugins.android.application)\n}\n\nandroid {\n    namespace = \"x\"\n}\n"


def _top_level_android(folder, wrapper=False):
    (folder / "app").mkdir(parents=True, exist_ok=True)
    (folder / "settings.gradle.kts").write_text('include(":app")\n', encoding="utf-8")
    (folder / "app" / "build.gradle.kts").write_text(APP_GRADLE, encoding="utf-8")
    if wrapper:
        _wrap(folder)


def test_a_gradle_app_at_the_top_is_android_and_says_when_its_wrapper_is_missing(tmp_path):
    _top_level_android(tmp_path)
    assert launch.android_dir(tmp_path) == "."
    found = launch.choices(tmp_path, 1, None, android_tool=True, aab_problem="No signing file")
    assert keys(found) == [("android:wrapper", False), ("android:debug", True), ("android:aab", True)]
    assert found[1].problem.startswith(f"No Gradle wrapper ({WRAPPER}) at the top of the project")
    assert found[2].problem == found[1].problem                 # the wrapper first, then signing
    _wrap(tmp_path)
    found = launch.choices(tmp_path, 1, None, android_tool=True, aab_problem="No signing file")
    assert keys(found) == [("android:debug", False), ("android:aab", True)]
    assert launch.build_task("android:debug", ".")["description"] == "kind=debug\ndir=."


def test_an_android_folder_without_its_wrapper_shows_why(tmp_path):
    _top_level_android(tmp_path / "android")
    assert launch.android_dir(tmp_path) == "android"
    assert launch.choices(tmp_path, 1, None, android_tool=True)[1].problem.startswith(
        f"No Gradle wrapper ({WRAPPER}) in android/")


def test_a_gradle_project_that_is_not_android_offers_no_builds(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "settings.gradle.kts").write_text('include(":app")\n', encoding="utf-8")
    (tmp_path / "app" / "build.gradle.kts").write_text('plugins { application }\n', encoding="utf-8")
    assert launch.android_dir(tmp_path) is None
    assert launch.choices(tmp_path, 1, None, android_tool=True) == []


def test_the_launch_route_builds_a_top_level_app_with_dir_dot(client, settings, monkeypatch, tmp_path):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("android_build:\n  can_drive: [hub]\n  run_timeout_minutes: 2\n", encoding="utf-8")
    monkeypatch.setattr(main, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(main, "tools", {"android_build": FakeAndroid()})
    monkeypatch.setattr(main, "tool_health", {"android_build": True})
    client.post("/projects", data={"name": "Seesaw", "type": "game"})
    folder = settings.projects_root / "Seesaw"
    _top_level_android(folder)
    page = client.get("/projects/1").text
    assert "Build debug APK: No Gradle wrapper" in page
    assert "can&#39;t be started now" in client.post("/projects/1/launch", data={"key": "android:debug"}).text
    _wrap(folder)
    assert client.post("/projects/1/launch", data={"key": "android:debug"}).headers["HX-Redirect"] == "/runs/1"
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT description FROM tasks").fetchone()["description"] == "kind=debug\ndir=."


def test_a_buildable_top_level_app_beats_a_wrapperless_android_folder(tmp_path):
    _top_level_android(tmp_path / "android")
    _top_level_android(tmp_path, wrapper=True)
    assert launch.android_dir(tmp_path) == "."


def test_a_library_module_or_a_comment_is_not_an_app(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "settings.gradle.kts").write_text('include(":app")\n', encoding="utf-8")
    gradle = tmp_path / "app" / "build.gradle.kts"
    gradle.write_text('plugins { id("com.android.library") }\nandroid {\n}\n', encoding="utf-8")
    assert launch.android_dir(tmp_path) is None
    gradle.write_text('// id("com.android.application") later\nplugins { id("com.android.library") }\n',
                      encoding="utf-8")
    assert launch.android_dir(tmp_path) is None


class FakeAndroidWithVersion(FakeAndroid):
    gradle_version = "9.6.0"


def test_the_add_gradle_wrapper_button_makes_the_builds_work(client, settings, monkeypatch, tmp_path):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("android_build:\n  can_drive: [hub]\n  run_timeout_minutes: 2\n", encoding="utf-8")
    monkeypatch.setattr(main, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(main, "tools", {"android_build": FakeAndroidWithVersion()})
    monkeypatch.setattr(main, "tool_health", {"android_build": True})
    client.post("/projects", data={"name": "Seesaw", "type": "game"})
    folder = settings.projects_root / "Seesaw"
    _top_level_android(folder)
    page = client.get("/projects/1").text
    assert "Add Gradle wrapper (free, no agent)" in page and "/android/wrapper" in page
    response = client.post("/projects/1/android/wrapper")
    assert response.headers["HX-Refresh"] == "true"
    assert (folder / WRAPPER).is_file() and (folder / "gradle" / "wrapper" / "gradle-wrapper.jar").is_file()
    page = client.get("/projects/1").text
    assert "Add Gradle wrapper" not in page and "No Gradle wrapper" not in page
    assert "can't be added" in client.post("/projects/1/android/wrapper").text   # offered no more


def test_the_wrapper_button_is_refused_while_a_run_is_going(client, settings, monkeypatch, tmp_path):
    monkeypatch.setattr(main, "tools", {"android_build": FakeAndroidWithVersion()})
    monkeypatch.setattr(main, "tool_health", {"android_build": True})
    client.post("/projects", data={"name": "Seesaw", "type": "game"})
    folder = settings.projects_root / "Seesaw"
    _top_level_android(folder)
    monkeypatch.setattr(main, "_busy", lambda conn, project_id: True)
    assert "already has a run" in client.post("/projects/1/android/wrapper").text
    assert not (folder / WRAPPER).exists()


# T3 (Dan 2026-12-10): Android and Windows targets a project isn't set up for yet.

def _kind_folder(root, name, files):
    folder = root / name
    for rel, text in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def test_what_kind_of_app_a_project_is(tmp_path):
    cases = {
        "web": {"index.html": ""},
        "node": {"package.json": '{"devDependencies": {"vite": "5"}}'},
        "nested": {"src/web/index.html": ""},
        "cli": {"package.json": '{"bin": {"tool": "cli.js"}, "dependencies": {"yargs": "1"}}'},
        "dart": {"pubspec.yaml": "name: x\ndependencies:\n  path: any\n", "lib/x.dart": ""},
        "electron": {"package.json": '{"devDependencies": {"electron": "1"}}'},
        "godot": {"project.godot": ""},
        "flutter": {"pubspec.yaml": "name: x\nflutter:\n", "lib/main.dart": ""},
        "flutter-sdk": {"pubspec.yaml": "name: x\ndependencies:\n  flutter:\n    sdk: flutter\n",
                        "lib/main.dart": ""},
        "flutter-lib": {"pubspec.yaml": "name: x\nflutter:\n", "lib/x.dart": ""},
        "native-page": {"settings.gradle.kts": "", "index.html": "",
                        "app/build.gradle.kts": 'plugins { id("com.android.application") }'},
        "android": {"settings.gradle.kts": "", "app/build.gradle.kts": 'plugins { id("com.android.application") }'},
        "print": {"part.stl": ""},
    }
    kinds = {name: launch.app_kind(_kind_folder(tmp_path, name, files)) for name, files in cases.items()}
    assert kinds == {"web": "web", "node": "web", "nested": "web", "cli": None, "dart": None,
                     "flutter-sdk": "flutter", "flutter-lib": None, "native-page": "android",
                     "electron": "electron", "godot": "godot",
                     "flutter": "flutter", "android": "android", "print": None}


def test_a_web_app_shows_both_targets_as_not_set_up(tmp_path):
    folder = _kind_folder(tmp_path, "web", {"index.html": ""})
    found = launch.choices(folder, "u", None, android_tool=True, windows_tool=True)
    items = {c.key: c for c in found if launch.is_build(c.key)}
    assert list(items) == ["android:make", "windows:make"]
    assert items["android:make"].label == "Make it an Android app"
    assert "a web app, so Capacitor would wrap it" in items["android:make"].problem
    assert "a web app, so Electron would wrap it" in items["windows:make"].problem
    assert launch.choices(folder, "u", None) == [c for c in found if not launch.is_build(c.key)]  # no tools


def test_a_ready_target_shows_its_build_not_make_it(tmp_path):
    folder = _kind_folder(tmp_path, "both", {"index.html": ""})
    _android(folder)
    found = launch.choices(folder, "u", None, android_tool=True, windows_problem="", windows_tool=True)
    keys_found = [c.key for c in found if launch.is_build(c.key)]
    assert keys_found == ["android:debug", "android:aab", "windows:build"]


def test_a_native_android_app_or_a_print_gets_no_make_it(tmp_path):
    native = _kind_folder(tmp_path, "native", {"settings.gradle.kts": "",
                                                "app/build.gradle.kts": 'plugins { id("com.android.application") }'})
    assert "windows:make" not in [c.key for c in launch.choices(native, "u", None, android_tool=True,
                                                                windows_tool=True)]
    printed = _kind_folder(tmp_path, "print", {"part.stl": ""})
    assert launch.choices(printed, "u", None, android_tool=True, windows_tool=True) == []


def test_make_it_shows_on_the_page_and_cannot_be_started_yet(client, settings, monkeypatch):
    from app.tools.windows_build import WindowsBuild
    monkeypatch.setattr(main, "tools", {"android_build": FakeAndroid(), "windows_build": WindowsBuild()})
    client.post("/projects", data={"name": "Seesaw", "type": "website"})
    (settings.projects_root / "Seesaw" / "index.html").write_text("", encoding="utf-8")
    page = client.get("/projects/1").text
    assert "Build</summary>" in page
    assert "Make it an Android app: not set up yet" in page and "Make it a Windows app: not set up yet" in page
    for key in ("android:make", "windows:make"):
        assert "can&#39;t be started now" in client.post("/projects/1/launch", data={"key": key}).text


def test_a_godot_game_with_an_android_preset_is_not_told_to_add_one(tmp_path):
    folder = _kind_folder(tmp_path, "g", {"project.godot": ""})
    assert "android:make" in [c.key for c in launch.choices(folder, "u", None, android_tool=True)]
    (folder / "export_presets.cfg").write_text('[preset.0]\nname="Android"\nplatform = "Android"\n',
                                               encoding="utf-8")
    items = {c.key: c for c in launch.choices(folder, "u", None, android_tool=True)}
    assert "android:make" not in items
    assert "hub doesn't run Godot's Android export yet" in items["android:godot"].problem
