"""Phone messages for social cards waiting for Dan's OK (SP8).

A `card_ready` event (main._announce_card()) becomes one message per card:
a script with its lines and caption, or made content with its caption,
networks and time, followed by its slides or video. Dan can only OK what he
can read, so these messages hold the script and caption themselves (only to
his own chat, through `reports.redact()`), and say so when something was
too long or too big to send. What he answers goes to app/phone/chat.py.
"""

from pathlib import Path

from app import reports
from app.phone.links import project_link

SCRIPTS_READY, CONTENT_READY = "scripts_ready", "content_ready"
MAX_TEXT = 3000                 # of script and caption; Telegram takes 4096 in all
PHOTO_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_TYPES = {".mp4"}          # what Telegram plays in the chat
MAX_BYTES = {"photo": 10_000_000, "video": 50_000_000}      # a bot's upload limits


def message(data: dict, base: str) -> tuple[str, str]:
    script = data["stage"] == "script"
    title = reports.phone_line(data["title"])
    head = [f"{'Script' if script else 'Content'} ready for your OK: {title}",
            f"Project: {data['project_name']}", f"{data['format']} ({data['card']})"]
    if data.get("problem"):
        head.append(f"About your last change: {reports.phone_line(data['problem'])}")
    if script:
        body = "\n".join(f"{n}. {line}" for n, line in enumerate(data["lines"], 1))
    else:
        head.append(f"To: {', '.join(data['networks'])}, {data['time'] or 'no time set yet'}")
        if data["tiktok_title"]:
            head.append(f"TikTok title: {reports.phone_line(data['tiktok_title'])}")
        head += [f"Fix first: {reports.phone_line(text)}" for text in data["fix"][:5]]
        left = len(_files(data)) - len(media(data))
        if left:
            head.append(f"{left} of its files can't be sent here (too big, or a type Telegram doesn't show): "
                        "look at it in the hub before you answer.")
        body = ""
    if data["caption"]:
        body = f"{body}\n\nCaption:\n{data['caption']}".strip()
    body = reports.redact(body)
    if len(body) > MAX_TEXT:
        body = body[:MAX_TEXT].rstrip() + "…\n(Cut here: read the rest in the hub before you answer.)"
    parts = ["\n".join(head), body, project_link(base, data.get("project_uid"))]
    return SCRIPTS_READY if script else CONTENT_READY, "\n\n".join(part for part in parts if part)


def offer(data: dict) -> dict:
    """What the message offers: OK, or change: ..., for exactly this version
    (`seen`, the card's revision; `digest`, the hashes of made files)."""
    return {"project_id": data["project_id"], "project_uid": data["project_uid"], "card": data["card"],
            "stage": data["stage"], "seen": data["seen"], "digest": data.get("digest", "")}


def media(data: dict) -> list[Path]:
    """Made content's files to send after its message: every slide, or the video."""
    return [path for path in _files(data) if _sendable(path, Path(data["folder"]))]


def _files(data: dict) -> list[Path]:
    return [Path(data["folder"]) / name for name in data.get("media") or []]


def _sendable(path: Path, folder: Path) -> bool:
    """Inside the card's folder, and a type and size Telegram takes."""
    kind = path.suffix.lower()
    limit = MAX_BYTES["photo"] if kind in PHOTO_TYPES else MAX_BYTES["video"] if kind in VIDEO_TYPES else 0
    try:
        return path.resolve().is_relative_to(folder.resolve()) and 0 < path.stat().st_size <= limit
    except OSError:
        return False
