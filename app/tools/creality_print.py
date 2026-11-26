"""Creality Print: slice a project's STLs to G-code for the printer (v0.3).

Creality Print (an OrcaSlicer fork) has a headless mode behind a hidden
`--cli` switch. For each stl/<name>.stl the hub runs

    CrealityPrint --cli --slice 0 --need-gcode-file
        --load-settings "<machine>.json;<process>.json" --load-filaments <filament>.json
        --outputdir gcode/<name> stl/<name>.stl

then moves gcode/<name>/plate_1.gcode to gcode/<name>.gcode. Without
--need-gcode-file the G-code stays in Creality's temp folder.

Presets are Creality Print's own, by name: the defaults are in the tool's
capabilities.yaml entry and a task can pick others with `machine=`,
`process=` and `filament=`. The hub looks in the user presets folder first
(presets saved in Creality Print), then the system one. The CLI cannot read
a user preset as saved (no "type", parent not resolved), so the hub merges
it onto its parent and passes the merged copy from a temp folder.
"""

import json
import shutil
import tempfile
from pathlib import Path

from app.adapters.base import RunResult
from app.tools.base import ParamError, Tool, parse_params, source_files

SOURCE_DIR = "stl"
OUTPUT_DIR = "gcode"
KINDS = ("machine", "process", "filament")
SLICED_NAME = "plate_1.gcode"           # what --outputdir gets for plate 1
MAX_INHERITS = 5                        # user preset -> user preset -> ... -> system


class CrealityPrint(Tool):
    name = "creality_print"
    executable = "CrealityPrint"
    check_args = ["--cli", "--help"]    # --version would open the GUI

    def __init__(self):
        self.profiles: Path | None = None           # the system presets: machine/, process/, filament/
        self.user_profiles: Path | None = None      # presets saved in Creality Print
        self.defaults: dict[str, str] = {}

    def configure(self, entry: dict) -> None:
        super().configure(entry)
        for key in ("profiles", "user_profiles"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                setattr(self, key, Path(value.strip()).expanduser())
        self.defaults = {kind: str(entry[kind]) for kind in KINDS if entry.get(kind)}

    def commands(self, params: dict[str, str], workdir: Path) -> list[list[str]]:
        params = dict(params)
        sources = _stls(params.pop("file", ""), workdir)
        chosen = {kind: params.pop(kind, "") or self.defaults.get(kind, "") for kind in KINDS}
        if params:
            raise ParamError(f"Unknown parameter {', '.join(params)}: use file, machine, process or filament")
        paths = {kind: self._preset_file(kind, name) for kind, name in chosen.items()}
        return [
            ["--cli", "--slice", "0", "--need-gcode-file",
             "--load-settings", f"{paths['machine']};{paths['process']}",
             "--load-filaments", paths["filament"],
             "--outputdir", f"{OUTPUT_DIR}/{source.stem}", source.relative_to(workdir).as_posix()]
            for source in sources
        ]

    def run(self, text: str, workdir: Path) -> RunResult:
        """Slice each STL, then move its G-code to gcode/<name>.gcode."""
        try:
            sources = _stls(parse_params(text).get("file", ""), workdir)
        except ParamError:
            return super().run(text, workdir)       # reports the bad input
        for source in sources:
            (workdir / OUTPUT_DIR / source.stem).mkdir(parents=True, exist_ok=True)
        try:
            result = super().run(text, workdir)
            moved = []
            for source in sources:
                sliced = workdir / OUTPUT_DIR / source.stem / SLICED_NAME
                if sliced.is_file():
                    target = workdir / OUTPUT_DIR / f"{source.stem}.gcode"
                    sliced.replace(target)
                    moved.append(f"G-code: {OUTPUT_DIR}/{target.name}")
                elif result.exit_code == 0:
                    result.exit_code = 1
                    result.stderr = (result.stderr + f"\nNo G-code was made for {source.name}.").strip()
            if moved:
                result.stdout = "\n\n".join(part for part in (result.stdout.rstrip(), "\n".join(moved)) if part)
            return result
        finally:
            for source in sources:
                shutil.rmtree(workdir / OUTPUT_DIR / source.stem, ignore_errors=True)

    def _preset_file(self, kind: str, name: str) -> str:
        """The path to pass for a preset: the system file as it is, or a
        merged copy of a user preset. Raises ParamError if it can't be found."""
        if not name:
            raise ParamError(f"No {kind} preset: set `{kind}` in config/capabilities.yaml or in the task")
        if self._user_file(kind, name) is None:
            return self._system_file(kind, name).as_posix()
        merged = self._resolved(kind, name, 0)
        folder = Path(tempfile.gettempdir()) / "agent-hub" / self.name
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{kind} - {_safe(name)}.json"
        path.write_text(json.dumps(merged, indent=1), encoding="utf-8")
        return path.as_posix()

    def _resolved(self, kind: str, name: str, depth: int) -> dict:
        """A user preset merged onto its parents, ending at a system preset
        (kept as it is: the CLI resolves system presets itself)."""
        user = self._user_file(kind, name)
        if user is None:
            return _read(self._system_file(kind, name))
        if depth >= MAX_INHERITS:
            raise ParamError(f"The {kind} preset {name} inherits too deeply")
        own = _read(user)
        parent = self._resolved(kind, own.get("inherits", ""), depth + 1) if own.get("inherits") else {}
        merged = {**parent, **{k: v for k, v in own.items() if k not in ("inherits", "from")}}
        merged["type"] = kind
        merged["inherits"] = parent.get("inherits", "")
        return merged

    def _user_file(self, kind: str, name: str) -> Path | None:
        if self.user_profiles is None:
            return None
        path = self.user_profiles / kind / f"{name}.json"
        return path if path.is_file() else None

    def _system_file(self, kind: str, name: str) -> Path:
        path = self.profiles / kind / f"{name}.json" if self.profiles else None
        if path is None or not path.is_file():
            raise ParamError(f"There is no {kind} preset named {name!r} in Creality Print")
        return path


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ParamError(f"Could not read the preset {path.name}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in " .@-_" else "_" for c in name)


def _stls(chosen: str, workdir: Path) -> list[Path]:
    return source_files(chosen, workdir, SOURCE_DIR, ".stl", ": run openscad first")
