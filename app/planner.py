"""Plans (v0.4 step 1): read and check a plan before anything runs.

A plan is a list of steps, each given to the cheapest worker that can do it:
a hub tool (no tokens), `ollama` (Qwen, no tokens) or `agent` (the router
picks which). Whoever writes the plan, it is only a suggestion: every step
passes the same checks a hand-made tool task does, and a step that fails them
goes to an agent instead of becoming a broken tool run. Nothing here runs
anything or reads a model; it is pure, so it is easy to test.

Step fields (JSON):
    title     what the step makes (required)
    worker    a tool name, "ollama" or "agent" (default "agent")
    input     a tool's `name=value` lines, or the brief for Qwen or an agent
    reason    why this worker, shown on the plan page
    after     step numbers (1-based) this step waits for
    file      where a Qwen step writes its answer, inside the project
    task_type for agent steps: one of TASK_TYPES (default "other")

Keyword rules (v0.4 step 2, `config/planner.yaml`): obvious steps and the
worker that does them for free. A step with no worker gets the matching one,
and an agent step that matches a free worker gets a hint on the plan page.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

import yaml

from app.db import TASK_TYPES
from app.settings import ROOT
from app import repaint
from app.router import pick_tool
from app.tools.base import ParamError, parse_params

AGENT = "agent"
OLLAMA = "ollama"
MAX_STEPS = 12      # Dan, 2026-11-27: one milestone at a time
CONFIG_FILE = ROOT / "config" / "planner.yaml"

OK = "ok"
MOVED = "moved to agent"
BLOCKED = "blocked"     # right worker, but it can't run now (not started, not set up)
DROPPED = "dropped"
NEEDS = "needs tool"    # G1: a step only a tool can do, and no tool here does it
NO_WORKER = "none"      # the worker of a NEEDS step


class PlanError(ValueError):
    """The plan as a whole can't be used: not JSON, too long, or a loop."""


@dataclass
class Rule:
    worker: str
    words: tuple[str, ...]


@dataclass
class PlannerConfig:
    max_steps: int = MAX_STEPS
    task_type: str = "docs"                     # how the router sees the planner's run
    models: dict[str, str] = field(default_factory=dict)    # agent -> model for planning
    rules: dict[str, list[Rule]] = field(default_factory=dict)  # project type (or default) -> rules
    capabilities: dict[str, tuple[str, ...]] = field(default_factory=dict)  # G1: what only tools do -> tools
    picture_agents: tuple[str, ...] = ()        # PM2: agents that can draw, first choice first
    picture_helpers: tuple[str, ...] = ()       # PM3: agents that look at a picture and write better settings

    def rules_for(self, project_type: str) -> list[Rule]:
        """The type's own rules first, then the default ones."""
        return [*self.rules.get(project_type, []), *self.rules.get("default", [])]


