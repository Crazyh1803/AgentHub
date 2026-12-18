"""Create and preview (social pipeline SP5, Dan 2026-12-17).

Create turns an approved script into a post package, with no agent tokens:

- `dan_video`: the `dan_voice` recipe (takes, made locally), then `dan_video`
  (the render). Media `<name>.mp4`, cover `<name>-cover.jpg`.
- `carousel`: ComfyUI makes `versions` pictures per slide; Pillow lays the
  slide's text on each (cropped to `size`). Version 1 is the slide at first;
  the preview can pick another (`pick()`), until the content is approved.

Then `post.yaml` (app/social_post.py) with the caption for every network and
`ai_generated: true` (Digital Dan and ComfyUI pictures are both AI-made). A
time already in `post.yaml` is kept; SP6 sets it from the slots.

`Create` has the shape of a hub tool (`run(text, workdir)` returning a
RunResult), so `runs.execute_run` records it like any tool run. The tools it
drives are passed in, so the tests use fakes.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from app import social_content, social_post
from app.adapters.base import RunResult, make_result
from app.heavy_lock import run_with_lock
from app.settings import ROOT
from app.tools.base import EXIT_BAD_INPUT, ParamError, parse_params

CONFIG_FILE = ROOT / "config" / "social.yaml"
PICTURES = "pictures"           # a carousel's versions, inside the post folder
PICKS = "picks.json"            # in PICTURES: slide number -> version picked
CAPTION = "caption.txt"
NETWORK_TYPES = {"dan_video": "REEL", "carousel": "POST"}
INSTAGRAM_MORE = 125            # characters Instagram shows before "... more"
SAVED = re.compile(r"^Saved (\S.*)$", re.M)
SLIDE_FILE = re.compile(r"slide-(\d{2})\.jpg")


class CreateError(ValueError):
    """Create can't go on: the card or its files aren't usable."""


@dataclass
class Config:
    networks: list[str] = field(default_factory=lambda: list(social_post.NETWORKS))
    timezone: str = ""              # IANA name for post.yaml, e.g. Europe/London
    versions: int = 2               # ComfyUI pictures per carousel slide
    workflow: str = ""              # ComfyUI workflow; empty: its default
    size: tuple[int, int] = (1080, 1350)
    font: str = ""                  # a .ttf/.otf file; empty: Pillow's own
    voice_device: str = "cpu"


def load_config(path: Path = CONFIG_FILE) -> Config:
    """The `create:` section of config/social.yaml; anything unusable keeps its default."""
    try:
        data = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("create") or {}
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        data = {}
    data, config = data if isinstance(data, dict) else {}, Config()
    networks = data.get("networks")
    if isinstance(networks, list) and networks and all(n in social_post.NETWORKS for n in networks):
        config.networks = [str(n) for n in networks]
    for key in ("timezone", "workflow", "font"):
        if isinstance(data.get(key), str):
            setattr(config, key, data[key].strip())
    if isinstance(data.get("versions"), int) and 1 <= data["versions"] <= 4:
        config.versions = data["versions"]
    size = data.get("size")
    if isinstance(size, list) and len(size) == 2 and all(isinstance(n, int) and 320 <= n <= 4096 for n in size):
        config.size = (size[0], size[1])
    if data.get("voice_device") in ("cpu", "cuda"):
        config.voice_device = data["voice_device"]
    return config


# --- The run ----------------------------------------------------------------------


class Create:
    """The Create run for one card: `post=<folder name>`, and for a video
    made again after a change, `remake=<line ids>` (their takes are made again)."""
    name = "social_create"
    heavy_job = ""                  # each tool it drives takes the lock itself
    run_timeout_s = 0.0

    def __init__(self, get_tool, config: Config):
        self.get_tool, self.config = get_tool, config
        self.commands: list[str] = []

    def command_line(self, text: str, workdir: Path) -> str:
        return f"social_create {text.strip()}"

    def run(self, text: str, workdir: Path) -> RunResult:
        started, self.commands = datetime.now(timezone.utc), []
        try:
            params = parse_params(text)
            card = social_content.load(_post_folder(workdir, params.get("post", "")))
            if card.problems:
                raise CreateError("; ".join(card.problems))
            if card.format == "dan_video":
                out = self._video(card, workdir, params.get("remake", ""))
            else:
                out = self._carousel(card, workdir)
            if "install" in out:
                with out["install"]():          # the old carousel comes back if post.yaml fails
                    write_post(card, out["media"], out.get("cover", ""), self.config)
            else:
                write_post(card, out["media"], out.get("cover", ""), self.config)
        except (ParamError, CreateError, OSError, ValueError) as exc:
            failed = getattr(exc, "result", None)       # a tool's own failure: its exit code and output
            result = make_result(self.name, started, failed.exit_code if failed else EXIT_BAD_INPUT,
                                 failed.stdout if failed else "", str(exc))
            result.command = "\n".join(self.commands) or self.command_line(text, workdir)
            return result
        lines = [f"Made {m}" for m in out["media"]] + ([f"Cover {out['cover']}"] if out.get("cover") else [])
        result = make_result(self.name, started, 0, "\n".join(out["log"] + lines + ["Wrote post.yaml"]), "")
        result.command = "\n".join(self.commands)
        return result

    def _tool(self, name: str, params: str, workdir: Path) -> RunResult:
        tool = self.get_tool(name)
        if tool is None:
            raise CreateError(f"the {name} tool isn't available")
        self.commands.append(tool.command_line(params, workdir) if hasattr(tool, "command_line") else name)
        result = run_with_lock(tool, params, workdir)
        if result.exit_code != 0:
            error = CreateError(f"{name} failed (exit {result.exit_code}): {result.stderr.strip()[-1500:]}")
            result.stdout = f"{name}:\n{result.stdout}"
            error.result = result
            raise error
        return result

    def _video(self, card: social_content.Card, workdir: Path, remake: str) -> dict:
        script = card.folder / "script.yaml"
        rel = script.relative_to(workdir).as_posix()
        name = _script_name(script)
        params = f"script={rel}\nseed=7\ndevice={self.config.voice_device}"
        if remake:
            if not re.fullmatch(r"[A-Za-z0-9_,-]{1,2000}", remake):
                raise CreateError(f"remake={remake}: line ids, comma separated")
            params += f"\nlines={remake}"
        voice = self._tool("dan_voice", params, workdir)
        video = self._tool("dan_video", f"script={rel}", workdir)
        media = f"{name}.mp4"
        if not (card.folder / media).is_file():
            raise CreateError(f"dan_video finished but {media} isn't in {card.folder.name}")
        cover = f"{name}-cover.jpg" if (card.folder / f"{name}-cover.jpg").is_file() else ""
        return {"media": [media], "cover": cover,
                "log": ["dan_voice:", voice.stdout.strip(), "dan_video:", video.stdout.strip()]}

    def _carousel(self, card: social_content.Card, workdir: Path) -> dict:
        """Made in pictures.new/ first: the old slides and picks stay until every
        new slide is ready, so a failure leaves the card as it was."""
        slides = _slides(card.folder)
        pictures, staging = card.folder / PICTURES, card.folder / f"{PICTURES}.new"
        for path in (pictures, staging):
            if path.is_symlink():
                raise CreateError(f"{path.name} is a link")
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir()
        try:
            log, media = self._slides(slides, staging, workdir)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return {"media": media, "log": log, "install": lambda: _install(card.folder, staging, len(slides))}

    def _slides(self, slides: list[dict], out: Path, workdir: Path) -> tuple[list[str], list[str]]:
        log, media = [], []
        for number, slide in enumerate(slides, 1):
            stem = f"slide-{number:02d}"
            params = (f"prompt={slide['image']}\ncount={self.config.versions}\n"
                      f"out={out.relative_to(workdir).as_posix()}\nname={stem}")
            if self.config.workflow:
                params += f"\nworkflow={self.config.workflow}"
            made = self._tool("comfyui", params, workdir)
            raw = [workdir / rel for rel in SAVED.findall(made.stdout)
                   if Path(rel).suffix.lower() in social_post.IMAGE]
            if not raw:
                raise CreateError(f"ComfyUI made no picture for slide {number}")
            for version, picture in enumerate(raw, 1):
                lay_text(picture, slide["text"], out / f"{stem}-v{version}.jpg", self.config)
            media.append(f"{stem}.jpg")
            log.append(f"slide {number}: {len(raw)} versions")
        return log, media


def _post_folder(workdir: Path, name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}", name or ""):
        raise CreateError(f"post={name}: a folder name under posts/")
    folder = workdir / "posts" / name
    if folder.is_symlink() or not (folder / social_content.FILE).is_file():
        raise CreateError(f"posts/{name} has no {social_content.FILE}")
    return folder


def _script_name(script: Path) -> str:
    data = _yaml(script)
    name = str(data.get("name") or "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", name):
        raise CreateError(f"{script.name}: name must be a plain file name")
    return name


def _slides(folder: Path) -> list[dict]:
    slides = _yaml(folder / "slides.yaml").get("slides")
    if not isinstance(slides, list) or not slides or not all(
            isinstance(s, dict) and str(s.get("text") or "").strip() and str(s.get("image") or "").strip()
            for s in slides):
        raise CreateError("slides.yaml: each slide needs text and an image prompt")
    return [{"text": str(s["text"]).strip(), "image": " ".join(str(s["image"]).split())} for s in slides]


def _yaml(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise CreateError(f"{path.name} is missing")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise CreateError(f"{path.name} can't be read: {exc}") from exc
    if not isinstance(data, dict):
        raise CreateError(f"{path.name} must be a mapping")
    return data


@contextlib.contextmanager
def _install(folder: Path, staging: Path, count: int):
    """Put the new carousel in place, the old one kept in pictures.old/ until
    the block finishes; on any failure the old one is put back."""
    pictures, old = folder / PICTURES, folder / f"{PICTURES}.old"
    if old.is_symlink():
        raise CreateError(f"{old.name} is a link")
    if old.exists():
        shutil.rmtree(old)
    old.mkdir()
    slides = [p for p in folder.glob("slide-*.jpg") if SLIDE_FILE.fullmatch(p.name) and not p.is_symlink()]
    try:
        for slide in slides:
            slide.rename(old / slide.name)
        if pictures.exists():
            pictures.rename(old / PICTURES)
        staging.rename(pictures)
        _save_picks(pictures, {})
        for number in range(1, count + 1):
            _copy_pick(folder, number, 1)
        yield
    except BaseException:
        for new in folder.glob("slide-*.jpg"):
            if SLIDE_FILE.fullmatch(new.name) and not new.is_symlink():
                new.unlink()
        if pictures.exists() and (old / PICTURES).exists():
            shutil.rmtree(pictures)
        if (old / PICTURES).exists():
            (old / PICTURES).rename(pictures)
        for slide in old.glob("slide-*.jpg"):
            slide.rename(folder / slide.name)
        shutil.rmtree(old, ignore_errors=True)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)


# --- Pictures ---------------------------------------------------------------------


def lay_text(picture: Path, text: str, out: Path, config: Config) -> Path:
    """The picture cropped to `size`, the text on a dark band at the bottom, as a JPEG."""
    try:
        with Image.open(picture) as source:
            image = ImageOps.fit(source.convert("RGB"), config.size, Image.Resampling.LANCZOS)
    except (OSError, UnidentifiedImageError) as exc:
        raise CreateError(f"{picture.name} isn't a picture Pillow can read: {exc}") from exc
    width, height = config.size
    margin = width // 14
    font, lines = _fit(text, width - 2 * margin, height // 3, config.font)
    line_height = _line_height(font)
    band = len(lines) * line_height + 2 * margin
    overlay = Image.new("RGBA", config.size, (0, 0, 0, 0))
    ImageDraw.Draw(overlay).rectangle([0, height - band, width, height], fill=(0, 0, 0, 165))
    image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(image)
    y = height - band + margin
    for line in lines:
        draw.text((margin, y), line, font=font, fill=(255, 255, 255))
        y += line_height
    out.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp = tempfile.mkstemp(prefix=f".{out.stem}-", suffix=".jpg", dir=out.parent)
    os.close(handle)
    try:
        image.save(tmp, "JPEG", quality=90)
        os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return out


def _fit(text: str, width: int, height: int, font_file: str):
    """The largest font (72 down to 20 px) at which the wrapped text fits.
    Raises CreateError if it doesn't fit even at the smallest."""
    for size in range(72, 19, -4):
        font = _font(font_file, size)
        lines = _wrap(text, font, width)
        if len(lines) * _line_height(font) <= height and all(font.getlength(l) <= width for l in lines):
            return font, lines
    raise CreateError("the slide text doesn't fit on the slide even at the smallest size: shorten it")


