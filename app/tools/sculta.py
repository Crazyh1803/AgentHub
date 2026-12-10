"""Sculta: exact-size parts from a project's .sculta scripts (2026-12-10).

For each sculta/<name>.sculta the hub runs

    sculta eval --strict --out assets/models/<name>.glb
                --render assets/previews/<name>.png sculta/<name>.sculta

Sculta (npm `sculta-3d`) is a small 3D modeller made for agents: a pipeline
script in, a watertight mesh and a preview PNG out, in milliseconds, no GPU.
`--strict` fails the run (exit 3) when the solid isn't watertight. Its
output is one line per part (size, watertight, genus, volume), which is what
an agent needs to fix its script.

Parameters the hub reads (the rest are the script's own numbers):
  file=    one script instead of every sculta/*.sculta
  format=  glb (default) or obj -> assets/models/, previews in assets/previews/;
           stl, 3mf or step -> stl/, preview beside it (the 3d-print layout).
           STL has no unit and slicers read millimetres, so an STL run fails,
           and its STLs are removed, unless the script says units("mm");
           3mf and step carry their unit.
  unit=    m, cm, mm, um, in or ft, for scripts that don't say `units(...)`
  scene=   true: export every named part together, not only the last one

Any other `name=value` sets that number (or "quoted" text) in the script, the
way openscad's -D does: the script's own top-level `name = <number>` line
gets the new value, or the line is added at the top when the script has
none. A name the script computes (`width = 2 * depth`) is refused: set the
numbers it comes from instead. A script with overrides runs from a copy in a
folder of its own (.sculta-run-*), removed afterwards.

The hub runs Sculta's own JavaScript with Node, never npm's `sculta.cmd`
shim: Windows hands a .cmd file to cmd.exe, which would read characters such
as & in a project's file names as commands.
"""

import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from app.adapters.base import EXIT_NOT_FOUND, RunResult, check_command, make_result
from app.tools.base import EXIT_BAD_INPUT, ParamError, Tool, parse_params, source_files

SOURCE_DIR = "sculta"
RUN_PREFIX = ".sculta-run-"
FORMATS = {"glb": "assets/models", "obj": "assets/models",
           "stl": "stl", "3mf": "stl", "step": "stl"}
PREVIEWS = {"assets/models": "assets/previews", "stl": "stl"}
UNITS = {"m", "cm", "mm", "um", "in", "ft"}
NOT_INSTALLED = "Sculta was not found: npm install -g sculta-3d@0.4.6 (needs Node)"
NOT_MM = ("STL has no unit and slicers read millimetres, but a script here is not in mm. "
          'Add units("mm") (and sizes in mm), or use format=3mf, which carries its unit. '
          "The STL files of this run were removed.")
_VALUE = re.compile(r'-?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?|"[^"\n]*"')
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


