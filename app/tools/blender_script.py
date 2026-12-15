"""Blender script: run a project's own Blender script again with new
parameters, headless (v0.4 step 6, option b). An agent writes the script
once (tokens once); later runs cost nothing.

    blender --background --factory-startup [<file.blend>] --python <script> -- --<name>=<value> ...

The script runs any Python Blender allows, so this tool is for the hub only:
`hub_only` keeps the MCP server from offering it to agents even if
capabilities.yaml lists them (they would get a way to run any code). The script reads
its parameters after "--" (agent-kit's ak_util.args does that).

Parameters (one name=value per line):
  script=  required: a .py file inside the project (agent-written scripts go in .ai/blender/)
  file=    a .blend inside the project to open first (optional)
  anything else is passed to the script as --name=value
"""

from pathlib import Path

from app.adapters.base import RunResult
from app.tools.base import ParamError, Tool
from app.tools.blender import hub_lines_first


class BlenderScript(Tool):
    name = "blender_script"
    looked_at = True                # IP3: its steps stop for Dan's check when later steps use them
    executable = "blender"          # capabilities.yaml `executable` gives the full path
    heavy_job = "blender"           # one heavy local job at a time (app/heavy_lock.py)
    hub_only = True                 # never offered to agents over MCP (app/mcp_server.py)

    def command_args(self, params: dict[str, str], workdir: Path) -> list[str]:
        params = dict(params)
        script = _inside(params.pop("script", ""), workdir, ".py", "script")
        if script is None:
            raise ParamError("script= is required: a .py file inside the project, e.g. .ai/blender/tree.py")
        opened = _inside(params.pop("file", ""), workdir, ".blend", "file")
        return ["--background", "--factory-startup", *([opened] if opened else []),
                "--python", script, "--", *(f"--{name}={value}" for name, value in params.items())]

    def run(self, text: str, workdir: Path) -> RunResult:
        return hub_lines_first(super().run(text, workdir))


def _inside(value: str, workdir: Path, suffix: str, name: str) -> str | None:
    """The path, relative to the project, if given; ParamError if it is not
    an existing file with that suffix inside the project."""
    value = value.strip()
    if not value:
        return None
    path = (workdir / value).resolve()
    if path.suffix.lower() != suffix or not path.is_relative_to(workdir.resolve()):
        raise ParamError(f"{name}={value} must be a {suffix} file inside the project")
    if not path.is_file():
        raise ParamError(f"{name}={value} does not exist")
    return path.relative_to(workdir.resolve()).as_posix()
