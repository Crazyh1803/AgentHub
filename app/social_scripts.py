"""The script run (social pipeline SP3, Dan 2026-12-17).

**Write scripts** on the Content board asks an agent, with no tools at all
(`--tools ""`: it only writes text), for `count` new pieces of content from
the newest trend brief (app/social_trends.py). **Ask for changes** on a
script asks for one piece again, with the current script and Dan's note.

The agent answers with YAML between two marker lines. The hub checks every
item and writes the files itself, so the formats stay fixed:

    SCRIPTS-START
    - format: dan_video
      title: Faceless app demos
      slug: faceless-app-demos
      trend: 1. Faceless demos
      caption: One app, zero faces. #indiedev
      lines:
        - {id: "1", text: "Nobody wants to see my face.", pause: 0.4, label: NO FACE}
        - {id: "2", text: "So here's the app instead.", deadpan: true}
    - format: carousel
      title: Five tiny app ideas
      slug: five-tiny-app-ideas
      trend: 3. Tiny tools
      caption: Save this for your next weekend build.
      slides:
        - {text: "5 tiny apps you can build this weekend", image: "flat illustration of a laptop..."}
    SCRIPTS-END

Per item the hub writes `posts/<date>-<slug>/` with `content.yaml` (stage
script), `caption.txt`, and `script.yaml` (the format Digital Dan's
dan_voice and dan_video read) or `slides.yaml` (text and image prompt per
slide, for SP5's ComfyUI run). An item that fails a check is skipped and
named on the run page.
"""

import re
import shutil
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

from app import social_content
from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "social.yaml"
START, END = "SCRIPTS-START", "SCRIPTS-END"
SCRIPT_FILE, SLIDES_FILE, CAPTION_FILE = "script.yaml", "slides.yaml", "caption.txt"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,49}")
LINE_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")
MAX_LINES, MAX_LINE_CHARS, MAX_LABEL = 40, 300, 40         # dan_script.py's limits (labels: ours)
SLIDES = (2, 10)
MAX_SLIDE_TEXT, MAX_PROMPT, MAX_TITLE, MAX_CAPTION = 200, 500, 80, 2200
VIDEO_SIZE, VIDEO_TAIL = "1080x1920", 1.6
REFUSED_NOTES = 10      # dropped scripts' reasons the brief passes on


@dataclass
class Config:
    agent: str = "claude_code"
    model: str = "sonnet"
    count: int = 3
    formats: list[str] = field(default_factory=lambda: list(social_content.FORMATS))

    def run_args(self, granted: list[str] = ()) -> list[str]:
        """No tools at all: `--tools ""` leaves no built-in or MCP tool (checked
        with the real CLI, 2026-12-17). Any MCP tools Claude Code's own settings
        allow (social_trends.inherited_grants) are refused by name as well."""
        args = ["-p", "--permission-mode", "default"]
        if granted:
            args += ["--disallowedTools", ",".join(dict.fromkeys(granted))]
        return args + ["--tools", ""]


def load_config(path: Path = CONFIG_FILE) -> Config:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError):
        data = {}
    data = data if isinstance(data, dict) else {}
    config = Config()
    for key in ("agent", "model"):
        if data.get(key):
            setattr(config, key, str(data[key]))
    if isinstance(data.get("count"), int) and 1 <= data["count"] <= 10:
        config.count = data["count"]
    formats = data.get("formats")
    if isinstance(formats, list) and formats and all(f in social_content.FORMATS for f in formats):
        config.formats = [str(f) for f in formats]
    return config


@dataclass
class Draft:
    format: str
    title: str
    slug: str
    trend: str
    caption: str
    lines: list[dict] = field(default_factory=list)     # dan_video
    slides: list[dict] = field(default_factory=list)    # carousel


# --- Reading the answer -----------------------------------------------------------

def extract(stdout: str) -> str:
    """The YAML between the last complete pair of marker lines ("" if none)."""
    lines = [line.rstrip() for line in stdout.splitlines()]
    ends = [i for i, line in enumerate(lines) if line.strip().strip("`") == END]
    for end in reversed(ends):
        starts = [i for i, line in enumerate(lines[:end]) if line.strip().strip("`") == START]
        if starts:
            return "\n".join(lines[starts[-1] + 1:end]).strip()
    return ""