def load_config(path: Path = CONFIG_FILE) -> PlannerConfig:
    """`config/planner.yaml`; defaults for anything missing or malformed."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    config = PlannerConfig()
    if isinstance(raw.get("max_plan_steps"), int) and raw["max_plan_steps"] > 0:
        config.max_steps = raw["max_plan_steps"]
    if raw.get("planner_task_type") in TASK_TYPES:
        config.task_type = raw["planner_task_type"]
    models = raw.get("planner_models")
    if isinstance(models, dict):
        config.models = {str(agent): str(model) for agent, model in models.items() if model}
    for key in ("picture_agents", "picture_helpers"):
        if isinstance(raw.get(key), list):
            setattr(config, key, tuple(str(name) for name in raw[key]))
    capabilities = raw.get("capabilities")
    if isinstance(capabilities, dict):
        config.capabilities = {
            capability_name(name): tuple(str(worker).lower() for worker in workers or [])
            for name, workers in capabilities.items() if isinstance(workers, list) or workers is None
        }
    rules = raw.get("rules")
    if isinstance(rules, dict):
        for type_name, entries in rules.items():
            config.rules[str(type_name)] = [
                Rule(str(entry["worker"]).lower(), tuple(str(word).lower() for word in entry.get("words") or []))
                for entry in (entries if isinstance(entries, list) else [])
                if isinstance(entry, dict) and entry.get("worker") and isinstance(entry.get("words"), list)
            ]
    return config


def capability_name(text) -> str:
    """`Video generation` and `video_generation` are the same capability."""
    return "_".join(str(text).lower().split())


def suggest_worker(text: str, rules: Sequence[Rule]) -> tuple[str, str] | None:
    """(worker, matched word) for the first rule with a word in `text`, as a
    whole word or phrase in any case; None when nothing matches."""
    lowered = text.lower()
    for rule in rules:
        for word in rule.words:
            if re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", lowered):
                return rule.worker, word
    return None


@dataclass
class Step:
    number: int                 # 1-based, as written in the plan
    title: str
    worker: str
    input: str
    reason: str
    after: tuple[int, ...]
    file: str | None
    task_type: str
    verdict: str                # OK, MOVED, BLOCKED, NEEDS or DROPPED
    note: str = ""              # why, when the verdict is not OK
    hint: str = ""              # a keyword rule's suggestion for an agent step
    final: bool = False         # the hub's independent review of the whole plan (W2)
    agent: str = ""             # an agent step's agent picked on the plan page; "" = the router picks
    needs: str = ""             # G1: what the step needs a tool for, e.g. video_generation
    install: str = ""           # G3b: the catalog option installed by itself before it runs
    no_free: bool = False       # G5: no free option fits (or none exists): it fails with paid advice
    uses: str = ""              # G3b: the installed catalog option this `needs` step runs as
    given_input: str = ""       # G3b: with uses, the step's own input (before the option's parameters)
    check: bool = False         # CK1: stop after this step for Dan's check
    look_for: str = ""          # AC1: the one question his check asks
    shows: str = ""             # AC1: "picture" if his check needs one; "" = whatever it made
    look: str = ""              # AC2: the approved look its picture must match, or "none"; "" = not said
    draws: bool = False         # PM2: an agent step that draws with the agent's own picture tool


PICTURE = "picture"
LOOK_FOR_CHARS = 300

FINAL_TITLE = "Independent review"
FINAL_INPUT = ("Review everything this plan built, as a reviewer who wrote none of it. Check that "
               "it works, matches what each step asked for, and has no bugs. List each problem "
               "as HIGH, MED or LOW with the file and line. Do not change any files.")
FINAL_NOTE = "added by the hub: an agent that worked on none of this plan's steps reviews it"


def parse_plan(text: str) -> list[dict]:
    """The steps from a planner's answer: a JSON list, or an object with a
    `steps` list. A ```json fence around it is allowed (models add one)."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        # A model may still say a sentence around it: try the outermost [...] or {...}.
        start = min((i for i in (text.find("["), text.find("{")) if i >= 0), default=-1)
        end = max(text.rfind("]"), text.rfind("}"))
        try:
            data = json.loads(text[start:end + 1]) if 0 <= start < end else None
        except json.JSONDecodeError:
            data = None
        if data is None:
            raise PlanError(f"The plan is not valid JSON: {exc}") from None
    if isinstance(data, dict):
        data = data.get("steps")
    if not isinstance(data, list) or not data:
        raise PlanError("The plan must be a non-empty list of steps")
    if not all(isinstance(step, dict) for step in data):
        raise PlanError("Every step must be an object")
    return data


def check_plan(raw: list[dict], tool_health: Mapping[str, bool], drivers: Mapping[str, list[str]],
               ollama_available: bool, max_steps: int = MAX_STEPS,
               rules: Sequence[Rule] = (),
               capabilities: Mapping[str, Sequence[str]] | None = None) -> list[Step]:
    """Check every step and return them with a verdict each.

    `tool_health` is each tool's `available()`, `drivers` each tool's
    `can_drive`, `rules` the keyword rules for the project's type,
    `capabilities` which tools can do what a `needs` step asks for. Raises
    PlanError for problems with the plan as a whole.
    """
    counted = [data for data in raw if not data.get("final")]     # the hub's review is extra
    if len(counted) > max_steps:
        raise PlanError(f"The plan has {len(counted)} steps; the most is {max_steps}. "
                        "Split this into milestones")
    steps = [_step(number, data, tool_health, drivers, ollama_available, rules, capabilities or {})
             for number, data in enumerate(raw, start=1)]
    _drop_duplicates(steps)
    _final_review(steps)
    _clean_after(steps)
    _refuse_loops(steps)
    _refuse_turning(steps)
    return steps


def _refuse_turning(steps: list[Step]) -> None:
    """PS3: a repaint asked for a view its picture doesn't show is blocked."""
    rows = [asdict(step) for step in steps]
    for step, row in zip(steps, rows):
        why = repaint.problem(step.input, row, rows) if step.verdict in (OK, BLOCKED) else ""
        if why:
            step.verdict, step.note = BLOCKED, why


def _final_review(steps: list[Step]) -> None:
    """Every plan with agent steps ends with one independent review that
    waits for all of them (Dan, 2026-11-27). A review step that already
    waits for every other agent step counts as it; otherwise the hub adds
    one, also after it was deleted. Its `after` is worked out again on each
    check, so steps added later are reviewed too."""
    kept = [s for s in steps if s.verdict != DROPPED]
    finals = [s for s in kept if s.final]
    if not finals:
        for step in reversed(kept):
            others = {s.number for s in kept if s.worker == AGENT and s is not step}
            if step.worker == AGENT and step.task_type == "review" and others and others <= set(step.after):
                step.final = True
                finals = [step]
                break
    for extra in finals[:-1]:
        extra.verdict, extra.note = DROPPED, "the plan has one independent review already"
    final = finals[-1] if finals else None
    work = [s.number for s in kept if s.worker == AGENT and s is not final and not s.final]
    if not work:
        if final is not None:
            final.verdict, final.note = DROPPED, "no agent step for an independent review to check"
        return
    if final is None:
        final = Step(number=len(steps) + 1, title=FINAL_TITLE, worker=AGENT, input=FINAL_INPUT,
                     reason="every plan is reviewed by an agent that did none of it", after=(),
                     file=None, task_type="review", verdict=OK, note=FINAL_NOTE, final=True)
        steps.append(final)
    final.worker, final.task_type = AGENT, "review"
    final.after = tuple(sorted(set(final.after) | set(work)))


def _text(data: dict, name: str) -> str:
    value = data.get(name)
    return value.strip() if isinstance(value, str) else ""


def _step(number: int, data: dict, tool_health, drivers, ollama_available, rules, capabilities) -> Step:
    after = data.get("after") or []
    after = after if isinstance(after, list) else [after]
    task_type = _text(data, "task_type")
    title = _text(data, "title")
    suggested = suggest_worker(title, rules)
    needs = capability_name(_text(data, "needs"))
    worker = _text(data, "worker").lower()
    if needs and worker in ("", NO_WORKER):     # once a step has a worker, it keeps it
        worker = _tool_for(needs, capabilities, tool_health, drivers)
    worker = worker or (suggested[0] if suggested else AGENT)
    step = Step(
        number=number,
        title=title,
        worker=worker,
        input=_text(data, "input"),
        reason=_text(data, "reason"),
        after=tuple(n for n in after if isinstance(n, int) and not isinstance(n, bool)),
        file=_text(data, "file") or None,
        task_type=task_type if task_type in TASK_TYPES else "other",
        verdict=OK,
        final=bool(data.get("final")),
        agent=_text(data, "agent") if worker == AGENT else "",
        needs=needs,
        check=data.get("check") is True,
        look_for=" ".join(_text(data, "look_for").split())[:LOOK_FOR_CHARS],
        shows=PICTURE if _text(data, "shows").lower() == PICTURE else "",
        look=" ".join(_text(data, "look").split())[:LOOK_FOR_CHARS],
        draws=data.get("draws") is True and worker == AGENT,
    )
    if not step.title:
        step.verdict, step.note = DROPPED, "no title"
    elif step.worker == NO_WORKER:
        step.verdict, step.note = NEEDS, _needs_note(needs, capabilities)
    elif step.worker == AGENT:
        if suggested and suggested[0] != AGENT and not step.draws:
            step.hint = f"\"{suggested[1]}\" usually goes to {suggested[0]}, which costs no tokens"
    elif step.worker == OLLAMA:
        _check_ollama(step, ollama_available)
    else:
        _check_tool(step, tool_health, drivers)
    if step.needs and step.verdict == BLOCKED:
        others = [w for w in capabilities.get(step.needs, ())
                  if w != step.worker and tool_health.get(w) and "hub" in drivers.get(w, [])]
        if others:
            step.note += f"; or pick {' or '.join(others)} on the plan page and check its input"
    return step


def _tool_for(needs: str, capabilities, tool_health, drivers) -> str:
    """The tool for a `needs` step: the first listed one that is up and the
    hub may run here; else the first the hub may run (it is then blocked,
    with the reason); else NO_WORKER. Never an agent: a step that needs a
    tool is not given to one without the owner choosing it."""
    listed = [w for w in capabilities.get(needs, ()) if w in tool_health and "hub" in drivers.get(w, [])]
    up = [w for w in listed if tool_health[w]]
    return (up or listed or [NO_WORKER])[0]


def _needs_note(needs: str, capabilities) -> str:
    if not needs:
        return "no worker; pick one, or give it to an agent (uses tokens)"
    known = "" if needs in capabilities else f" ({needs} is not a capability in config/planner.yaml)"
    return (f"needs a tool for {needs}, and nothing here can do it{known}. "
            "Add a tool, pick another worker, or delete the step")


def _check_ollama(step: Step, available: bool) -> None:
    if step.file and not _inside_project(step.file):
        _move(step, f"file={step.file} must be a relative path inside the project")
    elif not available:
        step.verdict = BLOCKED
        step.note = "Ollama is not running; start it, or give this step to an agent (uses tokens)"


def _check_tool(step: Step, tool_health, drivers) -> None:
    if step.worker not in tool_health:
        _move(step, f"there is no tool called {step.worker}")
        return
    try:
        parse_params(step.input)
    except ParamError as exc:
        _move(step, f"bad input for {step.worker}: {exc}")
        return
    route = pick_tool(step.worker, tool_health, drivers.get(step.worker, []))
    if route.agent is None:
        step.verdict, step.note = BLOCKED, route.reason


def _move(step: Step, why: str) -> None:
    """Give the step to an agent. The original worker stays in the note, so
    the plan page can show what was suggested. A step that needs a tool (G1)
    is blocked instead: only the owner gives it to an agent."""
    if step.needs:
        step.verdict, step.note = BLOCKED, f"{why}; fix that, or pick another worker"
        return
    step.note = f"suggested {step.worker}, but {why}"
    step.worker, step.verdict = AGENT, MOVED


def _inside_project(path: str) -> bool:
    p = PurePosixPath(path.replace("\\", "/"))
    return not p.is_absolute() and ":" not in path and ".." not in p.parts


def _drop_duplicates(steps: list[Step]) -> None:
    """A step identical to an earlier one is dropped; steps waiting for it
    wait for the earlier one instead."""
    seen: dict[tuple, int] = {}
    for step in steps:
        if step.verdict == DROPPED:
            continue
        key = (step.worker, step.title.lower(), step.input, step.needs)
        if key in seen:
            step.verdict, step.note = DROPPED, f"same as step {seen[key]}"
            for other in steps:
                other.after = tuple(seen[key] if n == step.number else n for n in other.after)
        else:
            seen[key] = step.number


def _clean_after(steps: list[Step]) -> None:
    """Keep only references to other, existing, kept steps, once each."""
    kept = {s.number for s in steps if s.verdict != DROPPED}
    for step in steps:
        step.after = tuple(dict.fromkeys(n for n in step.after if n in kept and n != step.number))


def _refuse_loops(steps: list[Step]) -> None:
    waits = {s.number: s.after for s in steps if s.verdict != DROPPED}
    done: set[int] = set()

    def visit(number: int, path: list[int]) -> None:
        if number in path:
            loop = path[path.index(number):] + [number]
            raise PlanError("Steps wait for each other in a loop: " + " -> ".join(map(str, loop)))
        if number in done:
            return
        for before in waits[number]:
            visit(before, path + [number])
        done.add(number)

    for number in waits:
        visit(number, [])


def renumber(rows: list[dict]) -> list[dict]:
    """Rows from the plan page, in order, each with the `number` it had and
    `after` in those numbers. Rows marked `delete` go; the rest are numbered
    1, 2, ... again and `after` follows them (references to deleted rows go)."""
    kept = [row for row in rows if not row.get("delete")]
    new_number = {row.get("number"): index for index, row in enumerate(kept, start=1)
                  if isinstance(row.get("number"), int)}
    result = []
    for row in kept:
        after = [new_number[n] for n in row.get("after") or [] if n in new_number]
        result.append({k: v for k, v in row.items() if k not in ("number", "delete")} | {"after": after})
    return result


HEADING = "# Plan the next milestone for the project"    # how a planner run's brief starts

PLAN_FORMAT = """\
Reply with only a JSON list of steps, no other text. Each step is an object:
  "title":     what the step makes, a few words
  "worker":    who does it (one of the names under Workers)
  "input":     for a tool, its parameters as name=value lines (\n between
               lines); for "ollama" or "agent", the instructions
  "reason":    why this worker, one short sentence
  "after":     numbers of earlier steps it needs (1 is the first step); [] if none
  "file":      for "ollama" steps: the file to write its answer to, e.g. notes/items.md
  "task_type": for "agent" steps: code, review, docs or other
  "needs":     only when no worker listed can do the step: leave "worker" out
               and name what it needs, one of the capabilities listed
  "check":     true to stop after this step so the owner can look at what it
               made and approve it or ask for changes; leave it out otherwise
  "look_for":  with "check": one plain question the owner can answer by looking,
               e.g. "Do the shoulders and face match the approved hero?"
  "shows":     with "check": "picture" if the step must make a picture to look at
  "draws":     for "agent" steps: true if the agent must draw a new picture itself
Example:
[{"title": "Crop sprites", "worker": "comfyui", "input": "prompt=five pixel-art crops, white background\ncount=5\nout=assets/sprites",
  "reason": "images are free in ComfyUI", "after": [], "check": true,
  "look_for": "Which crops fit the farm's style best?", "shows": "picture"},
 {"title": "Inventory code", "worker": "agent", "input": "Add an inventory that holds the crops", "reason": "game logic needs an agent",
  "after": [1], "task_type": "code"}]"""


def planner_brief(description: str, project: Mapping, workers: Mapping[str, str],
                  rules: Sequence[Rule], max_steps: int, files: Sequence[str] = (),
                  capabilities: Sequence[str] = (), ask: str = "", looks: Sequence[tuple[str, str]] = (),
                  draws: bool = False) -> str:
    """The brief that asks an agent for a plan. `workers` is each free
    worker's name and what it does (a tool's docstring); `files` are paths
    already in the project, so the plan builds on them; `capabilities` the
    names a step with no worker may need (G1); `ask` the leave to ask
    questions instead of planning (R4), placed before the answer format;
    `looks` the approved looks (AC2), as (name, path); `draws` whether an
    agent that can draw is there (PM2)."""
    lines = [
        f"{HEADING} \"{project.get('name', '')}\"",
        "",
        "You are planning, not building: do not create, edit or run anything.",
        f"Split the work below into at most {max_steps} steps for ONE milestone. If it needs more,",
        "plan only the first milestone and end its last step's title with \"(milestone 1)\".",
        "Give each step to the cheapest worker that can do it well: a tool or \"ollama\" costs",
        "no tokens; \"agent\" (a coding agent) costs tokens, so use it for code, game logic,",
        "build setup and anything the free workers can't do.",
        "Don't add a final review of the whole milestone: the hub adds one itself.",
        "",
        "## What to build",
        description.strip(),
    ]
    if project.get("goal"):
        lines += ["", "## Project goal", str(project["goal"]).strip()]
    if project.get("type"):
        lines += ["", f"Project type: {project['type']}"]
    if files:
        lines += ["", "## Files already in the project", *(f"- {path}" for path in files)]
    lines += ["", "## Workers", "- agent: a coding agent; can read and edit the project's files.",
              "- ollama: a small local model; writes text only (names, item lists, flavor text,",
              "  dialogue, descriptions) into one file. No code."]
    for name, doc in workers.items():
        lines.append(f"- {name}: " + " ".join(doc.split())[:900])
    if "model3d" in workers and "mesh_finish" in workers:
        lines += ["", "## Recipe: a 3D model with no agent",
                  "1. comfyui: a concept image of ONE object on a plain white background,",
                  "   three-quarter view; set name=<model> and out=assets/concepts. \"check\": true:",
                  "   the owner approves the look before the 3D steps.",
                  "2. model3d: image=assets/concepts/<model>.png (after step 1).",
                  "3. mesh_finish: file=assets/models/raw/<model>.glb (after step 2).",
                  "Then sprites: file=assets/models/<model>.glb for a 2D game. For quick filler",
                  "(crate, rock, tree, terrain) use blender_make instead."]
        if "hullyeah" in workers:
            lines += ["4. For a 3D game: hullyeah, input two lines, mode=collision and",
                      "   file=assets/models/<model>.glb (after step 3): convex collision hulls in",
                      "   assets/models/<model>_collision.glb."]
    if "hullyeah" in workers:
        lines += ["", "## hullyeah: full mode only for small raw meshes",
                  "hullyeah with no mode (full) replaces mesh_finish only for a raw mesh of up to",
                  "200,000 triangles (a scan or an imported model, not model3d's, which are millions):",
                  "it cleans, reduces, bakes, and adds two LODs and collision hulls in seconds. The",
                  "hub refuses a bigger mesh in either mode. mode=collision makes hulls for a finished",
                  "model (mesh_finish's are well under the limit); a bigger one needs mesh_finish first."]
    if "sculta" in workers:
        lines += ["", "## Recipe: an exact-size part (sizes matter: a bracket, enclosure, crate, furniture)",
                  "1. agent: write sculta/<part>.sculta, a Sculta-Pipe script with the sizes as named",
                  "   numbers at the top (`width = 400`) and units(\"mm\").",
                  "2. sculta: file=sculta/<part>.sculta (after step 1); add format=stl for printing.",
                  "   A later size change is a sculta step with the same file= and format= and only",
                  "   the changed number (width=<new>): no agent.",
                  "For a 2D game, then sprites: file=assets/models/<part>.glb. Don't run mesh_finish",
                  "on it: its remesh rounds the exact edges. Organic shapes (creatures, rocks) are not",
                  "for sculta."]
    if "dan_voice" in workers and "dan_video" in workers:
        lines += ["", "## Recipe: a Digital Dan video (the voice and video steps cost no tokens)",
                  "1. agent (task_type docs): write posts/<date>-<slug>/script.yaml in the format of",
                  "   tools/local_avatar/dan_script.py: name (use <date>-<slug>: voice takes are kept",
                  "   by name, so it must be unique), then lines with id, text and pause",
                  "   (optional label, deadpan, brow, image for a cut-away, music). Short lines.",
                  "   \"check\": true: the owner approves the script before the voice is made.",
                  "2. dan_voice: script=posts/<date>-<slug>/script.yaml (after step 1).",
                  "3. dan_video: script=posts/<date>-<slug>/script.yaml (after step 2).",
                  "4. ollama: one caption per platform, file=posts/<date>-<slug>/<platform>-caption.txt.",
                  "Nothing is scheduled or posted in the plan: the owner approves the files first."]
    lines += ["", "## Stops for the owner's check",
              "Set \"check\": true on a step whose result later steps build on and that the owner",
              "should see first: a first draft, a concept image, a script, a look or a layout,",
              "before slow or costly steps use it (animation, 3D, video, agent work built on it).",
              "The plan stops after it until the owner approves it or asks for changes; steps",
              "that don't need it keep going. Mark only those few steps (usually 1 to 3), not",
              "routine ones the owner doesn't need to see.",
              "The owner doesn't read code: never set it on a step that only writes code (the",
              "hub's AI review covers that). Give every check a \"look_for\" about how the result",
              "looks or reads, naming what must match and what to watch for, with no technical words.",
              "Pictures of different things (several outfits, several poses) are separate steps:",
              "one image prompt draws one thing.",
              "Pictures and models that later steps build on (concept art, sprite sheets, textures,",
              "3D models) always stop for the owner's check; the hub marks those itself."]
    if "comfyui" in workers:        # IP4: text alone draws a new character every time
        lines += ["", "## Pictures that must match existing art",
                  "ComfyUI never sees the project's art: from text alone it invents a new character",
                  "(a fighter called Rex comes out as a dinosaur). When a picture must match an existing",
                  "character, object or style, give the comfyui step image=<that picture in the project>.",
                  "For a picture an earlier step makes, write image=step:N (N in \"after\"): the hub uses",
                  "the one the owner picks at step N's check. Choose the workflow by what is needed:",
                  "- workflow=flux2-klein-edit: the same character with other hair, clothes, colours or build,",
                  "  as a girl, or standing seen from the side or behind. The prompt is an instruction: what",
                  "  to change, then \"keep everything else exactly the same\", naming the pose, the art style",
                  "  and the outline, never the background: the hub puts it on plain magenta, to cut out",
                  "  later. One change of look for each step.",
                  "- workflow=z-image-turbo-img2img, strength=0.5-0.8: a rough idea or a background. It keeps",
                  "  the pose and view, so it can't turn a character, and it ignores small colour changes.",
                  "- workflow=wan22-i2v: a video that starts from the picture.",
                  "None of them can draw a body in motion (running, jumping, throwing)" + (
                      ": use a drawing step, below." if draws else ". " + (
                          "Ask the owner for a picture of it." if ask else
                          "Say so in the last step's reason and plan only what works without it.")),
                  "After a flux2-klein-edit or drawing step, an agent step cleans the picked picture with a",
                  "script when it is a game sprite: background removed, the look's exact colours and square size.",
                  "An exact recolour of finished art, with nothing redrawn, is also a job for an agent's script."]
    if draws:                       # PM2: an agent with a picture tool of its own
        lines += ["", "## Drawing steps",
                  "Some agents can draw from a picture with their own image tool. Give a new pose of an existing",
                  "character, above all a body in motion, to an \"agent\" step with \"draws\": true and the",
                  "\"look\" it must match; the hub picks an agent that can. It costs tokens, so don't use it for",
                  "what comfyui does. In its input list each pose on its own line: which leg and arm are in front",
                  "(near or far side), which way it faces. The poses of one animation go in one step, at most 6."]
    if looks:                       # AC2: what Dan locked
        lines += ["", "## Approved looks (locked by the owner)", *(f"- {name}: {path}" for name, path in looks),
                  "Give every step that makes or changes a picture, sprite, video or model a \"look\": the",
                  "name of the look above that its result must match, or \"none\" if it shows none of them.",
                  "The hub gives the step that picture and shows it beside the result at the check.",
                  "Build all art of one of them from its picture: never plan steps that redraw it from",
                  "text, or that patch it together from other drawings. A step that must match a look",
                  "also stops for the owner's check before other steps build on it.",
                  *(["A comfyui step takes it as image=<its path>, as above."] if "comfyui" in workers else [])]
    lines += ["", "## What no agent can do",
              "Agents and ollama write text and code only" + (
                  ", except in a drawing step." if draws else ".") + " They can't make other images, speech, music,",
              "sound or video themselves, and must not fake it (no placeholder files)."]
    if capabilities:
        lines += ["A step that needs one of these and that no worker above does: leave \"worker\"",
                  "out and set \"needs\" to one of: " + ", ".join(capabilities) + ".",
                  "The hub then finds a tool for it, or tells the owner what is missing."]
    if rules:
        lines += ["", "## Usual choices"]
        for rule in rules:
            lines.append(f"- {', '.join(rule.words)}: {rule.worker}")
    answer_format = PLAN_FORMAT
    if ask:
        lines += ["", ask]
        answer_format = PLAN_FORMAT.replace(
            "no other text.", "no other text (or, if you ask, only the QUESTIONS block above).", 1)
    lines += ["", "## Answer format", answer_format]
    return "\n".join(lines) + "\n"
