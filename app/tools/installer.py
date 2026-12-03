"""Installer: add or remove a free tool from config/tool_catalog.yaml (G3).
No agent, no tokens. Runs app/install.py as its own process, with the
project as its folder, so each install is a run with its log and a line in
the project's notes/installs.md.

Parameters (one name=value per line):
  id=      required: the catalog id, e.g. wan21-t2v-1.3b
  action=  install (default), auto (an automatic install: the
           auto_install rules are checked again first), uninstall (deletes only files the hub
           installed, while unchanged) or uninstall-legacy (also files
           logged before the hub recorded file identity, if their sha256
           still matches)
  expect=  for uninstall: the token of the files a Remove confirmed; if
           they changed since, nothing is deleted

Hub only: never offered to agents over MCP.
"""

import re
import sys
from pathlib import Path

from app.tools.base import ParamError, Tool

SCRIPT = Path(__file__).resolve().parent.parent / "install.py"


class Installer(Tool):
    name = "installer"
    executable = sys.executable     # the hub's own Python
    hub_only = True                 # never offered to agents over MCP (app/mcp_server.py)
    in_plans = False                # never a plan worker: installs start from their own button

    def command_args(self, params: dict[str, str], workdir: Path) -> list[str]:
        params = dict(params)
        option_id = params.pop("id", "").strip()
        action = params.pop("action", "install").strip().lower() or "install"
        expect = params.pop("expect", "").strip().lower()
        if params:
            raise ParamError(f"installer has no parameter {sorted(params)[0]} (it takes: id, action, expect)")
        if expect and not re.fullmatch(r"[0-9a-f]{64}", expect):
            raise ParamError("expect= is the 64-character token of the files a Remove confirmed")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", option_id):
            raise ParamError("id= is required: a tool catalog id, e.g. wan21-t2v-1.3b")
        flags = {"install": [], "auto": ["--auto"], "uninstall": ["--uninstall"],
                 "uninstall-legacy": ["--uninstall", "--legacy"]}
        if action not in flags:
            raise ParamError("action must be install, auto, uninstall or uninstall-legacy")
        return [str(SCRIPT), "--id", option_id, *flags[action],
                *(["--expect", expect] if expect and action != "install" else [])]
