"""Tool research (G4): when the catalog has no free tool for what a plan step
needs, an agent looks on the web and proposes up to three catalog entries.

The agent is Claude Code with web search and web fetch only: it can't edit
files or run commands. Its reply is read by the hub (app/proposals.py) and
written to the project's notes/tool-proposals.md; nothing goes into the
catalog or gets installed until a person accepts a proposal on the plan
page, and accepted entries stay `checked: false` (never installed by
themselves).
"""

import copy
from dataclasses import dataclass
from pathlib import Path

import yaml

from app import proposals, toolfinder
from app.settings import SETTINGS_FILE

AGENT = "claude_code"           # the only CLI here whose headless runs can search the web
NOTES = Path("notes") / "tool-proposals.md"
# Only these tools exist in the run (--tools), approved without asking
# (--allowedTools); --restricted ignores user, project and local settings
# and --strict-mcp-config every MCP server, so a web page can't steer it to
# read files, run commands or reach other tools.
WEB_TOOLS = "WebSearch,WebFetch"
RUN_ARGS = ["-p", "--restricted", "--strict-mcp-config", "--permission-mode", "default",
            "--tools", WEB_TOOLS, "--allowedTools", WEB_TOOLS]


@dataclass
class Settings:
    model: str | None = "sonnet"     # a cheap model is enough to look things up


def load_settings(path: Path = SETTINGS_FILE) -> Settings:
    """`tool_research:` in config/settings.yaml; defaults when missing."""
    try:
        raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("tool_research") or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError, AttributeError):
        raw = {}
    model = raw.get("model", "sonnet") if isinstance(raw, dict) else "sonnet"
    return Settings(str(model) if model else None)


def adapter_for(adapter, model: str | None, timeout_s: float):
    """A copy of the Claude Code adapter for one research run: web search and
    fetch only, no project access grants, no agent tools."""
    research = copy.copy(adapter)
    research.run_args = list(RUN_ARGS)
    research.model = model
    research.run_timeout_s = timeout_s
    return research


def _limit(value) -> str:
    return "unknown" if value is None else f"{value:g} GB"


def brief(capability: str, machine: toolfinder.Machine, min_free_gb: float,
          licences: list[str], catalog: dict) -> str:
    """What the research agent is asked."""
    known = sorted({option.id for options in catalog.values() for option in options})
    room = None if machine.free_gb is None else max(machine.free_gb - min_free_gb, 0)
    return f"""Find at most 3 free, locally run tools for this capability: {capability}

This machine: GPU memory {_limit(machine.vram_gb)}, RAM {_limit(machine.ram_gb)},
disk the install may use {_limit(room)}.
Licences that can be installed: {", ".join(licences) or "none listed"}; propose others only
if nothing else exists, and say so in `what`.

Rules:
- Search the web; use official sources (the project's own page, its Hugging Face or
  GitHub repository). Put that page in `source`.
- Every file needs its download url (https), the path it goes to under ComfyUI's
  models folder (`to`, e.g. diffusion_models/name.safetensors), its size in GB and its
  sha256 exactly as the source publishes it (Hugging Face shows it on the file's page).
  If you can't find a sha256, leave the tool out.
- Only method comfy_models (files ComfyUI loads) can be installed here.
- Don't propose these ids, they are known already: {", ".join(known) or "none"}.
- Don't create or edit files and don't run commands: only reply.

Reply with one ```yaml block per tool, like this:

```yaml
id: short-name-1.0
what: one line on what it does and how good it is
source: https://huggingface.co/org/model
licence: Apache-2.0
method: comfy_models
files:
  - url: https://huggingface.co/org/model/resolve/main/model.safetensors
    to: diffusion_models/model.safetensors
    size_gb: 5.2
    sha256: 64 hex characters
needs: {{vram_gb: 8, ram_gb: 16, disk_gb: 6}}
becomes: comfyui workflow=short-name
```

If you find nothing that fits, say why in one paragraph and give no yaml block."""


def record(reply: str, capability: str, run_id: int, catalog: dict, notes: Path, when: str) -> int:
    """Write the reply's proposals (with what is wrong with each) to the
    notes file; how many there were."""
    entries = proposals.extract(reply)
    proposals.append_notes(notes, capability, run_id, when, entries,
                           [proposals.check(entry, catalog) for entry in entries])
    return len(entries)
