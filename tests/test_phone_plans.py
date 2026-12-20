"""PA6: Approve / Retry / Skip on plan messages, by button or typed answer."""

import time
from contextlib import closing
from pathlib import Path

import pytest
from conftest import FakeTool
from test_plans import (BrokenTool, hub, make_plan, plan_waiting_for_check,  # noqa: F401 (fixtures)
                        plan_waiting_for_picture_check)

from app import events, main, plans
from app import phone_view
from app.routes import planning as planning_routes
from app import engine
from app import core
from app.db import connect
from app.phone import notify
from app.phone.chat import Chat
from app.phone.commands import Hub, Project
from app.phone.telegram import keyboard
from app.runs import get_run

BASE = "https://omen.example.ts.net"
DAN = 42
FARM = Project(1, "Farm", "uid-1", "C:/farm")


class FakeClient:
    def __init__(self):
        self.sent, self.edits, self.answers = [], [], []

    def send(self, chat_id, text, buttons=None):
        self.sent.append((chat_id, text, buttons))
        return len(self.sent)

    def edit(self, chat_id, message_id, text, buttons=None):
        self.edits.append((message_id, text, buttons))

    def answer(self, callback_id, text=""):
        self.answers.append(text)


class PlanHub:
    """A fake hub whose plan 7 can be approved and its step 2 retried or skipped."""

    def __init__(self):
        self.calls, self.print = [], "abc"
        self.hub = Hub(
            projects=lambda: [FARM], preview_task=lambda p, f: ("claude_code", None),
            start_task=lambda p, f, a=None: (100, None), preview_plan=lambda p: ("claude_code", None),
            start_plan=lambda p, g, a=None: (200, None), status=list, recent_runs=lambda p, n: [],
            run=lambda run_id: None, task_form=engine.task_form,
            plan_fingerprint=lambda p, plan_id: self.print,
            approve_plan=lambda p, plan_id, fp: self.calls.append(("approve", plan_id, fp)) and None,
            plan_step=lambda p, plan_id, n, action, fp: self.calls.append((action, plan_id, n, fp)) and None,
            plan_check=lambda *args: self.calls.append(args),
        )


@pytest.fixture
def talk():
    client, fake = FakeClient(), PlanHub()
    return client, fake, Chat(client, DAN, fake.hub, lambda: BASE)


def offered(chat, client, step=None, check_run=None, folder=FARM.path, files=()):
    """The notifier's part: offer, send with the buttons, bind. The message id."""
    spec = {"project_id": 1, "project_uid": "uid-1", "plan_id": 7, "status": "attention" if step else "draft",
            "fingerprint": "abc", "step": step, "step_title": "Crop sprites" if step else ""}
    if check_run is not None:
        spec = notify.plan_offer("step_checking", {
            "project_id": 1, "project_uid": FARM.uid, "plan_id": 7, "step": step,
            "title": "Crop sprites", "run_id": check_run, "worker": "faketool", "folder": folder, "files": files,
        })
    hint, buttons, token = chat.offer(spec)
    message_id = client.send(DAN, "Plan message" + hint, buttons)
    chat.bind(message_id, token)
    return message_id


def data_of(client, message_id):
    return [data for row in client.sent[message_id - 1][2] for _, data in row]


def press(chat, data, message_id):
    chat.on_button({"id": "cb", "data": data, "message": {"message_id": message_id}})


def say(chat, text, reply_id=None):
    msg = {"chat": {"id": DAN, "type": "private"}, "text": text}
    if reply_id:
        msg["reply_to_message"] = {"text": "Plan message", "from": {"is_bot": True}, "message_id": reply_id}
    chat.on_message(msg)


def test_check_offer_has_buttons_and_tool_hint(talk):
    client, fake, chat = talk
    message_id = offered(chat, client, step=2, check_run=12)
    _, text, buttons = client.sent[-1]
    assert [label for label, _ in buttons[0]] == ["Looks good", "Leave it"]
    assert "name=value" in text
    button = buttons[0][0][1]
    press(chat, button, message_id)
    press(chat, button, message_id)
    assert fake.calls == [(FARM, 7, 2, "ok", 12, "")]
    assert client.answers[-1] == "Already done, left or expired."