def _font(font_file: str, size: int):
    if font_file:
        try:
            return ImageFont.truetype(font_file, size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def _line_height(font) -> int:
    left, top, right, bottom = font.getbbox("Hg")
    return int((bottom - top) * 1.35) + 1


def _wrap(text: str, font, width: int) -> list[str]:
    """Words onto lines no wider than `width`; a word too long for a line is broken."""
    lines, line = [], ""
    for word in _pieces(text.split(), font, width):
        trial = f"{line} {word}".strip()
        if line and font.getlength(trial) > width:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + ([line] if line else [])


def _pieces(words: list[str], font, width: int) -> list[str]:
    for word in words:
        while font.getlength(word) > width and len(word) > 1:
            cut = max(1, next((i for i in range(len(word), 0, -1) if font.getlength(word[:i]) <= width), 1))
            yield word[:cut]
            word = word[cut:]
        yield word


def versions(folder: Path) -> list[dict]:
    """A carousel's slides: number, its versions (files) and the one picked."""
    pictures, picks = folder / PICTURES, read_picks(folder)
    found = []
    for slide in sorted(folder.glob("slide-*.jpg")):
        match = SLIDE_FILE.fullmatch(slide.name)
        if not match:
            continue
        number = int(match.group(1))
        files = sorted(pictures.glob(f"slide-{number:02d}-v*.jpg"), key=lambda p: _version(p.name))
        found.append({"number": number, "file": slide.name, "picked": picks.get(str(number), 1),
                      "versions": [{"version": _version(p.name), "file": f"{PICTURES}/{p.name}"} for p in files]})
    return found


def _version(name: str) -> int:
    match = re.search(r"-v(\d+)\.jpg$", name)
    return int(match.group(1)) if match else 0


def read_picks(folder: Path) -> dict[str, int]:
    try:
        data = json.loads((folder / PICTURES / PICKS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, int)} if isinstance(data, dict) else {}


def _save_picks(pictures: Path, picks: dict[str, int]) -> None:
    _replace(pictures / PICKS, json.dumps(picks, indent=2, sort_keys=True) + "\n")


def pick(folder: Path, number: int, version: int) -> None:
    """Make version `version` slide `number`. Raises CreateError."""
    picks = read_picks(folder)
    _copy_pick(folder, number, version)
    picks[str(number)] = version
    _save_picks(folder / PICTURES, picks)


def _copy_pick(folder: Path, number: int, version: int) -> None:
    source = folder / PICTURES / f"slide-{number:02d}-v{version}.jpg"
    target = folder / f"slide-{number:02d}.jpg"
    if source.is_symlink() or not source.is_file():
        raise CreateError(f"slide {number} has no version {version}")
    if target.is_symlink():
        raise CreateError(f"{target.name} is a link")
    _replace(target, source.read_bytes())


def _replace(path: Path, data: str | bytes) -> None:
    handle, tmp = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data.encode("utf-8") if isinstance(data, str) else data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- post.yaml and the preview ------------------------------------------------------


def write_post(card: social_content.Card, media: list[str], cover: str, config: Config) -> Path:
    """post.yaml for the card: media, cover, a network block per configured
    network. A time already there is kept (SP6 sets it)."""
    old = social_post.load(card.folder).data if (card.folder / social_post.FILE).is_file() else {}
    kind, networks = NETWORK_TYPES[card.format], {}
    for name in config.networks:
        options = {"caption": CAPTION}
        if name in social_post.TYPES:
            options["type"] = kind
        if name == "tiktok":
            options.update(title=card.title[:90], privacy="PUBLIC_TO_EVERYONE", own_brand=False)
        if name in ("instagram", "tiktok"):
            options["ai_generated"] = True
        networks[name] = options
    data = {**({"time": old["time"]} if old.get("time") else {}),
            "timezone": str(old.get("timezone") or config.timezone),
            "media": media, **({"cover": cover} if cover else {}), "networks": networks}
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    return social_content.write_file(card.folder, social_post.FILE, text)


POST_SETTINGS = "post.yaml (without time)"


def content_hashes(folder: Path) -> dict[str, str]:
    """The hashes Approve covers: the media, cover and captions, and post.yaml
    without `time` (SP6 sets that after approval): the media's order, the
    networks, their types and TikTok's title. Schedule refuses if any changed."""
    package = social_post.load(folder)
    found = {name: value for name, value in social_post.fingerprint(package).items() if name != social_post.FILE}
    settings = {key: value for key, value in package.data.items() if key != "time"}
    found[POST_SETTINGS] = hashlib.sha256(
        json.dumps(_plain(settings), sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return found


def _plain(value):
    """Mapping keys as text (YAML allows numbers and other keys), so the hash never fails."""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def needs_making(card: social_content.Card) -> bool:
    """The script was rewritten after the content was last made: what is in
    the folder no longer matches it, so it can't be approved until made again."""
    made = [h.get("event") for h in card.history if h.get("event") in ("created", "made again", "rewritten")]
    return bool(made) and made[-1] == "rewritten"


def preview(folder: Path, now: datetime | None = None) -> dict:
    """What the preview shows for a created card."""
    if not (folder / social_post.FILE).is_file():
        return {"ready": False}
    stale = needs_making(social_content.load(folder))
    package = social_post.load(folder)
    usable = [name for name, options in package.networks.items() if isinstance(options, dict)]
    caption = package.caption(usable[0]) if usable else ""
    short = caption if len(caption) <= INSTAGRAM_MORE else caption[:INSTAGRAM_MORE].rstrip()
    tiktok = package.networks.get("tiktok") if isinstance(package.networks.get("tiktok"), dict) else {}
    problems = social_post.check(package, now)
    hashes = content_hashes(folder)
    return {
        "ready": True,
        "media": [{"file": m, "video": Path(m).suffix.lower() in social_post.VIDEO} for m in package.media],
        "cover": str(package.data.get("cover") or ""),
        "caption": caption, "caption_short": short, "caption_more": len(caption) > INSTAGRAM_MORE,
        "tiktok_title": str(tiktok.get("title") or ""),
        "networks": list(package.networks),
        "problems": [p for p in problems if not p.startswith("time ")],
        "no_time": any(p.startswith("time ") for p in problems),
        "versions": versions(folder), "digest": digest(hashes), "stale": stale,
    }


def digest(hashes: dict[str, str]) -> str:
    return ",".join(f"{name}:{hashes[name][:16]}" for name in sorted(hashes))


def changed_lines(before: str, after: str) -> list[str]:
    """Line ids in the new script.yaml whose text is new or different: their takes are made again."""
    def lines(text: str) -> dict[str, str]:
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError:
            return {}
        found = data.get("lines") if isinstance(data, dict) else None
        return {str(l.get("id")): str(l.get("text")) for l in found or [] if isinstance(l, dict)}
    old = lines(before)
    return [line_id for line_id, text in lines(after).items() if old.get(line_id) != text]
