"""What a run made, ready to show (v0.4 L6).

For each file a run changed: an image is shown, a 3D model as its rendered
preview PNG when there is one, a video or a sound with a player, text as its
first lines, anything else by name. Files are served through the Play route
(app/play.py), so `runs/` and `.git` never show. Godot's `.import` and
`.uid` sidecars are counted, not listed.
"""
from dataclasses import dataclass, field
from pathlib import Path

IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
MODELS = {".glb", ".gltf", ".blend", ".fbx", ".obj", ".stl"}
VIDEOS = {".mp4", ".webm", ".mov"}
SOUNDS = {".wav", ".ogg", ".mp3", ".flac"}
TEXT = {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".py", ".js", ".ts", ".html", ".css",
        ".gd", ".gdshader", ".tscn", ".tres", ".cfg", ".godot", ".cs", ".scad", ".toml", ".ini"}
SIDECARS = {".import", ".uid", ".gitkeep"}
TEXT_LINES = 12
TEXT_BYTES = 4000
MAX_FILES = 40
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
    shown, hidden = [], 0
    for rel in changed:
        rel = rel.replace("\\", "/")
        top = rel.split("/", 1)[0].casefold()
        if top in ("runs", ".git"):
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
    more = max(0, len(described) - MAX_FILES)
    return Outputs(described[:MAX_FILES], hidden, more)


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
    """IP2: what a check can pick one of, in the order shown: the run's
    pictures, its models that have a preview picture, and its videos."""
    return [o for o in outputs(folder, changed).files if o.can_pick]
