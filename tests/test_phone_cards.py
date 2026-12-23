"""Social cards on the phone: ready messages, ok and change: ... (social pipeline SP8)."""

import hashlib
import time
from contextlib import closing

import pytest

from app import events, main, publish_record
from app import phone_view
from app import engine
from app import core
from app.routes import social as social_routes
from app.db import connect
from app.phone import cards, notify
from app.phone.bot import load_config
from app.phone.chat import Chat
from app.phone.commands import Project
from app.phone.telegram import Telegram, TelegramError
from app.social_content import load
from tests.test_create_run import _card, _create, social as made_social  # noqa: F401 (fixture)
from tests.test_phone_plans import BASE, DAN, FARM, FakeClient, PlanHub, press, say
from tests.test_script_run import REWRITE, social  # noqa: F401 (fixture)
from tests.test_trend_run import FakeClaude


def event(**more):
    return {"project_id": 1, "project_uid": "uid-1", "project_name": "Farm", "card": "2026-12-21-demo",
            "title": "Demo", "stage": "script", "seen": "rev1", "format": "Carousel", "problem": "",
            "folder": "C:/farm/posts/2026-12-21-demo", "lines": ["First", "Second"], "captions": [("", "Look! #app")]} | more


def content(folder, media, **more):
    hashes = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
              for name in media if (folder / name).is_file()}
    return event(hashes=hashes, cover="", stage="created", folder=folder, media=media, networks=["instagram", "tiktok"],
                 tiktok_title="Tiny app", digest="d1", time="Tue 22 Dec 18:00", fix=[]) | more


class MediaClient(FakeClient):
    """Sent messages, then pictures and videos, each with its own message id."""

    def __init__(self):
        super().__init__()
        self.media = []

    def send_photo(self, chat_id, path, caption=""):
        self.media.append((path.name, caption))
        return 1000 + len(self.media)

    def send_video(self, chat_id, path):
        return self.send_photo(chat_id, path, "video")


class CardHub(PlanHub):
    def __init__(self):
        super().__init__()
        self.error = None
        self.hub.card_answer = lambda *args: self.calls.append(args) or self.error


@pytest.fixture
def talk():
    client, fake = MediaClient(), CardHub()
    return client, fake, Chat(client, DAN, fake.hub, lambda: BASE)


def send(chat, client, data):
    """The notifier's part, with the real queue and offer. The message's id."""
    notifier = notify.Notifier(client, DAN, notify.KINDS, lambda: BASE, retry_s=0,
                               offer=chat.offer, bind=chat.bind, release=chat.release)
    notifier("card_ready", data)
    notifier.send_waiting()
    return len(client.sent)


# --- messages -------------------------------------------------------------------

def test_a_script_message_holds_the_whole_script():
    text, ok = cards.message(event(), BASE)
    assert ok and cards.kind(event()) == "scripts_ready" and text.startswith("Script ready for your OK: Demo\nProject: Farm")
    assert "1. First\n2. Second" in text and "Caption:\nLook! #app" in text
    assert text.endswith(f"{BASE}/projects/uid-1")


def test_a_long_script_says_it_was_cut_and_secrets_are_hidden():
    text, ok = cards.message(event(lines=["password: hunter2secret", "x " * 3000]), "")
    assert not ok and len(text) < 3800 and "Cut here: read the rest in the hub" in text and "hunter2secret" not in text


def test_a_content_message_names_networks_time_and_what_to_fix(tmp_path):
    data = content(tmp_path, [], fix=["caption is too long"], problem="busy",
                   captions=[("instagram", "One"), ("tiktok", "Two")])
    text, ok = cards.message(data, BASE)
    assert not ok and cards.kind(data) == "content_ready" and text.startswith("Content ready for your OK: Demo")
    for part in ("To: instagram, tiktok, Tue 22 Dec 18:00", "TikTok title: Tiny app",
                 "Fix first: caption is too long", "About your last change: busy",
                 "Caption (instagram):\nOne", "Caption (tiktok):\nTwo"):
        assert part in text


