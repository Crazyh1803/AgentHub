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

A plan that waits for Dan (a draft, or a failed step) can also offer
buttons (PA6): `plan_offer()` says what, and the chat (`offer`) turns that
into buttons and a typed-answer hint; `bind` ties the sent message to them.

A step waiting for Dan's check (CK5, `step_checking`) is an approval
message too, followed by up to MAX_PHOTOS of the pictures it made
(`photos()`): images, or a model's preview. Dan asked for these
(2026-12-15); they go only to his own chat, like the rest.

A social card waiting for his OK (SP8, `card_ready`) is app/phone/cards.py.
"""

import hashlib
import json
import queue
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app import outputs, reports
from app.log import log
from app.phone import cards
from app.phone.links import plan_link, run_link
from app.plans import DRAFT, fingerprint, plan_path, read_plan
from app.phone.telegram import TelegramError
from app.stopping import EXIT_STOPPED

RUN_DONE, RUN_FAILED, APPROVAL = "run_done", "run_failed", "approval_waiting"
DEFAULT_KINDS = (RUN_DONE, RUN_FAILED, APPROVAL)        # without a `notify` list
KINDS = (*DEFAULT_KINDS, cards.SCRIPTS_READY, cards.CONTENT_READY)      # SP8's only when listed
MAX_FILES = 8
RETRY_S = 10
MAX_PHOTOS = 3
PHOTO_TYPES = {".png", ".jpg", ".jpeg", ".webp"}     # what Telegram's sendPhoto takes
MAX_PHOTO_BYTES = 10_000_000


def message(event: str, data: dict, base: str) -> tuple[str, str] | None:
    if event == "run_finished":
        return run_message(data["run"], data.get("folder"), base)
    if event == "plan_settled":
        return plan_message(data, base)
    if event == "step_checking":
        return check_message(data, base)
    return None


def check_message(data: dict, base: str) -> tuple[str, str]:
    """CK5: a step waits for Dan's check; the rest of the plan may still run."""
    lines = [f"Plan {data['plan_id']}, step {data['step']} waits for your check: {data.get('title', '')}",
             f"Project: {data.get('project_name') or data.get('project_id')}",
             *([f"Look for: {reports.phone_line(data['ask'])}"] if data.get("ask") else []),
             *([f"Step {', '.join(map(str, data['pick_for']))} starts from one of these pictures: reply with its "
                "number, or pick on the plan page to see them all."] if data.get("pick_for") and _numbered(data) else []),
             *[f"The last picture is your approved look ({name}), to compare with." for name, _ in _looks(data)],
             f"Made (run {data.get('run_id')}): {_files(data.get('files'))}",
             plan_link(base, data.get("project_uid"), data["plan_id"])]
    return APPROVAL, _join(lines)


def photos(event: str, data: dict) -> list[Path]:
    """CK5: the pictures a step waiting for a check made, to send after its
    message: images and models' previews inside the project, at most
    MAX_PHOTOS, each one Telegram takes."""
    if event != "step_checking" or not data.get("folder"):
        return []
    return [path for path, _ in check_pictures(data)]


def _looks(data: dict) -> list[tuple[str, Path]]:
    """AC2: the approved look the pictures must match, sent after them (so
    their numbers stay), at most one: (name, picture)."""
    if not data.get("folder") or not check_pictures(data):
        return []
    folder = Path(data["folder"]).resolve()
    for name, rel in data.get("looks") or []:
        path = (folder / rel).resolve()
        if (path.is_relative_to(folder) and path.suffix.lower() in PHOTO_TYPES and path.is_file()
                and path.stat().st_size <= MAX_PHOTO_BYTES):
            return [(name, path)]
    return []


def _numbered(data: dict) -> list[str]:
    """IP2: what replying 1, 2, ... to a check picks; none for one picture."""
    picks = [pick for _, pick in check_pictures(data)]
    if len(picks) < 2:
        return []
    can = {o.path for o in outputs.choices(Path(data["folder"]).resolve(), [str(f) for f in data.get("files") or []])}
    return picks if can.issuperset(picks) else []       # PS2: a comparison sheet is only to look at


