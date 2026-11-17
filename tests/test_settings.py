from pathlib import Path

from app.settings import ensure_folders, load_settings


def write_settings(tmp_path: Path, projects_root: str) -> Path:
    path = tmp_path / "settings.yaml"
    path.write_text(
        f"projects_root: {projects_root}\n"
        "db_path: data/hub.db\n"
        "default_theme: comfy\n",
        encoding="utf-8",
    )
    return path


def test_relative_paths_are_under_root(tmp_path):
    settings = load_settings(write_settings(tmp_path, "projects"), root=tmp_path)
    assert settings.projects_root == tmp_path / "projects"
    assert settings.db_path == tmp_path / "data" / "hub.db"
    assert settings.default_theme == "comfy"


def test_tilde_is_expanded(tmp_path):
    settings = load_settings(write_settings(tmp_path, "~/Hub"), root=tmp_path)
    assert settings.projects_root == Path.home() / "Hub"


def test_ensure_folders_creates_missing_folders(tmp_path):
    settings = load_settings(write_settings(tmp_path, "projects"), root=tmp_path)
    ensure_folders(settings)
    assert settings.projects_root.is_dir()
    assert settings.db_path.parent.is_dir()
    assert not settings.db_path.exists()


def test_save_theme_changes_only_the_theme_line(tmp_path):
    from app.settings import save_theme

    path = write_settings(tmp_path, "projects")
    save_theme("hackers", path)
    assert path.read_text(encoding="utf-8") == (
        "projects_root: projects\n"
        "db_path: data/hub.db\n"
        "default_theme: hackers\n"
    )
    assert load_settings(path, root=tmp_path).default_theme == "hackers"


def test_close_with_browser_defaults_to_on_and_can_be_turned_off(tmp_path):
    path = write_settings(tmp_path, "projects")
    assert load_settings(path, root=tmp_path).close_with_browser is True
    path.write_text(path.read_text(encoding="utf-8") + "close_with_browser: false\n", encoding="utf-8")
    assert load_settings(path, root=tmp_path).close_with_browser is False
