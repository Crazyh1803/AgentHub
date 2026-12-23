"""The project's Play menu (v0.4 L2): what can be opened, and starting it.

The hub looks in the project folder for:
- `index.html` at the top: opened in the browser through the Play route
  (app/play.py)
- `project.godot`: run in Godot, or open in the Godot editor
- exported builds: the `export_path`s in `export_presets.cfg` that exist,
  plus any `.exe` or `index.html` under `build/`
- an Android app: a Gradle project in `android/` or at the top of the folder
  (settings.gradle(.kts) and an app/ module on the Android plugin), or a
  Flutter app: Build debug APK and Build signed AAB, which the hub runs as an
  `android_build` tool task, not here. Without its Gradle wrapper
  (`gradlew.bat`, `gradlew` off Windows) both show, with the reason, unoffered

A program is started detached: the hub never waits for it or reads its
output. Godot's path is `godot.executable` in config/capabilities.yaml
(empty: `godot` on PATH). Only files inside the project folder are run.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

BUILD_DIR = "build"
MAX_BUILDS = 10
ANDROID_DIR = "android"
# T3 (Dan 2026-12-10): a target the project isn't set up for yet. What it would take,
# by app_kind(); T4 turns these into "Make it ..." agent tasks.
MAKE_ANDROID = "android:make"
MAKE_WINDOWS = "windows:make"
ANDROID_WAY = {
    "web": "a web app, so Capacitor would wrap it in an Android project",
    "electron": "an Electron app, so Capacitor would wrap its web part in an Android project",
    "godot": "a Godot game, so it needs an Android export preset (Project > Export) and the Android SDK",
    "flutter": "a Flutter app, so flutter create --platforms android adds the android/ folder",
}
WINDOWS_WAY = {
    "web": "a web app, so Electron would wrap it as a Windows program",
    "godot": "a Godot game, so it needs a Windows Desktop export preset (Project > Export) with an export path",
    "flutter": "a Flutter app, so flutter create --platforms windows adds the windows/ folder",
    "electron": "an Electron app, so it needs a build:win or dist script, or electron-builder",
}
FLUTTER_PUBSPEC = re.compile(r"^flutter:|^\s+sdk:\s*flutter\b", re.M)   # shared with windows_build
GODOT_ANDROID = "android:godot"     # a Godot game with an Android preset: the hub can't export it yet
WEB_PAGES = ("index.html", "public/index.html", "src/index.html", "web/index.html", "src/web/index.html")
WEB_DEPS = {"vite", "react", "vue", "svelte", "next", "@angular/core", "webpack", "parcel", "preact",
            "solid-js", "lit"}
NOT_YET = "not set up yet. This is {way}."
WINDOWS_BUILD = "windows:build"     # T2: the windows_build tool, with the project's own packager
ADD_WRAPPER = "android:wrapper"     # T1: the hub adds the Gradle wrapper itself (free)
ANDROID_BUILDS = {      # menu key: (the tool's kind=, label)
    "android:debug": ("debug", "Build debug APK"),
    "android:aab": ("aab", "Build signed AAB"),
}
# An app/ module on the Android application plugin (not the library one): by id or
# through a version catalog alias. Comment lines don't count.
ANDROID_MODULE = re.compile(r"com\.android\.application|plugins\.android\.application\b")
COMMENT = re.compile(r"^\s*(//|/\*|\*).*$", re.M)
EXPORT_PATH = re.compile(r'^export_path="([^"]+)"', re.MULTILINE)


@dataclass
class Choice:
    key: str            # "browser", "godot", "godot_editor", "build:<path>"
    label: str
    url: str | None = None      # opened in a new tab; else the hub starts a program
    problem: str = ""           # why it can't be used now (shown, not offered)


def godot_program(capabilities_file: Path) -> str | None:
    """Godot's executable: the configured path if it exists, else `godot`
    on PATH, else None."""
    try:
        data = yaml.safe_load(capabilities_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    configured = str((data.get("godot") or {}).get("executable") or "").strip()
    if configured:
        path = Path(configured).expanduser()
        return str(path) if path.is_file() else None
    return shutil.which("godot")


def choices(folder: Path, project_uid: str, godot: str | None,
            android_tool: bool = False, aab_problem: str = "",
            windows_problem: str | None = None, windows_tool: bool = False) -> list[Choice]:
    """What the Play menu offers for this folder, in menu order. The Android
    builds need the android_build tool; aab_problem says why signing can't
    work yet (empty: it can)."""
    found = []
    if (folder / "index.html").is_file():
        found.append(Choice("browser", "In the browser", url=f"/projects/{project_uid}/play/"))
    if (folder / "project.godot").is_file():
        problem = "" if godot else ("Godot was not found: set godot.executable in "
                                    "config/capabilities.yaml, then restart the hub")
        found.append(Choice("godot", "Run in Godot", problem=problem))
        found.append(Choice("godot_editor", "Open in the Godot editor", problem=problem))
    for rel in builds(folder):
        if rel.endswith(".html"):
            found.append(Choice(f"build:{rel}", f"Web build: {rel}", url=f"/projects/{project_uid}/play/{rel}"))
        else:
            found.append(Choice(f"build:{rel}", f"Build: {rel}"))
    gradle_dir = android_dir(folder) if android_tool else None
    if gradle_dir is not None:
        missing = wrapper_problem(folder, gradle_dir)
        if missing:
            found.append(Choice(ADD_WRAPPER, "Add Gradle wrapper (free, no agent)"))
        found.append(Choice("android:debug", ANDROID_BUILDS["android:debug"][1], problem=missing))
        found.append(Choice("android:aab", ANDROID_BUILDS["android:aab"][1], problem=missing or aab_problem))
    kind = app_kind(folder) if android_tool or windows_tool else None
    if android_tool and gradle_dir is None and kind == "godot" and _godot_platform(folder, "Android"):
        found.append(Choice(GODOT_ANDROID, "Build Android app",
                            problem="it has an Android export preset, but the hub doesn't run Godot's Android "
                                    "export yet: export it from Godot (Project > Export)"))
    elif android_tool and gradle_dir is None and kind in ANDROID_WAY:
        found.append(Choice(MAKE_ANDROID, "Make it an Android app", problem=NOT_YET.format(way=ANDROID_WAY[kind])))
    if windows_problem is not None:      # None: no Windows build for this project (or no tool)
        found.append(Choice(WINDOWS_BUILD, "Build Windows app", problem=windows_problem))
    elif windows_tool and kind in WINDOWS_WAY:
        found.append(Choice(MAKE_WINDOWS, "Make it a Windows app", problem=NOT_YET.format(way=WINDOWS_WAY[kind])))
    return found


def app_kind(folder: Path) -> str | None:
    """What sort of app the project is, for the Build menu's targets:
    flutter, godot, android (a native Android app), electron, web, or None
    (not an app: a 3D print, ideas, a document...)."""
    if _flutter_pubspec(folder):
        return "flutter"
    if (folder / "project.godot").is_file():
        return "godot"
    if android_dir(folder) == ROOT_DIR:
        return "android"                 # a native app at the top, even with a web page beside it
    package = _package_json(folder)
    if package is not None and _depends_on(package, "electron", "electron-builder"):
        return "electron"
    if any((folder / page).is_file() for page in WEB_PAGES) or (
            package is not None and _depends_on(package, *WEB_DEPS)):
        return "web"                     # a page or a browser framework, not a Node tool
    if android_dir(folder) is not None:
        return "android"
    return None


def _flutter_pubspec(folder: Path) -> bool:
    """A Flutter app: pubspec.yaml on Flutter and lib/main.dart (a library has no main)."""
    try:
        text = (folder / "pubspec.yaml").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return FLUTTER_PUBSPEC.search(text) is not None and (folder / "lib" / "main.dart").is_file()


def _godot_platform(folder: Path, platform: str) -> bool:
    try:
        text = (folder / "export_presets.cfg").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return re.search(rf'^platform\s*=\s*"{re.escape(platform)}"\s*$', text, re.M) is not None


def _package_json(folder: Path) -> dict | None:
    try:
        data = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _depends_on(package: dict, *names: str) -> bool:
    return any(isinstance(package.get(key), dict) and set(names) & package[key].keys()
               for key in ("dependencies", "devDependencies"))


WRAPPER = "gradlew.bat" if os.name == "nt" else "gradlew"
ROOT_DIR = "."
WRAPPER_JAR = "gradle/wrapper/gradle-wrapper.jar"   # without it the launcher can't start Gradle
WRAPPER_PROPERTIES = "gradle/wrapper/gradle-wrapper.properties"   # which Gradle to fetch


def has_android(folder: Path) -> bool:
    """True if the folder holds an Android app the hub can build (see android_dir)."""
    return android_dir(folder) is not None


def android_dir(folder: Path) -> str | None:
    """Where the app's Gradle build lives, as the tool's dir=: "android" for a
    Flutter app (pubspec.yaml with a flutter: section, and android/) or a
    Gradle project in android/, "." for one at the top of the folder, else None.
    A Gradle project is its wrapper, or settings.gradle(.kts) with an app/
    module that uses the Android plugin (made without a wrapper yet)."""
    if (folder / ANDROID_DIR / WRAPPER).is_file() or is_flutter(folder):
        return ANDROID_DIR
    found = [base for base in (ANDROID_DIR, ROOT_DIR) if _android_gradle(folder / base)]
    ready = [base for base in found if (folder / base / WRAPPER).is_file()]
    return (ready or found or [None])[0]        # one that can build comes first


def is_flutter(folder: Path) -> bool:
    try:
        pubspec = (folder / "pubspec.yaml").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return (folder / ANDROID_DIR).is_dir() and re.search(r"^flutter:", pubspec, re.M) is not None


def _android_gradle(base: Path) -> bool:
    if not any((base / name).is_file() for name in ("settings.gradle", "settings.gradle.kts")):
        return False
    for name in ("build.gradle", "build.gradle.kts"):
        try:
            text = (base / "app" / name).read_text(encoding="utf-8", errors="replace")
            if ANDROID_MODULE.search(COMMENT.sub("", text)):
                return True
        except OSError:
            continue
    return False


def wrapper_problem(folder: Path, gradle_dir: str) -> str:
    """Why the app can't be built yet ("" if it can): a Gradle project with no wrapper.
    (A Flutter app builds with flutter, not a wrapper.)"""
    base = folder / gradle_dir
    if is_flutter(folder) or all((base / rel).is_file() for rel in (WRAPPER, WRAPPER_JAR, WRAPPER_PROPERTIES)):
        return ""
    where = "at the top of the project" if gradle_dir == ROOT_DIR else f"in {gradle_dir}/"
    return f"No Gradle wrapper ({WRAPPER}) {where} yet: press Add Gradle wrapper first"


def is_build(key: str) -> bool:
    """An Android or Windows build, or Add Gradle wrapper: the Build menu, not Play."""
    return key.startswith(("android:", "windows:"))


def windows_task(kind: str) -> dict:
    """The task Build Windows app starts: a windows_build tool run of that kind."""
    return {"title": "Build Windows app", "description": f"kind={kind}", "type": "other",
            "agent": "windows_build", "model": "", "follows": "", "quality": ""}


def build_task(key: str, gradle_dir: str = ANDROID_DIR) -> dict | None:
    """The task an Android menu choice starts, as the task form's fields;
    None for any other key. `gradle_dir`: android_dir()'s answer."""
    if key not in ANDROID_BUILDS:
        return None
    kind, label = ANDROID_BUILDS[key]
    return {"title": label, "description": f"kind={kind}\ndir={gradle_dir}", "type": "other",
            "agent": "android_build", "model": "", "follows": "", "quality": ""}


