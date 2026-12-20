"""PA4: phone messages, the bot's chat check and its config."""

import io
import json
import subprocess
import time
import urllib.error
from contextlib import closing
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest

from app import events, plans
from app.phone import bot, notify
from app.phone.telegram import Telegram, TelegramError
from app.db import connect
from app.runs import create_task, execute_run, fail_run, start_run
from conftest import FakeAgent

from app.db import init_db
from app.projects import create_project, load_types
from app.settings import ROOT

BASE = "https://omen.example.ts.net"
TOKEN = "123456:SECRET-token-value"


class FakeClient:
    def __init__(self, updates=()):
        self.sent: list[tuple[int, str]] = []
        self._updates = [list(updates)]

    def send(self, chat_id, text):
        self.sent.append((chat_id, text))

    def updates(self, offset, wait_s=30):
        return self._updates.pop(0) if self._updates else []


UID = "abababababababababababababababab"


def run_row(**over):
    row = {"id": 7, "title": "Add a README", "agent": "claude", "project_id": 2, "project_uid": UID,
           "project_name": "Sketchbook", "exit_code": 0,
           "files_changed": json.dumps(["README.md", "runs/7.md", "STATE.md"]),
           "stdout": "", "stderr": ""}
    return row | over


# --- message text -----------------------------------------------------------

def test_finished_run_message():
    kind, text = notify.run_message(run_row(), None, BASE)
    assert kind == notify.RUN_DONE
    assert text.splitlines() == ["Run 7 finished: Add a README", "Project: Sketchbook", "Agent: claude",
                                 "Files changed: README.md, STATE.md", f"{BASE}/runs/7"]


def test_failed_run_message_has_no_stderr_or_output():
    secret = "sk-live-THIS-MUST-NOT-LEAVE"
    kind, text = notify.run_message(run_row(exit_code=2, stderr=f"token={secret}", stdout=secret), None, BASE)
    assert kind == notify.RUN_FAILED
    assert secret not in text
    assert "failed (exit code 2)" in text and f"{BASE}/runs/7" in text


def test_no_link_without_hub_url():
    _, text = notify.run_message(run_row(), None, "")
    assert "http" not in text


def test_many_files_are_cut():
    names = [f"f{i}.py" for i in range(12)]
    _, text = notify.run_message(run_row(files_changed=json.dumps(names)), None, BASE)
    assert "f7.py (+4 more)" in text and "f8.py" not in text


def test_planner_run_with_a_draft_asks_for_approval(tmp_path):
    plans.write_plan(tmp_path, 7, {"status": "draft", "description": "x", "steps": []})
    kind, text = notify.run_message(run_row(title="Plan: a todo app"), tmp_path, BASE)
    assert kind == notify.APPROVAL
    assert text.startswith("Plan ready for your approval: a todo app")
    assert f"{BASE}/projects/{UID}/plans/7" in text


def test_plan_messages():
    data = {"project_id": 2, "project_uid": UID, "project_name": "Sketchbook", "plan_id": 9, "summary": "a todo app"}
    kind, text = notify.plan_message(data | {"status": "attention"}, BASE)
    assert kind == notify.APPROVAL and "Plan 9 needs you" in text and f"{BASE}/projects/{UID}/plans/9" in text
    assert notify.plan_message(data | {"status": "done"}, BASE)[0] == notify.RUN_DONE
    assert notify.plan_message(data | {"status": "stopped"}, BASE) is None


@pytest.fixture
def check_event(tmp_path):
    return {"project_id": 2, "project_uid": UID, "project_name": "Sketchbook", "plan_id": 9,
            "step": 2, "title": "Crop sprites", "worker": "faketool", "run_id": 12,
            "files": ["front.png", "back.webp"], "folder": tmp_path}


def test_check_message_lists_the_step_and_its_files(check_event):
    kind, text = notify.check_message(check_event, BASE)
    assert kind == "approval_waiting"
    assert text.splitlines() == [
        "Plan 9, step 2 waits for your check: Crop sprites",
        "Project: Sketchbook",
        "Made (run 12): front.png, back.webp",
        f"{BASE}/projects/{UID}/plans/9",
    ]


@pytest.mark.parametrize("name", ["front.png", "side.jpg", "back.webp", "figure.glb"])
def test_check_photos_include_images_and_model_previews(tmp_path, name):
    (tmp_path / name).touch()
    photo = (tmp_path / name).with_suffix(".png") if name == "figure.glb" else tmp_path / name
    photo.touch()
    assert notify.photos("step_checking", {"folder": tmp_path, "files": [name]}) == [photo]