def test_only_files_telegram_takes_are_sent_and_the_rest_is_said(talk, tmp_path, monkeypatch):
    client, fake, chat = talk
    monkeypatch.setitem(cards.MAX_BYTES, "video", 5)
    folder = tmp_path / "card"
    folder.mkdir()
    for path, data in ((folder / "a.jpg", b"x"), (folder / "big.mp4", b"123456"), (folder / "c.mov", b"x"),
                       (tmp_path / "outside.jpg", b"x")):
        path.write_bytes(data)
    data = content(folder, ["a.jpg", "big.mp4", "c.mov", "../outside.jpg", "gone.jpg"])
    message_id = send(chat, client, data)
    assert [name for name, _ in client.media] == ["a.jpg"]
    text, buttons = client.sent[-1][1:]
    assert "Not sent here: big.mp4, c.mov, ../outside.jpg, gone.jpg" in text
    assert [label for label, _ in buttons[0]] == ["Leave it"] and "Approve this one on the Content board" in text
    say(chat, "ok", reply_id=message_id)
    assert fake.calls == [] and "Not done: approve this one on the Content board" in client.sent[-1][1]
    say(chat, "change: another picture", reply_id=message_id)       # still open, and change works
    assert fake.calls[0][2] == "change"


@pytest.mark.parametrize("failures, ok", [(1, True), (2, False)])
def test_a_failed_upload_is_tried_again_then_takes_the_ok_away(talk, tmp_path, failures, ok):
    client, _, chat = talk
    real, left = client.send_photo, [failures]

    def send_photo(chat_id, path, caption=""):
        if path.name == "b.jpg" and left[0]:
            left[0] -= 1
            raise TelegramError("no")
        return real(chat_id, path, caption)
    client.send_photo = send_photo
    for name in ("a.jpg", "b.jpg"):
        (tmp_path / name).write_bytes(b"x")
    send(chat, client, content(tmp_path, ["a.jpg", "b.jpg"]))
    text, buttons = client.sent[-1][1:]
    assert ("Not sent here: b.jpg" in text) is not ok and (buttons[0][0][0] == "OK") is ok


def test_a_file_changed_since_the_hashes_is_not_shown_as_approvable(talk, tmp_path):
    client, _, chat = talk
    (tmp_path / "a.jpg").write_bytes(b"x")
    data = content(tmp_path, ["a.jpg"])
    (tmp_path / "a.jpg").write_bytes(b"y")
    send(chat, client, data)
    assert client.media == [] and client.sent[-1][2][0][0][0] == "Leave it"


def test_kinds_not_asked_for_are_not_sent():
    client = MediaClient()
    notifier = notify.Notifier(client, DAN, (notify.RUN_DONE,), lambda: BASE, retry_s=0)
    notifier("card_ready", event())
    notifier.send_waiting()
    assert client.sent == []


# --- answers --------------------------------------------------------------------

def test_ok_approves_exactly_the_version_sent_once(talk):
    client, fake, chat = talk
    message_id = send(chat, client, event())
    buttons = client.sent[-1][2]
    assert [label for label, _ in buttons[0]] == ["OK", "Leave it"] and buttons[1][0][0] == "Open"
    press(chat, buttons[0][0][1], message_id)
    press(chat, buttons[0][0][1], message_id)
    say(chat, "ok", reply_id=message_id)
    assert fake.calls == [(FARM, "2026-12-21-demo", "ok", "script", "rev1", "", "")]
    assert "Press Create" in client.edits[0][1]


def test_every_slide_is_sent_numbered_and_takes_an_answer(talk, tmp_path):
    client, fake, chat = talk
    names = [f"slide-{n:02}.jpg" for n in range(1, 6)]
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    send(chat, client, content(tmp_path, names))
    assert client.media == [(name, str(n)) for n, name in enumerate(names, 1)]
    say(chat, "change: a warmer slide 2", reply_id=1003)
    assert fake.calls == [(FARM, "2026-12-21-demo", "change", "created", "rev1", "d1", "a warmer slide 2")]


