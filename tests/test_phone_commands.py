"""PA5: bot commands, confirmations and the hub calls behind them."""

import time
from contextlib import closing

import pytest
from conftest import FakeAgent

from app import main
from app import phone_view
from app import engine
from app import core
from app.db import connect
from app.phone import bot, chat as chat_module, commands
from app.phone.chat import Chat
from app.phone.commands import Hub, Project, match_project, parse
from app.runs import create_task, get_run, start_run

BASE = "https://omen.example.ts.net"
DAN = 42
PROJECTS = [Project(1, "Sketchbook"), Project(2, "Mediocrity"), Project(3, "Social Posts")]


# --- parsing ----------------------------------------------------------------

def test_new_with_overrides_and_more_lines():
    command = parse("/new Sketchbook Draw a cat agent=codex type=art\nwith a hat\nand boots")
    assert command.name == "new"
    assert command.words == "Sketchbook Draw a cat"
    assert command.overrides == {"agent": "codex", "type": "art"}
    assert command.body == "with a hat\nand boots"


def test_command_with_the_bot_s_name_and_unknown_commands():
    assert parse("/status@AgentH18bot").name == "status"
    assert parse("/frobnicate").name == "unknown"
    assert parse("hello there") is None


def test_a_reply_to_a_run_message_is_a_follow_up():
    command = parse("Now add a test\nfor the menu", reply_to="Run 12 finished: Add a menu\nProject: X")
    assert (command.name, command.run_id, command.words, command.body) == (
        "followup", 12, "Now add a test", "for the menu")
    assert parse("thanks", reply_to="Agent Hub is connected.") is None
    assert parse("/status", reply_to="Run 12 failed (exit code 1): x").name == "status"


def test_project_names_match_longest_first_and_any_case():
    project, rest, near = match_project("social posts Write a thread", PROJECTS)
    assert project.name == "Social Posts" and rest == "Write a thread" and near == []
    assert match_project("SKETCHBOOK cat", PROJECTS)[0].name == "Sketchbook"


def test_a_near_miss_gives_choices_and_no_project():
    project, rest, near = match_project("Sketchbok Draw a cat", PROJECTS)
    assert project is None and [(p.name, words) for p, words in near] == [("Sketchbook", "Draw a cat")]
    assert match_project("Zebra x", PROJECTS)[2] == []


def test_a_long_first_line_is_cut_for_the_title_and_kept_in_the_description():
    line = "word " * 30
    title, description = commands.title_and_description(line.strip(), "more")
    assert len(title) == 80 and title.endswith("…")
    assert description.startswith(line.strip()) and description.endswith("more")


# --- the conversation, with a fake hub and client ---------------------------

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


class FakeHub:
    def __init__(self):
        self.started, self.plans = [], []
        self.gone, self.busy, self.agent = set(), False, "claude_code"
        self.hub = Hub(
            projects=lambda: [p for p in PROJECTS if p.id not in self.gone],
            preview_task=self.preview_task, start_task=self.start_task,
            preview_plan=lambda p: ((self.agent, None) if p.id not in self.gone
                                    else (None, "that project is gone (deleted or moved).")),
            start_plan=self.start_plan,
            status=lambda: ["Run 9 running: Slow one (Sketchbook, codex)"],
            recent_runs=lambda pid, n: [{"id": 9, "title": "Slow one", "agent": "codex",
                                         "exit_code": None, "project_name": "Sketchbook"},
                                        {"id": 8, "title": "Old one", "agent": "claude_code",
                                         "exit_code": 2, "project_name": "Sketchbook"}][:n],
            run=lambda run_id: ({"id": run_id, "title": "Add a menu", "project_id": 2,
                                 "task_type": "docs"} if run_id == 12 else None),
            task_form=engine.task_form,
        )

    def preview_task(self, project, form):
        if project.id in self.gone:
            return None, "that project is gone (deleted or moved)."
        return form["agent"] if form["agent"] != "auto" else self.agent, (core.BUSY_ERROR if self.busy else None)

    def start_task(self, project, form, agent=None):
        if project.id in self.gone:
            return None, "that project is gone (deleted or moved)."
        self.started.append((project.id, form))
        return 100 + len(self.started), None

    def start_plan(self, project, goal, agent=None):
        self.plans.append((project.id, goal))
        return 200, None


