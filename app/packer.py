"""Builds the brief for a task: plain markdown, under a size budget.

Sections, in order (see docs/features/context-packer.md):
task, earlier runs in the thread (follow-ups and plan steps), project
summary, project state (STATE.md), recent decisions, named files, guides
for the tools the task names, the project type's checklist, output rules.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app import look

DEFAULT_BUDGET_CHARS = 24000
DECISION_LINES = 10
DECISION_LINES_WHEN_CUT = 5
TEXT_TYPES = ("code", "doc", "data")    # asset types whose contents can be inlined
SUMMARY_KEYS = ("name", "type", "goal", "stack", "conventions")
REPORT_CHARS = 4000     # the end of each earlier run's report; that is where the summary is
STATE_CHARS = 4000      # STATE.md in the brief, at most (its start is kept)
STATE_CHARS_WHEN_CUT = 1500

OUTPUT_RULES = """\
- Change only what this task needs. Stay inside this project folder.
- Do not edit `project.yaml` or anything in `runs/`.
- Do not run `git commit`; the hub commits your changes after the run.
- If this run changed where the project stands, update `STATE.md` (the sections above
  `## Recent runs`; the hub writes that one). Replace stale lines rather than adding,
  and keep the file under 60 lines.
- Finish with a short report: what you changed, which files, and anything left open."""

CHECKLIST_INTRO = (
    "This project's type asks for the checks below. Before you report, do the ones that "
    "apply to this task. In your report, say which you did and what you found, and which "
    "you couldn't do and why.")


@dataclass
class Brief:
    text: str
    budget: int
    inlined: list[str] = field(default_factory=list)    # files sent in full
    cuts: list[str] = field(default_factory=list)       # what was cut to fit

    @property
    def size(self) -> int:
        return len(self.text)

    @property
    def over_budget(self) -> bool:
        return self.size > self.budget


def budget_for(agent: str, capabilities_file: Path) -> int:
    """The agent's `brief_budget_chars` from capabilities.yaml, or the default."""
    try:
        data = yaml.safe_load(capabilities_file.read_text(encoding="utf-8")) or {}
    except OSError:
        data = {}
    entry = data.get(agent) or {}
    return int(entry.get("brief_budget_chars", DEFAULT_BUDGET_CHARS))


def named_assets(text: str, assets: Sequence[Mapping]) -> list[Mapping]:
    """The indexed files whose path appears in the text (either slash style)."""
    text = text.replace("\\", "/")
    found = []
    for asset in assets:
        # The path must stand alone: not part of a longer path or file name.
        pattern = rf"(?<![\w./-]){re.escape(asset['path'])}(?![\w/-]|\.\w)"
        if re.search(pattern, text, flags=re.IGNORECASE):
            found.append(asset)
    return found


