"""The conversation with Dan's chat (PA5): commands, confirmations, buttons.

Anything that spends tokens (/new, /plan, a follow-up reply) is shown first
with Start / Cancel. Each confirmation is single-use: Start takes it out of
`_pending` under a lock before the run starts, so a double press or a
redelivered update never starts it twice. Confirmations expire after an
hour. A name that matches no project exactly gets buttons for the near
misses. Replies never hold run output, only titles, status and links.

Typed answers work too, for chat apps that don't show Telegram's buttons
(Beeper, Dan 2026-12-08): "yes" / "no", or a number for a choice. Sent as a
reply to a question, they answer that question; otherwise only the latest.
They do exactly what its buttons do. A reply to a run message stays a
follow-up, whatever it says, and a reply to a "Run N has questions" message
is its answers (R6), shown with Start / Cancel like any other run.

A plan waiting for Dan (PA6) gets a message from the notifier with
Approve (a draft) or Retry / Skip (its first failed step), through
`offer()` and `bind()`. Pressing one, or typing approve / retry / skip,
calls the plan page's own code, once, and only if the plan is still exactly
as it was when the message was sent (its fingerprint); otherwise it says
the plan changed and does nothing. A plan message becomes the latest
question only when no other question is open, so a "yes" meant for a task
never approves a plan.

A social card waiting for Dan's OK (SP8) works like a step check, but stays
open for a week: scripts arrive on a timer and he may read them days later.
After the first hour it is answered by its buttons or a reply to its
message or pictures only, never by a bare "ok" (`Pending.fresh`).

Start checks again before it starts: if routing would now pick another
agent than the one shown, it asks again instead (review 2026-12-08). The
project travels with its uid and path, so a project deleted meanwhile is
never confused with a new one that got its id.
"""

import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app import reports
from app.log import log
from app.phone import commands
from app.phone.commands import Command, Hub, Project
from app.phone.links import plan_link, project_link, run_link
from app.phone.telegram import TelegramError
from app.plans import PICK_FIRST, TEXT_WORKERS, WORD_TOOLS

TTL_S = 3600
CARD_TTL_S = 7 * 24 * 3600      # SP8
MAX_PENDING = 50
RECENT = 5
YES = {"yes", "y", "start", "ok", "go"}         # a task's Start
PLAN_WORDS = {"approve", "retry", "skip"}       # a plan's buttons; never a task's
NO = {"no", "n", "cancel", "stop"}
LOOKS_GOOD = YES | {"approve", "looks good", "good"}    # CK5: a step check's Looks good
CHANGE = re.compile(r"\s*change\s*:\s*(\S.*)", re.IGNORECASE | re.DOTALL)    # CK5: change: <notes or input>
STALE_CHECK = ("isn't waiting", "ran again meanwhile", "gone", "changed since this message", "is not waiting")      # answers that can never work again
MAX_CHECK_MESSAGES = 200
CHECK_MESSAGE = re.compile(r"Plan \d+, step \d+ waits for your check|(?:Script|Content) ready for your OK: ")
CONFIRM_HINT = "\n\nReply yes to start, or no to cancel."
CHOICE_HINT = "\n\nReply with a number, or no to cancel."


