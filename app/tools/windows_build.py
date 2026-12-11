"""Build a Windows app with the project's own packager (T2, Dan 2026-12-10).

What runs depends on the project, found by kind_of():
- electron: an Electron app (electron in package.json) runs its own Windows
  script (npm run build:win or dist:win), else the project's
  node_modules/.bin/electron-builder --win, else its dist or build script
  (one that runs a packager first); the app is looked for in dist/ (or
  electron-builder.yml's directories: output:, or out/make/ for Electron
  Forge). A run that makes no Windows app fails.
- flutter: a Flutter app with a windows/ folder runs flutter build windows.
- godot: a Godot game with a "Windows Desktop" preset in export_presets.cfg
  runs godot --headless --export-release with that preset's export_path.

kind= picks one (default: what the project is). Nothing is installed or
downloaded here: a project that isn't set up says what's missing
(problem()), and making it a Windows app is an agent's job (plan T4).
"""

import glob
import json
import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

from app.adapters.base import RunResult, make_result, run_command
from app.settings import ROOT
from app.tools.base import EXIT_BAD_INPUT, ParamError, Tool, parse_params

KINDS = ("electron", "tauri", "flutter", "godot")
TAURI_CONFIG = "src-tauri/tauri.conf.json"
GODOT_PLATFORM = "Windows Desktop"
EXE = (".exe", ".msi", ".appx", ".zip")
_PRESET = re.compile(r"^\[preset\.\d+\]\s*$(.*?)(?=^\[preset\.\d+\]\s*$|\Z)", re.M | re.S)
_FIELD = re.compile(r'^(\w+)\s*=\s*"((?:[^"\\]|\\.)*)"\s*$', re.M)
WINDOWS_SCRIPTS = ("build:win", "dist:win")     # an Electron app's own Windows build: first
OTHER_SCRIPTS = ("dist", "build")                # after electron-builder: may build only the web part
PACKAGER = re.compile(r"electron-(builder|forge|packager)")   # a dist/build script that packages
FORGE = re.compile(r"electron-forge\s+make\b")      # Forge itself makes the app
FORGE_FOUND = ("squirrel.windows/*/*.exe", "wix/*/*.msi", "appx/*/*.appx", "zip/win32/*/*.zip")


@dataclass
class Build:
    kind: str
    program: str
    args: list[str]
    outputs: Path          # where to look for what it made
    patterns: tuple[str, ...]     # globs under outputs, no deeper


def kind_of(folder: Path) -> str | None:
    """What sort of Windows build this project can have, or None. An Electron
    app counts once it has a Windows build set up (electron-builder, its
    config file, or a build:win / dist:win script); before that it is one to
    make a Windows app of (plan T4)."""
    if (folder / TAURI_CONFIG).is_file():
        return "tauri"
    package = _package(folder)
    if package and _electron(package) and _electron_set_up(folder, package):
        return "electron"
    if _is_flutter(folder) and (folder / "windows").is_dir():
        return "flutter"
    if (folder / "project.godot").is_file() and _godot_preset(folder) is not None:
        return "godot"
    return None