def build_brief(
    title: str,
    description: str,
    folder: Path,
    assets: Sequence[Mapping],
    budget: int = DEFAULT_BUDGET_CHARS,
    thread: Sequence[Mapping] = (),
    output_rules: str = OUTPUT_RULES,
    checklist: Sequence[str] | str | None = (),
    guides: Mapping[str, str] | None = None,
    with_look: bool = True,
) -> Brief:
    """Pack the brief. `assets` are the project's asset index rows; `thread`
    is the earlier runs a follow-up continues, oldest first (runs.thread_for).

    Over budget, cut file contents (largest first, replaced by their index
    entry), then the reports of earlier runs (oldest first, never the latest),
    then STATE.md down to 1,500 characters, then decisions down to 5 lines.
    `checklist` is the project type's `checklist:` list. `guides` is tool
    name -> how to write its input (app.tools.tool_guides); last of all, the
    largest guide is left out, with a line saying so. The approved look (AC2;
    `with_look` False for Qwen, which can't see pictures), the task, the
    checklist and the output rules are never cut, so a brief can still end
    up over budget.
    """
    checklist = _checklist(checklist)
    summary = _project_summary(folder)
    approved = look.brief_section(look.looks(folder)) if with_look else ""
    project_state = _state(folder)
    state_chars = STATE_CHARS
    decisions = _decisions(folder)
    named = named_assets(f"{title}\n{description}", assets)
    contents = {a["path"]: _read_text(folder, a) for a in named}
    contents = {path: text for path, text in contents.items() if text is not None}

    with_report = [step["run_id"] for step in thread]
    guides = dict(guides or {})
    dropped: list[str] = []

    def render(decision_lines: int) -> str:
        files = [
            _file_block(a["path"], contents[a["path"]]) if a["path"] in contents else _index_entry(a)
            for a in named
        ]
        earlier = [_thread_step(step, step["run_id"] in with_report) for step in thread]
        tool_guides = [f"### {name}\n{text.strip()}" for name, text in guides.items()]
        tool_guides += [f"### {name}\nLeft out to fit the brief: run `{name} --help` for its own reference."
                        for name in dropped]
        return _render(title, description, earlier, summary, decisions[:decision_lines], files,
                       output_rules, _cut(project_state, state_chars), checklist, tool_guides, approved)

    cuts = []
    text = render(DECISION_LINES)
    while len(text) > budget and contents:
        largest = max(contents, key=lambda path: len(contents[path]))
        del contents[largest]
        cuts.append(f"{largest}: contents replaced by its index entry")
        text = render(DECISION_LINES)
    while len(text) > budget and len(with_report) > 1:
        oldest = with_report.pop(0)
        cuts.append(f"run {oldest}: report left out")
        text = render(DECISION_LINES)
    if len(text) > budget and len(project_state) > STATE_CHARS_WHEN_CUT:
        state_chars = STATE_CHARS_WHEN_CUT
        cuts.append(f"STATE.md cut to {STATE_CHARS_WHEN_CUT} characters")
        text = render(DECISION_LINES)
    if len(text) > budget and len(decisions) > DECISION_LINES_WHEN_CUT:
        cuts.append(f"decisions cut to the first {DECISION_LINES_WHEN_CUT} lines")
        text = render(DECISION_LINES_WHEN_CUT)
    decision_lines = DECISION_LINES_WHEN_CUT if any("decisions cut" in c for c in cuts) else DECISION_LINES
    while len(text) > budget and guides:
        largest = max(guides, key=lambda name: len(guides[name]))
        del guides[largest]
        dropped.append(largest)
        cuts.append(f"{largest} guide left out")
        text = render(decision_lines)
    return Brief(text=text, budget=budget, inlined=list(contents), cuts=cuts)


def _render(
    title: str, description: str, earlier: list[str], summary: dict, decisions: list[str], files: list[str],
    output_rules: str = OUTPUT_RULES, project_state: str = "", checklist: Sequence[str] = (),
    tool_guides: Sequence[str] = (), approved: str = "",
) -> str:
    parts = [f"# Task: {title.strip()}"]
    if description.strip():
        parts.append(description.strip())
    if approved:
        parts.append("## Approved look (locked)\n" + approved)
    if earlier:
        parts.append(
            "## Earlier in this thread\n"
            "This task follows on from the runs below (oldest first). Their changes are already "
            "in the project folder; open the files if you need them.\n\n" + "\n\n".join(earlier)
        )
    parts.append("## Project\n" + "\n".join(
        f"- {key.capitalize()}: {summary.get(key) or '(not set)'}" for key in SUMMARY_KEYS
    ))
    if project_state:
        parts.append("## Project state (from STATE.md)\n" + project_state)
    parts.append("## Recent decisions\n" +("\n".join(decisions) or "None recorded yet."))
    if files:
        parts.append("## Files named in the task\n" + "\n\n".join(files))
    if tool_guides:
        parts.append("## Tool guides\nHow to write input for the tools this task names.\n\n"
                     + "\n\n".join(tool_guides))
    if checklist:
        parts.append("## Checklist\n" + CHECKLIST_INTRO + "\n" + "\n".join(f"- {item}" for item in checklist))
    parts.append("## Output rules\n" + output_rules)
    return "\n\n".join(parts) + "\n"


