"""What the hub knows about a post's publishing (S3 step M3, Dan 2026-12-02).

Two files in the post folder:

  metricool.json      the hub's own state, read back by the Publish panel:
                      {"approvals": [{"at", "hashes"}], "posts": [{"networks",
                      "id", "uuid", "plannerUrl", "run"}]}. The schedule
                      run (app/social_schedule.py) fills "posts". A post
                      made on the Content board also has
                      "content_approvals" (SP5): the media and captions
                      Dan approved in the preview. "results" (SP7): the
                      numbers read back (app/social_results.py).
  publish-record.md   the human record the social conventions already ask
                      for. The hub only appends to it, never rewrites it.

Dan's Schedule click writes the approval (time and the sha256 of every file
the post uses) here first, before anything is sent.
"""

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from app import social_post, social_schedule

STATE_FILE = "metricool.json"
RECORD_FILE = "publish-record.md"


def state(folder: Path) -> dict:
    """The post's state; a missing or broken file is an empty state."""
    try:
        data = json.loads((folder / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    def entries(key: str) -> list[dict]:
        found = data.get(key) if isinstance(data.get(key), list) else []
        return [entry for entry in found if isinstance(entry, dict)]
    return {"approvals": entries("approvals"), "posts": entries("posts"),
            "content_approvals": entries("content_approvals"), "results": entries("results")}


def scheduled(folder: Path) -> list[dict]:
    """The Metricool posts already made for this package (each with a uuid)."""
    return [p for p in state(folder)["posts"] if p.get("uuid")]


def last_approval(folder: Path) -> dict | None:
    approvals = state(folder)["approvals"]
    return approvals[-1] if approvals else None


def digest(hashes: dict[str, str]) -> str:
    """One short value for a set of file hashes, to carry in a form."""
    return ",".join(f"{name}:{hashes[name][:16]}" for name in sorted(hashes))


def approve(folder: Path, hashes: dict[str, str], posts: list[dict], at: datetime) -> dict:
    """Record Dan's approval of exactly these files: in metricool.json and
    appended to publish-record.md. `posts` is what will be sent (M2)."""
    approval = {"at": at.isoformat(timespec="seconds"), "hashes": dict(sorted(hashes.items()))}
    data = state(folder)
    data["approvals"].append(approval)
    save_state(folder, data)
    _append_record(folder, _record_lines(approval, posts))
    return approval


def approve_content(folder: Path, hashes: dict[str, str], at: datetime) -> dict:
    """Dan's OK in the preview (SP5) for exactly these media and captions.
    Schedule refuses the post if any of them changed since."""
    approval = {"at": at.isoformat(timespec="seconds"), "hashes": dict(sorted(hashes.items()))}
    data = state(folder)
    data["content_approvals"].append(approval)
    save_state(folder, data)
    _append_record(folder, ["", f"## Content approved in the preview, {approval['at']}", "",
                            *[f"- {name}: sha256 {value}" for name, value in approval["hashes"].items()]])
    return approval


def last_content_approval(folder: Path) -> dict | None:
    approvals = state(folder)["content_approvals"]
    return approvals[-1] if approvals else None


def save_state(folder: Path, data: dict) -> None:
    """Through a new temporary file, then replaced: a write that fails leaves
    the approvals and Metricool ids as they were."""
    handle, tmp = tempfile.mkstemp(prefix=".hub-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write((json.dumps(data, indent=2) + "\n").encode("utf-8"))
        os.replace(tmp, folder / STATE_FILE)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def add_results(folder: Path, found: list[dict], run_id: int, at: datetime) -> None:
    """Record what the schedule run reported (social_schedule.results):
    posts made, or found already in the queue, go into metricool.json; every
    line, errors too, is appended to publish-record.md."""
    data = state(folder)
    lines = ["", f"## Schedule run {run_id}, {at.isoformat(timespec='seconds')}", ""]
    for item in found:
        networks = ", ".join(item["networks"]) or "(none)"
        if item["kind"] == "ERROR":
            lines.append(f"- {networks}: error: {item.get('message', '')}")
            continue
        post = {key: item.get(key) for key in ("networks", "id", "uuid", "plannerUrl") if item.get(key)}
        post |= {"run": run_id, "found_in_queue": item["kind"] == "DUPLICATE"}
        data["posts"].append(post)
        how = "already in the queue" if item["kind"] == "DUPLICATE" else "scheduled"
        lines.append(f"- {networks}: {how}, id {item.get('id')}, uuid {item.get('uuid')}"
                     + (f", {item['plannerUrl']}" if item.get("plannerUrl") else ""))
    if not found:
        lines.append("- No result from the run. Check Metricool before scheduling again.")
    save_state(folder, data)
    _append_record(folder, lines)


def _record_lines(approval: dict, posts: list[dict]) -> list[str]:
    lines = ["", f"## Approved in the hub, {approval['at']}", ""]
    for post in posts:
        lines.append(f"- {', '.join(post['networks'])} at {post['date']}")
    lines += ["", "Files (sha256):", ""]
    lines += [f"- `{name}` {value}" for name, value in approval["hashes"].items()]
    return lines


def _append_record(folder: Path, lines: list[str]) -> None:
    """Append, keeping the file's own line endings."""
    path = folder / RECORD_FILE
    old = path.read_bytes() if path.is_file() else b""
    newline = b"\r\n" if b"\r\n" in old else b"\n"
    if old and not old.endswith(newline):
        old += newline
    if not old:
        old = b"# Publish record" + newline
    path.write_bytes(old + newline.join(line.encode("utf-8") for line in lines) + newline)


def row(package, now: datetime | None = None) -> dict:
    """One Publish panel row for a post package (app/social_post.py)."""
    folder = package.folder
    hashes = social_post.fingerprint(package)
    problems = social_post.check(package, now)
    approval = last_approval(folder)
    made = scheduled(folder)
    when = social_post.zoned_time(package) or social_post.publish_time(package)     # as Metricool gets it
    to_send = social_schedule.pending(social_post.metricool_posts(package, _same_names(package)), made)         if not problems else []
    networks = []
    for name, options in package.networks.items():
        options = options if isinstance(options, dict) else {}
        networks.append({"name": name, "type": str(options.get("type") or "POST").upper(),
                         "title": str(options.get("title") or ""), "caption": package.caption(name)})
    media = [{"file": m, "video": Path(m).suffix.lower() in social_post.VIDEO} for m in package.media]
    return {
        "name": package.name, "rel": f"posts/{package.name}",
        "time": when.isoformat() if when else str(package.data.get("time") or ""),
        "timezone": str(package.data.get("timezone") or ""),
        "media": media, "cover": str(package.data.get("cover") or ""), "networks": networks,
        "problems": problems, "hashes": hashes, "digest": digest(hashes),
        "approval": approval, "changed": bool(approval) and approval.get("hashes") != hashes,
        "scheduled": made, "to_send": [n for post in to_send for n in post["networks"]],
        "can_schedule": bool(to_send),
    }


def _same_names(package) -> dict[str, str]:
    """Each file as its own "link", to build the posts without Drive."""
    return {name: name for name in social_post.files(package)}
