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
RUN_MESSAGE = re.compile(r"^Run (\d+) (?:finished|failed \(exit code -?\d+\)): (.*)$", re.M)
QUESTIONS_MESSAGE = re.compile(r"^Run (\d+) has questions: (.*)$", re.M)     # R6
PROJECT_LINE = re.compile(r"^Project: (.*)$", re.M)
TITLE_CHARS = 80


@dataclass(frozen=True)
class Project:
    """A project as the bot showed it. `uid` and `path` tell it apart from a
    later project that got the same id (SQLite reuses ids)."""
    id: int
    name: str
    uid: str | None = None
    path: str = ""


@dataclass
class Hub:
    """What the bot may do in the hub; each returns text-ready values.

    projects()                    every project
    preview_task(project, form)   (agent that would run it, error)
    start_task(project, form, agent)  (run id, error); refused if routing
                                  no longer picks `agent`, the one confirmed
    preview_plan(project)         (agent that would write the plan, error)
    start_plan(project, goal, agent)  (run id of the planner, error); same
    Each refuses a project whose id now names another one (uid, path).
    status()                      lines: runs in progress, busy projects
    recent_runs(pid | None, n)    dicts: id, title, agent, exit_code, project_name
    run(run_id)                   dict: id, title, project_id, task_type, or None
    plan_fingerprint(project, plan_id)  plans.fingerprint() of it now, or None (PA6)
    approve_plan(project, plan_id, fingerprint)  the plan page's Approve: error or None
    plan_step(project, plan_id, n, action, fingerprint)  its Retry / Skip on step n
    Both write nothing unless the saved plan still has that fingerprint.
    task_form(...)                a task form with the web form's defaults
    answer(project, run_id, text) (run id, error): answer a run's questions (R6)
    """
    projects: Callable[[], list[Project]]
    preview_task: Callable[[Project, dict], tuple[str | None, str | None]]
    start_task: Callable[[Project, dict, str | None], tuple[int | None, str | None]]
    preview_plan: Callable[[Project], tuple[str | None, str | None]]
    start_plan: Callable[[Project, str, str | None], tuple[int | None, str | None]]
    status: Callable[[], list[str]]
    recent_runs: Callable[[int | None, int], list[dict]]
    run: Callable[[int], dict | None]
    task_form: Callable[..., dict]
    plan_fingerprint: Callable[[Project, int], str | None] = lambda project, plan_id: None
    approve_plan: Callable[[Project, int, str], str | None] = lambda *args: "not available"
    plan_step: Callable[[Project, int, int, str, str], str | None] = lambda *args: "not available"
    # CK5: plan_check(project, plan_id, n, "ok" | "change", seen run, notes or name=value lines)
    plan_check: Callable[[Project, int, int, str, int, str], str | None] = lambda *args: "not available"
    answer: Callable[[Project, int, str], tuple[int | None, str | None]] | None = None
    # SP8: card_answer(project, card, "ok" | "change", stage, its revision seen, media digest, notes)
    card_answer: Callable[[Project, str, str, str, str, str, str], str | None] = lambda *args: "not available"


@dataclass
class Command:
    name: str                       # new, plan, runs, status, help, start, followup, answer, unknown
    words: str = ""                 # what follows the command on its first line
    body: str = ""                  # the lines after the first
    overrides: dict = field(default_factory=dict)
    run_id: int | None = None       # followup, answer: the run replied to
    run_title: str = ""             # followup, answer: its title as the message gave it
    project_name: str = ""          # answer: the project as the message gave it


def parse(text: str, reply_to: str | None = None) -> Command | None:
    """A Command for a message, or None for plain chat. A reply to a "Run N
    finished/failed" message is a follow-up on run N."""
    text = (text or "").strip()
    asked = QUESTIONS_MESSAGE.match(reply_to) if reply_to is not None else None
    if asked and text:      # R6: the whole reply is the answers, even "/usr/bin" or "/help"
        project = PROJECT_LINE.search(reply_to)
        return Command("answer", text, "", {}, int(asked.group(1)), asked.group(2).strip(),
                       project.group(1).strip() if project else "")
    if reply_to is not None and not text.startswith("/"):
        found = RUN_MESSAGE.match(reply_to)
        if found and text:
            first, _, rest = text.partition("\n")
            first, overrides = _overrides(first)
            return Command("followup", first, rest.strip(), overrides, int(found.group(1)),
                           found.group(2).strip())
    if not text.startswith("/"):
        return None
    first, _, rest = text.partition("\n")
    head, _, words = first.partition(" ")
    name = head[1:].split("@", 1)[0].lower()        # /new@AgentBot works too
    words, overrides = (words.strip(), {}) if name == "plan" else _overrides(words.strip())   # a goal keeps type=
    known = {"new", "plan", "runs", "status", "help", "start"}
    return Command(name if name in known else "unknown", words, rest.strip(), overrides)


def _overrides(line: str) -> tuple[str, dict]:
    overrides = {key: value for key, value in OVERRIDE.findall(line)}
    return " ".join(OVERRIDE.sub(" ", line).split()), overrides


def match_project(words: str, projects: list[Project]
                  ) -> tuple[Project | None, str, list[tuple[Project, str]]]:
    """(project, the rest of the words, near misses). The longest run of
    leading words that names a project exactly (any case) wins. Otherwise
    no project, and up to 4 near misses, each with the rest of the words
    after the leading words it stands for (a name can be several words)."""
    tokens = words.split()
    by_name = {p.name.casefold(): p for p in projects}
    for n in range(len(tokens), 0, -1):
        found = by_name.get(" ".join(tokens[:n]).casefold())
        if found:
            return found, " ".join(tokens[n:]), []
    best: dict[str, tuple[float, int]] = {}         # name -> (score, words it took)
    for name in by_name:
        span = len(name.split())
        for n in ({span, 1} if len(tokens) >= span else {1}):
            guess = " ".join(tokens[:n]).casefold()
            if not guess:
                continue
            score = difflib.SequenceMatcher(None, guess, name).ratio()
            if name.startswith(guess):
                score = max(score, 0.6)
            if score >= 0.6 and score > best.get(name, (0, 0))[0]:
                best[name] = (score, n)
    ranked = sorted(best.items(), key=lambda item: -item[1][0])[:4]
    near = [(by_name[name], " ".join(tokens[n:])) for name, (_, n) in ranked]
    return None, " ".join(tokens[1:]), near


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
