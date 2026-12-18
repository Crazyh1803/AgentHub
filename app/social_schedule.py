"""The schedule run (S3 step M4, Dan 2026-12-02).

After Dan's Schedule click (app/publish_record.py) the hub:

1. shares the post's media and cover on Google Drive (app/gdrive.py),
2. writes a brief with the exact Metricool calls (app/social_post.py's data),
3. runs `claude -p` with only Metricool's getScheduledPosts and
   createScheduledPost allowed (Dan's claude.ai connector), on a cheap model.
   It runs in the default permission mode, so headless every tool not
   allowed is refused; the shell, file-writing and web tools are refused by
   name as well. (`--tools ""` can't be used: it hides MCP tools too.)
4. reads the agent's result lines back into metricool.json and
   publish-record.md.

The agent checks the day's queue first and never creates a post whose text
and time are already there; it calls createScheduledPost at most once per
post and never retries. Its answer ends with one line per post:

  METRICOOL: {"networks": [...], "id": ..., "uuid": "...", "plannerUrl": "..."}
  DUPLICATE: {"networks": [...], "id": ..., "uuid": "..."}
  ERROR: {"networks": [...], "message": "..."}

Only the networks not yet in metricool.json are sent, so after a partial
failure a new Schedule click sends just the rest.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "metricool.yaml"
TOOLS = ("getScheduledPosts", "createScheduledPost")
REFUSED = ("Bash", "PowerShell", "Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch", "Agent")
KINDS = ("METRICOOL", "DUPLICATE", "ERROR")
# claude -p connects MCP servers in the background and may answer before the
# Metricool connector is there; with this it waits for it (real CLI 2.1.330,
# 2026-12-18: without it a results run never had the tools and a trend run
# missed them once in 4; with it 6 of 6 had them).
WAIT_FOR_CONNECTOR = {"MCP_CONNECTION_NONBLOCKING": "0"}


@dataclass
class Config:
    brand_id: str = ""
    server: str = "claude_ai_Metricool_Social_Media_Management"
    agent: str = "claude_code"
    model: str = "haiku"

    def tool_names(self) -> list[str]:
        return [f"mcp__{self.server}__{name}" for name in TOOLS]

    def run_args(self) -> list[str]:
        """The whole `claude` command line after the executable (the model is
        added by the adapter): only the two Metricool tools allowed."""
        return ["-p", "--permission-mode", "default",
                "--allowedTools", ",".join(self.tool_names()),
                "--disallowedTools", ",".join(REFUSED)]


def load_config(path: Path = CONFIG_FILE) -> Config:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    defaults = Config()
    return Config(**{key: str(data.get(key) or getattr(defaults, key)) for key in defaults.__dict__})


def pending(posts: list[dict], done: list[dict]) -> list[dict]:
    """The posts (from social_post.metricool_posts) whose networks are not
    yet in Metricool."""
    sent = {n for post in done for n in post.get("networks") or []}
    return [post for post in posts if not set(post["networks"]) & sent]


def brief(package_name: str, posts: list[dict], config: Config) -> str:
    """The exact instructions for the schedule run."""
    first = datetime.fromisoformat(posts[0]["date"])
    day = first.strftime("%Y-%m-%d")
    offset = first.strftime("%z")
    offset = f"{offset[:3]}:{offset[3:]}"
    timezone = posts[0]["info"]["publicationDate"]["timezone"]
    lines = [
        f"# Schedule post {package_name} in Metricool",
        "",
        "Dan approved this post in the hub. Make exactly the Metricool calls below,"
        " nothing else. Do not change any value. Do not retry anything.",
        "",
        "## 1. Check the queue",
        "",
        "Call getScheduledPosts once with:",
        "",
        "```json",
        json.dumps({"brandId": config.brand_id, "fromDate": f"{day}T00:00:00{offset}",
                    "toDate": f"{day}T23:59:59{offset}", "timezone": timezone,
                    "extendedRange": True}, indent=2),
        "```",
        "",
        "If that call fails, print `ERROR: {\"networks\": [], \"message\": \"<the error>\"}` and stop.",
        "",
        f"## 2. Create each post ({len(posts)})",
        "",
        "For each post below: if the queue already has a post with the same text and"
        " the same publication time, do NOT create it; print"
        " `DUPLICATE: {\"networks\": [...], \"id\": <its id>, \"uuid\": \"<its uuid>\"}`."
        " Otherwise call createScheduledPost exactly once with the blogId, date and info"
        " given (info is a JSON string: pass it exactly as written). On success print"
        " `METRICOOL: {\"networks\": [...], \"id\": <id>, \"uuid\": \"<uuid>\", \"plannerUrl\": \"<url>\"}`"
        " from its answer. On an error print"
        " `ERROR: {\"networks\": [...], \"message\": \"<the error, word for word>\"}` and go on"
        " to the next post.",
        "",
    ]
    for number, post in enumerate(posts, 1):
        call = {"blogId": config.brand_id, "date": post["date"],
                "info": json.dumps(post["info"], ensure_ascii=False)}
        lines += [f"### Post {number}: {', '.join(post['networks'])}", "",
                  "```json", json.dumps(call, indent=2, ensure_ascii=False), "```", ""]
    lines += ["## 3. Answer", "",
              "End with one result line per post, each on its own line, as shown above"
              " (the networks are the post's networks). Nothing after them."]
    return "\n".join(lines) + "\n"


def results(stdout: str) -> list[dict]:
    """The agent's result lines: [{"kind", "networks", ...}]. Lines that
    aren't valid JSON are skipped."""
    found = []
    for line in stdout.splitlines():
        line = line.strip().strip("`").strip()
        kind, _, rest = line.partition(":")
        if kind not in KINDS:
            continue
        try:
            data = json.loads(rest)
        except ValueError:
            continue
        if isinstance(data, dict):
            data["networks"] = [str(n) for n in data.get("networks") or []]
            found.append({"kind": kind, **data})
    return found


def share_media(package, drive) -> dict[str, str]:
    """Upload the media and cover to Drive: {file: public link}."""
    names = list(package.media)
    if package.data.get("cover"):
        names.append(str(package.data["cover"]))
    return {name: drive.share_file(package.folder / name) for name in dict.fromkeys(names)}