def builds(folder: Path) -> list[str]:
    """Exported builds that exist, as paths relative to the folder."""
    found: list[str] = []
    try:
        presets = (folder / "export_presets.cfg").read_text(encoding="utf-8")
    except OSError:
        presets = ""
    candidates = [folder / p for p in EXPORT_PATH.findall(presets)]
    build = folder / BUILD_DIR
    if build.is_dir():
        candidates += sorted(build.rglob("*.exe")) + sorted(build.rglob("index.html"))
    root = folder.resolve()
    for path in candidates:
        path = path.resolve()
        if not path.is_file() or not path.is_relative_to(root):
            continue
        if path.suffix.lower() not in (".exe", ".html", ".x86_64"):
            continue
        rel = path.relative_to(root).as_posix()
        if rel not in found:
            found.append(rel)
    return found[:MAX_BUILDS]


def command(folder: Path, key: str, godot: str | None) -> list[str] | None:
    """The program to start for a menu choice, or None if it isn't one."""
    if key in ("godot", "godot_editor"):
        if godot is None or not (folder / "project.godot").is_file():
            return None
        return [godot, *(["-e"] if key == "godot_editor" else []), "--path", str(folder)]
    if key.startswith("build:"):
        rel = key.removeprefix("build:")
        if rel in builds(folder) and not rel.endswith(".html"):
            return [str(folder.resolve() / rel)]
    return None


def start_console(args: list[str], cwd: Path, outlive: bool = False) -> None:
    """Start a console program in a new console window of its own (Windows),
    for a terminal Dan asked for (W4, app/opener.py). outlive: outside the
    desktop window's job, as in start(), so quitting the hub leaves it open."""
    flags = subprocess.CREATE_NEW_CONSOLE
    if outlive:
        try:
            subprocess.Popen(args, cwd=cwd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB)
            return
        except PermissionError:     # a job that allows no breakaway
            pass
    subprocess.Popen(args, cwd=cwd, creationflags=flags)


def start(args: list[str], cwd: Path) -> None:
    """Start a program and let it go: no waiting, no output kept."""
    options = {"cwd": cwd, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
               "stderr": subprocess.DEVNULL, "close_fds": True}
    if sys.platform != "win32":
        subprocess.Popen(args, start_new_session=True, **options)
        return
    detached = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:    # outside the desktop window's job (app/desktop.py): a game outlives the hub
        subprocess.Popen(args, creationflags=detached | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
    except PermissionError:     # a job that allows no breakaway (the hub in a browser tab, under one)
        subprocess.Popen(args, creationflags=detached, **options)
