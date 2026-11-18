from contextlib import closing
from pathlib import Path

import pytest

import subprocess

from app.assets import asset_tree, asset_type, list_assets, scan_project
from app.db import connect, init_db


@pytest.fixture
def conn(settings):
    with closing(connect(settings.db_path)) as conn:
        init_db(conn)
        yield conn


def add_project(conn, folder: Path) -> int:
    folder.mkdir(parents=True)
    return conn.execute(
        "INSERT INTO projects (name, type, path, created_at) VALUES (?, ?, ?, ?)",
        (folder.name, "game", str(folder), "2026-11-16T12:00:00+00:00"),
    ).lastrowid


def write(folder: Path, relative: str, content: str = "x") -> None:
    path = folder / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def paths(conn, project_id):
    return [row["path"] for row in list_assets(conn, project_id)]


def test_asset_type_comes_from_the_extension():
    assert asset_type(Path("logo.PNG")) == "image"
    assert asset_type(Path("part.scad")) == "model"
    assert asset_type(Path("main.py")) == "code"
    assert asset_type(Path("MainActivity.kt")) == "code"
    assert asset_type(Path("build.gradle.kts")) == "code"
    assert asset_type(Path("scripts/build.mjs")) == "code"
    assert asset_type(Path("notes.md")) == "doc"
    assert asset_type(Path("mystery.xyz")) == "other"
    assert asset_type(Path("Makefile")) == "other"


def test_scan_records_path_type_size_and_tags(conn, tmp_path):
    folder = tmp_path / "MyGame"
    project_id = add_project(conn, folder)
    write(folder, "project.yaml", "name: MyGame")
    write(folder, "assets/textures/wall.png", "12345")

    assert scan_project(conn, project_id, folder) == 2

    texture, config = list_assets(conn, project_id)
    assert (config["path"], config["type"], config["size"]) == ("project.yaml", "data", 12)
    assert config["tags"] == ""
    assert (texture["path"], texture["type"], texture["size"]) == ("assets/textures/wall.png", "image", 5)
    assert texture["tags"] == "assets,textures"


def test_scan_skips_hidden_files_and_folders(conn, tmp_path):
    folder = tmp_path / "MyGame"
    project_id = add_project(conn, folder)
    write(folder, ".git/config")
    write(folder, "notes/.gitkeep", "")
    write(folder, ".env")
    write(folder, "notes/idea.md")

    scan_project(conn, project_id, folder)
    assert paths(conn, project_id) == ["notes/idea.md"]


def test_rescan_adds_updates_and_removes(conn, tmp_path):
    folder = tmp_path / "MyGame"
    project_id = add_project(conn, folder)
    write(folder, "keep.md", "one")
    write(folder, "gone.md")
    scan_project(conn, project_id, folder)
    conn.execute("UPDATE assets SET tags = 'important' WHERE path = 'keep.md'")

    write(folder, "keep.md", "one two")
    write(folder, "new.md")
    (folder / "gone.md").unlink()
    assert scan_project(conn, project_id, folder) == 2

    assert paths(conn, project_id) == ["keep.md", "new.md"]
    keep = list_assets(conn, project_id)[0]
    assert keep["size"] == 7
    assert keep["tags"] == "important"  # a rescan never overwrites tags


def test_scan_only_touches_its_own_project(conn, tmp_path):
    first = add_project(conn, tmp_path / "A")
    second = add_project(conn, tmp_path / "B")
    write(tmp_path / "A", "a.md")
    write(tmp_path / "B", "b.md")
    scan_project(conn, first, tmp_path / "A")
    scan_project(conn, second, tmp_path / "B")

    (tmp_path / "A" / "a.md").unlink()
    scan_project(conn, first, tmp_path / "A")
    assert paths(conn, first) == []
    assert paths(conn, second) == ["b.md"]