def test_check_photos_skip_unsendable_files_and_stop_at_three(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    (tmp_path / "outside.png").touch()
    (folder / "drawing.svg").touch()
    names = ["first.png", "second.jpg", "third.webp", "fourth.png"]
    for name in names:
        (folder / name).touch()
    rejected = ["missing.png", "drawing.svg", "../outside.png"]
    assert notify.photos("step_checking", {"folder": folder, "files": rejected}) == []
    assert notify.photos("step_checking", {"folder": folder, "files": rejected + names}) == [
        folder / name for name in names[:3]
    ]


@pytest.mark.parametrize("count", [1, 2, 3])
def test_check_photos_are_numbered_only_when_there_is_a_choice(check_event, count):
    folder = check_event["folder"]
    choices = [("front.png", "front.png"), ("back.webp", "back.webp"), ("figure.png", "figure.glb")][:count]
    check_event["files"] = [picked for _, picked in choices]
    for picture, picked in choices:
        (folder / picture).touch()
        (folder / picked).touch()
    offers, sent = [], []

    class CheckClient(FakeClient):
        def send(self, chat_id, text, buttons=None):
            return super().send(chat_id, text)

        def send_photo(self, chat_id, path, caption=""):
            sent.append((path, caption))

    client = CheckClient()
    notifier = notify.Notifier(client, 42, notify.KINDS, lambda: BASE, retry_s=0, offer=offers.append)
    notifier("step_checking", check_event)
    notifier.send_waiting()

    offer, = offers
    assert offer["pictures"] == ([picked for _, picked in choices] if count > 1 else [])
    assert sent == [(folder / picture, str(number) if count > 1 else "")
                    for number, (picture, _) in enumerate(choices, 1)]


def test_check_videos_are_not_sent_and_do_not_shift_the_numbers(check_event):
    folder = check_event["folder"]
    check_event["files"] = ["a-walk.mp4", "front.png", "b-run.webm", "back.webp"]
    for name in check_event["files"]:
        (folder / name).touch()
    assert notify.check_pictures(check_event) == [(folder / "front.png", "front.png"), (folder / "back.webp", "back.webp")]
    assert notify.plan_offer("step_checking", check_event)["pictures"] == ["front.png", "back.webp"]

    check_event["files"] = ["a-walk.mp4", "b-run.webm"]
    assert notify.photos("step_checking", check_event) == []
    assert notify.plan_offer("step_checking", check_event)["pictures"] == []


@pytest.fixture
def conn(settings, git_identity):
    settings.projects_root.mkdir()
    with closing(connect(settings.db_path)) as conn:
        init_db(conn)
        yield conn


@pytest.fixture
def folder(conn, settings):
    return create_project(conn, settings.projects_root, load_types(ROOT / "types")["utility"], "Tool")


# --- the notifier -----------------------------------------------------------

def test_notifier_sends_only_the_kinds_asked_for():
    client = FakeClient()
    notifier = notify.Notifier(client, 42, (notify.RUN_FAILED,), lambda: BASE, retry_s=0)
    notifier("run_finished", {"run": run_row(), "folder": None})
    notifier("run_finished", {"run": run_row(exit_code=1), "folder": None})
    notifier.send_waiting()
    assert len(client.sent) == 1 and client.sent[0][0] == 42 and "failed" in client.sent[0][1]


def test_notifier_without_chat_id_sends_nothing():
    client = FakeClient()
    notifier = notify.Notifier(client, 0, notify.KINDS, lambda: BASE, retry_s=0)
    notifier("run_finished", {"run": run_row(), "folder": None})
    notifier.send_waiting()
    assert client.sent == []


@pytest.mark.parametrize("message_fails", [False, True])
def test_notifier_only_sends_check_photos_after_the_message(check_event, capsys, message_fails):
    calls = []

    class CheckClient(FakeClient):
        def send(self, chat_id, text, buttons=None):
            calls.append(("message", chat_id))
            assert buttons == [[("Looks good", "o:tok")]]
            if message_fails:
                raise TelegramError("message refused", 403)
            return 7

        def send_photo(self, chat_id, path, caption=""):
            calls.append((path.name, chat_id))
            if path.name == "front.png":
                raise TelegramError("photo refused")

    for name in check_event["files"]:
        (check_event["folder"] / name).touch()
    notifier = notify.Notifier(
        CheckClient(), 42, notify.KINDS, lambda: BASE, retry_s=0,
        offer=lambda spec: ("", [[("Looks good", "o:tok")]], "tok"),
        bind=lambda *args: calls.append(("bind", *args)),
        release=lambda token: calls.append(("release", token)),
    )
    notifier("step_checking", check_event)
    notifier.send_waiting()
    if message_fails:
        assert calls == [("message", 42), ("release", "tok")]
    else:
        assert calls == [("message", 42), ("bind", 7, "tok"), ("front.png", 42), ("back.webp", 42)]
        assert "a picture wasn't sent (photo refused)" in capsys.readouterr().err


def test_a_finished_run_reaches_the_phone(conn, settings, folder):
    """The real path: execute_run emits, the notifier turns it into a message."""
    client = FakeClient()
    events.subscribe(notify.Notifier(client, 42, notify.KINDS, lambda: BASE, retry_s=0))
    run_id = start_run(conn, create_task(conn, 1, "Say hello", "hello", "code", "auto"), "fake")
    execute_run(settings.db_path, run_id, FakeAgent(), "brief", folder)
    failed = start_run(conn, create_task(conn, 1, "Never ran", "", "code", "auto"), "fake")
    fail_run(conn, failed, "no thread")
    for listener in list(events._listeners):
        listener.send_waiting()
    texts = [text for _, text in client.sent]
    assert texts[0].startswith(f"Run {run_id} finished: Say hello") and "src/hello.txt" in texts[0]
    assert texts[1].startswith(f"Run {failed} failed (exit code 125)") and "no thread" not in texts[1]


def test_plan_steps_are_quiet(conn, settings, folder):
    client = FakeClient()
    events.subscribe(notify.Notifier(client, 42, notify.KINDS, lambda: BASE, retry_s=0))
    run_id = start_run(conn, create_task(conn, 1, "Plan 1, step 1: x", "x", "code", "auto"), "fake")
    execute_run(settings.db_path, run_id, FakeAgent(), "brief", folder, announce=False)
    for listener in list(events._listeners):
        listener.send_waiting()
    assert client.sent == []


def test_a_broken_listener_never_breaks_the_caller(capsys):
    def broken(event, data):
        raise RuntimeError(TOKEN)
    events.subscribe(broken)
    events.emit("run_finished", run={}, folder=None)
    assert TOKEN not in capsys.readouterr().err


# --- the bot's chat check ---------------------------------------------------

def private(chat_id, text="/start", kind="private", update_id=1):
    return {"update_id": update_id, "message": {"chat": {"id": chat_id, "type": kind}, "text": text}}


def test_unknown_chat_gets_its_id_once_before_setup(capsys):
    client = FakeClient([private(555), private(555, update_id=2)])
    bot.Bot(client, 0).poll_once(0)
    assert client.sent == [(555, client.sent[0][1])] and "555" in client.sent[0][1]
    assert "ignored a message from chat 555" in capsys.readouterr().err


def test_unknown_chat_is_ignored_once_set_up():
    client = FakeClient([private(555), private(555, "/status", update_id=2)])
    bot.Bot(client, 42).poll_once(0)
    assert client.sent == []


def test_group_chat_is_ignored_even_the_known_id():
    client = FakeClient([private(42, kind="group"), private(-100, kind="supergroup", update_id=2)])
    bot.Bot(client, 0).poll_once(0)
    assert client.sent == []


def test_known_chat_start_is_answered():
    client = FakeClient([private(42)])
    bot.Bot(client, 42).poll_once(0)
    assert client.sent and client.sent[0][0] == 42 and "connected" in client.sent[0][1]


# --- config -----------------------------------------------------------------

def test_missing_config_means_no_bot(tmp_path):
    assert bot.load_config(tmp_path / "telegram.local.yaml") is None
    assert bot.start(lambda: BASE, tmp_path / "telegram.local.yaml") is None
    assert events._listeners == []


def test_config_without_token_means_no_bot(tmp_path):
    path = tmp_path / "telegram.local.yaml"
    path.write_text('token: ""\nchat_id: 42\n', encoding="utf-8")
    assert bot.load_config(path) is None


def test_config_reads_token_chat_and_kinds(tmp_path):
    path = tmp_path / "telegram.local.yaml"
    path.write_text(f'token: "{TOKEN}"\nchat_id: 42\nnotify: [run_failed, nonsense]\n', encoding="utf-8")
    assert bot.load_config(path) == bot.BotConfig(TOKEN, 42, ("run_failed",))
    path.write_text(f'token: "{TOKEN}"\n', encoding="utf-8")
    assert bot.load_config(path).notify == notify.DEFAULT_KINDS


def test_example_config_matches_the_loader(tmp_path):
    example = Path(bot.ROOT) / "config" / "telegram.example.yaml"
    copy = tmp_path / "telegram.local.yaml"
    copy.write_text(example.read_text(encoding="utf-8").replace('token: ""', f'token: "{TOKEN}"'),
                    encoding="utf-8")
    assert bot.load_config(copy) == bot.BotConfig(TOKEN, 0, notify.KINDS)


def test_a_config_that_is_not_utf8_leaves_the_bot_off(tmp_path, capsys):
    path = tmp_path / "telegram.local.yaml"
    path.write_bytes(b'token: "\xff\xfe"\n')
    assert bot.load_config(path) is None
    assert "Telegram is off" in capsys.readouterr().err


def test_stop_unsubscribes_and_ends_the_workers(tmp_path, monkeypatch):
    class Idle(FakeClient):
        def updates(self, offset, wait_s=30):
            time.sleep(0.01)
            return []
    monkeypatch.setattr(bot, "Telegram", lambda token: Idle())      # never the real API
    path = tmp_path / "telegram.local.yaml"
    path.write_text(f'token: "{TOKEN}"\nchat_id: 42\n', encoding="utf-8")
    stop =bot.start(lambda: BASE, path)
    assert len(events._listeners) == 1
    stop()
    assert events._listeners == []


def test_local_config_is_git_ignored():
    subprocess.run(["git", "check-ignore", "-q", "config/telegram.local.yaml"], cwd=bot.ROOT, check=True)


# --- the token never leaves the client --------------------------------------

def test_errors_never_hold_the_token():
    def refused(request, timeout):
        raise urllib.error.URLError(f"could not reach {request.full_url}")
    with pytest.raises(TelegramError) as caught:
        Telegram(TOKEN, opener=refused).send(42, "hi")
    assert TOKEN not in str(caught.value) and "<token>" in str(caught.value)

    def unauthorized(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {},
                                     io.BytesIO(b'{"ok":false,"description":"Unauthorized"}'))
    with pytest.raises(TelegramError) as caught:
        Telegram(TOKEN, opener=unauthorized).send(42, "hi")
    assert TOKEN not in str(caught.value) and "401" in str(caught.value)


def test_send_failure_is_logged_without_the_token(capsys):
    def refused(request, timeout):
        raise urllib.error.URLError(f"could not reach {request.full_url}")
    notifier = notify.Notifier(Telegram(TOKEN, opener=refused), 42, notify.KINDS, lambda: BASE, retry_s=0)
    notifier.send_one("hello")
    err = capsys.readouterr().err
    assert "Telegram" in err and TOKEN not in err


def test_client_posts_json():
    seen = {}

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(request, timeout):
        seen.update(url=request.full_url, body=json.loads(request.data), timeout=timeout)
        return Response(b'{"ok":true,"result":[]}')
    assert Telegram(TOKEN, opener=opener).updates(5, wait_s=30) == []
    assert seen["url"].endswith("/getUpdates") and seen["body"]["offset"] == 5
    assert seen["body"]["timeout"] == 30 and seen["timeout"] == 40


@pytest.mark.parametrize("caption", ["", "2"])
def test_send_photo_posts_multipart(tmp_path, caption):
    photo = tmp_path / "sprite.png"
    contents = b"\x89PNG\x00\xff"
    photo.write_bytes(contents)
    requests = []

    def opener(request, timeout):
        requests.append(request)
        return io.BytesIO(b'{"ok":true}')

    Telegram(TOKEN, opener=opener).send_photo(42, photo, caption=caption)
    request, = requests
    assert request.get_method() == "POST" and request.full_url.endswith("/sendPhoto")
    header = f"Content-Type: {request.get_header('Content-type')}\r\n\r\n".encode()
    body = BytesParser(policy=policy.default).parsebytes(header + request.data)
    assert body.get_content_type() == "multipart/form-data"
    parts = {part.get_param("name", header="content-disposition"): part for part in body.iter_parts()}
    assert parts["chat_id"].get_payload(decode=True) == b"42"
    assert parts["photo"].get_filename() == photo.name
    assert parts["photo"].get_payload(decode=True) == contents
    if caption:
        assert parts["caption"].get_payload(decode=True) == caption.encode()
    else:
        assert "caption" not in parts


def test_send_photo_redacts_the_token_from_an_http_error(tmp_path):
    photo = tmp_path / "sprite.png"
    photo.touch()

    def opener(request, timeout):
        body = json.dumps({"ok": False, "description": f"Refused {TOKEN}"}).encode()
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(body))

    with pytest.raises(TelegramError) as caught:
        Telegram(TOKEN, opener=opener).send_photo(42, photo)
    assert str(caught.value) == "sendPhoto: HTTP 400 Refused <token>"


