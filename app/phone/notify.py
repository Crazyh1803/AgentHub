"""Phone messages for hub events (PA4).

`message(event, data, base)` turns a run_finished or plan_settled event
(app/events.py) into (kind, text). Messages hold only titles, status, agent,
exit code, file names and a hub link: never output, stderr, reports or file
contents (review 2026-12-08: truncation does not keep secrets out).
The one exception (R6, Dan 2026-12-09): the agent's own SUMMARY lines (in
Summary style) and its questions, each one line, cut short and passed
through `reports.redact()`, which hides anything that looks like a secret.

`Notifier` is the event listener. It queues the text and a thread of its own
sends it, so a slow or broken Telegram never holds up a run.
"""

import json
import queue
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app import reports
from app.phone.links import plan_link, run_link
from app.plans import DRAFT, plan_path
from app.phone.telegram import TelegramError

RUN_DONE, RUN_FAILED, APPROVAL = "run_done", "run_failed", "approval_waiting"
KINDS = (RUN_DONE, RUN_FAILED, APPROVAL)
MAX_FILES = 8
RETRY_S = 10


def message(event: str, data: dict, base: str) -> tuple[str, str] | None:
    if event == "run_finished":
        return run_message(data["run"], data.get("folder"), base)
    if event == "plan_settled":
        return plan_message(data, base)
    return None


QUESTIONS_HINT = "Reply to this message with your answers."


def run_message(run: dict, folder: Path | None, base: str) -> tuple[str, str]:
    title, agent = run.get("title") or "", run.get("agent") or "?"
    project = f"Project: {run.get('project_name') or run.get('project_id')}"
    questions = reports.parse_questions(run.get("stdout")) if run.get("task_status") == "questions" else None
    if questions:       # R3/R4: it asked before starting; a reply answers
        lines = [f"Run {run['id']} has questions: {title}", project, f"Agent: {agent}",
                 *(f"{n}. {reports.phone_line(q)}" for n, q in enumerate(questions, 1)),
                 QUESTIONS_HINT, run_link(base, run["id"])]
        return APPROVAL, _join(lines)
    if run.get("exit_code") == 0 and _is_draft(folder, run["id"]):
        # The planner's run: its id is the plan's id (app/plans.py).
        lines = [f"Plan ready for your approval: {title.removeprefix('Plan: ')}", project,
                 f"Planned by: {agent}", plan_link(base, run.get("project_uid"), run["id"])]
        return APPROVAL, _join(lines)
    if run.get("exit_code") == 0:
        lines = [f"Run {run['id']} finished: {title}", project, f"Agent: {agent}",
                 f"Files changed: {_files(run.get('files_changed'))}",
                 *_summary_lines(reports.parse_summary(run.get("stdout"))), run_link(base, run["id"])]
        return RUN_DONE, _join(lines)
    lines = [f"Run {run['id']} failed (exit code {run.get('exit_code')}): {title}", project,
             f"Agent: {agent}", run_link(base, run["id"])]
    return RUN_FAILED, _join(lines)


def plan_message(data: dict, base: str) -> tuple[str, str] | None:
    plan_id, status = data["plan_id"], data.get("status")
    project = f"Project: {data.get('project_name') or data.get('project_id')}"
    link = plan_link(base, data.get("project_uid"), plan_id)
    report = _summary_lines(data.get("report"))
    if status == "done":
        return RUN_DONE, _join([f"Plan {plan_id} done: {data.get('summary', '')}", project, *report, link])
    if status == "attention":
        return APPROVAL, _join([f"Plan {plan_id} needs you: a step failed or could not run.",
                                data.get("summary", ""), project, *report, link])
    return None


def _summary_lines(summary: dict | None) -> list[str]:
    """R6: Done / Needs you / Next, in Summary style only, each line made safe."""
    if not summary or reports.load().style != "summary":
        return []
    return [f"{name}: {reports.phone_line(text)}" for name, text in summary.items() if text]


def _is_draft(folder: Path | None, plan_id: int) -> bool:
    if folder is None:
        return False
    try:
        plan = json.loads(plan_path(folder, plan_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(plan, dict) and plan.get("status") == DRAFT


def _files(value) -> str:
    try:
        names = json.loads(value) if isinstance(value, str) else list(value or [])
    except (TypeError, ValueError):
        names = []
    names = [str(name) for name in names if not str(name).startswith("runs/")]
    if not names:
        return "none"
    more = f" (+{len(names) - MAX_FILES} more)" if len(names) > MAX_FILES else ""
    return ", ".join(names[:MAX_FILES]) + more


def _join(lines: list) -> str:
    return "\n".join(line for line in lines if line)


class Notifier:
    """Listens for hub events and sends the kinds asked for to one chat."""

    def __init__(self, client, chat_id: int, kinds: tuple[str, ...], hub_url: Callable[[], str],
                 retry_s: float = RETRY_S):
        self._client, self._chat_id, self._kinds = client, chat_id, set(kinds)
        self._hub_url, self._retry_s = hub_url, retry_s
        self._queue: queue.Queue[str] = queue.Queue(maxsize=100)
        self._stop = threading.Event()

    def __call__(self, event: str, data: dict) -> None:
        if not self._chat_id:
            return
        built = message(event, data, self._hub_url())
        if built and built[0] in self._kinds:
            try:
                self._queue.put_nowait(built[1])
            except queue.Full:
                print("Agent Hub: Telegram: too many messages waiting; one was dropped", file=sys.stderr)

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="telegram-send").start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._queue.put_nowait("")      # wakes the loop
        except queue.Full:
            pass                            # it is awake anyway

    def _loop(self) -> None:
        while not self._stop.is_set():
            text = self._queue.get()
            if text and not self._stop.is_set():
                try:
                    self.send_one(text)
                except Exception as exc:         # the sender never dies
                    print(f"Agent Hub: Telegram: sending failed ({type(exc).__name__})", file=sys.stderr)

    def send_waiting(self) -> None:
        """Send everything queued now (tests)."""
        while not self._queue.empty():
            self.send_one(self._queue.get_nowait())

    def send_one(self, text: str) -> None:
        for attempt in range(2):
            try:
                self._client.send(self._chat_id, text)
                return
            except TelegramError as exc:        # its text never holds the token
                print(f"Agent Hub: Telegram: {exc}", file=sys.stderr)
                if attempt == 0 and not exc.permanent:
                    time.sleep(exc.retry_after or self._retry_s)     # Telegram's wait in full
                else:
                    return
