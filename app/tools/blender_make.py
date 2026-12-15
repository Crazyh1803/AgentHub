"""Blender make: quick low-poly models from the hub's own generators, for
filler and prototypes, headless (v0.4 step 6, option a). No agent, no
tokens, no image needed.

    blender --background --factory-startup --python app/tools/scripts/generators.py --
        <make> assets/models/<name>.glb assets/previews/<name>.png <seed> <size> <height>

Parameters (one name=value per line):
  make=    required: crate, rock, tree or terrain
  name=    the file name (default: the generator's name)
  seed=    the same seed gives the same model (default 1)
  size=    across, in metres, 0.1-100 (default 1; terrain 20)
  height=  terrain only: hill height in metres, 0-50 (default 2)
"""

import re
from pathlib import Path

from app.adapters.base import RunResult
from app.tools.base import ParamError, Tool, number_param
from app.tools.blender import hub_lines_first

GENERATORS = ("crate", "rock", "tree", "terrain")
MODEL_DIR = "assets/models"
PREVIEW_DIR = "assets/previews"
SCRIPT = Path(__file__).parent / "scripts" / "generators.py"


class BlenderMake(Tool):
    name = "blender_make"
    looked_at = True                # IP3: its steps stop for Dan's check when later steps use them
    executable = "blender"          # capabilities.yaml `executable` gives the full path
    heavy_job = "blender"           # one heavy local job at a time (app/heavy_lock.py)

    def command_args(self, params: dict[str, str], workdir: Path) -> list[str]:
        params = dict(params)
        make = params.pop("make", "").strip().lower()
        if make not in GENERATORS:
            raise ParamError(f"make= is required: one of {', '.join(GENERATORS)}")
        name = params.pop("name", "").strip() or make
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", name):
            raise ParamError(f"name={name}: use letters, digits, _ and - only")
        seed = number_param(params, "seed", 1, 0, 2**31 - 1)
        size = number_param(params, "size", 20 if make == "terrain" else 1, 0.1, 100, whole=False)
        height = number_param(params, "height", 2, 0, 50, whole=False)
        if params:
            raise ParamError(f"Unknown parameter {', '.join(params)}: use make, name, seed, size or height")
        return ["--background", "--factory-startup", "--python", SCRIPT.as_posix(), "--", make,
                f"{MODEL_DIR}/{name}.glb", f"{PREVIEW_DIR}/{name}.png", str(seed), f"{size:g}", f"{height:g}"]

    def run(self, text: str, workdir: Path) -> RunResult:
        return hub_lines_first(super().run(text, workdir))
