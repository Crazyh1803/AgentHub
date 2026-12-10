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
           stl, 3mf or step -> stl/, preview beside it (the 3d-print layout)
  unit=    m, cm, mm, um, in or ft, for scripts that don't say `units(...)`
  scene=   true: export every named part together, not only the last one

Any other `name=value` sets that number (or "quoted" text) in the script, the
way openscad's -D does: the script's own top-level `name = value` line gets
the new value, or the line is added at the top when the script has none. A
script with overrides runs from a copy in .sculta-run/, removed afterwards.
"""

import re
import shutil
from pathlib import Path

from app.adapters.base import RunResult
from app.tools.base import ParamError, Tool, parse_params, source_files

SOURCE_DIR = "sculta"
RUN_DIR = ".sculta-run"
FORMATS = {"glb": "assets/models", "obj": "assets/models",
           "stl": "stl", "3mf": "stl", "step": "stl"}
PREVIEWS = {"assets/models": "assets/previews", "stl": "stl"}
UNITS = {"m", "cm", "mm", "um", "in", "ft"}
_VALUE = re.compile(r'-?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?|"[^"\n]*"')
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


class Sculta(Tool):
    name = "sculta"
    executable = "sculta"           # capabilities.yaml `executable` can give a full path

    def commands(self, params: dict[str, str], workdir: Path) -> list[list[str]]:
        return [args for args, _ in self._plan(params, workdir)]

    def _plan(self, params: dict[str, str], workdir: Path) -> list[tuple[list[str], str | None]]:
        """Per script: its argument list, and the edited source to write to
        .sculta-run/ first (None when the script runs as it is)."""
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
            stem = source.stem
            args = ["eval", "--strict",
                    "--out", f"{out_dir}/{stem}.{fmt}",
                    "--render", f"{PREVIEWS[out_dir]}/{stem}.png"]
            if unit:
                args += ["--unit", unit]
            if scene == "true":
                args.append("--scene")
            edited = None
            script = source.relative_to(workdir).as_posix()
            if overrides:
                edited = with_overrides(source.read_text(encoding="utf-8"), overrides)
                script = f"{RUN_DIR}/{stem}.sculta"
            planned.append(([*args, script], edited))
        return planned

    def guide(self) -> str | None:
        """Sculta's own agent guide (SKILL.md: syntax, recipes, pitfalls), read
        from the installed npm package so it matches that version. It is
        GPL-3.0, so the hub reads it in place and never keeps a copy."""
        path = guide_path(self.executable)
        try:
            return path.read_text(encoding="utf-8").strip() if path else None
        except OSError:
            return None

    def run(self, text: str, workdir: Path) -> RunResult:
        """Make the output folders and any edited copies, run, then remove
        the copies."""
        try:
            planned = self._plan(parse_params(text), workdir)
        except ParamError:
            return super().run(text, workdir)   # reports the bad input the usual way
        for args, edited in planned:
            for flag in ("--out", "--render"):
                (workdir / args[args.index(flag) + 1]).parent.mkdir(parents=True, exist_ok=True)
            if edited is not None:
                copy = workdir / args[-1]
                copy.parent.mkdir(exist_ok=True)
                copy.write_text(edited, encoding="utf-8")
        try:
            return super().run(text, workdir)
        finally:
            shutil.rmtree(workdir / RUN_DIR, ignore_errors=True)


def guide_path(executable: str) -> Path | None:
    """SKILL.md of the installed sculta-3d package. npm puts the `sculta`
    launcher beside node_modules/ on Windows, and in bin/ beside lib/ elsewhere."""
    found = shutil.which(executable)
    if found is None:
        return None
    here = Path(found).resolve().parent
    for package in (here / "node_modules" / "sculta-3d",
                    here.parent / "lib" / "node_modules" / "sculta-3d",
                    here.parent):     # a launcher inside the package's own bin/
        if (package / "SKILL.md").is_file():
            return package / "SKILL.md"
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
    """The script with each name's top-level `name = value` line set to the
    new value; names the script doesn't set are added at the top."""
    missing = []
    for name, value in overrides.items():
        line = re.compile(rf"^(?P<head>{re.escape(name)}\s*=\s*)(?:{_VALUE.pattern})(?P<tail>\s*(?:#.*)?)$", re.M)
        source, count = line.subn(lambda m: m["head"] + value + m["tail"], source)
        if not count:
            missing.append(f"{name} = {value}")
    return "".join(f"{line}\n" for line in missing) + source