def test_a_truncated_response_is_a_telegram_error_and_the_next_call_works():
    import http.client
    calls = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(request, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise http.client.IncompleteRead(b"{", 10)
        return Response(b'{"ok":true,"result":[]}')
    client = Telegram(TOKEN, opener=opener)
    with pytest.raises(TelegramError):
        client.updates(0)
    assert client.updates(0) == []


def test_a_failed_id_reply_is_tried_again_on_the_next_start():
    class Flaky(FakeClient):
        failures = 1

        def send(self, chat_id, text):
            if self.failures:
                self.failures -= 1
                raise TelegramError("sendMessage: URLError")
            super().send(chat_id, text)
    client = Flaky([private(555), private(555, update_id=2)])
    bot.Bot(client, 0).poll_once(0)
    assert len(client.sent) == 1 and "555" in client.sent[0][1]


class Scripted(FakeClient):
    """updates() raises the given errors in turn, then stops the bot."""

    def __init__(self, errors, poller_box):
        super().__init__()
        self.errors, self.box = list(errors), poller_box

    def updates(self, offset, wait_s=30):
        if self.errors:
            raise self.errors.pop(0)
        self.box[0].stopped.set()
        return []


def test_polling_backs_off_and_honours_telegram_s_wait():
    box, waits = [None], []
    client = Scripted([TelegramError("x"), TelegramError("x"), TelegramError("429", 429, retry_after=7),
                       RuntimeError("surprise")], box)
    box[0] = bot.Bot(client, 42)
    box[0].run_forever(sleep=waits.append)
    assert waits == [5, 10, 7, 40]


def test_a_refused_token_stops_polling(capsys):
    box, waits = [None], []
    client = Scripted([TelegramError("getUpdates: HTTP 401 Unauthorized", 401)] * 3, box)
    box[0] = bot.Bot(client, 42)
    box[0].run_forever(sleep=waits.append)
    assert waits == [] and len(client.errors) == 2
    assert "token was refused" in capsys.readouterr().err


def test_the_sender_honours_retry_after(monkeypatch):
    slept = []
    monkeypatch.setattr(notify.time, "sleep", slept.append)

    class Limited(FakeClient):
        def send(self, chat_id, text):
            if not slept:
                raise TelegramError("429", 429, retry_after=3)
            super().send(chat_id, text)
    client = Limited()
    notify.Notifier(client, 42, notify.KINDS, lambda: BASE).send_one("hi")
    assert slept == [3] and client.sent == [(42, "hi")]


class FakeContext:
    def __init__(self):
        self.added = []

    def load_verify_locations(self, cafile):
        self.added.append(cafile)


def test_the_client_adds_certifi_to_the_windows_list(monkeypatch):
    import certifi
    from app.phone import telegram
    context = telegram.tls_context()
    assert context.verify_mode == telegram.ssl.CERT_REQUIRED and context.check_hostname
    fake = FakeContext()
    monkeypatch.setattr(telegram.ssl, "create_default_context", lambda: fake)
    assert telegram.tls_context() is fake and fake.added == [certifi.where()]


def test_without_certifi_the_windows_list_is_used(monkeypatch):
    import builtins
    from app.phone import telegram
    real_import = builtins.__import__

    def no_certifi(name, *args, **kwargs):
        if name == "certifi":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", no_certifi)
    fake = FakeContext()
    monkeypatch.setattr(telegram.ssl, "create_default_context", lambda: fake)
    assert telegram.tls_context() is fake and fake.added == []


def test_the_default_client_opens_with_the_verified_context(monkeypatch):
    from app.phone import telegram
    seen = {}

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(request, timeout, context):
        seen.update(timeout=timeout, context=context)
        return Response(b'{"ok":true,"result":{}}')
    monkeypatch.setattr(telegram.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(telegram, "tls_context", lambda: "verified")
    Telegram(TOKEN).call("getMe")
    assert seen == {"timeout": 20, "context": "verified"}