def test_a_video_is_sent_as_a_video(talk, tmp_path):
    client, _, chat = talk
    for name in ("demo.mp4", "cover.jpg"):
        (tmp_path / name).write_bytes(b"x")
    data = content(tmp_path, ["demo.mp4"])
    data |= {"cover": "cover.jpg", "hashes": data["hashes"] | {"cover.jpg": data["hashes"]["demo.mp4"]}}
    send(chat, client, data)
    assert client.media == [("demo.mp4", "video"), ("cover.jpg", "cover")]


def test_several_scripts_need_a_reply(talk):
    client, fake, chat = talk
    first = send(chat, client, event(card="one"))
    send(chat, client, event(card="two"))
    say(chat, "ok")
    say(chat, "change: shorter")
    assert fake.calls == [] and "Reply to its message" in client.sent[-1][1]
    say(chat, "ok", reply_id=first)
    say(chat, "ok")                                 # one left: a bare ok means it
    assert [call[1] for call in fake.calls] == ["one", "two"]


def test_after_an_hour_only_a_reply_answers_and_after_a_week_nothing(talk, monkeypatch):
    client, fake, chat = talk
    message_id = send(chat, client, event())
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + 2 * 3600)
    say(chat, "ok")
    assert "Nothing is waiting" in client.sent[-1][1]
    say(chat, "change: shorter")
    assert "Reply to its message" in client.sent[-1][1] and fake.calls == []
    monkeypatch.setattr(time, "monotonic", lambda: now + 8 * 24 * 3600)
    say(chat, "ok", reply_id=message_id)
    assert fake.calls == [] and "no longer open" in client.sent[-1][1]


def test_an_old_card_never_takes_a_newer_plans_answer(talk):
    client, fake, chat = talk
    message_id = send(chat, client, event())
    for pending in chat._pending.values():
        pending.created -= 2 * 3600
    _, _, token = chat.offer({"project_id": 1, "project_uid": "uid-1", "plan_id": 7, "status": "draft",
                              "fingerprint": "abc", "step": None})
    chat.bind(client.send(DAN, "Plan message"), token)
    say(chat, "approve")
    assert fake.calls == [("approve", 7, "abc")]
    say(chat, "ok", reply_id=message_id)
    assert fake.calls[-1][1:3] == ("2026-12-21-demo", "ok")


@pytest.mark.parametrize("error, open_after", [("The project is busy.", True),
                                               ("x changed since this message.", False)])
def test_a_refused_answer_stays_open_only_if_it_can_work_later(talk, error, open_after):
    client, fake, chat = talk
    message_id = send(chat, client, event())
    fake.error = error
    say(chat, "change: shorter", reply_id=message_id)
    assert f"Not done: {error}" in client.sent[-1][1]
    fake.error = None
    say(chat, "change: shorter", reply_id=message_id)
    assert len(fake.calls) == (2 if open_after else 1)


def test_a_newer_message_about_a_card_replaces_the_older(talk):
    client, fake, chat = talk
    first = send(chat, client, event())
    send(chat, client, event(seen="rev2"))
    say(chat, "ok", reply_id=first)
    assert fake.calls == []
    say(chat, "ok")
    assert fake.calls[0][4] == "rev2"


def test_no_leaves_the_card(talk):
    client, fake, chat = talk
    send(chat, client, event())
    say(chat, "no")
    assert fake.calls == [] and "Left as it is. Open the project" in client.sent[-1][1]


# --- the real hub ---------------------------------------------------------------

class Now:
    """_Threads without the thread."""

    def add_task(self, fn, *args):
        fn(*args)


