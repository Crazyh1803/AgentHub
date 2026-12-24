"""What a run made, ready to show (v0.4 L6).

For each file a run changed: an image is shown, a 3D model as its rendered
preview PNG when there is one, a video or a sound with a player, text as its
first lines, anything else by name. Files are served through the Play route
(app/play.py), so `runs/` and `.git` never show. Godot's `.import` and
`.uid` sidecars are counted, not listed.
"""
import re
from dataclasses import dataclass, field
from pathlib import Path

from app import look

IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
MODELS = {".glb", ".gltf", ".blend", ".fbx", ".obj", ".stl"}
VIDEOS = {".mp4", ".webm", ".mov"}
SHOWN = IMAGES | VIDEOS | MODELS
SOUNDS = {".wav", ".ogg", ".mp3", ".flac"}
TEXT = {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".py", ".js", ".ts", ".html", ".css",
        ".gd", ".gdshader", ".tscn", ".tres", ".cfg", ".godot", ".cs", ".scad", ".toml", ".ini"}
SIDECARS = {".import", ".uid", ".gitkeep"}
TEXT_LINES = 12
TEXT_BYTES = 4000
MAX_FILES = 40
MAX_MAIN = 6                    # AC1: pictures a check shows before the working files
OVERVIEWS = (re.compile(r"compar|contact|overview"), re.compile(r"preview|montage"))   # best first
# PS2: a picture made only to compare, by the names the hub's own briefs ask for
SHEET = re.compile(r"plan_\d+_step_\d+_try_\d+_overview|reply_.+_compare", re.I)
PICTURE_PATH = r"[^\r\n\"`<>|*?]+?\.(?:png|jpe?g|webp|gif|mp4|webm|mov)"
MADE_PATH = PICTURE_PATH.replace("(?:", "(?:glb|gltf|blend|stl|")
# AC1: how a run says which file is its result when it changed none. An agent
# must declare its picture on a line of its own. A tool prints "Saved <path>",
# "HUB preview: <path>", "HUB sprites: ... in <folder>", the hub's own notes
# (sculta, OpenSCAD) or a JSON report, where an input's key names what it
# read, not what it made.
DECLARED = re.compile(rf"(?mi)^[ \t>*-]*CHECK PICTURE:[ \t*`]*({PICTURE_PATH})[ \t*`.]*$")
SAVED = re.compile(r"(?m)^(?:Saved[ \t]+|HUB (?:glb|preview): |Preview drawn by the hub: |Saved by the hub: )(.+?)"
                   r"(?: \(\d+ KB\))?[ \t]*$")
SPRITES = re.compile(r"(?m)^HUB sprites: .+? in (.+?)[ \t]*$")
JSON_PATH = re.compile(rf'"(\w+)"\s*:\s*"({MADE_PATH})"', re.I)
JSON_INPUTS = {"image", "file", "input", "source", "reference", "ref"}
ORDER = ["image", "model", "video", "sound", "text", "other", "removed"]


@dataclass
class Output:
    path: str                   # relative to the project folder
    kind: str                   # image, model, video, sound, text, removed, other
    picture: str | None = None  # the image to show (for a model: its preview)
    lines: list[str] = field(default_factory=list)

    @property
    def can_pick(self) -> bool:
        """IP2: whether a check can pick it: it shows a picture or plays as a video."""
        return self.kind == "video" or self.picture is not None


@dataclass
class Outputs:
    files: list[Output]
    hidden: int = 0             # Godot sidecars and the like
    more: int = 0               # past MAX_FILES


def outputs(folder: Path, changed: list[str]) -> Outputs:
    """What to show for the files a run changed."""
    described, hidden = _described(folder, changed)
    return Outputs(described[:MAX_FILES], hidden, max(0, len(described) - MAX_FILES))


def _described(folder: Path, changed: list[str]) -> tuple[list[Output], int]:
    """Every file to show, pictures first, and how many are hidden."""
    shown, hidden = [], 0
    for rel in changed:
        rel = rel.replace("\\", "/")
        top = rel.split("/", 1)[0].casefold()
        if top in ("runs", ".git") or look.inside(rel):       # AC2: the reference is not a result
            continue
        if Path(rel).suffix.lower() in SIDECARS:
            hidden += 1
            continue
        shown.append(rel)
    described = [describe(folder, rel) for rel in shown]
    # A model's preview picture shows with the model, so not again on its own.
    pictures = {o.picture for o in described if o.kind == "model" and o.picture}
    described = [o for o in described if not (o.kind == "image" and o.path in pictures)]
    described.sort(key=lambda o: ORDER.index(o.kind))     # pictures and sounds first
    return described, hidden


