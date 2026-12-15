"""Sprites: render a 3D model from evenly spaced angles, for a 2D game, in
Blender, headless (v0.4 step 6).

For each assets/models/<name>.glb (or only file=..., a .glb or a .blend)
the hub runs

    blender --background --factory-startup [<file.blend>] --python app/tools/scripts/sprites.py --
        <file.glb or -> assets/sprites/<name> <name> <dirs> <size> <elevation>

One orthographic camera fitted to the whole model, so every frame has the
same scale; transparent background. Files: <out>/<name>/<name>_<degrees>.png,
0 being the model's front.

Parameters (one name=value per line):
  file=       one .glb or .blend inside the project (default: every .glb in assets/models)
  dirs=       how many angles, 1-16 (default 8)
  size=       pixels per side, 16-1024 (default 128)
  elevation=  camera height in degrees, 0-90 (default 30; 0 is side-on, 90 top-down)
  out=        the folder for the sprite folders (default assets/sprites)
"""

from pathlib import Path

from app.adapters.base import RunResult
from app.tools.base import ParamError, Tool, number_param, source_files
from app.tools.blender import hub_lines_first

MODEL_DIR = "assets/models"
OUT_DIR = "assets/sprites"
SCRIPT = Path(__file__).parent / "scripts" / "sprites.py"


class Sprites(Tool):
    name = "sprites"
    looked_at = True                # IP3: its steps stop for Dan's check when later steps use them
    executable = "blender"          # capabilities.yaml `executable` gives the full path
    heavy_job = "blender"           # one heavy local job at a time (app/heavy_lock.py)

    def commands(self, params: dict[str, str], workdir: Path) -> list[list[str]]:
        params = dict(params)
        chosen = params.pop("file", "").strip()
        suffix = ".blend" if chosen.lower().endswith(".blend") else ".glb"
        sources = source_files(chosen, workdir, MODEL_DIR, suffix)
        dirs = number_param(params, "dirs", 8, 1, 16)
        size = number_param(params, "size", 128, 16, 1024)
        elevation = number_param(params, "elevation", 30, 0, 90, whole=False)
        out = params.pop("out", "").strip() or OUT_DIR
        if not (workdir / out).resolve().is_relative_to(workdir.resolve()):
            raise ParamError(f"out={out} must be a folder inside the project")
        if params:
            raise ParamError(f"Unknown parameter {', '.join(params)}: use file, dirs, size, elevation or out")
        commands = []
        for source in sources:
            path = source.relative_to(workdir).as_posix()
            opened = [path] if suffix == ".blend" else []
            commands.append(["--background", "--factory-startup", *opened, "--python", SCRIPT.as_posix(), "--",
                             "-" if opened else path, f"{Path(out).as_posix()}/{source.stem}", source.stem,
                             str(dirs), str(size), f"{elevation:g}"])
        return commands

    def run(self, text: str, workdir: Path) -> RunResult:
        return hub_lines_first(super().run(text, workdir))
