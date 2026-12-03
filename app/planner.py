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
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import yaml

from app.db import TASK_TYPES
from app.settings import ROOT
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
    rules = raw.get("rules")
    if isinstance(rules, dict):
        for type_name, entries in rules.items():
            config.rules[str(type_name)] = [
                Rule(str(entry["worker"]).lower(), tuple(str(word).lower() for word in entry.get("words") or []))
                for entry in (entries if isinstance(entries, list) else [])
                if isinstance(entry, dict) and entry.get("worker") and isinstance(entry.get("words"), list)
            ]
    return config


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
    verdict: str                # OK, MOVED, BLOCKED or DROPPED
    note: str = ""              # why, when the verdict is not OK
    hint: str = ""              # a keyword rule's suggestion for an agent step
    final: bool = False         # the hub's independent review of the whole plan (W2)
    agent: str = ""             # an agent step's agent picked on the plan page; "" = the router picks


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
               rules: Sequence[Rule] = ()) -> list[Step]:
    """Check every step and return them with a verdict each.

    `tool_health` is each tool's `available()`, `drivers` each tool's
    `can_drive`, `rules` the keyword rules for the project's type. Raises
    PlanError for problems with the plan as a whole.
    """
    counted = [data for data in raw if not data.get("final")]     # the hub's review is extra
    if len(counted) > max_steps:
        raise PlanError(f"The plan has {len(counted)} steps; the most is {max_steps}. "
                        "Split this into milestones")
    steps = [_step(number, data, tool_health, drivers, ollama_available, rules)
             for number, data in enumerate(raw, start=1)]
    _drop_duplicates(steps)
    _final_review(steps)
    _clean_after(steps)
    _refuse_loops(steps)
    return steps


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


def _step(number: int, data: dict, tool_health, drivers, ollama_available, rules) -> Step:
    after = data.get("after") or []
    after = after if isinstance(after, list) else [after]
    task_type = _text(data, "task_type")
    title = _text(data, "title")
    suggested = suggest_worker(title, rules)
    worker = _text(data, "worker").lower() or (suggested[0] if suggested else AGENT)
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
    )
    if not step.title:
        step.verdict, step.note = DROPPED, "no title"
    elif step.worker == AGENT:
        if suggested and suggested[0] != AGENT:
            step.hint = f"\"{suggested[1]}\" usually goes to {suggested[0]}, which costs no tokens"
    elif step.worker == OLLAMA:
        _check_ollama(step, ollama_available)
    else:
        _check_tool(step, tool_health, drivers)
    return step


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
    the plan page can show what was suggested."""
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
        key = (step.worker, step.title.lower(), step.input)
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
Example:
[{"title": "Crop sprites", "worker": "comfyui", "input": "prompt=five pixel-art crops, white background\ncount=5\nout=assets/sprites",
  "reason": "images are free in ComfyUI", "after": []},
 {"title": "Inventory code", "worker": "agent", "input": "Add an inventory that holds the crops", "reason": "game logic needs an agent",
  "after": [1], "task_type": "code"}]"""


def planner_brief(description: str, project: Mapping, workers: Mapping[str, str],
                  rules: Sequence[Rule], max_steps: int, files: Sequence[str] = ()) -> str:
    """The brief that asks an agent for a plan. `workers` is each free
    worker's name and what it does (a tool's docstring); `files` are paths
    already in the project, so the plan builds on them."""
    lines = [
        f"# Plan the next milestone for the project \"{project.get('name', '')}\"",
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
                  "   three-quarter view; set name=<model> and out=assets/concepts.",
                  "2. model3d: image=assets/concepts/<model>.png (after step 1).",
                  "3. mesh_finish: file=assets/models/raw/<model>.glb (after step 2).",
                  "Then sprites: file=assets/models/<model>.glb for a 2D game. For quick filler",
                  "(crate, rock, tree, terrain) use blender_make instead."]
    if "dan_voice" in workers and "dan_video" in workers:
        lines += ["", "## Recipe: a Digital Dan video (the voice and video steps cost no tokens)",
                  "1. agent (task_type docs): write posts/<date>-<slug>/script.yaml in the format of",
                  "   tools/local_avatar/dan_script.py: name (use <date>-<slug>: voice takes are kept",
                  "   by name, so it must be unique), then lines with id, text and pause",
                  "   (optional label, deadpan, brow, image for a cut-away, music). Short lines.",
                  "2. dan_voice: script=posts/<date>-<slug>/script.yaml (after step 1).",
                  "3. dan_video: script=posts/<date>-<slug>/script.yaml (after step 2).",
                  "4. ollama: one caption per platform, file=posts/<date>-<slug>/<platform>-caption.txt.",
                  "Nothing is scheduled or posted in the plan: the owner approves the files first."]
    if rules:
        lines += ["", "## Usual choices"]
        for rule in rules:
            lines.append(f"- {', '.join(rule.words)}: {rule.worker}")
    lines += ["", "## Answer format", PLAN_FORMAT]
    return "\n".join(lines) + "\n"
