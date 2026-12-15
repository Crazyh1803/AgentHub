"""Mesh finish: turn a raw image-to-3D mesh into a game model, in Blender,
headless (v0.4 step 6).

For each assets/models/raw/<name>.glb (or only file=...) the hub runs

    blender --background --factory-startup --python app/tools/scripts/mesh_finish.py --
        assets/models/raw/<name>.glb assets/models/<name>.glb assets/previews/<name>.png
        <tris> <tex> <voxels>

The raw mesh is remeshed into an even surface, reduced to the triangle
budget, UV-unwrapped, and its vertex colours are baked into one texture
image. Then a GLB and a preview.

Parameters (one name=value per line):
  file=    one raw .glb inside the project (default: every .glb in assets/models/raw)
  tris=    triangle budget, 100-200000 (default 5000)
  tex=     texture size in pixels, 256-4096 (default 1024)
  voxels=  remesh detail: voxels across the longest side, 50-400 (default 200)
"""

from pathlib import Path

from app.adapters.base import RunResult
from app.tools.base import ParamError, Tool, number_param, source_files
from app.tools.blender import hub_lines_first

RAW_DIR = "assets/models/raw"
MODEL_DIR = "assets/models"
PREVIEW_DIR = "assets/previews"
SCRIPT = Path(__file__).parent / "scripts" / "mesh_finish.py"


class MeshFinish(Tool):
    name = "mesh_finish"
    looked_at = True                # IP3: its steps stop for Dan's check when later steps use them
    executable = "blender"          # capabilities.yaml `executable` gives the full path
    heavy_job = "blender"           # one heavy local job at a time (app/heavy_lock.py)

    def commands(self, params: dict[str, str], workdir: Path) -> list[list[str]]:
        params = dict(params)
        sources = source_files(params.pop("file", ""), workdir, RAW_DIR, ".glb",
                               " (model3d puts raw meshes there)")
        tris = number_param(params, "tris", 5000, 100, 200000)
        tex = number_param(params, "tex", 1024, 256, 4096)
        voxels = number_param(params, "voxels", 200, 50, 400)
        if params:
            raise ParamError(f"Unknown parameter {', '.join(params)}: use file, tris, tex or voxels")
        return [
            ["--background", "--factory-startup", "--python", SCRIPT.as_posix(), "--",
             source.relative_to(workdir).as_posix(), f"{MODEL_DIR}/{source.stem}.glb",
             f"{PREVIEW_DIR}/{source.stem}.png", str(tris), str(tex), str(voxels)]
            for source in sources
        ]

    def run(self, text: str, workdir: Path) -> RunResult:
        return hub_lines_first(super().run(text, workdir))