def parse(stdout: str) -> tuple[list[Draft], list[str]]:
    """The checked drafts, and one problem line per item that was skipped."""
    text = extract(stdout)
    if not text:
        return [], [f"no answer between {START} and {END}"]
    try:
        items = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, TypeError) as exc:     # ValueError: e.g. a bad date scalar
        return [], [f"the answer is not YAML: {exc}"]
    if not isinstance(items, list):
        return [], ["the answer must be a list of items"]
    drafts, problems = [], []
    for number, item in enumerate(items, 1):
        try:
            drafts.append(check(item))
        except ValueError as exc:
            problems.append(f"item {number}: {exc}")
    return drafts, problems


def check(item) -> Draft:
    """One item as a Draft. Raises ValueError naming the first problem."""
    if not isinstance(item, dict):
        raise ValueError("not a mapping")
    fmt = str(item.get("format") or "")
    if fmt not in social_content.FORMATS:
        raise ValueError(f"format {fmt or '(missing)'} is not one of {', '.join(social_content.FORMATS)}")
    title = _text(item, "title", MAX_TITLE)
    caption = _text(item, "caption", MAX_CAPTION)
    trend = " ".join(str(item.get("trend") or "").split())[:120]
    slug = str(item.get("slug") or "")
    if not SLUG.fullmatch(slug):
        slug = slugify(title)
    draft = Draft(fmt, title, slug, trend, caption)
    if fmt == "dan_video":
        draft.lines = _lines(item.get("lines"))
    else:
        draft.slides = _slides(item.get("slides"))
    return draft


def _text(item: dict, key: str, limit: int) -> str:
    value = str(item.get(key) or "").strip()
    if not value:
        raise ValueError(f"{key} is missing")
    if len(value) > limit:
        raise ValueError(f"{key} is longer than {limit} characters")
    return value


def _lines(raw) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("lines: a list with at least one line")
    if len(raw) > MAX_LINES:
        raise ValueError(f"lines: at most {MAX_LINES}")
    lines, seen = [], set()
    for number, line in enumerate(raw, 1):
        if not isinstance(line, dict):
            raise ValueError(f"line {number} is not a mapping")
        line_id = str(line.get("id") if line.get("id") is not None else number)
        if not LINE_ID.fullmatch(line_id) or line_id.lower() in seen:
            raise ValueError(f"line {number}: id {line_id!r} is not a new 1-32 letters, digits, - or _")
        seen.add(line_id.lower())
        text = " ".join(str(line.get("text") or "").split())
        if not text or len(text) > MAX_LINE_CHARS:
            raise ValueError(f"line {number}: text must be 1-{MAX_LINE_CHARS} characters")
        out = {"id": line_id, "text": text}
        pause = line.get("pause")
        if isinstance(pause, (int, float)) and not isinstance(pause, bool) and 0 <= pause <= 5:
            out["pause"] = float(pause)
        label = " ".join(str(line.get("label") or "").split())
        if label:
            out["label"] = label[:MAX_LABEL]
        for flag in ("deadpan", "brow"):
            if line.get(flag) is True:
                out[flag] = True
        lines.append(out)
    return lines


def _slides(raw) -> list[dict]:
    low, high = SLIDES
    if not isinstance(raw, list) or not low <= len(raw) <= high:
        raise ValueError(f"slides: a list of {low} to {high}")
    slides = []
    for number, slide in enumerate(raw, 1):
        if not isinstance(slide, dict):
            raise ValueError(f"slide {number} is not a mapping")
        text = " ".join(str(slide.get("text") or "").split())
        image = " ".join(str(slide.get("image") or "").split())
        if not text or len(text) > MAX_SLIDE_TEXT:
            raise ValueError(f"slide {number}: text must be 1-{MAX_SLIDE_TEXT} characters")
        if not image or len(image) > MAX_PROMPT:
            raise ValueError(f"slide {number}: image (a picture prompt) must be 1-{MAX_PROMPT} characters")
        slides.append({"text": text, "image": image})
    return slides