def _checklist(value) -> list[str]:
    """A type's `checklist:` as non-blank lines. A single string is one item;
    anything that isn't a string or a list is ignored."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip() for item in value if item is not None and str(item).strip()]


def _thread_step(step: Mapping, with_report: bool) -> str:
    """One earlier run: what it was asked, what it changed, what it said."""
    status = "done" if step["exit_code"] == 0 else f"failed, exit code {step['exit_code']}"
    by = step["agent"] + (f", {step['model']}" if step["model"] else "")
    lines = [f"### Run {step['run_id']}: {step['title']} ({by}; {status})"]
    if step["description"].strip():
        lines.append("Asked: " + step["description"].strip())
    changed = ", ".join(f"`{path}`" for path in step["files_changed"]) or "none"
    lines.append(f"Files changed: {changed}")
    report = step["report"].strip()
    if with_report and report:
        if len(report) > REPORT_CHARS:
            report = "[...start cut...]\n" + report[-REPORT_CHARS:]
        lines.append("Agent's report:\n" + fenced(report))
    return "\n".join(lines)


def _project_summary(folder: Path) -> dict:
    try:
        data = yaml.safe_load((folder / "project.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _state(folder: Path) -> str:
    """STATE.md's sections that have something in them, as `### ` headings
    under the brief's own; its comment and empty sections are left out."""
    try:
        text = (folder / "STATE.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    sections: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line.rstrip())
    kept = []
    for heading, body in sections:
        body_text = "\n".join(body).strip()
        if body_text and body_text != "None yet.":
            kept.append(f"### {heading}\n{body_text}")
    return "\n\n".join(kept)


def _cut(text: str, chars: int) -> str:
    return text if len(text) <= chars else text[:chars].rstrip() + "\n[...rest of STATE.md cut...]"


def _decisions(folder: Path) -> list[str]:
    """decisions.md as one line per decision, newest first.

    Two shapes are read. One decision per line (the original rule; the file
    is newest-first). Or, as agents tend to write it, a `## <title>` section
    per decision with bullets under it: each becomes "<title>: <its first
    bullet>", and sections whose titles start with a date are put newest
    first. A top `# Decisions` heading is skipped either way."""
    try:
        text = (folder / "decisions.md").read_text(encoding="utf-8")
    except OSError:
        return []
    lines = [line.rstrip() for line in text.splitlines()]
    if not any(line.startswith("## ") for line in lines):
        return [line for line in lines if line.strip() and not line.startswith("# ")]
    sections: list[tuple[str, list[str]]] = []
    for line in lines:
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
    entries = [(title, _first_point(body)) for title, body in sections]
    if all(DATE.match(title) for title, _ in entries):
        entries.sort(key=lambda entry: DATE.match(entry[0]).group(0), reverse=True)
    return [_clip(f"- {title}: {point}" if point else f"- {title}") for title, point in entries]


DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
DECISION_CHARS = 240        # one decision's line in the brief, at most


def _first_point(body: list[str]) -> str:
    """The first bullet (or paragraph) of a section, joined onto one line."""
    point: list[str] = []
    for line in body:
        stripped = line.strip()
        if not stripped:
            if point:
                break
            continue
        if stripped[:2] in ("- ", "* ") and point:
            break
        point.append(stripped[2:] if not point and stripped[:2] in ("- ", "* ") else stripped)
    return " ".join(point)


def _clip(line: str) -> str:
    return line if len(line) <= DECISION_CHARS else line[:DECISION_CHARS - 1].rstrip() + "…"


def _read_text(folder: Path, asset: Mapping) -> str | None:
    """A text file's contents, or None if it is binary or cannot be read."""
    if asset["type"] not in TEXT_TYPES:
        return None
    try:
        return (folder / asset["path"]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def fenced(text: str) -> str:
    """The text in a code fence longer than any run of backticks inside it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text.rstrip()}\n{fence}"


def _file_block(path: str, text: str) -> str:
    return f"### `{path}`\n{fenced(text)}"


def _index_entry(asset: Mapping) -> str:
    tags = f", tags: {asset['tags'].replace(',', ', ')}" if asset["tags"] else ""
    return f"- `{asset['path']}` ({asset['type']}, {asset['size']} bytes{tags})"
