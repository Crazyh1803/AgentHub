"""Bot commands (PA5): parsing, project matching and the hub calls they need.

Pure text work, no Telegram: `parse()` turns a message into a Command, and
`match_project()` finds the project a name means. `Hub` is what the bot may
do in the hub; app/main.py fills it with the same functions the web pages
use (same routing, quota checks, busy lock and packer).
"""

import difflib
import re
from collections.abc import Callable
from dataclasses import dataclass, field

OVERRIDE = re.compile(r"(?<!\S)(type|agent)=(\S+)")
RUN_MESSAGE = re.compile(r"^Run (\d+) (?:finished|failed)\b")
TITLE_CHARS = 80


@dataclass(frozen=True)
class Project:
    id: int
    name: str


@dataclass
class Hub:
    """What the bot may do in the hub; each returns text-ready values.

    projects()                    every project
    preview_task(pid, form)       (agent that would run it, error)
    start_task(pid, form)         (run id, error)
    preview_plan(pid)             (agent that would write the plan, error)
    start_plan(pid, goal)         (run id of the planner, error)
    status()                      lines: runs in progress, busy projects
    recent_runs(pid | None, n)    dicts: id, title, agent, exit_code, project_name
    run(run_id)                   dict: id, title, project_id, task_type, or None
    task_form(...)                a task form with the web form's defaults
    """
    projects: Callable[[], list[Project]]
    preview_task: Callable[[int, dict], tuple[str | None, str | None]]
    start_task: Callable[[int, dict], tuple[int | None, str | None]]
    preview_plan: Callable[[int], tuple[str | None, str | None]]
    start_plan: Callable[[int, str], tuple[int | None, str | None]]
    status: Callable[[], list[str]]
    recent_runs: Callable[[int | None, int], list[dict]]
    run: Callable[[int], dict | None]
    task_form: Callable[..., dict]


@dataclass
class Command:
    name: str                       # new, plan, runs, status, help, start, followup, unknown
    words: str = ""                 # what follows the command on its first line
    body: str = ""                  # the lines after the first
    overrides: dict = field(default_factory=dict)
    run_id: int | None = None       # followup: the run replied to


def parse(text: str, reply_to: str | None = None) -> Command | None:
    """A Command for a message, or None for plain chat. A reply to a "Run N
    finished/failed" message is a follow-up on run N."""
    text = (text or "").strip()
    if reply_to is not None and not text.startswith("/"):
        found = RUN_MESSAGE.match(reply_to)
        if found and text:
            first, _, rest = text.partition("\n")
            first, overrides = _overrides(first)
            return Command("followup", first, rest.strip(), overrides, int(found.group(1)))
    if not text.startswith("/"):
        return None
    first, _, rest = text.partition("\n")
    head, _, words = first.partition(" ")
    name = head[1:].split("@", 1)[0].lower()        # /new@AgentBot works too
    words, overrides = _overrides(words.strip())
    known = {"new", "plan", "runs", "status", "help", "start"}
    return Command(name if name in known else "unknown", words, rest.strip(), overrides)


def _overrides(line: str) -> tuple[str, dict]:
    overrides = {key: value for key, value in OVERRIDE.findall(line)}
    return " ".join(OVERRIDE.sub(" ", line).split()), overrides


def match_project(words: str, projects: list[Project]) -> tuple[Project | None, str, list[Project]]:
    """(project, the rest of the words, near misses). The longest run of
    leading words that names a project exactly (any case) wins. Otherwise
    no project, and the near misses for the first word (or all words)."""
    tokens = words.split()
    by_name = {p.name.casefold(): p for p in projects}
    for n in range(len(tokens), 0, -1):
        found = by_name.get(" ".join(tokens[:n]).casefold())
        if found:
            return found, " ".join(tokens[n:]), []
    if not tokens:
        return None, "", []
    guess = tokens[0].casefold()
    names = list(by_name)
    close = difflib.get_close_matches(guess, names, n=4, cutoff=0.5)
    close += [name for name in names if name.startswith(guess) and name not in close]
    return None, " ".join(tokens[1:]), [by_name[name] for name in close[:4]]


def title_and_description(first: str, body: str) -> tuple[str, str]:
    """A task title from the first line (cut to 80 characters; the whole
    line then goes in the description too) and the description."""
    if len(first) <= TITLE_CHARS:
        return first, body
    title = first[:TITLE_CHARS - 1].rstrip() + "…"
    return title, "\n\n".join(part for part in (first, body) if part)


HELP = """Commands:
/status - what is running now
/runs [project] - the last 5 runs
/new <project> <title> - a task; more lines become its description.
    Add type=<type> or agent=<agent> to choose them.
/plan <project> <goal> - a plan draft, like the Plan button
Reply to a "Run ... finished" message to follow up on that run.
Anything that uses tokens asks you to press Start first."""