class WindowsBuild(Tool):
    name = "windows_build"
    executable = "electron-builder"     # what an Electron build runs; the others vary

    def __init__(self):
        self.flutter = "flutter"         # the entry's flutter: path, else on PATH
        self.godot = ""                  # the entry's godot: path, else Godot's own entry

    def configure(self, entry: dict) -> None:
        for key in ("flutter", "godot"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                setattr(self, key, str(Path(value.strip()).expanduser()))

    def available(self) -> bool:
        return os.name == "nt"           # a Windows build needs Windows; per project see problem()

    def problem(self, folder: Path) -> str | None:
        """For the Build menu: None if the project has no Windows build,
        "" if it can be built now, else what's missing."""
        kind = kind_of(folder)
        if kind is None:
            return None
        try:
            self._plan(kind, folder.resolve())
        except ParamError as exc:
            return str(exc)
        return ""

    def command_line(self, text: str, workdir: Path) -> str:
        build = self._plan(_kind(parse_params(text), workdir), workdir.resolve())
        return subprocess.list2cmdline([build.program, *build.args])

    def run(self, text: str, workdir: Path) -> RunResult:
        started = datetime.now(timezone.utc)
        try:
            build = self._plan(_kind(parse_params(text), workdir), workdir.resolve())
        except ParamError as exc:
            result = make_result(self.name, started, EXIT_BAD_INPUT, "", str(exc))
            result.command = f"{self.name} (not run: bad input)"
            return result
        build.outputs.mkdir(parents=True, exist_ok=True)     # Godot won't make its export folder
        before = _snapshot(build)
        result = run_command(self.name, build.program, build.args, workdir.resolve(), self.run_timeout_s)
        result.command = subprocess.list2cmdline([build.program, *build.args])
        if result.exit_code == 0:
            made = _newest(build, before)
            where = build.outputs.relative_to(workdir.resolve()).as_posix() or "."
            if made is not None:
                result.stdout = "\n".join(filter(None, [
                    result.stdout.rstrip(), f"Made {made.relative_to(workdir.resolve()).as_posix()}"]))
            else:                     # e.g. a build script that made only the web part
                result.exit_code = 1
                result.stderr = "\n".join(filter(None, [
                    result.stderr.rstrip(), f"The build finished but made no new Windows app in {where}"]))
        return result

    def _plan(self, kind: str, project: Path) -> Build:
        if kind == "tauri":
            if not (project / TAURI_CONFIG).is_file():
                raise ParamError(f"No {TAURI_CONFIG}: this isn't a Tauri app yet")
            if not (project / "node_modules").is_dir():
                raise ParamError("The project's packages aren't installed: run npm install in the "
                                 "project folder first")
            outputs = project / "src-tauri" / "target"          # release/ or <target triple>/release/
            found = ("release/bundle/nsis/*.exe", "release/bundle/msi/*.msi",
                     "*/release/bundle/nsis/*.exe", "*/release/bundle/msi/*.msi")
            scripts = (_package(project) or {}).get("scripts")
            if isinstance(scripts, dict) and isinstance(scripts.get("build:win"), str):
                npm = shutil.which("npm")
                if npm is None:
                    raise ParamError("npm was not found: install Node.js")
                return Build(kind, npm, ["run", "build:win"], outputs, found)
            cli = project / "node_modules" / ".bin" / ("tauri.cmd" if os.name == "nt" else "tauri")
            if not cli.is_file():
                raise ParamError("No build:win script and no Tauri CLI in the project: add "
                                 "@tauri-apps/cli, then npm install")
            return Build(kind, str(cli), ["build"], outputs, found)
        if kind == "electron":
            package = _package(project)
            if not (package and _electron(package)):
                raise ParamError("No electron in package.json: this isn't an Electron app yet")
            if not (project / "node_modules").is_dir():
                raise ParamError("The project's packages aren't installed: run npm install in the "
                                 "project folder first")
            outputs = _inside(project, _electron_output(project))
            found = ("*.exe", "*.msi", "*.appx", "*.zip", "*/*.exe")     # installer, or win-unpacked/App.exe
            scripts = _scripts(package)
            builder = project / "node_modules" / ".bin" / ("electron-builder.cmd" if os.name == "nt"
                                                           else "electron-builder")
            script = next((n for n in WINDOWS_SCRIPTS if isinstance(scripts.get(n), str)), None)
            if script is None and builder.is_file():
                return Build(kind, str(builder), ["--win", "--publish", "never"], outputs, found)
            script = script or _packaging_script(scripts) or next(
                (n for n in OTHER_SCRIPTS if isinstance(scripts.get(n), str)), None)
            if script is not None and FORGE.search(scripts[script]):
                outputs, found = _inside(project, f"{_forge_out(package)}/make"), FORGE_FOUND
            if script is None:
                raise ParamError("No build script (build:win, dist or build) and no electron-builder "
                                 "in the project: add one, then npm install")
            npm = shutil.which("npm")
            if npm is None:
                raise ParamError("npm was not found: install Node.js")
            return Build(kind, npm, ["run", script], outputs, found)
        if kind == "flutter":
            if not (_is_flutter(project) and (project / "windows").is_dir()):
                raise ParamError("No windows/ folder: this Flutter app isn't set up for Windows yet")
            program = shutil.which(self.flutter)
            if program is None:
                raise ParamError(f"Flutter was not found ({self.flutter}): set flutter: in the tool's "
                                 "capabilities.yaml entry or put flutter on PATH")
            return Build(kind, program, ["build", "windows", "--release"],     # x64 or arm64
                         project / "build" / "windows", ("*/runner/Release/*.exe",))
        if kind == "godot":
            preset = _godot_preset(project)
            if preset is None:
                raise ParamError(f'No "{GODOT_PLATFORM}" preset in export_presets.cfg: add one in '
                                 "Godot (Project > Export) first")
            name, export_path = preset
            if not export_path:
                raise ParamError(f'The "{name}" export preset has no export path: set one in Godot first')
            target = _inside(project, export_path)
            program = self._godot()
            if program is None:
                raise ParamError("Godot was not found: set godot.executable in config/capabilities.yaml")
            return Build(kind, program, ["--headless", "--path", str(project), "--export-release", name,
                                         str(target)], target.parent, (glob.escape(target.name),))
        raise ParamError(f"kind must be one of {', '.join(KINDS)}")

    def _godot(self) -> str | None:
        if self.godot:
            return self.godot if Path(self.godot).is_file() else None
        from app import launch            # Godot's own capabilities entry, as the Play menu uses
        return launch.godot_program(ROOT / "config" / "capabilities.yaml")


def _kind(params: dict[str, str], workdir: Path) -> str:
    unknown = params.keys() - {"kind"}
    if unknown:
        raise ParamError(f"Unknown parameter {', '.join(sorted(unknown))}: use kind")
    kind = params.get("kind", "").strip() or kind_of(workdir.resolve())
    if kind is None:
        raise ParamError("This project has no Windows build: it isn't an Electron, Flutter or Godot app "
                         "set up for Windows")
    return kind


def _package(folder: Path) -> dict | None:
    try:
        package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return package if isinstance(package, dict) else None


def _electron_set_up(folder: Path, package: dict) -> bool:
    """A Windows build is set up: electron-builder, its config, or a Windows script."""
    scripts = _scripts(package)
    return (_depends(package, "electron-builder")
            or any((folder / name).is_file() for name in ("electron-builder.yml", "electron-builder.yaml"))
            or isinstance(package.get("build"), dict)
            or any(isinstance(scripts.get(name), str) for name in WINDOWS_SCRIPTS)
            or _packaging_script(scripts) is not None)


def _forge_out(package: dict) -> str:
    """Forge's outDir from package.json's config.forge, else out. (A
    forge.config.js can set it too; that is code, so it isn't read.)"""
    config = package.get("config") if isinstance(package.get("config"), dict) else {}
    forge = config.get("forge") if isinstance(config.get("forge"), dict) else {}
    out = forge.get("outDir")
    return out.strip() if isinstance(out, str) and out.strip() else "out"


def _scripts(package: dict) -> dict:
    return package.get("scripts") if isinstance(package.get("scripts"), dict) else {}


def _packaging_script(scripts: dict) -> str | None:
    """The first dist / build script that runs a packager, shared by the menu
    and the build, so the script that put the button there is the one run."""
    return next((name for name in OTHER_SCRIPTS
                 if isinstance(scripts.get(name), str) and PACKAGER.search(scripts[name])), None)


def _depends(package: dict, name: str) -> bool:
    return any(isinstance(package.get(key), dict) and name in package[key]
               for key in ("devDependencies", "dependencies"))


def _electron(package: dict) -> bool:
    """Electron or electron-builder among its dependencies."""
    return any(isinstance(package.get(key), dict) and ({"electron", "electron-builder"} & package[key].keys())
               for key in ("devDependencies", "dependencies"))


def _electron_output(folder: Path) -> str:
    """electron-builder's output folder: directories.output in its yml, else
    package.json's build.directories.output, else dist."""
    for name in ("electron-builder.yml", "electron-builder.yaml"):
        path = folder / name
        if not path.is_file():
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise ParamError(f"{name} can't be read: {type(exc).__name__}") from None
        return _output_of(data) or "dist"
    package = _package(folder) or {}
    return _output_of(package.get("build")) or "dist"


def _output_of(config) -> str:
    directories = config.get("directories") if isinstance(config, dict) else None
    output = directories.get("output") if isinstance(directories, dict) else None
    return output.strip() if isinstance(output, str) and output.strip() else ""


def _is_flutter(folder: Path) -> bool:
    """A Flutter app, as the Build menu sees it (launch._flutter_pubspec)."""
    from app import launch
    return launch._flutter_pubspec(folder)


def _godot_preset(folder: Path) -> tuple[str, str] | None:
    """The first "Windows Desktop" export preset: (name, export_path)."""
    try:
        text = (folder / "export_presets.cfg").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    for block in _PRESET.finditer(text):
        fields = dict(_FIELD.findall(block.group(1)))
        if fields.get("platform") == GODOT_PLATFORM and fields.get("name"):
            return fields["name"], fields.get("export_path", "")
    return None


def _inside(project: Path, rel: str) -> Path:
    """A path the project names, which must stay inside it."""
    rel = rel.removeprefix("res://")
    target = (project / rel).resolve()
    if Path(rel).is_absolute() or not target.is_relative_to(project):
        raise ParamError(f"{rel} is outside the project folder")
    return target


def _files(build: Build) -> dict[Path, tuple[int, int]]:
    """The Windows app files where this packager puts them: path -> (mtime, size)."""
    found = {}
    for pattern in build.patterns:
        try:
            for path in build.outputs.glob(pattern):
                if path.is_file() and path.suffix.lower() in EXE and _is_app(path):
                    stat = path.stat()
                    found[path] = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            continue
    return found


def _is_app(path: Path) -> bool:
    """A .zip counts only with a Windows program inside (not a zipped web build)."""
    if path.suffix.lower() != ".zip":
        return True
    try:
        with zipfile.ZipFile(path) as archive:
            return any(name.lower().endswith(".exe") for name in archive.namelist())
    except (OSError, zipfile.BadZipFile):
        return False


def _snapshot(build: Build) -> dict[Path, tuple[int, int]]:
    return _files(build)


def _newest(build: Build, before: dict[Path, tuple[int, int]]) -> Path | None:
    """The newest app file that is new or changed since the snapshot."""
    after = _files(build)
    changed = [path for path, seen in after.items() if before.get(path) != seen]
    return max(changed, key=lambda path: after[path][0], default=None)
