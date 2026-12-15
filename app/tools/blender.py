"""Blender: scene info, a preview PNG and a GLB export of a project's .blend
files, headless (v0.3 step 7).

For each assets/models/<name>.blend (or only `file=...`) the hub runs

    blender --background --factory-startup assets/models/<name>.blend
        --python app/tools/scripts/blender_hub.py -- info,preview,glb
        assets/models/<name>.glb assets/previews/<name>.png

`do=` picks the actions (a comma list of info, preview, glb; all three by
default). The script opens the file and never saves it. --factory-startup
keeps the user's Blender add-ons and preferences out of the run.
"""

from pathlib import Path

from app.adapters.base import RunResult
from app.tools.base import ParamError, Tool, parse_params, source_files

SOURCE_DIR = "assets/models"
PREVIEW_DIR = "assets/previews"
ACTIONS = ("info", "preview", "glb")
SCRIPT = Path(__file__).parent / "scripts" / "blender_hub.py"


class Blender(Tool):
    name = "blender"
    looked_at = True                # IP3: its steps stop for Dan's check when later steps use them
    executable = "blender"          # capabilities.yaml `executable` can give a full path
    heavy_job = "blender"           # one heavy local job at a time (app/heavy_lock.py)

    def makes_pictures(self, params: dict[str, str]) -> bool:
        """IP3: `do=info` only reports the scene's numbers."""
        try:
            return any(action != "info" for action in _actions(params.get("do", "")))
        except ParamError:
            return True

    def commands(self, params: dict[str, str], workdir: Path) -> list[list[str]]:
        params = dict(params)
        sources = source_files(params.pop("file", ""), workdir, SOURCE_DIR, ".blend")
        actions = _actions(params.pop("do", ""))
        if params:
            raise ParamError(f"Unknown parameter {', '.join(params)}: use file or do")
        return [
            ["--background", "--factory-startup", source.relative_to(workdir).as_posix(),
             "--python", SCRIPT.as_posix(), "--", ",".join(actions),
             f"{SOURCE_DIR}/{source.stem}.glb", f"{PREVIEW_DIR}/{source.stem}.png"]
            for source in sources
        ]

    def run(self, text: str, workdir: Path) -> RunResult:
        (workdir / PREVIEW_DIR).mkdir(parents=True, exist_ok=True)
        return hub_lines_first(super().run(text, workdir))


def hub_lines_first(result: RunResult) -> RunResult:
    """Blender's own chatter is long; put the hub's result lines first. Shared
    by every tool that runs a hub script inside Blender."""
    hub_lines = [line for line in result.stdout.splitlines() if line.startswith(("HUB ", "$ "))]
    if hub_lines:
        result.stdout = "\n".join(hub_lines) + "\n\n--- Blender output ---\n" + result.stdout
    return result


def _actions(value: str) -> list[str]:
    """The comma list from `do=`, in the order given; all of them if empty."""
    actions = [part.strip() for part in value.split(",") if part.strip()] or list(ACTIONS)
    unknown = [action for action in actions if action not in ACTIONS]
    if unknown:
        raise ParamError(f"do={value}: use one or more of {', '.join(ACTIONS)}")
    return list(dict.fromkeys(actions))