@pytest.fixture
def talk():
    client, hub = FakeClient(), FakeHub()
    return client, hub, Chat(client, DAN, hub.hub, lambda: BASE)


def say(chat, text, reply_to=None, reply_id=None):
    msg = {"chat": {"id": DAN, "type": "private"}, "text": text}
    if reply_to or reply_id:
        msg["reply_to_message"] = {"text": reply_to or "", "from": {"is_bot": True}, "message_id": reply_id}
    chat.on_message(msg)


def press(chat, data, message_id=1):
    chat.on_button({"id": "cb", "data": data, "message": {"message_id": message_id}})


def buttons_of(client):
    """The callback data of the last message's buttons (sent or edited)."""
    last = (client.edits or client.sent)[-1]
    return [data for row in (last[-1] or []) for _, data in row]


def test_new_asks_first_and_start_runs_it_once(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Draw a cat\nwith a hat")
    text = client.sent[-1][1]
    assert "Start this task?" in text and "Project: Sketchbook" in text and "Agent: claude_code" in text
    assert hub.started == []                    # nothing spent before Start
    start, cancel = buttons_of(client)
    press(chat, start)
    press(chat, start)                          # a double press or a redelivered update
    assert len(hub.started) == 1
    pid, form = hub.started[0]
    assert pid == 1 and form["title"] == "Draw a cat" and form["description"] == "with a hat"
    assert client.edits[0][1].startswith("Started run 101: Draw a cat") and f"{BASE}/runs/101" in client.edits[0][1]
    assert client.answers[-1] == "Already started, cancelled or expired."


def test_cancel_starts_nothing(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Draw a cat")
    start, cancel = buttons_of(client)
    press(chat, cancel)
    press(chat, start)
    assert hub.started == [] and client.edits[0][1] == "Cancelled."


def test_overrides_reach_the_form(talk):
    client, hub, chat = talk
    say(chat, "/new Mediocrity Fix the menu type=bugfix agent=codex")
    assert "Type: bugfix" in client.sent[-1][1] and "Agent: codex" in client.sent[-1][1]
    press(chat, buttons_of(client)[0])
    assert hub.started[0][1]["type"] == "bugfix" and hub.started[0][1]["agent"] == "codex"


def test_a_near_miss_offers_buttons_then_confirms(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbok Draw a cat")
    assert "Did you mean" in client.sent[-1][1]
    choices = buttons_of(client)
    press(chat, next(data for data in choices if data.endswith(":1")))
    assert "Project: Sketchbook" in client.edits[-1][1]
    press(chat, buttons_of(client)[0])
    assert hub.started[0][0] == 1 and hub.started[0][1]["title"] == "Draw a cat"


def test_no_title_or_unknown_project_is_explained(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook")
    assert "give the task a title" in client.sent[-1][1]
    say(chat, "/new Zebra stripes")
    assert 'No project is called "Zebra"' in client.sent[-1][1]
    say(chat, "/new")
    assert "Say which project" in client.sent[-1][1]


def test_a_busy_project_is_refused_before_any_button(talk):
    client, hub, chat = talk
    hub.busy = True
    say(chat, "/new Sketchbook Draw a cat")
    assert "already has a run in progress" in client.sent[-1][1] and client.sent[-1][2] is None


def test_a_project_that_vanished_before_start_gets_a_reply(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Draw a cat")
    hub.gone.add(1)
    press(chat, buttons_of(client)[0])
    assert client.edits[-1][1] == "Not started: that project is gone (deleted or moved)."


def test_plan_asks_first_then_writes_the_plan(talk):
    client, hub, chat = talk
    say(chat, "/plan Mediocrity A level select screen\nwith three worlds")
    assert "Make a plan?" in client.sent[-1][1] and "Planner: claude_code" in client.sent[-1][1]
    press(chat, buttons_of(client)[0])
    assert hub.plans == [(2, "A level select screen\nwith three worlds")]
    assert "Writing the plan (run 200)" in client.edits[-1][1]


def test_a_reply_to_a_run_message_follows_up_on_that_run(talk):
    client, hub, chat = talk
    say(chat, "Now add a test", reply_to="Run 12 finished: Add a menu\nProject: Mediocrity")
    text = client.sent[-1][1]
    assert "Project: Mediocrity" in text and "Follows: run 12" in text and "Type: docs" in text
    press(chat, buttons_of(client)[0])
    assert hub.started[0][1]["follows"] == "12" and hub.started[0][1]["type"] == "docs"


def test_a_reply_to_a_vanished_run_says_so(talk):
    client, hub, chat = talk
    say(chat, "again", reply_to="Run 5 failed (exit code 1): x")
    assert "Run 5 is gone" in client.sent[-1][1] and hub.started == []


def test_status_runs_and_help(talk):
    client, hub, chat = talk
    say(chat, "/status")
    assert client.sent[-1][1] == "Run 9 running: Slow one (Sketchbook, codex)"
    say(chat, "/runs")
    text = client.sent[-1][1]
    assert "Run 9 running: Slow one" in text and "Run 8 failed (2): Old one" in text and f"{BASE}/runs/9" in text
    say(chat, "/help")
    assert "/new <project> <title>" in client.sent[-1][1]
    say(chat, "hello")
    assert "/help" in client.sent[-1][1]


def test_a_confirmation_expires(talk, monkeypatch):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Draw a cat")
    start = buttons_of(client)[0]
    later = time.monotonic() + chat_module.TTL_S + 1
    monkeypatch.setattr(chat_module.time, "monotonic", lambda: later)
    press(chat, start)
    assert hub.started == []


def test_a_command_that_crashes_answers_instead_of_killing_the_poller(talk):
    client, hub, chat = talk
    hub.hub.status = lambda: 1 / 0
    say(chat, "/status")
    assert "didn't work: ZeroDivisionError" in client.sent[-1][1]


# --- only Dan's chat --------------------------------------------------------

def test_buttons_from_another_chat_are_ignored(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Draw a cat")
    start = buttons_of(client)[0]
    poller = bot.Bot(client, DAN, chat)
    poller.handle({"callback_query": {"id": "x", "data": start, "from": {"id": 555},
                                      "message": {"message_id": 1, "chat": {"id": 555, "type": "private"}}}})
    poller.handle({"callback_query": {"id": "x", "data": start, "from": {"id": DAN},
                                      "message": {"message_id": 1, "chat": {"id": -100, "type": "group"}}}})
    assert hub.started == []
    poller.handle({"callback_query": {"id": "x", "data": start, "from": {"id": DAN},
                                      "message": {"message_id": 1, "chat": {"id": DAN, "type": "private"}}}})
    assert len(hub.started) == 1


def test_commands_from_another_chat_are_ignored(talk):
    client, hub, chat = talk
    poller = bot.Bot(client, DAN, chat)
    poller.handle({"message": {"chat": {"id": 555, "type": "private"}, "text": "/new Sketchbook x"}})
    poller.handle({"message": {"chat": {"id": DAN, "type": "group"}, "text": "/new Sketchbook x"}})
    assert client.sent == []


# --- the real hub functions behind the bot ----------------------------------

@pytest.fixture
def hub(client, settings, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    return phone_view.phone_hub()


def wait_for_run(settings, run_id):
    for _ in range(200):
        with closing(connect(settings.db_path)) as conn:
            run = get_run(conn, run_id)
        if run["exit_code"] is not None:
            return run
        time.sleep(0.05)
    raise AssertionError("the run never finished")


def test_the_hub_starts_a_task_like_the_web_form(hub, settings):
    assert [p.name for p in hub.projects()] == ["MyGame"]
    form = engine.task_form("Say hello", type="docs")
    project = hub.projects()[0]
    assert hub.preview_task(project, form) == ("claude_code", None)
    run_id, error = hub.start_task(project, form)
    assert error is None
    run = wait_for_run(settings, run_id)
    assert run["title"] == "Say hello" and run["exit_code"] == 0
    assert hub.run(run_id)["project_id"] == 1
    assert hub.recent_runs(1, 5)[0]["id"] == run_id


def test_the_hub_refuses_a_busy_project_and_shows_it_in_status(hub, settings):
    with closing(connect(settings.db_path)) as conn:
        start_run(conn, create_task(conn, 1, "Slow one", "", "code", "auto"), "claude_code")
    project = hub.projects()[0]
    assert hub.preview_task(project, engine.task_form("Another"))[1] == core.BUSY_ERROR
    assert hub.start_task(project, engine.task_form("Another")) == (None, core.BUSY_ERROR)
    assert hub.preview_plan(project) == (None, core.BUSY_ERROR)
    assert hub.status() == ["Run 1 running: Slow one (MyGame, claude_code)"]


def test_the_hub_says_a_vanished_project_is_gone(hub):
    gone = Project(99, "Gone", "nope", "C:/nowhere")
    assert hub.preview_task(gone, engine.task_form("x")) == (None, core.PROJECT_GONE)
    assert hub.start_task(gone, engine.task_form("x")) == (None, core.PROJECT_GONE)
    assert hub.start_plan(gone, "a goal") == (None, core.PROJECT_GONE)
    assert hub.preview_plan(gone) == (None, core.PROJECT_GONE)


def test_a_project_whose_id_was_reused_is_gone(hub, settings):
    """Shown, then deleted, then a new project gets the same id: Start must
    not run in the new one (review 2026-12-08)."""
    shown = hub.projects()[0]
    with closing(connect(settings.db_path)) as conn:
        conn.execute("UPDATE projects SET uid = 'someone-else' WHERE id = ?", (shown.id,))
        conn.commit()
    assert hub.start_task(shown, engine.task_form("Say hello")) == (None, core.PROJECT_GONE)
    assert hub.start_plan(shown, "a goal") == (None, core.PROJECT_GONE)


def test_the_hub_never_runs_the_installer(hub, monkeypatch):
    class Installer:
        in_plans = False
    monkeypatch.setattr(core, "tools", {"installer": Installer()})
    form = engine.task_form("Install", agent="installer")
    project = hub.projects()[0]
    assert "runs only from the hub's own pages" in hub.preview_task(project, form)[1]
    assert hub.start_task(project, form)[0] is None


def test_the_client_sends_buttons_edits_and_answers():
    import io
    import json
    from app.phone.telegram import Telegram
    calls = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(request, timeout):
        calls.append((request.full_url.rsplit("/", 1)[1], json.loads(request.data)))
        return Response(b'{"ok":true,"result":{"message_id":77}}')
    client = Telegram("1:x", opener=opener)
    assert client.send(DAN, "Start?", [[("Start", "s:ab"), ("Cancel", "c:ab")]]) == 77
    client.edit(DAN, 77, "Cancelled.")
    client.answer("cb1", "ok")
    (send, params), (edit, edited), (answer, answered) = calls
    assert params["reply_markup"] == {"inline_keyboard": [[{"text": "Start", "callback_data": "s:ab"},
                                                           {"text": "Cancel", "callback_data": "c:ab"}]]}
    assert edit == "editMessageText" and edited["reply_markup"] == {"inline_keyboard": []}
    assert answer == "answerCallbackQuery" and answered["callback_query_id"] == "cb1"


def test_a_multi_word_near_miss_keeps_the_right_words(talk):
    """/plan Social Psts Write a thread: choosing Social Posts leaves the goal
    as "Write a thread", not "Psts Write a thread" (review 2026-12-08)."""
    client, hub, chat = talk
    say(chat, "/plan Social Psts Write a thread")
    press(chat, next(data for data in buttons_of(client) if data.endswith(":3")))
    press(chat, buttons_of(client)[0])
    assert hub.plans == [(3, "Write a thread")]


def test_start_asks_again_when_routing_changed(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Draw a cat")
    hub.agent = "codex"                        # claude_code hit its limit meanwhile
    press(chat, buttons_of(client)[0])
    assert hub.started == [] and "Agent: codex" in client.edits[-1][1]
    assert client.answers[-1].startswith("Routing changed: now codex")
    press(chat, buttons_of(client)[0])
    assert len(hub.started) == 1


def test_a_reply_to_a_message_about_another_run_is_refused(talk):
    client, hub, chat = talk
    say(chat, "again", reply_to="Run 12 finished: Something else entirely")
    assert "Run 12 is gone" in client.sent[-1][1] and hub.started == []


def test_an_answer_is_retried_after_a_rate_limit(talk, monkeypatch):
    from app.phone.telegram import TelegramError
    client, hub, chat = talk
    slept = []
    monkeypatch.setattr(chat_module.time, "sleep", slept.append)
    real_edit = client.edit

    def limited_once(*args):
        if not slept:
            raise TelegramError("429", 429, retry_after=4)
        real_edit(*args)
    say(chat, "/new Sketchbook Draw a cat")
    client.edit = limited_once
    press(chat, buttons_of(client)[0])
    assert slept == [4] and len(hub.started) == 1 and client.edits[-1][1].startswith("Started run")


def test_a_plan_goal_keeps_type_and_agent_words(talk):
    client, hub, chat = talk
    say(chat, "/plan Mediocrity Change type=game to type=app")
    press(chat, buttons_of(client)[0])
    assert hub.plans == [(2, "Change type=game to type=app")]


def test_start_refuses_when_routing_changes_between_check_and_launch(hub, settings):
    """The confirmed agent goes into the start itself, so a change after the
    last check still never runs another agent (review 2026-12-08)."""
    project = hub.projects()[0]
    run_id, error = hub.start_task(project, engine.task_form("Say hello"), "codex")    # codex is down
    assert run_id is None and error.startswith(engine.ROUTE_CHANGED) and "now claude_code" in error
    run_id, error = hub.start_plan(project, "a goal", "codex")
    assert run_id is None and error.startswith(engine.ROUTE_CHANGED)
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    run_id, error = hub.start_task(project, engine.task_form("Say hello"), "claude_code")
    assert error is None
    wait_for_run(settings, run_id)          # no thread left running into the next test


# --- typed answers, for chat apps without buttons (Beeper) -----------------

def test_typed_yes_starts_once(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Draw a cat")
    assert client.sent[-1][1].endswith("Reply yes to start, or no to cancel.")
    say(chat, "Yes!")
    assert len(hub.started) == 1 and client.sent[-1][1].startswith("Started run 101: Draw a cat")
    say(chat, "yes")
    assert len(hub.started) == 1 and "Nothing is waiting" in client.sent[-1][1]


def test_typed_no_cancels(talk):
    client, hub, chat = talk
    say(chat, "/plan Mediocrity A level select")
    say(chat, "no")
    say(chat, "yes")
    assert hub.plans == [] and client.sent[-2][1] == "Cancelled."


def test_typed_number_picks_then_yes_starts(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbok Draw a cat")
    assert "1. Sketchbook" in client.sent[-1][1] and client.sent[-1][1].endswith("or no to cancel.")
    say(chat, "yes")
    assert "Reply with a number from 1 to" in client.sent[-1][1] and hub.started == []
    say(chat, "1")
    assert "Project: Sketchbook" in client.sent[-1][1]
    say(chat, "7")
    assert client.sent[-1][1] == "Reply yes to start, or no to cancel."
    say(chat, "yes")
    assert hub.started[0][0] == 1 and hub.started[0][1]["title"] == "Draw a cat"


def test_typed_yes_answers_only_the_latest_question(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook First one")
    first_start = buttons_of(client)[0]
    say(chat, "/new Mediocrity Second one")
    say(chat, "yes")
    assert [form["title"] for _, form in hub.started] == ["Second one"]
    press(chat, first_start)                    # the older question still has its button
    assert [form["title"] for _, form in hub.started] == ["Second one", "First one"]


def test_typed_yes_after_a_button_start_does_nothing(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Draw a cat")
    press(chat, buttons_of(client)[0])
    say(chat, "yes")
    assert len(hub.started) == 1 and "Nothing is waiting" in client.sent[-1][1]


def test_typed_yes_expires_with_its_question(talk, monkeypatch):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Draw a cat")
    later = time.monotonic() + chat_module.TTL_S + 1
    monkeypatch.setattr(chat_module.time, "monotonic", lambda: later)
    say(chat, "yes")
    assert hub.started == [] and "Nothing is waiting" in client.sent[-1][1]


def test_ordinary_words_are_not_answers(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Draw a cat")
    say(chat, "yes please draw it")
    assert hub.started == [] and "/help" in client.sent[-1][1]


def test_a_typed_reply_answers_the_question_it_replies_to(talk):
    """Review 2026-12-08: "yes" as a reply to an older question starts that
    one, never the newer one."""
    client, hub, chat = talk
    say(chat, "/new Sketchbook First one")
    first_id = len(client.sent)                 # FakeClient's message id
    say(chat, "/new Mediocrity Second one")
    say(chat, "yes", reply_id=first_id)
    assert [form["title"] for _, form in hub.started] == ["First one"]
    say(chat, "yes", reply_id=first_id)
    assert "no longer open" in client.sent[-1][1] and len(hub.started) == 1
    say(chat, "yes")                            # not a reply: the latest
    assert [form["title"] for _, form in hub.started] == ["First one", "Second one"]


def test_a_reply_to_a_run_message_stays_a_follow_up(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Pending one")
    say(chat, "Go", reply_to="Run 12 finished: Add a menu\nProject: Mediocrity")
    assert hub.started == [] and "Follows: run 12" in client.sent[-1][1] and "Title: Go" in client.sent[-1][1]


def test_odd_digits_are_not_a_choice(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbok Draw a cat")
    say(chat, "²")                         # a "digit" that int() refuses
    assert "/help" in client.sent[-1][1]
    say(chat, "1")
    assert "Project: Sketchbook" in client.sent[-1][1]


def test_yes_to_the_choice_message_never_skips_the_preview(talk):
    """Review 2026-12-08: after a typed choice, only the new preview can be
    confirmed; a "yes" replying to the choice message starts nothing."""
    client, hub, chat = talk
    say(chat, "/new Sketchbok Draw a cat")
    choice_id = len(client.sent)
    say(chat, "1", reply_id=choice_id)
    preview_id = len(client.sent)
    assert "Project: Sketchbook" in client.sent[-1][1]
    say(chat, "yes", reply_id=choice_id)
    assert hub.started == [] and "no longer open" in client.sent[-1][1]
    say(chat, "yes", reply_id=preview_id)
    assert len(hub.started) == 1


def test_an_open_question_stays_answerable_after_many_others(talk):
    client, hub, chat = talk
    say(chat, "/new Sketchbook Keep me")
    keep_id = len(client.sent)
    for n in range(chat_module.MAX_PENDING + 5):
        say(chat, f"/new Mediocrity Throwaway {n}")
        say(chat, "no")
    say(chat, "yes", reply_id=keep_id)
    assert [form["title"] for _, form in hub.started] == ["Keep me"]


# --- answering a run's questions (R6) -----------------------------------------

def test_a_reply_to_a_questions_message_is_its_answers():
    command = parse("1. level 2\n2. yes", "Run 12 has questions: Add a menu\nProject: Mediocrity")
    assert (command.name, command.run_id, command.run_title, command.words) == \
        ("answer", 12, "Add a menu", "1. level 2\n2. yes")


def test_answers_are_confirmed_then_sent(talk):
    client, fake, chat = talk
    answered = []
    fake.hub.run = lambda run_id: ({"id": 12, "title": "Add a menu", "project_id": 2, "project_uid": None,
                                    "project_name": "Mediocrity", "task_type": "docs",
                                    "task_status": "questions"} if run_id == 12 else None)
    fake.hub.answer = lambda project, run_id, text: answered.append((project.id, run_id, text)) or (31, None)
    say(chat, "yes", reply_to="Run 12 has questions: Add a menu")      # "yes" is an answer here
    text = client.sent[-1][1]
    assert text.startswith("Answer run 12's questions and start it again?") and "Answers: yes" in text
    assert answered == []                                               # nothing before Start
    say(chat, "yes")                                                    # confirms
    assert answered == [(2, 12, "yes")]
    assert "Started run 31, answering run 12." in (client.edits[-1][1] if client.edits else client.sent[-1][1])


def test_answers_to_a_run_that_is_gone_start_nothing(talk):
    client, fake, chat = talk
    fake.hub.answer = lambda *args: pytest.fail("must not answer")
    say(chat, "1. x", reply_to="Run 77 has questions: Gone")
    assert client.sent[-1][1] == "Run 77 is gone or no longer has questions, so I can't answer it."


def test_a_reply_starting_with_a_slash_is_still_answers():
    command = parse("/usr/local/bin is fine", "Run 12 has questions: Add a menu\nProject: Mediocrity")
    assert (command.name, command.words, command.project_name) ==         ("answer", "/usr/local/bin is fine", "Mediocrity")


def test_answers_to_a_run_that_no_longer_matches_start_nothing(talk):
    client, fake, chat = talk
    fake.hub.answer = lambda *args: pytest.fail("must not answer")
    for changed in ({"task_status": "done"}, {"project_name": "Elsewhere"}):
        fake.hub.run = lambda run_id, changed=changed: {"id": 12, "title": "Add a menu", "project_id": 2,
                                                        "project_uid": None, "project_name": "Mediocrity",
                                                        "task_status": "questions"} | changed
        say(chat, "1. x", reply_to="Run 12 has questions: Add a menu\nProject: Mediocrity")
        assert client.sent[-1][1].startswith("Run 12 is gone or no longer has questions")
