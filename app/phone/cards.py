"""Phone messages for social cards waiting for Dan's OK (SP8).

A `card_ready` event (main._announce_card()) becomes one message per card:
a script with its lines and caption, or made content with its captions,
networks and time, after its slides or video and cover. Dan can only OK
what he was shown, so these messages hold the script and captions
themselves (only to his own chat, through `reports.redact()`). If something
was too long, too big or failed to send, the message says so and offers no
OK: he approves that one on the board. Answers go to app/phone/chat.py.
"""

from pathlib import Path

from app import reports
from app.phone.links import project_link

SCRIPTS_READY, CONTENT_READY = "scripts_ready", "content_ready"
MAX_TEXT = 3000                 # of script and captions; Telegram takes 4096 in all
PHOTO_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_TYPES = {".mp4"}          # what Telegram plays in the chat
MAX_BYTES = {"photo": 10_000_000, "video": 50_000_000}      # a bot's upload limits


def kind(data: dict) -> str:
    return SCRIPTS_READY if data["stage"] == "script" else CONTENT_READY


def message(data: dict, base: str, missing: list[str] = ()) -> tuple[str, bool]:
    """(text, whether an OK may be offered: everything it covers is shown and
    nothing is left to fix). `missing`: the files that weren't sent."""
    script = data["stage"] == "script"
    title = reports.phone_line(data["title"])
    head = [f"{'Script' if script else 'Content'} ready for your OK: {title}",
            f"Project: {data['project_name']}", f"{data['format']} ({data['card']})"]
    if data.get("problem"):
        head.append(f"About your last change: {reports.phone_line(data['problem'])}")
    fix = data.get("fix") or []
    body = []
    if script:
        body.append("\n".join(f"{n}. {line}" for n, line in enumerate(data["lines"], 1)))
    else:
        head.append(f"To: {', '.join(data['networks'])}, {data['time'] or 'no time set yet'}")
        head += [f"Fix first: {reports.phone_line(text)}" for text in fix[:5]]
        if missing:
            head.append(f"Not sent here: {', '.join(missing)}")
        if data["tiktok_title"]:
            body.append(f"TikTok title: {data['tiktok_title']}")
    for networks, text in data["captions"]:
        label = f"Caption ({networks})" if len(data["captions"]) > 1 else "Caption"
        body.append(f"{label}:\n{text or '(none)'}")
    plain = "\n\n".join(body)
    shown = reports.redact(plain)
    whole = shown == plain and len(shown) <= MAX_TEXT
    if len(shown) > MAX_TEXT:
        shown = shown[:MAX_TEXT].rstrip() + "…\n(Cut here: read the rest in the hub.)"
    parts = ["\n".join(head), shown, project_link(base, data.get("project_uid"))]
    return "\n\n".join(part for part in parts if part), whole and not missing and not fix


def offer(data: dict, ok: bool) -> dict:
    """What the message offers: change: ..., and OK if `ok`, for exactly this
    version (`seen`, the card's revision; `digest`, the hashes of made files)."""
    return {"project_id": data["project_id"], "project_uid": data["project_uid"], "card": data["card"],
            "stage": data["stage"], "seen": data["seen"], "digest": data.get("digest", ""), "ok": ok}


def files(data: dict) -> list[str]:
    """Made content's files to send: every slide or the video, then the cover."""
    cover = [data["cover"]] if data.get("cover") else []
    return list(dict.fromkeys([*(data.get("media") or []), *cover]))


def sendable(data: dict, name: str) -> Path | None:
    """The file, if it is inside the card's folder and of a type and size Telegram takes."""
    folder = Path(data["folder"])
    path = folder / name
    suffix = path.suffix.lower()
    limit = MAX_BYTES["photo"] if suffix in PHOTO_TYPES else MAX_BYTES["video"] if suffix in VIDEO_TYPES else 0
    try:
        inside = path.resolve().is_relative_to(folder.resolve())
        return path if inside and 0 < path.stat().st_size <= limit else None
    except OSError:
        return None
