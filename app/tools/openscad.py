"""OpenSCAD: render a project's .scad files to STL and a preview PNG (v0.3).

For each scad/<name>.scad the hub runs

    openscad -o stl/<name>.stl -D width=40 scad/<name>.scad

then draws stl/<name>.png from the STL itself (app/tools/stl_preview.py):
OpenSCAD's own PNG export needs an OpenGL offscreen view, which Dan's laptop
does not provide.

Every parameter in the task becomes a `-D name=value` override, so a
dimension change costs no tokens. The parameter `file` is the hub's, not the
model's: `file=scad/bracket.scad` renders that one file instead of all.
"""

import re
from datetime import datetime, timezone
from pathlib import Path

from app.adapters.base import RunResult
from app.tools.base import ParamError, Tool, parse_params
from app.tools.stl_preview import render_png

SOURCE_DIR = "scad"
OUTPUT_DIR = "stl"
# Values OpenSCAD reads as they are; anything else is passed as a string.
_LITERAL = re.compile(r'-?\d+(\.\d+)?([eE][-+]?\d+)?|true|false|undef|\[.*\]|".*"')


class OpenSCAD(Tool):
    name = "openscad"
    executable = "openscad"         # capabilities.yaml `executable` can give a full path

    def commands(self, params: dict[str, str], workdir: Path) -> list[list[str]]:
        params = dict(params)
        sources = _sources(params.pop("file", ""), workdir)
        defines = [arg for name, value in params.items() for arg in ("-D", f"{name}={scad_value(value)}")]
        return [
            ["-o", f"{OUTPUT_DIR}/{source.stem}.stl", *defines, source.relative_to(workdir).as_posix()]
            for source in sources
        ]

    def run(self, text: str, workdir: Path) -> RunResult:
        """Export the STLs, then draw a preview PNG beside each one. A preview
        that fails is noted in the log but does not fail the run."""
        (workdir / OUTPUT_DIR).mkdir(exist_ok=True)     # OpenSCAD won't create it
        result = super().run(text, workdir)
        if result.exit_code != 0:
            return result
        notes, problems = [], []
        for source in _sources(parse_params(text).get("file", ""), workdir):
            stl = workdir / OUTPUT_DIR / f"{source.stem}.stl"
            png = stl.with_suffix(".png")
            try:
                render_png(stl, png)
                notes.append(f"Preview drawn by the hub: {OUTPUT_DIR}/{png.name}")
            except (OSError, ValueError) as exc:
                problems.append(f"No preview for {OUTPUT_DIR}/{stl.name}: {exc}")
        result.stdout = _joined_parts(result.stdout, notes)
        result.stderr = _joined_parts(result.stderr, problems)
        result.finished_at = datetime.now(timezone.utc)     # include drawing the previews
        result.duration_s = round((result.finished_at - result.started_at).total_seconds(), 3)
        return result


def _joined_parts(output: str, lines: list[str]) -> str:
    """The program's output, then the hub's own lines after a blank line."""
    return "\n\n".join(part for part in (output.rstrip(), "\n".join(lines)) if part)


def scad_value(value: str) -> str:
    """The value as OpenSCAD source: numbers, booleans, undef, vectors and
    quoted strings as they are; other text becomes a quoted string."""
    if _LITERAL.fullmatch(value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _sources(chosen: str, workdir: Path) -> list[Path]:
    """The .scad files to render: the one named by `file`, or all in scad/."""
    if chosen:
        source = (workdir / chosen).resolve()
        if source.suffix != ".scad" or not source.is_relative_to(workdir.resolve()):
            raise ParamError(f"file={chosen} must be a .scad file inside the project")
        if not source.is_file():
            raise ParamError(f"file={chosen} does not exist")
        return [workdir / source.relative_to(workdir.resolve())]
    sources = sorted((workdir / SOURCE_DIR).glob("*.scad"))
    if not sources:
        raise ParamError(f"There are no .scad files in {SOURCE_DIR}/")
    return sources
