"""Play a web game from the hub (v0.4 W3).

Browsers block `<script type="module">` and `fetch()` on pages opened from
a file, so the hub serves the project folder over localhost instead. Only
files inside the folder, and never `.git` or `runs/`.
"""
from pathlib import Path

# Windows can map .js to text/plain in the registry, and browsers refuse
# modules served as that, so the common web types are fixed here.
MEDIA_TYPES = {
    ".html": "text/html", ".htm": "text/html", ".js": "text/javascript",
    ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json",
    ".svg": "image/svg+xml", ".wasm": "application/wasm",
}
HIDDEN_TOP = {"runs"}       # run records and briefs, not part of the game


def can_play(folder: Path) -> bool:
    """True when the project has an `index.html` at its top."""
    return (folder / "index.html").is_file()


def play_file(folder: Path, rel: str) -> Path | None:
    """The file to serve for `rel` (empty means index.html), or None."""
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    if not parts:
        parts = ["index.html"]
    if ".." in parts or _hidden(parts):
        return None
    root = folder.resolve()
    path = root.joinpath(*parts).resolve()
    if not path.is_relative_to(root) or _hidden(path.relative_to(root).parts):
        return None
    if path.is_dir():
        path = path / "index.html"
    return path if path.is_file() else None


def _hidden(parts) -> bool:
    """`.git` anywhere or `runs/` at the top, in any case (Windows folder
    names ignore case)."""
    names = [p.casefold() for p in parts]
    return ".git" in names or (bool(names) and names[0] in HIDDEN_TOP)


def media_type(path: Path) -> str | None:
    """A fixed type for web files, else None (let the server guess)."""
    return MEDIA_TYPES.get(path.suffix.lower())