def test_files_git_ignores_are_left_out(conn, tmp_path):
    folder = tmp_path / "MyApp"
    project_id = add_project(conn, folder)
    subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
    write(folder, ".gitignore", "build/\n*.log\n")
    write(folder, "src/main.kt")
    write(folder, "src/build/out.class")
    write(folder, "build/app.apk")
    write(folder, "debug.log")
    write(folder, "notes/new.md")              # untracked but not ignored: kept

    scan_project(conn, project_id, folder)
    assert paths(conn, project_id) == ["notes/new.md", "src/main.kt"]


def test_a_folder_that_is_not_a_git_repo_is_scanned_in_full(conn, tmp_path):
    folder = tmp_path / "Loose"
    project_id = add_project(conn, folder)
    write(folder, "build/app.apk")
    scan_project(conn, project_id, folder)
    assert paths(conn, project_id) == ["build/app.apk"]


def test_asset_tree_groups_files_into_folders_with_totals():
    rows = [
        {"path": "assets/textures/wall.png", "size": 100},
        {"path": "assets/textures/floor.png", "size": 50},
        {"path": "assets/models/hero.blend", "size": 1000},
        {"path": "notes/idea.md", "size": 5},
        {"path": "project.yaml", "size": 10},
    ]
    root = asset_tree(rows)

    assert (root.count, root.size) == (5, 1165)
    assert [f["path"] for f in root.files] == ["project.yaml"]
    assert [f.name for f in root.folders] == ["assets", "notes"]

    assets = root.folders[0]
    assert (assets.path, assets.count, assets.size) == ("assets", 3, 1150)
    assert assets.files == []
    assert [f.name for f in assets.folders] == ["models", "textures"]
    textures = assets.folders[1]
    assert textures.path == "assets/textures"
    assert [f["path"] for f in textures.files] == ["assets/textures/wall.png", "assets/textures/floor.png"]


def test_folders_that_only_hold_one_folder_are_shown_as_one_row():
    rows = [
        {"path": "src/android/app/src/main/java/com/x/A.kt", "size": 1},
        {"path": "src/android/app/src/main/java/com/x/ui/B.kt", "size": 1},
        {"path": "src/android/app/build.gradle.kts", "size": 1},
    ]
    src = asset_tree(rows).folders[0]
    assert (src.name, src.path) == ("src/android/app", "src/android/app")
    chain = src.folders[0]
    assert (chain.name, chain.path) == ("src/main/java/com/x", "src/android/app/src/main/java/com/x")
    assert [f["path"] for f in chain.files] == ["src/android/app/src/main/java/com/x/A.kt"]
    assert [f.name for f in chain.folders] == ["ui"]


def test_save_upload_puts_the_file_in_the_project(tmp_path):
    from app.assets import save_upload

    path = save_upload(tmp_path, "assets/refs", r"C:\fakepath\logo.png", b"png")
    assert path == tmp_path / "assets" / "refs" / "logo.png"
    assert path.read_bytes() == b"png"


@pytest.mark.parametrize("folder, name", [
    ("../outside", "a.txt"),
    ("/abs", "a.txt"),
    ("C:/Windows", "a.txt"),
    (".git", "a.txt"),
    ("assets", ".env"),
    ("assets", ""),
])
def test_save_upload_refuses_paths_outside_or_hidden(tmp_path, folder, name):
    from app.assets import UploadError, save_upload

    project = tmp_path / "project"
    project.mkdir()
    with pytest.raises(UploadError):
        save_upload(project, folder, name, b"x")
    assert not (tmp_path / "outside").exists()


def test_save_upload_never_overwrites(tmp_path):
    from app.assets import UploadError, save_upload

    save_upload(tmp_path, "notes", "plan.md", b"first")
    with pytest.raises(UploadError, match="already exists"):
        save_upload(tmp_path, "notes", "plan.md", b"second")
    assert (tmp_path / "notes" / "plan.md").read_bytes() == b"first"