def check_pictures(data: dict) -> list[tuple[Path, str]]:
    """(picture to send, what picking it picks) for a step check: an image
    picks itself, a model's preview picks the model (IP2). Videos are picked on the
    plan page only."""
    if not data.get("folder"):
        return []
    folder = Path(data["folder"]).resolve()
    found, seen = [], set()
    files = [str(f) for f in data.get("files") or []]
    if data.get("pick_for"):        # AC1: a later step starts from one: images, not just the overview
        items = [o for o in outputs.choices(folder, files) if o.kind == "image"]
    else:
        items = outputs.for_check(folder, files)[0]
    for item in items:
        if item.picture is None:
            continue
        path = (folder / item.picture).resolve()
        if (path.is_relative_to(folder) and path.suffix.lower() in PHOTO_TYPES and path.is_file()
                and path.stat().st_size <= MAX_PHOTO_BYTES and path not in seen):
            seen.add(path)
            found.append((path, item.path))
    return found[:MAX_PHOTOS]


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
                 *_summary_lines(reports.run_summary(run)), run_link(base, run["id"])]
        return RUN_DONE, _join(lines)
    what = "was stopped" if run.get("exit_code") == EXIT_STOPPED else f"failed (exit code {run.get('exit_code')})"
    lines = [f"Run {run['id']} {what}: {title}", project,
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
        return APPROVAL, _join([f"Plan {plan_id} is paused: you stopped a step." if data.get("stopped") else
                                f"Plan {plan_id} needs you: a step failed or could not run.",
                                data.get("summary", ""), project, *report, link])
    return None


def plan_offer(event: str, data: dict) -> dict | None:
    """What a waiting plan's message may offer (PA6): Approve for a draft,
    Retry / Skip for its first failed step. With the plan's fingerprint, so a
    press on a message older than the plan does nothing."""
    if event == "run_finished":
        run, folder = data["run"], data.get("folder")
        if run.get("exit_code") != 0 or folder is None:
            return None
        project_id, uid, plan_id = run["project_id"], run.get("project_uid"), run["id"]
    elif event == "step_checking" and data.get("folder"):        # CK5: Looks good, or change: ...
        return {"project_id": data["project_id"], "project_uid": data.get("project_uid"),
                "plan_id": data["plan_id"], "status": "checking", "fingerprint": "", "step": data["step"],
                "step_title": data.get("title", ""), "check_run": data["run_id"],
                "worker": data.get("worker", ""),
                "pictures": _numbered(data)}       # IP2: "2" picks the second picture
    elif event == "plan_settled" and data.get("status") == "attention" and data.get("folder"):
        project_id, uid, plan_id, folder = (data["project_id"], data.get("project_uid"), data["plan_id"],
                                            data["folder"])
    else:
        return None
    try:
        plan = read_plan(Path(folder), plan_id)
    except (OSError, ValueError):
        return None
    if not plan:
        return None
    spec = {"project_id": project_id, "project_uid": uid, "plan_id": plan_id, "status": plan.get("status"),
            "fingerprint": fingerprint(plan), "step": None}
    if plan.get("status") == DRAFT:
        return spec
    failed = next((s for s in plan.get("steps", []) if s.get("status") == "failed"), None)
    if plan.get("status") == "attention" and failed is not None:
        return spec | {"step": failed["number"], "step_title": failed.get("title", "")}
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
                 retry_s: float = RETRY_S, offer: Callable[[dict], tuple | None] | None = None,
                 bind: Callable[[int, str], None] | None = None,
                 release: Callable[[str], None] | None = None):
        """`offer(spec)` gives (extra text, buttons, token) for a plan_offer()
        spec, or None, when the message is sent (so its hour starts then);
        `bind(message_id, token)` ties the sent message to it, and
        `release(token)` drops it if the message never went out."""
        self._client, self._chat_id, self._kinds = client, chat_id, set(kinds)
        self._hub_url, self._retry_s = hub_url, retry_s
        self._offer, self._bind, self._release = offer, bind, release
        self._queue: queue.Queue[tuple | None] = queue.Queue(maxsize=100)
        self._stop = threading.Event()

    def __call__(self, event: str, data: dict) -> None:
        if not self._chat_id:
            return
        if event == "card_ready":
            if cards.kind(data) in self._kinds:
                self._put((data,))
            return
        built = message(event, data, self._hub_url())
        if not built or built[0] not in self._kinds:
            return
        spec = plan_offer(event, data) if self._offer and built[0] == APPROVAL else None
        self._put((built[1], spec, photos(event, data), _looks(data) if event == "step_checking" else []))

    def _put(self, item: tuple) -> None:
        """Queue send_one()'s arguments, or (card_ready data,) for send_card()."""
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            log.warning("Telegram: too many messages waiting; one was dropped")

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="telegram-send").start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._queue.put_nowait(None)    # wakes the loop
        except queue.Full:
            pass                            # it is awake anyway

    def _loop(self) -> None:
        while not self._stop.is_set():
            item = self._queue.get()
            if item and not self._stop.is_set():
                try:
                    self._deliver(item)
                except Exception as exc:         # the sender never dies
                    log.warning(f"Telegram: sending failed ({type(exc).__name__})")

    def send_waiting(self) -> None:
        """Send everything queued now (tests)."""
        while not self._queue.empty():
            item = self._queue.get_nowait()
            if item:
                self._deliver(item)

    def _deliver(self, item: tuple) -> None:
        if isinstance(item[0], dict):
            self.send_card(item[0])
        else:
            self.send_one(*item)

    def send_card(self, data: dict) -> None:
        """SP8: made content's files first, then the message. It offers OK only
        if everything an OK covers arrived, so Dan never approves what he
        wasn't shown; `change: ...` works either way."""
        sent, missing = [], []
        files = cards.files(data)
        for number, name in enumerate(files, 1):
            caption = "cover" if name == data.get("cover") else str(number) if len(files) > 1 else ""
            message_id = self._send_file(data, name, caption)
            if message_id is None:
                missing.append(name)
            else:
                sent.append(message_id)
        text, complete = cards.message(data, self._hub_url(), missing)
        offered = self._offer(cards.offer(data, complete)) if self._offer else None
        extra, buttons, token = offered or ("", None, None)
        if not self._send(text + extra, buttons, token):
            if token and self._release:
                self._release(token)
            return
        if token and self._bind:
            for message_id in sent:             # a reply to a slide answers too
                self._bind(message_id, token)

    def _send_file(self, data: dict, name: str, caption: str) -> int | None:
        """Send a copy of one file, if it is still what the card's hashes say.
        Its message id, or None. Once more after a failure, like a message."""
        path = cards.sendable(data, name)
        if path is None:
            return None
        with tempfile.TemporaryDirectory(prefix="hub-phone-", ignore_cleanup_errors=True) as scratch:
            for attempt in range(2):
                try:
                    copy = Path(shutil.copyfile(path, Path(scratch) / path.name))
                    if hashlib.sha256(copy.read_bytes()).hexdigest() != data["hashes"].get(name):
                        return None
                    if copy.suffix.lower() in cards.VIDEO_TYPES:
                        return self._client.send_video(self._chat_id, copy)
                    return self._client.send_photo(self._chat_id, copy, caption=caption)
                except (TelegramError, OSError) as exc:
                    log.warning(f"Telegram: {name} wasn't sent ({exc})")
                    if attempt == 0 and not getattr(exc, "permanent", False):
                        time.sleep(getattr(exc, "retry_after", None) or self._retry_s)
                    else:
                        return None
        return None

    def send_one(self, text: str, spec: dict | None = None, pictures: list[Path] = (),
                 looks: list[tuple[str, Path]] = ()) -> None:
        buttons = token = None
        offered = self._offer(spec) if spec and self._offer else None
        if offered:
            extra, buttons, token = offered
            text += extra
        if not self._send(text, buttons, token):
            if token and self._release:
                self._release(token)
            return
        # IP2: reply that number to pick it. AC2: the look has no number, as it is not one of the choices.
        captioned = [(path, str(number) if len(pictures) > 1 else "") for number, path in enumerate(pictures, 1)]
        captioned += [(path, f"Your approved look: {name}") for name, path in looks]
        for path, caption in captioned:     # CK5: after the message, so its buttons come first
            try:
                photo_id = self._client.send_photo(self._chat_id, path, caption=caption)
                if token and photo_id and self._bind:     # a reply to a picture answers the check too
                    self._bind(photo_id, token)
            except (TelegramError, OSError) as exc:
                log.warning(f"Telegram: a picture wasn't sent ({exc})")

    def _send(self, text: str, buttons, token: str | None) -> bool:
        """Send, once more after a failure; True if it went out."""
        for attempt in range(2):
            try:
                if buttons:
                    message_id = self._client.send(self._chat_id, text, buttons)
                    if token and message_id and self._bind:
                        self._bind(message_id, token)
                else:
                    self._client.send(self._chat_id, text)
                return True
            except TelegramError as exc:        # its text never holds the token
                log.warning(f"Telegram: {exc}")
                if attempt == 0 and not exc.permanent:
                    time.sleep(exc.retry_after or self._retry_s)     # Telegram's wait in full
                else:
                    return False
        return False
