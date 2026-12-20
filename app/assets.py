"""Asset index: scans a project folder into the assets table."""

import shutil
import sqlite3
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from app.procs import NO_WINDOW

# File extension -> asset type. Anything not listed is "other".
TYPES_BY_EXTENSION = {
    "image": "png jpg jpeg gif webp svg bmp tga psd",
    "model": "blend fbx obj gltf glb stl scad 3mf",
    "audio": "wav mp3 ogg flac",
    "video": "mp4 mov webm",
    "code": "py js mjs cjs ts tsx jsx kt kts gradle swift dart cs c cpp h gd lua rs go java html css sh ps1 bat",
    "doc": "md txt pdf docx",
    "data": "json yaml yml toml csv xml ini gcode",
}
EXTENSION_TYPE = {
    ext: asset_type
    for asset_type, extensions in TYPES_BY_EXTENSION.items()
    for ext in extensions.split()
}


def asset_type(path: Path) -> str:
    return EXTENSION_TYPE.get(path.suffix.lower().lstrip("."), "other")


def find_files(folder: Path) -> list[Path]:
    """Every file under the folder, skipping hidden ones (.git, .gitkeep, ...)
    and anything the project's .gitignore excludes (build output, caches)."""
    candidates = _git_files(folder)
    if candidates is None:      # not a git repo, or git is missing
        candidates = [path.relative_to(folder) for path in folder.rglob("*")]
    files = {
        relative
        for relative in candidates
        if not any(part.startswith(".") for part in relative.parts)
        and (folder / relative).is_file()
    }
    return sorted(files)


def _git_files(folder: Path) -> list[Path] | None:
    """Tracked and untracked files that git does not ignore, or None."""
    git = shutil.which("git")
    if git is None:
        return None
    result = subprocess.run(
        [git, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=folder, capture_output=True, shell=False, creationflags=NO_WINDOW
    )
    if result.returncode != 0:
        return None
    names = result.stdout.decode("utf-8", "replace").split("\0")
    return [Path(name) for name in names if name]


@dataclass
class Folder:
    """One folder of the asset index, for showing it as a tree."""

    name: str
    path: str                                       # relative, "" for the project root
    folders: list["Folder"] = field(default_factory=list)
    files: list[Mapping] = field(default_factory=list)
    count: int = 0                                  # files in this folder and below
    size: int = 0                                   # their bytes


def asset_tree(assets: Sequence[Mapping]) -> Folder:
    """Group asset rows (sorted by path) into nested folders."""
    root = Folder(name="", path="")
    for asset in assets:
        *parents, _ = asset["path"].split("/")
        folder = root
        folder.count += 1
        folder.size += asset["size"]
        for name in parents:
            folder = _subfolder(folder, name)
            folder.count += 1
            folder.size += asset["size"]
        folder.files.append(asset)
    for folder in root.folders:
        _merge_single_chains(folder)
    return root


def asset_folder(root: Folder, path: str) -> Folder | None:
    """The folder with this path in an asset_tree(), or None. "": the root."""
    if root.path == path:
        return root
    for sub in root.folders:
        if path == sub.path or path.startswith(f"{sub.path}/"):
            return asset_folder(sub, path)
    return None


def _merge_single_chains(folder: Folder) -> None:
    """Show a run of folders that only hold one folder each as one row,
    like "main/java/com/touchline", so deep source trees stay short."""
    while len(folder.folders) == 1 and not folder.files:
        child = folder.folders[0]
        folder.name = f"{folder.name}/{child.name}"
        folder.path = child.path
        folder.folders = child.folders
        folder.files = child.files
    for sub in folder.folders:
        _merge_single_chains(sub)


def _subfolder(parent: Folder, name: str) -> Folder:
    for folder in parent.folders:
        if folder.name == name:
            return folder
    path = f"{parent.path}/{name}" if parent.path else name
    folder = Folder(name=name, path=path)
    parent.folders.append(folder)
    parent.folders.sort(key=lambda f: f.name.lower())
    return folder


class UploadError(Exception):
    """An uploaded file could not be saved; the message is shown to the user."""


def save_upload(project_folder: Path, subfolder: str, filename: str, data: bytes) -> Path:
    """Save one uploaded file into a folder of the project. Returns its path.

    The folder must be inside the project, the name must not be hidden, and an
    existing file is never overwritten.
    """
    sub = Path(subfolder.strip().replace("\\", "/") or ".")
    if sub.is_absolute() or sub.drive or any(part.startswith(".") for part in sub.parts):
        raise UploadError(f"'{subfolder}' is not a folder inside the project.")
    name = Path(filename.replace("\\", "/")).name     # drop any folders the browser sent
    if not name or name.startswith("."):
        raise UploadError(f"'{filename}' is not a file name the hub will save.")
    target_folder = (project_folder / sub).resolve()
    if not target_folder.is_relative_to(project_folder.resolve()):
        raise UploadError(f"'{subfolder}' is not a folder inside the project.")
    target = target_folder / name
    if target.exists():
        raise UploadError(f"{(sub / name).as_posix()} already exists. Rename the file or remove the old one.")
    target_folder.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def scan_project(conn: sqlite3.Connection, project_id: int, folder: Path) -> int:
    """Bring the assets table in line with the folder. Returns the file count.

    New files are added, known files get their type and size refreshed (their
    tags are kept), and rows for files that are gone are removed.
    """
    files = find_files(folder)
    for relative in files:
        conn.execute(
            """
            INSERT INTO assets (project_id, path, type, size, tags)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (project_id, path)
            DO UPDATE SET type = excluded.type, size = excluded.size
            """,
            (
                project_id,
                relative.as_posix(),
                asset_type(relative),
                (folder / relative).stat().st_size,
                ",".join(relative.parts[:-1]),  # default tags: the folder names
            ),
        )
    found = {relative.as_posix() for relative in files}
    known = conn.execute("SELECT path FROM assets WHERE project_id = ?", (project_id,))
    for (path,) in known.fetchall():
        if path not in found:
            conn.execute(
                "DELETE FROM assets WHERE project_id = ? AND path = ?", (project_id, path)
            )
    conn.commit()
    return len(files)


def list_assets(conn: sqlite3.Connection, project_id: int, folder: str = "") -> list[sqlite3.Row]:
    """The project's files, or only those in `folder`, at any depth."""
    if not folder:
        return conn.execute("SELECT * FROM assets WHERE project_id = ? ORDER BY path", (project_id,)).fetchall()
    # "0" comes right after "/": this range is what starts with "<folder>/", by the index.
    return conn.execute("SELECT * FROM assets WHERE project_id = ? AND path > ? AND path < ? ORDER BY path",
                        (project_id, f"{folder}/", f"{folder}0")).fetchall()


def count_assets(conn: sqlite3.Connection, project_id: int) -> int:
    return conn.execute("SELECT count(*) FROM assets WHERE project_id = ?", (project_id,)).fetchone()[0]