def accept(drafts: list[Draft], count: int, formats: list[str]) -> tuple[list[Draft], list[str]]:
    """Keep at most `count` drafts in the configured formats; name the rest."""
    kept, problems = [], []
    for number, draft in enumerate(drafts, 1):
        if draft.format not in formats:
            problems.append(f"{draft.title}: {draft.format} is not one of this project's formats ({', '.join(formats)})")
        elif len(kept) >= count:
            problems.append(f"{draft.title}: more than the {count} asked for")
        else:
            kept.append(draft)
    return kept, problems


def slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50].strip("-")
    return slug or "post"


# --- Writing the files ------------------------------------------------------------

def write_new(project_folder: Path, draft: Draft, today: date, brief_rel: str, run_id: int) -> Path:
    """A new post folder posts/<date>-<slug>/ (-2, -3... if taken) with all its files."""
    posts = project_folder / "posts"
    posts.mkdir(parents=True, exist_ok=True)
    base = f"{today.isoformat()}-{draft.slug}"
    folder, count = posts / base, 1
    while True:
        try:
            folder.mkdir()
            break
        except FileExistsError:
            count += 1
            folder = posts / f"{base}-{count}"
    try:
        _write_files(folder, draft)
        trend = f"{brief_rel} · {draft.trend}" if draft.trend else brief_rel
        card = social_content.Card(folder, stage="script", format=draft.format, title=draft.title, trend=trend)
        card.history.append({"at": _now(), "event": "made", "from": "", "to": "script", "run": run_id})
        social_content.save(card)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)     # no half-made card left behind
        raise
    return folder


def rewrite(card: social_content.Card, draft: Draft, note: str, run_id: int) -> list[Path]:
    """Replace a card's script and caption with the new draft (git keeps the
    old ones). A script card stays a script; made content stays made (SP5
    makes it again). Each file is replaced whole (never half written, never
    through a link). Returns the files written, for the commit."""
    if draft.format != card.format:
        raise ValueError(f"the new version is a {draft.format}, the card is a {card.format}")
    if card.problems:
        raise social_content.ContentError(card.problems[0])
    names = (SCRIPT_FILE if draft.format == "dan_video" else SLIDES_FILE, CAPTION_FILE, social_content.FILE)
    before = {name: _read(card.folder, name) for name in names}
    social_content.move(card, card.stage if card.stage == "created" else "script", "rewritten",
                        note=note, run=run_id)
    card.title = draft.title
    try:
        written = _write_files(card.folder, draft)
        social_content.save(card)
    except BaseException:
        for name, old in before.items():       # put every file back as it was
            if old is None:
                (card.folder / name).unlink(missing_ok=True)
            else:
                social_content.write_file(card.folder, name, old)
        raise
    return [*written, card.folder / social_content.FILE]


def _write_files(folder: Path, draft: Draft) -> list[Path]:
    """The script or slides and the caption, each made in full before it replaces the old one."""
    if draft.format == "dan_video":
        name, data = SCRIPT_FILE, {"name": f"{folder.name}"[:81], "size": VIDEO_SIZE, "tail": VIDEO_TAIL,
                                   "lines": draft.lines}
    else:
        name, data = SLIDES_FILE, {"title": draft.title, "slides": draft.slides}
    texts = {name: yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100),
             CAPTION_FILE: draft.caption + "\n"}
    return [social_content.write_file(folder, file, text) for file, text in texts.items()]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- What the board and the briefs show -------------------------------------------

def _read(folder: Path, name: str) -> str | None:
    """A file of the card's own (not a link, not resolving outside the folder), or None."""
    path = folder / name
    try:
        if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def summary(folder: Path, fmt: str) -> list[str]:
    """The script as lines to read on a card: what Dan says, or each slide."""
    name, key = (SCRIPT_FILE, "lines") if fmt == "dan_video" else (SLIDES_FILE, "slides")
    try:
        data = yaml.safe_load(_read(folder, name) or "")
    except (ValueError, TypeError, yaml.YAMLError):
        return []
    items = data.get(key) if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    items = [item for item in items if isinstance(item, dict)]
    if fmt == "dan_video":
        return [str(item.get("text") or "") for item in items]
    return [f"{item.get('text', '')}  [picture: {item.get('image', '')}]" for item in items]


