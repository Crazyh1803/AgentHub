"""What the tokens bought (RV9): the numbers of the Value page.

Only reads tasks and runs; deleting this module means deleting the `/value`
route, its template and the links to it. Counts agents' finished runs: a tool
spends no tokens, and a captured idea is no work. What isn't known is said,
never shown as 0: a run without counts, a result Dan said nothing of.
"""

import re
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.runs import QUESTIONS
from app.stopping import EXIT_STOPPED
from app.tokens import LOCAL_AGENTS

PERIODS = {7: "7 days", 30: "30 days", 90: "90 days", 0: "All time"}
DEFAULT_DAYS = 30

# A plan's step keeps its title when it runs again, with new notes or input.
_PLAN_STEP = re.compile(r"(Plan \d+), step \d+: (.*)", re.DOTALL)
_REPLY = "Follow-up: "

_QUERY = """
SELECT runs.id, runs.agent, runs.started_at, runs.exit_code, runs.command, runs.tokens_in, runs.tokens_out,
       runs.accepted, tasks.title, tasks.description, tasks.status, tasks.project_id,
       tasks.follows_run_id,
       projects.name AS project_name, projects.uid AS project_uid
FROM runs JOIN tasks ON tasks.id = runs.task_id JOIN projects ON projects.id = tasks.project_id
WHERE runs.finished_at IS NOT NULL ORDER BY runs.id DESC
"""


@dataclass
class Row:
    """One project's or agent's runs."""
    name: str
    uid: str = ""           # a project's
    runs: int = 0
    worked: int = 0         # ended well with a result
    failed: int = 0
    stopped: int = 0        # by Dan: nobody's failure
    asked: int = 0          # ended with questions: no result yet
    redone: int = 0         # worked, but the same work was run again later
    accepted: int = 0
    rejected: int = 0
    tokens: int = 0         # read and written, in the runs that say
    unknown: int = 0        # runs of a paid agent without counts
    local: int = 0          # runs on this PC's own model
    judged_tokens: int = 0  # of the accepted and rejected runs that say
    accepted_known: int = 0  # accepted runs that say

    @property
    def judged(self) -> int:
        return self.accepted + self.rejected

    @property
    def counted(self) -> int:
        """Runs whose tokens are known."""
        return self.runs - self.unknown - self.local

    @property
    def failed_pct(self) -> int | None:
        return _pct(self.failed, self.worked + self.failed)

    @property
    def redone_pct(self) -> int | None:
        return _pct(self.redone, self.worked)

    @property
    def per_accepted(self) -> int | None:
        """Tokens of the judged runs, the rejected ones too, for each
        accepted one; None: nothing to tell by."""
        return round(self.judged_tokens / self.accepted_known) if self.accepted_known else None

    def add(self, run: sqlite3.Row, redone: bool) -> None:
        self.runs += 1
        if run["exit_code"] == EXIT_STOPPED:
            self.stopped += 1
        elif run["exit_code"] != 0:
            self.failed += 1
        elif run["status"] == QUESTIONS:
            self.asked += 1
        else:
            self.worked += 1
            self.redone += redone
        self.accepted += run["accepted"] == 1
        self.rejected += run["accepted"] == 0
        if run["agent"] in LOCAL_AGENTS:
            self.local += 1
        elif run["tokens_in"] is None or run["tokens_out"] is None:
            self.unknown += 1
        else:
            spent = run["tokens_in"] + run["tokens_out"]
            self.tokens += spent
            if run["accepted"] is not None:
                self.judged_tokens += spent
                self.accepted_known += run["accepted"]


@dataclass
class Report:
    total: Row
    projects: list[Row]
    agents: list[Row]


def _pct(part: int, whole: int) -> int | None:
    return round(100 * part / whole) if whole else None


def _work(run: sqlite3.Row) -> tuple:
    """What tells that two runs did the same work."""
    same_text = "" if _PLAN_STEP.match(run["title"]) else run["description"]
    return run["project_id"], run["title"], same_text


def _redo_of(run: sqlite3.Row) -> tuple | None:
    """What a plan's step says it redoes if it follows its own last try,
    whose number a draft's edit may have changed since."""
    step = _PLAN_STEP.match(run["title"])
    return (run["follows_run_id"], *step.groups()) if step and run["follows_run_id"] else None


def _is_redone(run: sqlite3.Row, run_later: set[tuple]) -> bool:
    if run["title"].startswith(_REPLY):     # the same words again ("go on") are new work
        return False
    step = _PLAN_STEP.match(run["title"])
    return _work(run) in run_later or bool(step and (run["id"], *step.groups()) in run_later)


def report(conn: sqlite3.Connection, agent_names: Collection[str], days: int = DEFAULT_DAYS,
           now: datetime | None = None) -> Report:
    """The runs of `agent_names` started in the last `days` (0: all)."""
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).isoformat() if days else ""
    total, projects, agents = Row("All"), {}, {}
    run_later: set[tuple] = set()
    for run in conn.execute(_QUERY):            # newest first
        if run["command"] or run["agent"] not in agent_names:
            continue
        if run["started_at"] >= since:
            for row in (total,
                        projects.setdefault(run["project_id"], Row(run["project_name"], run["project_uid"])),
                        agents.setdefault(run["agent"], Row(run["agent"]))):
                row.add(run, _is_redone(run, run_later))
        run_later |= {_work(run), _redo_of(run)}

    def order(rows: dict) -> list[Row]:
        return sorted(rows.values(), key=lambda row: (-row.tokens, -row.runs, row.name.lower()))

    return Report(total, order(projects), order(agents))