@pytest.mark.parametrize("word", ["ok", "looks good"])
def test_typed_check_approval_is_single_use(talk, word):
    client, fake, chat = talk
    message_id = offered(chat, client, step=2, check_run=12)
    say(chat, word)
    say(chat, word, reply_id=message_id)
    assert fake.calls == [(FARM, 7, 2, "ok", 12, "")]


def test_change_with_two_open_checks_needs_a_reply(talk):
    client, fake, chat = talk
    offered(chat, client, step=2, check_run=12)
    second = offered(chat, client, step=3, check_run=13)
    say(chat, "change: make it red")
    assert fake.calls == [] and "Reply to its message" in client.sent[-1][1]
    say(chat, "change: make it red", reply_id=second)
    say(chat, "change: make it red", reply_id=second)
    assert fake.calls == [(FARM, 7, 3, "change", 13, "make it red")]


def test_change_without_an_open_check_falls_through_to_commands(talk):
    client, fake, chat = talk
    say(chat, "change: make it red")
    assert fake.calls == [] and client.sent[-1][1] == "Send /help to see what I can do."


def test_a_draft_offers_approve_leave_and_open(talk):
    client, fake, chat = talk
    message_id = offered(chat, client)
    text, buttons = client.sent[-1][1], client.sent[-1][2]
    assert text.endswith("Reply approve to run it, or no to leave it.")
    assert [label for row in buttons for label, _ in row] == ["Approve and run", "Leave it", "Open"]
    assert buttons[-1][0][1] == f"{BASE}/projects/uid-1/plans/7"
    assert keyboard(buttons)["inline_keyboard"][-1][0] == {"text": "Open", "url": f"{BASE}/projects/uid-1/plans/7"}
    approve = data_of(client, message_id)[0]
    press(chat, approve, message_id)
    press(chat, approve, message_id)            # pressed twice, or a redelivered update
    assert fake.calls == [("approve", 7, "abc")]
    assert client.edits[0][1].startswith("Approved: plan 7 is running") and client.answers[-1].startswith("Already")


def test_typed_approve_answers_the_plan_message(talk):
    client, fake, chat = talk
    message_id = offered(chat, client)
    say(chat, "approve", reply_id=message_id)
    assert fake.calls == [("approve", 7, "abc")] and client.sent[-1][1].startswith("Approved: plan 7")


def test_a_failed_step_offers_retry_and_skip(talk):
    client, fake, chat = talk
    message_id = offered(chat, client, step=2)
    assert "Reply retry or skip (step 2: Crop sprites)" in client.sent[-1][1]
    say(chat, "yes")                            # ambiguous here: retry or skip?
    assert fake.calls == [] and "retry or skip" in client.sent[-1][1]
    say(chat, "skip")
    assert fake.calls == [("skip", 7, 2, "abc")] and "Skipped step 2" in client.sent[-1][1]


def test_retry_button(talk):
    client, fake, chat = talk
    message_id = offered(chat, client, step=2)
    press(chat, data_of(client, message_id)[0], message_id)
    assert fake.calls == [("retry", 7, 2, "abc")] and client.edits[-1][1].startswith("Retrying step 2")


def test_a_changed_plan_does_nothing(talk):
    client, fake, chat = talk
    message_id = offered(chat, client)
    fake.print = "edited since"
    press(chat, data_of(client, message_id)[0], message_id)
    assert fake.calls == []
    assert client.edits[-1][1].startswith("Plan 7 changed since this message, so I did nothing")
    assert f"{BASE}/projects/uid-1/plans/7" in client.edits[-1][1]


def test_a_vanished_plan_says_so(talk):
    client, fake, chat = talk
    message_id = offered(chat, client)
    fake.print = None
    press(chat, data_of(client, message_id)[0], message_id)
    assert fake.calls == [] and client.edits[-1][1] == "Plan 7 is gone."


def test_leave_it_does_nothing(talk):
    client, fake, chat = talk
    message_id = offered(chat, client)
    say(chat, "no")
    say(chat, "approve", reply_id=message_id)
    assert fake.calls == [] and "Left as it is" in client.sent[-2][1]