def caption(folder: Path) -> str:
    return (_read(folder, CAPTION_FILE) or "").strip()


def current_text(card: social_content.Card) -> str:
    """The card's files as the change brief shows them."""
    parts = []
    for name in (SCRIPT_FILE, SLIDES_FILE, CAPTION_FILE):
        text = _read(card.folder, name)
        if text is not None:
            parts.append(f"{name}:\n```\n{text.strip()}\n```")
    return "\n\n".join(parts)


def dropped_notes(cards: list[social_content.Card]) -> list[str]:
    """Why Dan dropped scripts lately (newest first), so new ones avoid it."""
    notes = []
    for card in cards:
        if card.problems:
            continue
        for entry in reversed(card.history):
            if isinstance(entry, dict) and entry.get("to") == social_content.DROPPED and entry.get("note"):
                notes.append(f"{card.title or card.name}: {entry['note']}")
                break
    return notes[:REFUSED_NOTES]


# --- Briefs -----------------------------------------------------------------------

FORMAT_RULES = """\
Formats:
- dan_video: a Digital Dan talking-head video, 15-45 seconds, vertical. Give
  `lines`: one entry per take, each {id, text, pause, label, deadpan, brow}.
  text is what Dan says (one or two short sentences, at most 300 characters);
  pause is seconds of silence before it (0-5, default 0.4); label is a short
  caps box on screen (optional, at most 40 characters); deadpan and brow are
  optional true. Dan's voice is dry and self-deprecating. Start with a hook.
- carousel: 2-10 slides for Instagram and Facebook. Give `slides`: each
  {text, image}. text is what the slide says (at most 200 characters); image
  is a prompt for a picture with no words in it (the hub lays the text on).
Every item: format, title (at most 80 characters), slug (lowercase letters,
digits and -), trend (which trend from the brief, e.g. "2. Tiny tools"), and
caption (the post text, hashtags at the end, at most 2200 characters)."""


def brief(project_name: str, topic: str, trend_rel: str, trend_text: str, count: int,
          formats: list[str], titles: list[str], dropped: list[str]) -> str:
    """Instructions for writing `count` new scripts from the trend brief."""
    mix = ", ".join(formats)
    lines = [
        f"# New scripts for {project_name}",
        "",
        f"Write {count} new pieces of content from the trend brief below, mixing the"
        f" formats ({mix}). Use no tools: just answer.",
        "",
        f"What the project posts about: {topic or '(see the trend brief)'}",
        "",
        FORMAT_RULES,
        "",
        f"## The trend brief ({trend_rel})",
        "",
        trend_text.strip(),
        "",
    ]
    if titles:
        lines += ["## Already made (do not repeat these)", "", *[f"- {t}" for t in titles], ""]
    if dropped:
        lines += ["## Dan dropped these, and why (avoid the same mistakes)", "", *[f"- {d}" for d in dropped], ""]
    lines += ["## Answer", "",
              f"Print a YAML list of exactly {count} items between a line `{START}` and a"
              f" line `{END}`, nothing after it."]
    return "\n".join(lines) + "\n"


def change_brief(card: social_content.Card, note: str) -> str:
    """Instructions for one script again, with Dan's note."""
    lines = [
        f"# Change the script {card.name}",
        "",
        f"Dan read this {card.format} script and asked for changes. Write it again,"
        " keeping what he didn't ask to change. Use no tools: just answer.",
        "",
        "## Dan's note",
        "",
        note.strip(),
        "",
        "## The script now",
        "",
        f"title: {card.title}",
        f"trend: {card.trend}",
        "",
        current_text(card),
        "",
        FORMAT_RULES,
        "",
        "## Answer",
        "",
        f"Print a YAML list with exactly one {card.format} item between a line `{START}`"
        f" and a line `{END}`, nothing after it.",
    ]
    return "\n".join(lines) + "\n"