@pytest.fixture
def heard(monkeypatch):
    monkeypatch.setattr(engine, "_Threads", Now)
    found = []
    listener = lambda name, data: found.append(data) if name == "card_ready" else None      # noqa: E731
    events.subscribe(listener)
    yield found
    events.unsubscribe(listener)


def shown(settings, project_id):
    with closing(connect(settings.db_path)) as conn:
        row = phone_view.get_project(conn, project_id)
    return Project(row["id"], row["name"], row["uid"], row["path"])


def answer(settings, project_id, data, action="ok", note="", **more):
    data = data | more
    return phone_view.phone_hub().card_answer(shown(settings, project_id), data["card"], action, data["stage"],
                                        data["seen"], data.get("digest", ""), note)


def test_new_scripts_are_announced_and_approved(client, social, settings, heard):  # noqa: F811
    project_id, folder = social
    client.post(f"/projects/{project_id}/scripts")
    assert len(heard) == 2 and {data["stage"] for data in heard} == {"script"}
    video = next(data for data in heard if data["format"] == "Digital Dan video")
    assert "Nobody wants to see my face." in cards.message(video, BASE)[0]
    assert "changed since this message" in answer(settings, project_id, video, seen="old")
    assert answer(settings, project_id, video) is None
    card = load(folder / "posts" / video["card"])
    assert card.stage == "script_ok" and card.last["note"] == "from the phone"


def test_change_rewrites_the_script_and_announces_it_again(client, social, settings, heard):  # noqa: F811
    project_id, folder = social
    client.post(f"/projects/{project_id}/scripts")
    video = next(data for data in heard if data["format"] == "Digital Dan video")
    heard.clear()
    FakeClaude.answer = REWRITE
    assert answer(settings, project_id, video, "change", "shorter hook") is None
    assert "shorter hook" in FakeClaude.seen[-1]["brief"]
    again, = heard
    assert again["lines"] == ["Short now."] and again["seen"] != video["seen"] and again["problem"] == ""
    FakeClaude.answer = "no markers here"
    assert answer(settings, project_id, again, "change", "funnier") is None
    assert heard[-1]["problem"] and heard[-1]["lines"] == ["Short now."]        # kept, and says why
    FakeClaude.exit_code = 1
    assert answer(settings, project_id, again, "change", "funnier") is None
    assert "the rewrite failed (run" in heard[-1]["problem"] and len(heard) == 3


def test_a_busy_or_replaced_project_is_refused(client, social, settings, heard):  # noqa: F811
    project_id, _ = social
    client.post(f"/projects/{project_id}/scripts")
    with social_routes._holding(project_id):
        assert answer(settings, project_id, heard[0], "change", "x") == core.BUSY_ERROR
    gone = Project(project_id, "Social", "another-uid", "C:/elsewhere")
    data = heard[0]
    assert phone_view.phone_hub().card_answer(gone, data["card"], "ok", "script", data["seen"], "", "") == core.PROJECT_GONE


def test_made_content_is_announced_and_only_those_files_approved(client, made_social, settings, heard):  # noqa: F811
    project_id, folder, _ = made_social
    _create(client, project_id, _card(folder, "carousel"))
    data, = heard
    assert data["stage"] == "created" and len(cards.files(data)) == len(data["media"]) > 1
    assert all(cards.sendable(data, name) for name in data["media"]) and cards.message(data, BASE)[1]
    runs = len(FakeClaude.seen)
    assert "changed since this message" in answer(settings, project_id, data, "change", "x", digest="other")
    assert len(FakeClaude.seen) == runs
    assert "changed since this message" in answer(settings, project_id, data, digest="other")
    assert answer(settings, project_id, data) is None
    card = _card(folder, "carousel")
    assert card.stage == "content_ok" and publish_record.last_content_approval(card.folder)


def test_a_change_to_made_content_announces_the_new_one_once(client, made_social, settings, heard):  # noqa: F811
    project_id, folder, _ = made_social
    _create(client, project_id, _card(folder, "dan_video"))
    first, = heard
    assert answer(settings, project_id, first, "change", "shorter") is None
    assert len(heard) == 2 and heard[1]["stage"] == "created" and heard[1]["seen"] != first["seen"]