def test_a_plan_message_never_takes_a_yes_meant_for_a_task(talk):
    client, fake, chat = talk
    say(chat, "/new Farm Draw a cow")           # a task question is open
    offered(chat, client)                       # then a plan draft arrives
    say(chat, "yes")
    assert fake.calls == [] and client.sent[-1][1].startswith("Started run 100")
    say(chat, "approve")                        # the task is answered: now the plan is the open one
    assert fake.calls == [("approve", 7, "abc")]


def test_with_nothing_else_open_a_plan_message_is_the_latest(talk):
    client, fake, chat = talk
    offered(chat, client)
    say(chat, "approve")
    assert fake.calls == [("approve", 7, "abc")]


def test_an_expired_offer_does_nothing(talk, monkeypatch):
    from app.phone import chat as chat_module
    client, fake, chat = talk
    message_id = offered(chat, client)
    later = time.monotonic() + chat_module.TTL_S + 1
    monkeypatch.setattr(chat_module.time, "monotonic", lambda: later)
    press(chat, data_of(client, message_id)[0], message_id)
    assert fake.calls == [] and client.answers[-1].startswith("Already done, left or expired")


# --- the notifier offers only for plans that wait ---------------------------

def test_plan_offer_for_a_draft_and_a_failed_step(tmp_path):
    plans.write_plan(tmp_path, 7, {"status": "draft", "steps": []})
    run = {"id": 7, "project_id": 1, "exit_code": 0}
    spec = notify.plan_offer("run_finished", {"run": run, "folder": tmp_path})
    assert spec["plan_id"] == 7 and spec["step"] is None and spec["fingerprint"]
    plans.write_plan(tmp_path, 8, {"status": "attention", "steps": [
        {"number": 1, "status": "done", "title": "a"}, {"number": 2, "status": "failed", "title": "b"}]})
    spec = notify.plan_offer("plan_settled", {"project_id": 1, "plan_id": 8, "status": "attention",
                                              "folder": tmp_path})
    assert (spec["step"], spec["step_title"]) == (2, "b")
    assert notify.plan_offer("run_finished", {"run": run | {"exit_code": 1}, "folder": tmp_path}) is None
    assert notify.plan_offer("run_finished", {"run": run | {"id": 99}, "folder": tmp_path}) is None


def test_the_notifier_sends_the_offer_and_binds_it(tmp_path):
    plans.write_plan(tmp_path, 7, {"status": "draft", "description": "x", "steps": []})
    client, bound = FakeClient(), []
    notifier = notify.Notifier(client, DAN, notify.KINDS, lambda: BASE, retry_s=0,
                               offer=lambda spec: ("\n\nhint", [[("Approve and run", "a:tok")]], "tok"),
                               bind=lambda message_id, token: bound.append((message_id, token)))
    run = {"id": 7, "project_id": 1, "exit_code": 0, "title": "Plan: x", "agent": "claude_code"}
    notifier("run_finished", {"run": run, "folder": tmp_path})
    notifier("run_finished", {"run": run | {"id": 8, "title": "Plain"}, "folder": tmp_path})
    notifier.send_waiting()
    assert client.sent[0][1].endswith("hint") and client.sent[0][2] == [[("Approve and run", "a:tok")]]
    assert bound == [(1, "tok")]
    assert client.sent[1][2] is None            # a plain run: no buttons


# --- the plan page's own code behind the buttons ----------------------------

def wait_until(check, seconds=20):
    for _ in range(int(seconds / 0.05)):
        try:
            if check():
                return
        except TypeError:           # the plan file is being swapped in: try again
            pass
        time.sleep(0.05)
    raise AssertionError("never happened")


def plan_done(folder, plan_id):
    """Done, and its thread has let go of the project (nothing leaks into
    the next test)."""
    return lambda: plans.read_plan(folder, plan_id)["status"] == "done" and not plans.is_active(1)


def test_change_with_nothing_after_the_colon_is_not_a_change(talk):
    client, fake, chat = talk
    message_id = offered(chat, client, step=2, check_run=12)
    looks_good = client.sent[-1][2][0][0][1]
    say(chat, "change:   ", reply_id=message_id)
    assert fake.calls == []
    press(chat, looks_good, message_id)        # still open: Looks good works
    assert fake.calls == [(FARM, 7, 2, "ok", 12, "")]