def describe(folder: Path, rel: str) -> Output:
    path = folder / rel
    suffix = path.suffix.lower()
    if not path.is_file():
        return Output(rel, "removed")
    if suffix in IMAGES:
        return Output(rel, "image", picture=rel)
    if suffix in MODELS:
        return Output(rel, "model", picture=preview_of(folder, rel))
    if suffix in VIDEOS:
        return Output(rel, "video")
    if suffix in SOUNDS:
        return Output(rel, "sound")
    if suffix in TEXT:
        return Output(rel, "text", lines=first_lines(path))
    return Output(rel, "other")


def preview_of(folder: Path, rel: str) -> str | None:
    """A model's rendered picture: next to it (OpenSCAD), in
    assets/previews/ (Blender, mesh_finish), or its first sprite."""
    stem = Path(rel).stem
    candidates = [Path(rel).with_suffix(".png").as_posix(), f"assets/previews/{stem}.png"]
    sprites = folder / "assets" / "sprites" / stem
    if sprites.is_dir():
        candidates += [p.relative_to(folder).as_posix() for p in sorted(sprites.glob("*.png"))[:1]]
    return next((c for c in candidates if (folder / c).is_file()), None)


def first_lines(path: Path) -> list[str]:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            text = handle.read(TEXT_BYTES)
    except OSError:
        return []
    return text.splitlines()[:TEXT_LINES]


def choices(folder: Path, changed: list[str]) -> list[Output]:
    """IP2: what a check can pick one of, in the order shown (AC1: the main
    ones first): the run's pictures, its models that have a preview picture,
    and its videos. PS2: never a comparison sheet: the hub's own by its name,
    another only if a picture that isn't one is there too."""
    main, rest = for_check(folder, changed)
    picks = [o for o in main + rest.files if o.can_pick and not is_sheet(o.path)]
    single = [o for o in picks if o.kind != "image" or not like_a_sheet(o.path)]
    return single if any(o.kind == "image" for o in single) else picks


def like_a_sheet(path: str) -> bool:
    """PS2: whether its name sounds like a comparison or overview; it may still be a single picture."""
    return OVERVIEWS[0].search(Path(path).stem.lower()) is not None


def is_sheet(path: str) -> bool:
    """PS2: whether it is a comparison sheet the hub asked an agent for."""
    return SHEET.fullmatch(Path(path.replace("\\", "/")).stem) is not None


def for_check(folder: Path, changed: list[str]) -> tuple[list[Output], Outputs]:
    """AC1: what a check shows first, and the working files under it. An
    overview (a comparison or contact sheet, else a preview) stands for the
    rest; without one, the first MAX_MAIN pictures and videos do."""
    files, hidden = _described(folder, changed)
    picks = [o for o in files if o.can_pick]
    main = picks
    for pattern in OVERVIEWS:
        found = [o for o in picks if pattern.search(Path(o.path).stem.lower())]
        if found:
            main = found
            break
    main = main[:MAX_MAIN]
    rest = [o for o in files if not any(o is m for m in main)]
    return main, Outputs(rest[:MAX_FILES], hidden, max(0, len(rest) - MAX_FILES))


def _sprites_in(folder: Path, places: list[str]) -> list[str]:
    """The pictures in the folders a sprites run says it drew into."""
    return [str(path) for place in places if (folder / place).is_dir()
            for path in sorted((folder / place).glob("*.png"))]


def check_files(folder: Path, changed: list[str], report: str | None, tool: bool) -> list[str]:
    """AC1: the files a check is about: what the run changed, or, when that
    has no picture or video (a comparison sheet alone doesn't count, PS2), also the existing ones it says are its result
    (making the same picture again changes no file). A picture an agent only
    mentions doesn't count: a blocked run names the art it lacked."""
    if any(o.can_pick and not is_sheet(o.path) for o in _described(folder, changed)[0]):
        return changed
    report = report or ""
    if tool:
        said = [path for line in SAVED.findall(report) for path in line.removeprefix("by the hub: ").split(", ")]
        said += _sprites_in(folder, SPRITES.findall(report))
        said += [path.replace("\\\\", "\\") for key, path in JSON_PATH.findall(report)
                                        if key.lower() not in JSON_INPUTS]
    else:
        said = DECLARED.findall(report)
    root, named = folder.resolve(), []
    for text in said:
        try:
            path = (root / text.strip()).resolve()
            if path.is_relative_to(root) and path.is_file() and path.suffix.lower() in SHOWN:
                rel = path.relative_to(root).as_posix()
                if rel not in named and rel not in changed and not look.inside(rel):
                    named.append(rel)
        except (OSError, ValueError):
            continue
    return [*changed, *named]