class Sculta(Tool):
    name = "sculta"
    executable = "node"             # runs the package's bin/sculta.mjs
    launcher = "sculta"             # capabilities.yaml `executable`: the npm launcher, to find the package

    def configure(self, entry: dict) -> None:
        path = entry.get("executable")
        if isinstance(path, str) and path.strip():
            self.launcher = str(Path(path.strip()).expanduser())

    def entry_script(self) -> str | None:
        """The package's bin/sculta.mjs, found from the launcher; None when
        Sculta or Node is missing."""
        package = package_dir(self.launcher)
        if package is None or shutil.which(self.executable) is None:
            return None
        return str(package / "bin" / "sculta.mjs")

    def available(self) -> bool:
        script = self.entry_script()
        return script is not None and check_command(
            self.executable, [script, *self.check_args], self.check_timeout_s)

    def commands(self, params: dict[str, str], workdir: Path) -> list[list[str]]:
        """For the preview: an edited copy shows as .sculta-run-*/<name>.sculta."""
        script = self.entry_script()
        if script is None:
            raise ParamError(NOT_INSTALLED)
        return [[script, *args, f"{RUN_PREFIX}*/{source.stem}.sculta" if edited is not None
                 else source.relative_to(workdir).as_posix()]
                for args, source, edited in self._plan(params, workdir)]

    def run(self, text: str, workdir: Path) -> RunResult:
        """Make the output folders and any edited copies in a folder of this
        run's own, run, then remove that folder."""
        started = datetime.now(timezone.utc)
        script = self.entry_script()
        if script is None:
            return _failed(self.name, started, EXIT_NOT_FOUND, NOT_INSTALLED, "not run: not installed")
        try:
            planned = self._plan(parse_params(text), workdir)
        except ParamError as exc:
            return _failed(self.name, started, EXIT_BAD_INPUT, str(exc), "not run: bad input")
        run_dir = None
        try:
            commands = []
            for args, source, edited in planned:
                for flag in ("--out", "--render"):
                    (workdir / args[args.index(flag) + 1]).parent.mkdir(parents=True, exist_ok=True)
                target = source.relative_to(workdir).as_posix()
                if edited is not None:
                    if run_dir is None:
                        run_dir = Path(tempfile.mkdtemp(prefix=RUN_PREFIX, dir=workdir))
                    (run_dir / source.name).write_text(edited, encoding="utf-8")
                    target = (run_dir / source.name).relative_to(workdir).as_posix()
                commands.append([script, *args, target])
            result = self.run_commands(commands, workdir, started)
            stls = [args[args.index("--out") + 1] for args, _, _ in planned
                    if args[args.index("--out") + 1].endswith(".stl")]
            if result.exit_code == 0 and stls and not all_in_mm(result.stdout):
                for stl in stls:
                    (workdir / stl).unlink(missing_ok=True)
                result.exit_code = 1
                result.stderr = "\n\n".join(part for part in (result.stderr.rstrip(), NOT_MM) if part)
            return result
        except OSError as exc:
            return _failed(self.name, started, 1, f"Could not prepare the run: {exc}", "not run: setup failed")
        finally:
            if run_dir is not None:
                shutil.rmtree(run_dir, ignore_errors=True)

    def _plan(self, params: dict[str, str], workdir: Path) -> list[tuple[list[str], Path, str | None]]:
        """Per script: the eval arguments (without the script), the source, and
        the edited source to run instead (None when it runs as it is)."""
        params = dict(params)
        sources = source_files(params.pop("file", ""), workdir, SOURCE_DIR, ".sculta")
        fmt = params.pop("format", "glb").strip().lower() or "glb"
        if fmt not in FORMATS:
            raise ParamError(f"format={fmt} must be one of {', '.join(FORMATS)}")
        unit = params.pop("unit", "").strip().lower()
        if unit and unit not in UNITS:
            raise ParamError(f"unit={unit} must be one of {', '.join(sorted(UNITS))}")
        scene = params.pop("scene", "").strip().lower()
        if scene not in ("", "true", "false"):
            raise ParamError(f"scene={scene} must be true or false")
        overrides = {name: script_value(name, value) for name, value in params.items()}

        out_dir = FORMATS[fmt]
        planned = []
        for source in sources:
            args = ["eval", "--strict",
                    "--out", f"{out_dir}/{source.stem}.{fmt}",
                    "--render", f"{PREVIEWS[out_dir]}/{source.stem}.png"]
            if unit:
                args += ["--unit", unit]
            if scene == "true":
                args.append("--scene")
            edited = None
            if overrides:
                try:
                    text = source.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise ParamError(f"Could not read {source.relative_to(workdir).as_posix()} "
                                     f"as UTF-8 text: {exc}") from None
                edited = with_overrides(text, overrides)
            planned.append((args, source, edited))
        return planned

    def guide(self) -> str | None:
        """Sculta's own agent guide (SKILL.md: syntax, recipes, pitfalls), read
        from the installed npm package so it matches that version. It is
        GPL-3.0, so the hub reads it in place and never keeps a copy."""
        package = package_dir(self.launcher)
        try:
            return (package / "SKILL.md").read_text(encoding="utf-8").strip() if package else None
        except OSError:
            return None


def _failed(name: str, started: datetime, exit_code: int, message: str, note: str) -> RunResult:
    result = make_result(name, started, exit_code, "", message)
    result.command = f"sculta ({note})"
    return result


def all_in_mm(output: str) -> bool:
    """True when every script's result line (`OK [..ms] parts=N unit=mm`)
    says mm. Sculta leaves the unit out for its default, metres."""
    results = re.findall(r"^OK \[.*$", output, re.M)
    return bool(results) and all(re.search(r"\bunit=mm\b", line) for line in results)


def package_dir(launcher: str) -> Path | None:
    """The installed sculta-3d package. npm puts the `sculta` launcher beside
    node_modules/ on Windows, and in bin/ beside lib/ elsewhere."""
    found = shutil.which(launcher)
    if found is None:
        return None
    here = Path(found).resolve().parent
    for package in (here / "node_modules" / "sculta-3d",
                    here.parent / "lib" / "node_modules" / "sculta-3d",
                    here.parent):     # a launcher inside the package's own bin/
        if (package / "bin" / "sculta.mjs").is_file():
            return package
    return None


def script_value(name: str, value: str) -> str:
    """The value as Sculta source: a number, or text in double quotes.
    Raises ParamError for anything else, or a name Sculta can't use."""
    if not _NAME.fullmatch(name):
        raise ParamError(f"{name} is not a name a Sculta script can use")
    value = value.strip()
    if not _VALUE.fullmatch(value):
        raise ParamError(f'{name}={value} must be a number or "quoted text"')
    return value


def with_overrides(source: str, overrides: dict[str, str]) -> str:
    """The script with each name's top-level `name = <value>` line set to the
    new value; names the script doesn't set are added at the top. Raises
    ParamError for a name the script sets to anything else (a sum, a part)
    or sets more than once, since the script's own lines would undo or
    split an override."""
    missing = []
    for name, value in overrides.items():
        literal = re.compile(
            rf"^(?P<head>{re.escape(name)}\s*=\s*)(?:{_VALUE.pattern})(?P<tail>\s*(?:#.*)?)$", re.M)
        assignments = re.findall(rf"^{re.escape(name)}\s*=(?!=).*$", source, re.M)
        if len(assignments) > 1:
            raise ParamError(f"{name} is set {len(assignments)} times in the script; "
                             "change the script so it is set once")
        if assignments and not literal.fullmatch(assignments[0]):
            raise ParamError(f"{name} is not a plain number in the script ({assignments[0].strip()}); "
                             "change the script, or set the numbers it comes from")
        source, count = literal.subn(lambda m: m["head"] + value + m["tail"], source)
        if not count:
            missing.append(f"{name} = {value}")
    return "".join(f"{line}\n" for line in missing) + source