def test_a_refused_change_leaves_the_check_open(talk):
    client, fake, chat = talk
    fake.hub.plan_check = lambda *args: fake.calls.append(args) or "Line 1 is not name=value: red"
    message_id = offered(chat, client, step=2, check_run=12)
    say(chat, "change: red", reply_id=message_id)
    assert "Not done: Line 1 is not name=value" in client.sent[-1][1]
    say(chat, "change: colour=red", reply_id=message_id)
    assert [call[-1] for call in fake.calls] == ["red", "colour=red"]


def test_a_reply_to_a_check_already_answered_says_so(talk):
    client, fake, chat = talk
    message_id = offered(chat, client, step=2, check_run=12)
    say(chat, "ok")
    chat.on_message({"chat": {"id": DAN, "type": "private"}, "text": "change: make it red",
                     "reply_to_message": {"text": "Plan 7, step 2 waits for your check: Crop sprites",
                                          "from": {"is_bot": True}, "message_id": message_id}})
    assert client.sent[-1][1] == "That check is no longer open."
    assert len(fake.calls) == 1


def test_a_stale_or_failed_ok_answer_closes_the_check(talk):
    client, fake, chat = talk
    fake.hub.plan_check = lambda *args: fake.calls.append(args) or "That step ran again meanwhile. Look at its latest try."
    message_id = offered(chat, client, step=2, check_run=12)
    say(chat, "change: red", reply_id=message_id)
    say(chat, "change: blue", reply_id=message_id)
    assert len(fake.calls) == 1 and client.sent[-1][1] == "That check is no longer open."


def test_a_newer_try_replaces_the_older_check(talk):
    client, fake, chat = talk
    offered(chat, client, step=2, check_run=12)
    offered(chat, client, step=2, check_run=14)
    say(chat, "change: make it red")
    assert fake.calls == [(FARM, 7, 2, "change", 14, "make it red")]


def test_a_reply_to_an_answered_check_s_picture_says_so(talk):
    client, fake, chat = talk
    message_id = offered(chat, client, step=2, check_run=12)
    token = chat._asked[message_id]
    chat.bind(99, token)            # its picture
    say(chat, "ok")
    say(chat, "change: make it red", reply_id=99)
    assert client.sent[-1][1] == "That check is no longer open." and len(fake.calls) == 1


def test_numbered_check_reply_picks_the_second_picture_once(talk, tmp_path):
    client, fake, chat = talk
    files = ["front.png", "side.png", "back.png"]
    for name in files:
        (tmp_path / name).touch()
    message_id = offered(chat, client, step=2, check_run=12, folder=tmp_path, files=files)
    _, text, buttons = client.sent[-1]
    hint = "1-3 to pick that picture"
    assert hint in text
    assert [label for label, _ in buttons[0]] == ["Looks good", "Leave it"]

    say(chat, "4", reply_id=message_id)
    assert hint in client.sent[-1][1]
    assert fake.calls == []

    say(chat, "2", reply_id=message_id)
    assert fake.calls == [(FARM, 7, 2, "choose", 12, "side.png")]
    assert "picked side.png" in client.sent[-1][1]
    say(chat, "2", reply_id=message_id)
    assert len(fake.calls) == 1
    assert "no longer open" in client.sent[-1][1]


def test_single_picture_check_offers_no_numbered_reply(talk, tmp_path):
    client, fake, chat = talk
    (tmp_path / "front.png").touch()
    message_id = offered(chat, client, step=2, check_run=12, folder=tmp_path, files=["front.png"])
    assert "Reply ok if it looks good" in client.sent[-1][1]

    say(chat, "1", reply_id=message_id)

    assert "Reply ok if it looks good" in client.sent[-1][1]
    assert fake.calls == []


def test_a_check_s_pictures_answer_it_too(tmp_path):
    bound = []

    class Client:
        def send(self, chat_id, text, buttons=None):
            return 7

        def send_photo(self, chat_id, path, caption=""):
            return 8

    (tmp_path / "front.png").touch()
    notifier = notify.Notifier(Client(), DAN, notify.KINDS, lambda: BASE, retry_s=0,
                               offer=lambda spec: ("", [[("Looks good", "o:tok")]], "tok"),
                               bind=lambda message_id, token: bound.append((message_id, token)))
    notifier("step_checking", {"project_id": 1, "project_uid": FARM.uid, "project_name": "Farm", "plan_id": 7,
                               "step": 2, "title": "Crop sprites", "worker": "faketool", "run_id": 12,
                               "files": ["front.png"], "folder": tmp_path})
    notifier.send_waiting()
    assert bound == [(7, "tok"), (8, "tok")]