def test_a_failed_create_announces_nothing(client, made_social, heard):  # noqa: F811
    project_id, folder, made = made_social
    made["dan_voice"].exit_code = 2
    _create(client, project_id, _card(folder, "dan_video"))
    assert heard == []


def test_a_failed_remake_says_so(client, made_social, settings, heard):  # noqa: F811
    project_id, folder, made = made_social
    _create(client, project_id, _card(folder, "dan_video"))
    made["dan_voice"].exit_code = 2
    assert answer(settings, project_id, heard[0], "change", "shorter") is None
    assert "making it failed (run" in heard[-1]["problem"] and len(heard) == 2


def test_a_rewrite_that_cannot_be_made_again_says_so(client, made_social, settings, heard, monkeypatch):  # noqa: F811
    project_id, folder, _ = made_social
    _create(client, project_id, _card(folder, "dan_video"))
    monkeypatch.setattr(core, "tool_health", {name: False for name in core.tools})
    assert answer(settings, project_id, heard[0], "change", "shorter") is None
    text = cards.message(heard[-1], BASE)[0]
    assert "not made again" in text and "make it again first" in text


def test_the_client_uploads_a_video(tmp_path):
    sent = []

    class Answer:
        __enter__ = lambda self: self               # noqa: E731
        __exit__ = lambda self, *args: None         # noqa: E731
        read = lambda self: b'{"ok": true, "result": {"message_id": 9}}'    # noqa: E731

    path = tmp_path / "demo.mp4"
    path.write_bytes(b"the video")
    client = Telegram("T0KEN", opener=lambda request, timeout: sent.append(request) or Answer())
    assert client.send_video(DAN, path) == 9
    assert sent[0].full_url.endswith("/sendVideo")
    assert b'name="video"; filename="demo.mp4"' in sent[0].data and b"the video" in sent[0].data


@pytest.mark.parametrize("line", ["word " * 2000, "\U0001f600" * 3000])
def test_what_is_offered_for_ok_always_fits_one_message(talk, line):
    """Telegram.send() cuts at 4000: never with an OK button on it."""
    client, _, chat = talk
    for count in range(0, len(line), 200):
        data = event(lines=[line[:count] + "end"], title="T" * 500, problem="p" * 900)
        text, ok = cards.message(data, BASE)
        assert len(text.encode("utf-16-le")) // 2 <= cards.MAX_TEXT
        assert not ok or "end\n" in text
    send(chat, client, event(lines=[line]))
    assert client.sent[-1][2][0][0][0] == "Leave it" and len(client.sent[-1][1]) < 4000


@pytest.mark.parametrize("broken", [{"lines": []}, {"captions": []}, {"lines": ["One", ""]}])
def test_a_script_that_cannot_be_read_offers_no_ok(broken):
    text, ok = cards.message(event(**broken), BASE)
    assert not ok and "can't be read" in text


def test_a_bare_change_never_means_a_message_still_on_its_way(talk):
    client, fake, chat = talk
    real = client.send

    def send_slowly(chat_id, text, buttons=None):
        if buttons:                                 # Dan writes while it is being sent
            client.send = real
            say(chat, "change: shorter")
        return real(chat_id, text, buttons)
    client.send = send_slowly
    send(chat, client, event())
    assert fake.calls == []
    say(chat, "change: shorter")
    assert len(fake.calls) == 1


def test_cards_are_sent_only_when_the_config_lists_them(tmp_path):
    path = tmp_path / "telegram.local.yaml"
    path.write_text("token: x\nchat_id: 1\n", encoding="utf-8")
    assert load_config(path).notify == notify.DEFAULT_KINDS
    path.write_text("token: x\nchat_id: 1\nnotify: [scripts_ready]\n", encoding="utf-8")
    assert load_config(path).notify == ("scripts_ready",)