@dataclass
class Pending:
    kind: str                       # task, plan, answer (R6: words holds the answers), plan_action (PA6) or card (SP8)
    project: Project | None
    words: str                      # the title (task) or goal (plan), first line
    body: str
    overrides: dict
    follows: int | None = None
    agent: str | None = None        # what the preview showed
    choices: dict = field(default_factory=dict)     # project id -> (Project, words) for near misses
    plan_id: int | None = None      # plan_action: the plan, its failed step and fingerprint
    step: int | None = None
    fingerprint: str = ""
    check_run: int | None = None    # CK5: a step check, the run Dan looks at
    worker: str = ""                # CK5: its worker (a tool takes name=value lines)
    pictures: list = field(default_factory=list)    # IP2: what replying 1, 2, ... picks
    card: dict = field(default_factory=dict)        # SP8: cards.offer()'s card, stage, seen, digest
    created: float = field(default_factory=time.monotonic)

    @property
    def is_check(self) -> bool:
        """Takes ok / change: ... (a step check or a social card)."""
        return self.check_run is not None or self.kind == "card"

    @property
    def offered(self) -> bool:
        """The notifier sent it (a plan or a card), not a command's question."""
        return self.kind in ("plan_action", "card")

    def age(self) -> float:
        return time.monotonic() - self.created

    @property
    def fresh(self) -> bool:
        """A bare "ok" may still answer it; later it takes a reply or a button."""
        return self.age() <= TTL_S