def test_the_hub_accepts_a_check_and_carries_on(plan_waiting_for_check):  # noqa: F811
    folder, plan_id = plan_waiting_for_check
    phone = phone_view.phone_hub()
    farm, = phone.projects()
    seen = plans.read_plan(folder, plan_id)["steps"][0]["run_id"]
    assert phone.plan_check(farm, plan_id, 1, "ok", seen, "") is None
    wait_until(plan_done(folder, plan_id))
    checked, dependent, _ = plans.read_plan(folder, plan_id)["steps"]
    assert (checked["status"], checked["tries"], dependent["status"]) == ("done", [seen], "done")


def test_the_hub_accepts_a_phone_picture_pick(plan_waiting_for_picture_check):  # noqa: F811
    folder, plan_id = plan_waiting_for_picture_check
    phone = phone_view.phone_hub()
    farm, = phone.projects()
    seen = plans.read_plan(folder, plan_id)["steps"][0]["tries"][-1]

    assert phone.plan_check(farm, plan_id, 1, "choose", seen, "out/turnip.png") is None
    wait_until(plan_done(folder, plan_id))
    checked = plans.read_plan(folder, plan_id)["steps"][0]
    assert (checked["status"], checked["picked"]) == ("done", "out/turnip.png")


def test_the_hub_reruns_a_qwen_check_and_refuses_the_old_try(plan_waiting_for_check, settings):  # noqa: F811
    folder, plan_id = plan_waiting_for_check
    phone = phone_view.phone_hub()
    farm, = phone.projects()
    seen = plans.read_plan(folder, plan_id)["steps"][0]["run_id"]
    notes = "Add barley"
    assert phone.plan_check(farm, plan_id, 1, "change", seen, notes) is None
    wait_until(lambda: not plans.is_active(farm.id))
    before = plans.read_plan(folder, plan_id)
    step = before["steps"][0]
    redo = step["run_id"]
    assert step["status"] == "checking" and redo != seen and step["tries"] == [seen, redo]
    with closing(connect(settings.db_path)) as conn:
        run = get_run(conn, redo)
    assert run["agent"] == "ollama" and run["follows_run_id"] == seen
    assert notes in (folder / run["brief_path"]).read_text(encoding="utf-8")
    assert "ran again meanwhile" in phone.plan_check(farm, plan_id, 1, "ok", seen, "")
    assert plans.read_plan(folder, plan_id) == before


def test_the_hub_approves_a_draft_like_the_plan_page(hub, settings):     # noqa: F811
    plan_id = make_plan(hub)
    phone = phone_view.phone_hub()
    farm = phone.projects()[0]
    folder = Path(farm.path)
    assert phone.plan_fingerprint(farm, plan_id) == plans.fingerprint(plans.read_plan(folder, plan_id))
    sent = phone.plan_fingerprint(farm, plan_id)
    assert phone.approve_plan(farm, plan_id, sent) is None
    wait_until(plan_done(folder, plan_id))
    assert phone.approve_plan(farm, plan_id, sent) == planning_routes.PLAN_CHANGED     # it ran: no longer that draft


class FailsOnce(FakeTool):
    """Fails its first run in a project, then works: a Retry that helps."""
    script = ("import os, sys\n"
              "if not os.path.exists('fails_once.txt'):\n"
              "    open('fails_once.txt', 'w').close(); sys.exit(3)\n"
              "os.makedirs('out', exist_ok=True); open('out/params.txt', 'w').write('ok')\n")


def failed_plan(hub, monkeypatch, tool):      # noqa: F811
    monkeypatch.setattr(core, "tools", {"faketool": tool})
    plan_id = make_plan(hub)
    hub.post(f"/projects/1/plans/{plan_id}/run")
    phone = phone_view.phone_hub()
    farm = phone.projects()[0]
    assert plans.read_plan(Path(farm.path), plan_id)["status"] == "attention"
    return phone, farm, plan_id


