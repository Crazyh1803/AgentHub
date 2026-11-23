"""Builds the brief for a task: plain markdown, under a size budget.

Sections, in order (see ARCHITECTURE.md, "Context packer"):
task, earlier runs in the thread (follow-ups only), project summary, recent
decisions, named files, output rules.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_BUDGET_CHARS = 24000
DECISION_LINES = 10
DECISION_LINES_WHEN_CUT = 5
TEXT_TYPES = ("code", "doc", "data")    # asset types whose contents can be inlined
SUMMARY_KEYS = ("name", "type", "goal", "stack", "conventions")
REPORT_CHARS = 4000     # the end of each earlier run's report; that is where the summary is

OUTPUT_RULES = """\
- Change only what this task needs. Stay inside this project folder.
- Do not edit `project.yaml` or anything in `runs/`.
- Do not run `git commit`; the hub commits your changes after the run.
- Finish with a short report: what you changed, which files, and anything left open."""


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
) -> Brief:
    """Pack the brief. `assets` are the project's asset index rows; `thread`
    is the earlier runs a follow-up continues, oldest first (runs.thread_for).

    Over budget, cut file contents (largest first, replaced by their index
    entry), then the reports of earlier runs (oldest first, never the latest),
    then decisions down to 5 lines. The task and the output rules are never
    cut, so a brief can still end up over budget.
    """
    summary = _project_summary(folder)
    decisions = _decisions(folder)
    named = named_assets(f"{title}\n{description}", assets)
    contents = {a["path"]: _read_text(folder, a) for a in named}
    contents = {path: text for path, text in contents.items() if text is not None}

    with_report = [step["run_id"] for step in thread]

    def render(decision_lines: int) -> str:
        files = [
            _file_block(a["path"], contents[a["path"]]) if a["path"] in contents else _index_entry(a)
            for a in named
        ]
        earlier = [_thread_step(step, step["run_id"] in with_report) for step in thread]
        return _render(title, description, earlier, summary, decisions[:decision_lines], files,
                       output_rules)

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
    if len(text) > budget and len(decisions) > DECISION_LINES_WHEN_CUT:
        cuts.append(f"decisions cut to the first {DECISION_LINES_WHEN_CUT} lines")
        text = render(DECISION_LINES_WHEN_CUT)
    return Brief(text=text, budget=budget, inlined=list(contents), cuts=cuts)


def _render(
    title: str, description: str, earlier: list[str], summary: dict, decisions: list[str], files: list[str],
    output_rules: str = OUTPUT_RULES,
) -> str:
    parts = [f"# Task: {title.strip()}"]
    if description.strip():
        parts.append(description.strip())
    if earlier:
        parts.append(
            "## Earlier in this thread\n"
            "This task follows up on the runs below (oldest first). Their changes are already "
            "in the project folder; open the files if you need them.\n\n" + "\n\n".join(earlier)
        )
    parts.append("## Project\n" + "\n".join(
        f"- {key.capitalize()}: {summary.get(key) or '(not set)'}" for key in SUMMARY_KEYS
    ))
    parts.append("## Recent decisions\n" + ("\n".join(decisions) or "None recorded yet."))
    if files:
        parts.append("## Files named in the task\n" + "\n\n".join(files))
    parts.append("## Output rules\n" + output_rules)
    return "\n\n".join(parts) + "\n"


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


def _decisions(folder: Path) -> list[str]:
    """The non-blank lines of decisions.md; the file is newest-first."""
    try:
        text = (folder / "decisions.md").read_text(encoding="utf-8")
    except OSError:
        return []
    return [line.rstrip() for line in text.splitlines() if line.strip()]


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