class Chat:
    def __init__(self, client, chat_id: int, hub: Hub, hub_url: Callable[[], str]):
        self._client, self._chat_id, self._hub, self._hub_url = client, chat_id, hub, hub_url
        self._pending: dict[str, Pending] = {}
        self._lock = threading.Lock()
        self._latest: str | None = None     # the token of the last question asked
        self._asked: dict[int, str] = {}    # question message id -> its token
        self._check_messages: list[int] = []    # CK5: message ids (text and pictures) of step checks

    # --- messages ---------------------------------------------------------

    def on_message(self, msg: dict) -> None:
        replied = msg.get("reply_to_message") or {}
        from_bot = bool((replied.get("from") or {}).get("is_bot"))
        reply_to = replied.get("text") if from_bot else None
        try:
            to_run = reply_to is not None and (commands.RUN_MESSAGE.match(reply_to)
                                               or commands.QUESTIONS_MESSAGE.match(reply_to))
            question = replied.get("message_id") if from_bot else None
            change = CHANGE.fullmatch(msg.get("text") or "")
            if not to_run and change and self._change(change.group(1).strip(), question, reply_to):
                return
            if not to_run and self._typed_answer(msg.get("text") or "", question):
                return
            self._dispatch(commands.parse(msg.get("text") or "", reply_to))
        except Exception as exc:        # a bug never kills the poller; the chat hears of it
            log.warning(f"Telegram: a command failed ({type(exc).__name__}: {exc})")
            self._say(f"That didn't work: {type(exc).__name__}. The hub's log has more.")

    def _typed_answer(self, text: str, question: int | None = None) -> bool:
        """yes / no / a number answers a question like its buttons: the one
        replied to (`question`, a message id), else the latest. True if the
        text was one of those."""
        word = " ".join(text.strip().strip(".!").casefold().split())
        number = re.fullmatch(r"[0-9]{1,3}", word) is not None
        if word not in YES and word not in NO and word not in PLAN_WORDS and word not in LOOKS_GOOD and not number:
            return False
        if question is not None:
            with self._lock:
                token = self._asked.get(question)
        else:
            token = self._open_latest()
        pending = self._get(token) if token else None
        if pending is None:
            if question is None:
                self._latest = None
            self._say("That question is no longer open. Send the command again." if question is not None
                      else "Nothing is waiting for an answer. Send /help to see what I can do.")
            return True
        if pending.offered and question is None and self._open_offers() > 1:
            self._say("More than one plan or post is waiting. Reply to its message with your "
                      "answer, or use its buttons.")
            return True
        if word in NO:
            notice = self._press("c", token, "", None)
        elif pending.is_check:
            if word in LOOKS_GOOD:
                notice = self._press("o", token, "", None)
            elif number and 1 <= int(word) <= len(pending.pictures):      # IP2: pick that picture
                taken = self._take(token)       # single-use, before anything starts
                notice = (self._check_answer("choose", taken, taken.pictures[int(word) - 1], token)
                          if taken else "That check is no longer open.")
            else:
                self._say(self._plan_hint(pending).strip())
                return True
        elif pending.kind == "plan_action":
            if pending.step is None and word == "approve":
                notice = self._press("a", token, "", None)
            elif pending.step is not None and word in ("retry", "skip"):
                notice = self._press("r" if word == "retry" else "k", token, "", None)
            else:
                self._say(self._plan_hint(pending).strip())
                return True
        elif word in PLAN_WORDS or word in LOOKS_GOOD - YES:
            self._say("Reply yes to start, or no to cancel.")
            return True
        elif pending.choices:
            order = list(pending.choices)
            if not number or not 1 <= int(word) <= len(order):
                self._say(f"Reply with a number from 1 to {len(order)}, or no to cancel.")
                return True
            notice = self._press("p", token, str(order[int(word) - 1]), None)
        elif number:
            self._say("Reply yes to start, or no to cancel.")
            return True
        else:
            notice = self._press("s", token, "", None)
        if notice:
            self._say(notice)
        return True

    def _dispatch(self, command: Command | None) -> None:
        if command is None:
            self._say("Send /help to see what I can do.")
        elif command.name in ("start", "help"):
            self._say("Agent Hub is connected.\n\n" + commands.HELP)
        elif command.name == "unknown":
            self._say("I don't know that command.\n\n" + commands.HELP)
        elif command.name == "status":
            self._say("\n".join(self._hub.status()) or "Nothing is running.")
        elif command.name == "runs":
            self._runs(command.words)
        elif command.name in ("new", "plan"):
            self._ask(command)
        elif command.name == "followup":
            self._follow_up(command)
        elif command.name == "answer":
            self._answer(command)

    def _runs(self, words: str) -> None:
        project_id = None
        if words:
            project, _, near = commands.match_project(words, self._hub.projects())
            if project is None:
                self._say(self._no_project(words, [p for p, _ in near]))
                return
            project_id = project.id
        runs = self._hub.recent_runs(project_id, RECENT)
        if not runs:
            self._say("No runs yet.")
            return
        lines = []
        for run in runs:
            code = run.get("exit_code")
            state = "running" if code is None else "done" if code == 0 else f"failed ({code})"
            lines.append(f"Run {run['id']} {state}: {run['title']}\n"
                         f"  {run.get('project_name', '')}, {run.get('agent', '')}")
            if link := run_link(self._hub_url(), run["id"]):
                lines.append(f"  {link}")
        self._say("\n".join(lines))

    def _ask(self, command: Command) -> None:
        project, rest, near = commands.match_project(command.words, self._hub.projects())
        pending = Pending(command.name if command.name == "plan" else "task", project, rest,
                          command.body, command.overrides)
        if project is None:
            if not near:
                self._say(self._no_project(command.words, []))
                return
            pending.choices = {p.id: (p, rest) for p, rest in near}
            token = self._keep(pending)
            buttons = [[(p.name, f"p:{token}:{p.id}")] for p, _ in near] + [[("Cancel", f"c:{token}")]]
            first = command.words.split()[0] if command.words.split() else ""
            names = "\n".join(f"{n}. {p.name}" for n, (p, _) in enumerate(near, 1))
            self._asked_with(self._say(f'No project is called "{first}". Did you mean:\n{names}{CHOICE_HINT}',
                                       buttons), token)
            return
        self._confirm(pending)

    def _follow_up(self, command: Command) -> None:
        run = self._hub.run(command.run_id)
        if run is None or (command.run_title and run["title"].strip() != command.run_title):
            self._say(f"Run {command.run_id} is gone, so I can't follow up on it.")
            return
        project = next((p for p in self._hub.projects() if p.id == run["project_id"]), None)
        if project is None:
            self._say("That project is gone.")
            return
        overrides = {"type": run.get("task_type") or "code"} | command.overrides
        self._confirm(Pending("task", project, command.words, command.body, overrides,
                              follows=run["id"]))

    def _answer(self, command: Command) -> None:
        """R6: a reply to "Run N has questions" answers them, after Start."""
        run = self._hub.run(command.run_id)
        # A run id SQLite gave again would also need the same title, project and questions.
        if (run is None or run["title"].strip() != command.run_title
                or (command.project_name and run.get("project_name") != command.project_name)
                or run.get("task_status") != "questions"):
            self._say(f"Run {command.run_id} is gone or no longer has questions, so I can't answer it.")
            return
        project = next((p for p in self._hub.projects() if p.id == run["project_id"]), None)
        if project is None or project.uid != run.get("project_uid"):
            self._say("That project is gone.")
            return
        self._confirm(Pending("answer", project, command.words, "", {}, follows=run["id"]))

    def _confirm(self, pending: Pending, message_id: int | None = None, token: str | None = None) -> None:
        """Show what would start, with Start / Cancel; or why it can't."""
        text, agent, error = self._preview(pending)
        if error:
            if token:
                self._drop(token)
            self._show(f"Can't start that: {error}", message_id)
            return
        pending.agent = agent
        token = token or self._keep(pending)
        self._asked_with(self._show(text + CONFIRM_HINT, message_id,
                                    [[("Start", f"s:{token}"), ("Cancel", f"c:{token}")]]), token)

    def _preview(self, pending: Pending) -> tuple[str, str | None, str | None]:
        """(text, agent, error)."""
        project = pending.project
        if pending.kind == "answer":        # routing happens when it starts, as on the run page
            if self._hub.answer is None:
                return "", None, "this hub can't take answers from the phone."
            short = pending.words if len(pending.words) <= 300 else pending.words[:299] + "…"
            return (f"Answer run {pending.follows}'s questions and start it again?\n"
                    f"Project: {project.name}\nAnswers: {short}"), None, None
        if pending.kind == "plan":
            goal = "\n".join(part for part in (pending.words, pending.body) if part)
            if not goal:
                return "", None, "say what the plan is for: /plan <project> <goal>"
            agent, error = self._hub.preview_plan(project)
            short = goal if len(goal) <= 300 else goal[:299] + "…"
            return (f"Make a plan?\nProject: {project.name}\nGoal: {short}\n"
                    f"Planner: {agent}"), agent, error
        form = self._form(pending)
        if not form["title"]:
            return "", None, "give the task a title: /new <project> <title>"
        agent, error = self._hub.preview_task(project, form)
        lines = ["Start this task?", f"Project: {project.name}", f"Title: {form['title']}",
                 f"Type: {form['type']}", f"Agent: {agent}"]
        if pending.follows:
            lines.append(f"Follows: run {pending.follows}")
        if form.get("art"):         # AC3
            lines.append("About looks: uses the agent's best model, and makes a before and after")
        if form["description"] and form["description"] != form["title"]:
            text = form["description"]
            lines.append(f"Description: {text if len(text) <= 300 else text[:299] + '…'}")
        return "\n".join(lines), agent, error

    def _form(self, pending: Pending) -> dict:
        title, description = commands.title_and_description(pending.words, pending.body)
        overrides = pending.overrides
        return self._hub.task_form(title, description, type=overrides.get("type", "code"),
                                   agent=overrides.get("agent", "auto"),
                                   follows=str(pending.follows or ""))

    # --- buttons ----------------------------------------------------------

    def _change(self, text: str, question: int | None, reply_to: str | None = None) -> bool:
        """CK5: "change: ..." answers a step check, the one replied to (its
        message or one of its pictures), else the only open one. True if it
        was for a check (answered or not)."""
        if question is not None:
            with self._lock:
                token = self._asked.get(question)
            pending = self._get(token) if token else None
            if pending is None and ((reply_to and CHECK_MESSAGE.match(reply_to))
                                    or question in self._check_messages):
                self._say("That check is no longer open.")
                return True
            if pending is None or not pending.is_check:
                return False
        else:
            with self._lock:
                self._expire()
                waiting = [t for t, p in self._pending.items() if p.is_check]
                sent = set(self._asked.values())        # not one whose message is still on its way
                checks = [t for t in waiting if self._pending[t].fresh and t in sent]
            if not waiting:
                return False
            if len(checks) != 1:        # several, or only cards from a while ago
                self._say("More than one step or post is waiting for your check. Reply to its message with change: ..."
                          if checks else "Reply to its message with change: ..., so I know which one you mean.")
                return True
            token = checks[0]
        pending = self._take(token)         # single-use, before anything starts
        if pending is None:
            self._say("That check is no longer open.")
            return True
        self._say(self._check_answer("change", pending, text, token))
        return True

    def on_button(self, callback: dict) -> None:
        data = str(callback.get("data") or "")
        message_id = (callback.get("message") or {}).get("message_id")
        kind, _, rest = data.partition(":")
        token, _, extra = rest.partition(":")
        try:
            notice = self._press(kind, token, extra, message_id)
        except Exception as exc:
            log.warning(f"Telegram: a button failed ({type(exc).__name__}: {exc})")
            notice = "That didn't work. The hub's log has more."
        self._client.answer(callback.get("id", ""), notice)

    def _press(self, kind: str, token: str, extra: str, message_id: int | None) -> str:
        if kind == "c":
            pending = self._get(token)
            self._drop(token)
            left = pending is not None and pending.offered
            where = "project" if left and pending.kind == "card" else "plan"
            self._show(f"Left as it is. Open the {where} in the hub to change it." if left else "Cancelled.",
                       message_id)
            return ""
        if kind in ("a", "r", "k", "o"):
            pending = self._take(token)         # single-use, before anything starts
            if pending is None or not pending.offered or (pending.kind == "card" and kind != "o"):
                return "Already done, left or expired."
            text = (self._check_answer("ok", pending, "", token) if kind == "o" and pending.is_check
                    else self._plan_action(kind, pending))
            self._show(text, message_id)
            return ""
        if kind == "p":
            pending = self._get(token)
            choice = pending.choices.get(int(extra)) if pending and extra.isdigit() else None
            if choice is None:
                self._show("That choice has expired. Send the command again.", message_id)
                return ""
            pending.project, pending.words = choice
            pending.choices = {}
            # A new token for the confirmation: a "yes" to the choice message
            # must not start what the person hasn't seen previewed.
            self._drop(token)
            self._confirm(pending, message_id)
            return ""
        if kind == "s":
            pending = self._take(token)         # single-use, before anything starts
            if pending is None:
                return "Already started, cancelled or expired."
            shown = pending.agent        # the start itself refuses another agent too
            _, agent, error = self._preview(pending)
            if not error and agent != shown:    # routing changed since the preview: ask again
                self._confirm(pending, message_id)
                return f"Routing changed: now {agent}. Check and press Start again."
            self._show(f"Not started: {error}" if error else self._start(pending), message_id)
            return ""
        return ""

    # --- plans waiting for Dan (PA6) ---------------------------------------

    def offer(self, spec: dict) -> tuple[str, list, str] | None:
        """For the notifier: (hint text, buttons, token) for a plan_offer()
        spec, or None if its project is gone."""
        project = next((p for p in self._hub.projects() if p.id == spec["project_id"]
                        and p.uid == spec.get("project_uid")), None)
        if project is None:     # gone, or its id reused by another project since
            return None
        if spec.get("card"):
            return self._card_offer(project, spec)
        pending = Pending("plan_action", project, spec.get("step_title", ""), "", {},
                          plan_id=spec["plan_id"], step=spec.get("step"), fingerprint=spec["fingerprint"],
                          check_run=spec.get("check_run"), worker=spec.get("worker", ""),
                          pictures=list(spec.get("pictures") or []))
        if pending.check_run is not None:       # CK5: a newer try of the step replaces older checks
            with self._lock:
                for old, other in list(self._pending.items()):
                    if (other.kind == "plan_action" and other.check_run is not None and other.plan_id == pending.plan_id
                            and other.step == pending.step and other.project and other.project.uid == project.uid):
                        del self._pending[old]
        token = self._keep(pending)
        if pending.check_run is not None:       # CK5
            buttons = [[("Looks good", f"o:{token}"), ("Leave it", f"c:{token}")]]
        elif pending.step is None:
            buttons = [[("Approve and run", f"a:{token}"), ("Leave it", f"c:{token}")]]
        else:
            buttons = [[(f"Retry step {pending.step}", f"r:{token}"), (f"Skip step {pending.step}", f"k:{token}")],
                       [("Leave it", f"c:{token}")]]
        if link := plan_link(self._hub_url(), project.uid, pending.plan_id):
            buttons.append([("Open", link)])
        return self._plan_hint(pending), buttons, token

    def _card_offer(self, project: Project, spec: dict) -> tuple[str, list, str]:
        """SP8: OK / Leave it for a script or made content. A newer message
        about the same card replaces the older one."""
        pending = Pending("card", project, "", "", {},
                          card={key: spec[key] for key in ("card", "stage", "seen", "digest", "ok")})
        with self._lock:
            for old, other in list(self._pending.items()):
                if (other.kind == "card" and other.card["card"] == spec["card"]
                        and other.project.uid == project.uid):
                    del self._pending[old]
        token = self._keep(pending)
        approve = [("OK", f"o:{token}")] if spec["ok"] else []
        buttons = [[*approve, ("Leave it", f"c:{token}")]]
        if link := project_link(self._hub_url(), project.uid):
            buttons.append([("Open", link)])
        return self._plan_hint(pending), buttons, token

    def bind(self, message_id: int, token: str) -> None:
        """For the notifier: replies to this message answer its offer. It is
        the latest question only if no other question is open."""
        pending = self._get(token)
        if pending is not None and pending.is_check:      # CK5: known even once answered
            with self._lock:
                self._check_messages = [*self._check_messages, message_id][-MAX_CHECK_MESSAGES:]
        self._remember(message_id, token, latest=False)

    def _remember(self, message_id: int | None, token: str, latest: bool) -> None:
        """Replies to `message_id` answer `token`'s question; with `latest`,
        or when no other question is open, it is also the latest. Under the
        lock (the sender thread binds while the poller answers), and
        forgetting answered, cancelled and expired questions, never open ones."""
        with self._lock:
            self._expire()
            if message_id is not None:
                self._asked[message_id] = token
            self._asked = {mid: t for mid, t in self._asked.items() if t in self._pending}
            if latest or not self._is_fresh(self._latest):
                self._latest = token

    def _is_fresh(self, token: str | None) -> bool:
        """Open, and a bare answer may still mean it (under the lock)."""
        return token in self._pending and self._pending[token].fresh

    def _open_offers(self) -> int:
        """How many plan (PA6) and card (SP8) messages a bare answer could mean."""
        with self._lock:
            self._expire()
            return sum(1 for p in self._pending.values() if p.offered and p.fresh)

    def release(self, token: str) -> None:
        """For the notifier: an offer whose message never went out."""
        self._drop(token)

    def _open_latest(self) -> str | None:
        """The latest question if it is still open, else the newest open one
        (say, a plan message that came while a task question was open)."""
        with self._lock:
            self._expire()
            if self._is_fresh(self._latest):
                return self._latest
            newest = [token for token in list(self._asked.values()) if self._is_fresh(token)]
            self._latest = newest[-1] if newest else None
            return self._latest

    @staticmethod
    def _plan_hint(pending: Pending) -> str:
        if pending.kind == "card":              # SP8
            if pending.card["ok"]:
                return "\n\nReply ok to approve it, change: and what to change, or no to leave it."
            return ("\n\nApprove this one on the Content board in the hub. Here you can reply change: and "
                    "what to change, or no to leave it.")
        if pending.check_run is not None:       # CK5
            how = ("change: and its new name=value lines (a tool can't read notes)"
                   if pending.worker not in (*TEXT_WORKERS, *WORD_TOOLS) else "change: and what to change")
            if pending.pictures:        # IP2
                return (f"\n\nReply ok if any of them will do, 1-{len(pending.pictures)} to pick that picture, "
                        f"{how}, or no to leave it.")
            return f"\n\nReply ok if it looks good, {how}, or no to leave it."
        if pending.step is None:
            return "\n\nReply approve to run it, or no to leave it."
        title = f": {reports.phone_line(pending.words)}" if pending.words else ""     # planner-written
        return f"\n\nReply retry or skip (step {pending.step}{title}), or no to leave it."

    def _plan_action(self, kind: str, pending: Pending) -> str:
        """Approve, Retry or Skip, if the plan is still as the message showed."""
        project, plan_id = pending.project, pending.plan_id
        link = plan_link(self._hub_url(), project.uid, plan_id)
        now = self._hub.plan_fingerprint(project, plan_id)
        if now is None:
            return f"Plan {plan_id} is gone."
        if now != pending.fingerprint:
            return "\n".join(part for part in (
                f"Plan {plan_id} changed since this message, so I did nothing. Open it:", link) if part)
        if kind == "a":
            error = self._hub.approve_plan(project, plan_id, pending.fingerprint)
            done = f"Approved: plan {plan_id} is running. I'll message you when it's done or needs you."
        else:
            action = "retry" if kind == "r" else "skip"
            error = self._hub.plan_step(project, plan_id, pending.step, action, pending.fingerprint)
            done = (f"{'Retrying' if kind == 'r' else 'Skipped'} step {pending.step}; "
                    f"plan {plan_id} carries on.")
        text = f"Not done: {error}" if error else done
        return "\n".join(part for part in (text, link) if part)

    def _check_answer(self, action: str, pending: Pending, text: str, token: str) -> str:
        """CK5: Looks good or Change it on a step check, as the plan page's
        buttons do; refused there if the step ran again since this message.
        A refused answer (a mistyped name=value line) puts the check back
        under its token, so Dan can answer it again."""
        if pending.kind == "card":
            return self._card_answer(action, pending, text, token)
        project, plan_id = pending.project, pending.plan_id
        link = plan_link(self._hub_url(), project.uid, plan_id)
        error = self._hub.plan_check(project, plan_id, pending.step, action, pending.check_run, text)
        if error:
            if ((action == "change" and not any(part in error for part in STALE_CHECK))
                    or error.startswith(PICK_FIRST)):
                with self._lock:        # a mistyped change, or ok where one must be picked: still open
                    self._pending.setdefault(token, pending)
            done = f"Not done: {error}"
        elif action == "ok":
            done = f"Step {pending.step} checked; plan {plan_id} carries on."
        elif action == "choose":        # IP2
            done = f"Step {pending.step} checked, picked {Path(text).name}; plan {plan_id} carries on."
        else:
            done = f"Step {pending.step} runs again with your change. I'll message you when it's ready to check."
        return "\n".join(part for part in (done, link) if part)

    def _card_answer(self, action: str, pending: Pending, text: str, token: str) -> str:
        """SP8: the board's Approve or Ask for changes, refused there if the
        card or its files changed since this message. Refused for another
        reason (a run going, say), it stays open to answer again."""
        project, card = pending.project, pending.card
        error = "" if card["ok"] or action == "change" else "approve this one on the Content board"
        error = error or self._hub.card_answer(project, card["card"], action, card["stage"], card["seen"],
                                      card["digest"], text)
        if error:
            done = f"Not done: {error}"
            if not any(part in error for part in STALE_CHECK):
                with self._lock:
                    self._pending.setdefault(token, pending)
                done += "\nReply to its message to try again."
        elif action == "change":
            done = f"Changing {card['card']}. I'll message you when it's ready to look at."
        elif card["stage"] == "script":
            done = f"Script {card['card']} approved. Press Create on the Content board to make it."
        else:
            done = f"Content {card['card']} approved. Press Schedule in the Publish panel to send it."
        return "\n".join(part for part in (done, project_link(self._hub_url(), project.uid)) if part)

    def _start(self, pending: Pending) -> str:
        base = self._hub_url()
        if pending.kind == "answer":
            run_id, error = self._hub.answer(pending.project, pending.follows, pending.words)
            if error:
                return f"Not started: {error}"
            return "\n".join(part for part in (f"Started run {run_id}, answering run {pending.follows}.",
                                               run_link(base, run_id)) if part)
        if pending.kind == "plan":
            goal = "\n".join(part for part in (pending.words, pending.body) if part)
            run_id, error = self._hub.start_plan(pending.project, goal, pending.agent)
            if error:
                return f"Not started: {error}"
            link = run_link(base, run_id)
            return "\n".join(part for part in (
                f"Writing the plan (run {run_id}) for {pending.project.name}. "
                "I'll message you when it's ready to approve.", link) if part)
        form = self._form(pending)
        run_id, error = self._hub.start_task(pending.project, form, pending.agent)
        if error:
            return f"Not started: {error}"
        return "\n".join(part for part in (f"Started run {run_id}: {form['title']}",
                                           run_link(base, run_id)) if part)

    # --- pending confirmations --------------------------------------------

    def _keep(self, pending: Pending) -> str:
        token = secrets.token_hex(4)
        with self._lock:
            self._expire()
            while len(self._pending) >= MAX_PENDING:
                self._pending.pop(next(iter(self._pending)))
            self._pending[token] = pending
        return token

    def _get(self, token: str) -> Pending | None:
        with self._lock:
            self._expire()
            return self._pending.get(token)

    def _take(self, token: str) -> Pending | None:
        with self._lock:
            self._expire()
            return self._pending.pop(token, None)

    def _drop(self, token: str) -> None:
        with self._lock:
            self._pending.pop(token, None)

    def _expire(self) -> None:
        for token in [t for t, p in self._pending.items()
                      if p.age() > (CARD_TTL_S if p.kind == "card" else TTL_S)]:
            del self._pending[token]

    # --- sending ----------------------------------------------------------

    def _asked_with(self, message_id: int | None, token: str) -> None:
        """The question just shown is the latest, and replies to its message
        answer it."""
        self._remember(message_id, token, latest=True)

    def _say(self, text: str, buttons=None) -> int | None:
        """Send a message; its id."""
        return self._retried(self._client.send, self._chat_id, text, buttons)

    def _show(self, text: str, message_id: int | None, buttons=None) -> int | None:
        """Edit the message the buttons were on, or send a new one; its id."""
        if message_id is None:
            return self._say(text, buttons)
        self._retried(self._client.edit, self._chat_id, message_id, text, buttons)
        return message_id

    @staticmethod
    def _retried(call, *args):
        """Once more after a rate limit, waiting as long as Telegram asks, so
        an answer after a run started isn't lost. Other failures aren't
        retried: the first try may have arrived."""
        try:
            return call(*args)
        except TelegramError as exc:
            if exc.retry_after is None:
                raise
            time.sleep(exc.retry_after)
            return call(*args)

    @staticmethod
    def _no_project(words: str, near: list[Project]) -> str:
        if not words.split():
            return "Say which project first, like: /new Sketchbook Draw a cat"
        first = words.split()[0]
        if near:
            return f'No project is called "{first}". Close: {", ".join(p.name for p in near)}.'
        return f'No project is called "{first}". Send /runs to see recent work.'