def test_the_hub_retries_a_failed_step_and_it_runs_again(hub, monkeypatch, settings):     # noqa: F811
    phone, farm, plan_id = failed_plan(hub, monkeypatch, FailsOnce())
    folder = Path(farm.path)
    first_run = plans.read_plan(folder, plan_id)["steps"][0]["run_id"]
    assert phone.plan_step(farm, plan_id, 1, "retry", phone.plan_fingerprint(farm, plan_id)) is None
    wait_until(plan_done(folder, plan_id))
    step = plans.read_plan(folder, plan_id)["steps"][0]
    assert step["status"] == "done" and step["run_id"] != first_run


def test_the_hub_skips_a_failed_step(hub, monkeypatch, settings):     # noqa: F811
    phone, farm, plan_id = failed_plan(hub, monkeypatch, BrokenTool())
    folder = Path(farm.path)
    sent = phone.plan_fingerprint(farm, plan_id)
    assert phone.plan_step(farm, plan_id, 1, "agent", sent) == "That button isn't for the phone."
    assert phone.plan_step(farm, plan_id, 1, "skip", sent) is None
    wait_until(plan_done(folder, plan_id))
    assert [s["status"] for s in plans.read_plan(folder, plan_id)["steps"]] == ["skipped", "done", "done", "done"]
    assert phone.plan_step(farm, plan_id, 99, "retry", sent) in (planning_routes.PLAN_CHANGED, "that plan or step is gone.")


def test_an_edit_before_approve_changes_nothing(hub, settings):     # noqa: F811
    plan_id = make_plan(hub)
    phone = phone_view.phone_hub()
    farm = phone.projects()[0]
    folder = Path(farm.path)
    sent = phone.plan_fingerprint(farm, plan_id)
    edited = plans.read_plan(folder, plan_id) | {"description": "Edited on the web"}
    plans.write_plan(folder, plan_id, edited)
    assert phone.approve_plan(farm, plan_id, sent) == planning_routes.PLAN_CHANGED
    assert plans.read_plan(folder, plan_id) == edited


def test_an_edit_during_approve_is_caught_under_the_lock(hub, settings, monkeypatch):     # noqa: F811
    """Review 2026-12-08: the web saves an edit after the first check but
    before the plan is written as started: nothing starts, the edit stays."""
    plan_id = make_plan(hub)
    phone = phone_view.phone_hub()
    farm = phone.projects()[0]
    folder = Path(farm.path)
    sent = phone.plan_fingerprint(farm, plan_id)
    edited = plans.read_plan(folder, plan_id) | {"description": "Edited on the web"}
    real_recheck = plans.recheck

    def recheck_then_web_edit(*args):
        real_recheck(*args)
        plans.write_plan(folder, plan_id, edited)
    monkeypatch.setattr(main.plans, "recheck", recheck_then_web_edit)
    assert phone.approve_plan(farm, plan_id, sent) == planning_routes.PLAN_CHANGED
    assert plans.read_plan(folder, plan_id) == edited and not plans.is_active(1)


def test_a_plan_message_reaches_the_phone_with_its_offer(hub, settings):     # noqa: F811
    """End to end: the planner's run ends, the notifier offers Approve."""
    client = FakeClient()
    phone = phone_view.phone_hub()
    chat = Chat(client, DAN, phone, lambda: BASE)
    notifier = notify.Notifier(client, DAN, notify.KINDS, lambda: BASE, retry_s=0,
                               offer=chat.offer, bind=chat.bind)
    events.subscribe(notifier)
    plan_id = make_plan(hub)
    notifier.send_waiting()
    text, buttons = client.sent[-1][1], client.sent[-1][2]
    assert text.startswith("Plan ready for your approval") and "Reply approve" in text
    say(chat, "approve", reply_id=len(client.sent))
    folder = Path(phone.projects()[0].path)
    wait_until(plan_done(folder, plan_id))


def test_approve_never_starts_a_task_and_yes_never_approves_a_plan(talk):
    """Review 2026-12-08: the words are kept apart."""
    client, fake, chat = talk
    say(chat, "/new Farm Draw a cow")
    say(chat, "approve")
    assert client.sent[-1][1] == "Reply yes to start, or no to cancel." and fake.calls == []
    say(chat, "no")
    offered(chat, client)
    say(chat, "yes")
    assert fake.calls == [] and "Reply approve" in client.sent[-1][1]
    say(chat, "approve")
    assert fake.calls == [("approve", 7, "abc")]


