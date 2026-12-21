import subprocess
import threading
from pathlib import Path

import pytest
import yaml

from app.settings import ROOT, ensure_folders, load_settings, local_file, read_config, save_local, save_theme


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


def test_save_theme_goes_to_the_local_file_only(tmp_path):
    path = write_settings(tmp_path, "projects")
    before = path.read_bytes()
    save_theme("hackers", path)
    assert path.read_bytes() == before
    assert load_settings(path, root=tmp_path).default_theme == "hackers"
    assert load_settings(path, root=tmp_path).projects_root == tmp_path / "projects"


def test_close_with_browser_defaults_to_on_and_can_be_turned_off(tmp_path):
    path = write_settings(tmp_path, "projects")
    assert load_settings(path, root=tmp_path).close_with_browser is True
    path.write_text(path.read_text(encoding="utf-8") + "close_with_browser: false\n", encoding="utf-8")
    assert load_settings(path, root=tmp_path).close_with_browser is False


# --- personal values in <name>.local.yaml (RV1) --------------------------------------

@pytest.fixture
def pair(tmp_path):
    path = tmp_path / "x.yaml"
    path.write_text("a: 1\nphone: {keep_awake: plugged_in, other: 2}\nlist: [1, 2]\n", encoding="utf-8")
    return path, tmp_path / "x.local.yaml"


def test_local_values_win_and_sections_merge(pair):
    path, local = pair
    assert read_config(path)["a"] == 1
    local.write_text("phone: {keep_awake: off}\nlist: [3]\n", encoding="utf-8")
    assert read_config(path) == {"a": 1, "phone": {"keep_awake": False, "other": 2}, "list": [3]}
    local.write_text("# nothing yet\n", encoding="utf-8")
    assert read_config(path)["list"] == [1, 2]


def test_either_file_may_be_missing_but_not_both(pair):
    path, local = pair
    path.unlink()
    with pytest.raises(OSError):
        read_config(path)
    local.write_text("a: 5\n", encoding="utf-8")
    assert read_config(path) == {"a": 5}


@pytest.mark.parametrize("bad", [b"a: [unclosed", b"- a list", b"a: \xff"])
def test_a_bad_local_file_is_named_and_never_overwritten(pair, bad):
    path, local = pair
    local.write_bytes(bad)
    with pytest.raises(yaml.YAMLError, match="x.local.yaml"):
        read_config(path)
    with pytest.raises(ValueError, match="x.local.yaml can't be read"):
        save_local(path, "a", 2)
    assert local.read_bytes() == bad


def test_save_local_keeps_other_lines_and_takes_any_value(pair):
    path, local = pair
    local.write_text("# mine\na: 1   # old\nlist:\n- 1\n- 2\nb: 3   # keep\n", encoding="utf-8")
    save_local(path, "list", ["C:\\C# work", "~/é 'x'"])
    save_local(path, "a", "off")
    save_local(path, "new", True)
    text = local.read_text(encoding="utf-8")
    assert text.startswith("# mine\n") and "b: 3   # keep\n" in text
    assert yaml.safe_load(text) == {"a": "off", "list": ["C:\\C# work", "~/é 'x'"], "b": 3, "new": True}
    assert [p.name for p in local.parent.glob("*.tmp")] == []


def test_save_local_keeps_comments_around_the_changed_entry(pair):
    path, local = pair
    local.write_text("list:\n  # inside\n  - 1\n  # about a\n# also a\na: 1\n  # end\n", encoding="utf-8")
    save_local(path, "list", [2])
    save_local(path, "a", 3)
    assert local.read_text(encoding="utf-8") == "list: [2]\n  # about a\n# also a\na: 3\n  # end\n"


def test_two_saves_at_once_leave_the_running_hub_and_the_file_agreeing(client, monkeypatch):
    from app import main
    from app.routes import hub_settings as hub_settings_routes
    from app import core
    real, first_in, go = hub_settings_routes.save_theme, threading.Event(), threading.Event()

    def slow(theme, path):
        real(theme, path)
        if theme == "hackers":
            first_in.set()
            go.wait(10)
    monkeypatch.setattr(hub_settings_routes, "save_theme", slow)
    one = threading.Thread(target=hub_settings_routes.set_theme, args=("hackers",))
    two = threading.Thread(target=hub_settings_routes.set_theme, args=("comfy",))
    one.start()
    assert first_in.wait(10)
    two.start()
    two.join(0.3)           # time to overtake, if nothing held it back
    go.set()
    one.join(10)
    two.join(10)
    assert core.settings.default_theme == read_config(hub_settings_routes.SETTINGS_FILE)["default_theme"] == "comfy"


def test_git_ignores_every_local_file():
    names = [f"config/{n}" for n in ("settings.local.yaml", "reports.local.yaml", "settings.local.yaml.tmp",
                                     "telegram.local.yaml", "android_signing.local.yaml")]
    found = subprocess.run(["git", "check-ignore", *names], cwd=ROOT, capture_output=True, text=True)
    assert found.stdout.split() == names


def test_the_shipped_settings_hold_no_phone_address():
    shipped = yaml.safe_load((ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"))
    assert shipped["hub_url"] == ""


def test_the_settings_page_says_when_a_local_file_is_broken(client):
    from app import main
    from app.routes import hub_settings as hub_settings_routes
    from app import core
    local_file(hub_settings_routes.SETTINGS_FILE).write_text("a: [unclosed", encoding="utf-8")
    assert client.get("/settings").status_code == 200
    for url, data in (("/settings/hub-url", {"url": "https://x.example.net"}),
                      ("/settings/close-with-browser", {"on": "1"})):
        assert "Not saved: settings.local.yaml" in client.post(url, data=data).text
    assert core.hub_url() == ""
    refused = client.post("/settings/theme", data={"theme": "hackers"})
    assert refused.status_code == 409 and "settings.local.yaml" in refused.json()["detail"]   # web/pickers.js shows it