def test_two_waiting_plans_need_a_reply_or_a_button(talk):
    """Review 2026-12-08: a bare "approve" with two drafts open could pick
    the wrong one."""
    client, fake, chat = talk
    first = offered(chat, client)
    offered(chat, client)
    say(chat, "approve")
    assert fake.calls == [] and "More than one plan or post is waiting" in client.sent[-1][1]
    say(chat, "approve", reply_id=first)
    assert fake.calls == [("approve", 7, "abc")]


def test_an_offer_is_made_when_sent_and_dropped_if_it_never_goes(tmp_path):
    from app.phone.telegram import TelegramError
    plans.write_plan(tmp_path, 7, {"status": "draft", "description": "x", "steps": []})
    offers, released = [], []

    class Down(FakeClient):
        def send(self, chat_id, text, buttons=None):
            raise TelegramError("sendMessage: URLError")
    notifier = notify.Notifier(Down(), DAN, notify.KINDS, lambda: BASE, retry_s=0,
                               offer=lambda spec: offers.append(spec) or ("", [[("A", "a:t")]], "t"),
                               bind=lambda *args: None, release=released.append)
    run = {"id": 7, "project_id": 1, "exit_code": 0, "title": "Plan: x", "agent": "claude_code"}
    notifier("run_finished", {"run": run, "folder": tmp_path})
    assert offers == []                         # queued: no question open yet
    notifier.send_waiting()
    assert len(offers) == 1 and released == ["t"]


def test_a_web_save_never_overwrites_an_approval_that_landed_meanwhile(hub, settings, monkeypatch):  # noqa: F811
    """Review 2026-12-08: the web read the draft, the phone approved, then
    the web's save must not write the old draft back."""
    plan_id = make_plan(hub)
    folder = Path(phone_view.phone_hub().projects()[0].path)
    approved = plans.read_plan(folder, plan_id) | {"status": "done", "approved_at": "now"}
    real_recheck = plans.recheck

    def recheck_then_phone_approves(*args):
        real_recheck(*args)
        plans.write_plan(folder, plan_id, approved)
    monkeypatch.setattr(main.plans, "recheck", recheck_then_phone_approves)
    page = hub.post(f"/projects/1/plans/{plan_id}/save", data={"title_1": "Edited"}).text
    assert "approved or edited elsewhere" in page
    assert plans.read_plan(folder, plan_id) == approved


@pytest.mark.parametrize("path", ["steps/1/run", "run"])
def test_a_web_start_never_overwrites_an_approval_that_landed_meanwhile(hub, settings, monkeypatch, path):  # noqa: F811
    """Review 2026-12-11: Run one step and Approve read the draft, the phone
    approved meanwhile; neither the recheck nor the start may write the old
    draft over it."""
    plan_id = make_plan(hub)
    folder = Path(phone_view.phone_hub().projects()[0].path)
    approved = plans.read_plan(folder, plan_id) | {"status": "done", "approved_at": "now"}
    real_recheck = plans.recheck

    def recheck_then_phone_approves(*args):
        real_recheck(*args)
        plans.write_plan(folder, plan_id, approved)
    monkeypatch.setattr(main.plans, "recheck", recheck_then_phone_approves)
    page = hub.post(f"/projects/1/plans/{plan_id}/{path}").text
    assert "The plan changed meanwhile" in page
    assert plans.read_plan(folder, plan_id) == approved


@pytest.mark.parametrize("single, path", [(None, "steps/1/retry"), (1, "run")])
def test_a_plan_left_running_by_a_restart_can_be_started_from_the_web(hub, settings, monkeypatch,  # noqa: F811
                                                                     single, path):
    """Review 2026-12-11: the page reads a plan left `running` as recovered;
    the start must compare against that, not the raw file it claimed."""
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool()})
    plan_id = make_plan(hub)
    folder = Path(phone_view.phone_hub().projects()[0].path)
    left = plans.read_plan(folder, plan_id) | {"status": plans.RUNNING}
    left["steps"][0]["status"] = plans.RUNNING
    if single:
        left["single"] = single
    plans.write_plan(folder, plan_id, left)
    page = hub.post(f"/projects/1/plans/{plan_id}/{path}").text
    assert "changed meanwhile" not in page
