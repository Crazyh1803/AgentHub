import atexit
import re
import shutil
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import settings as app_settings

# Before app.main loads: tests never read or write Dan's own config/*.local.yaml.
_local_file = app_settings.local_file
_no_local = Path(tempfile.mkdtemp(prefix="hub-tests-config-"))
atexit.register(shutil.rmtree, _no_local, ignore_errors=True)


def _test_local_file(path):
    real = _local_file(path)
    return _no_local / real.name if real.parent == app_settings.ROOT / "config" else real


app_settings.local_file = _test_local_file

from app import main, same_origin
from app.routes import hub_settings as hub_settings_routes
from app import core
from app.adapters.base import Adapter, RunResult
from app.db import connect, init_db
from app.settings import Settings
from app.tools.base import Tool
from tests import split


def pytest_addoption(parser):
    parser.addoption("--shard", metavar="PART/PARTS",
                     help="run one of several equal parts of the tests, e.g. 2/6 (tests/split.py)")


def pytest_collection_modifyitems(config, items):
    """Mark the slow tests (`-m "not slow"` leaves them out), and keep one part if asked."""
    for item in items:
        if split.is_slow(item.fixturenames):
            item.add_marker("slow")
    if config.getoption("--shard") is not None:
        try:
            part, parts = split.parse(config.getoption("--shard"))
        except ValueError as exc:
            raise pytest.UsageError(str(exc)) from exc
        kept = split.shard(items, part, parts)
        mine = set(kept)
        config.hook.pytest_deselected(items=[item for item in items if item not in mine])
        items[:] = kept


class FakeAgent(Adapter):
    """Stands in for a CLI: writes one file and reports what it was sent."""

    name = "fake"
    run_args = []

    def __init__(self, exit_code=0):
        self.exit_code = exit_code

    def run(self, brief, workdir):
        type(self).last_timeout_s = self.run_timeout_s     # what the hub set for this run
        type(self).last_model = self.model
        type(self).last_run_args = list(self.run_args)
        (workdir / "src" / "hello.txt").write_text("hello\n", encoding="utf-8")
        now = datetime.now(timezone.utc)
        return RunResult(
            agent=self.name, started_at=now, finished_at=now, duration_s=1.5,
            exit_code=self.exit_code, stdout=f"got {len(brief)} characters", stderr="",
        )


class FakeTool(Tool):
    """Stands in for a program like openscad: Python writes the parameters it
    was given to out/params.txt."""

    name = "faketool"
    executable = sys.executable
    script = (
        "import pathlib, sys; out = pathlib.Path('out'); out.mkdir(exist_ok=True); "
        "(out / 'params.txt').write_text(' '.join(sys.argv[1:])); print('rendered')"
    )

    def command_args(self, params, workdir):
        return ["-c", self.script, *(f"{name}={value}" for name, value in sorted(params.items()))]


@pytest.fixture(autouse=True)
def private_heavy_lock(tmp_path, monkeypatch):
    """Tests never touch the machine's real GPU lock or ask local tools to
    unload their models."""
    from app import heavy_lock
    monkeypatch.setattr(heavy_lock, "load_config",
                        lambda *a, **k: heavy_lock.LockConfig(lock_dir=tmp_path / "agent-kit-lock"))
    monkeypatch.setattr(heavy_lock, "free_others", lambda job, config: None)


@pytest.fixture(autouse=True)
def no_run_asked_to_stop():
    """Each test's database numbers its runs from 1 again (RV7)."""
    from app import stopping
    stopping._asked.clear()
    yield
    stopping._asked.clear()


@pytest.fixture(autouse=True)
def no_claude_quota_asks(monkeypatch):
    """Tests never run the real `claude -p /usage` (Refresh, startup, after runs)."""
    from app import claude_quota
    monkeypatch.setattr(claude_quota, "settings", lambda capabilities_file: None)


@pytest.fixture(autouse=True)
def browser_mode_hub(monkeypatch):
    """Tests run as a browser hub, even when a desktop-window hub started
    them (Run the hub's tests) and passed AGENT_HUB_DESKTOP=1 down."""
    from app import instance
    monkeypatch.delenv(instance.DESKTOP_ENV, raising=False)


@pytest.fixture(autouse=True)
def no_automatic_fixes(monkeypatch):
    """A failed tool run never starts a fix by itself (M2) unless a test
    turns it on with `fixretry.Config(auto=True)`."""
    from app import fixretry
    monkeypatch.setattr(fixretry, "load_config", lambda *a, **k: fixretry.Config(auto=False))


@pytest.fixture(autouse=True)
def no_real_hub_worktree(monkeypatch, tmp_path_factory):
    """Hub Maintenance (M3) never makes a worktree of the real hub repo: its
    root is a folder that isn't a repo unless a test passes its own."""
    from app import hub_project
    monkeypatch.setattr(hub_project, "HUB_ROOT", tmp_path_factory.mktemp("no-hub-repo"))


@pytest.fixture(autouse=True)
def no_real_fixes(monkeypatch, tmp_path_factory):
    """No Log in / Start button opens a window, and no test asks gh, unless
    it writes a fixes.yaml of its own."""
    from app import fixes
    monkeypatch.setattr(fixes, "FIXES_FILE", tmp_path_factory.mktemp("fixes") / "fixes.yaml")
    monkeypatch.setattr(fixes, "services", {})


@pytest.fixture(autouse=True)
def no_resting_agents():
    """Each test starts with no agent resting after a usage-limit reply."""
    from app import limits
    limits.clear()
    yield
    limits.clear()


@pytest.fixture
def git_identity(monkeypatch):
    """Let git commit in tests even where no global user is configured."""
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Hub Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "hub-test@example.invalid")


@pytest.fixture
def settings(tmp_path):
    return Settings(
        projects_root=tmp_path / "projects",
        db_path=tmp_path / "hub.db",
        default_theme="comfy",
    )


@pytest.fixture
def client(settings, git_identity, monkeypatch):
    """The app, pointed at a temporary database and projects folder."""
    settings.projects_root.mkdir()
    with closing(connect(settings.db_path)) as conn:
        init_db(conn)
    settings_file = settings.db_path.parent / "settings.yaml"
    settings_file.write_text("default_theme: comfy   # keep me\n", encoding="utf-8")
    monkeypatch.setattr(core, "settings", settings)
    monkeypatch.setattr(hub_settings_routes, "SETTINGS_FILE", settings_file)
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": False})
    # No usage readings (never stale), so routing never depends on this machine's logs.
    monkeypatch.setattr(core, "_usage", {"at": float("inf"), "readings": {}})
    return UidClient(main.app, settings.db_path)


def uid(project_id: int) -> str:
    with closing(connect(core.settings.db_path)) as conn:
        return conn.execute("SELECT uid FROM projects WHERE id = ?", (project_id,)).fetchone()["uid"]


def link(project_id: int) -> str:
    """A project's link as pages now write it: /projects/<uid> (app/uid_paths.py)."""
    return f"/projects/{uid(project_id)}"


class UidClient(TestClient):
    """Project links name the uid (app/uid_paths.py). The route tests were
    written with ids, so this client turns /projects/<id> into that project's
    uid before sending; an id with no project stays an id (and gets 404).
    tests/test_uid_paths.py tests the real links with a plain TestClient."""

    ID_PATH = re.compile(r"(/projects/)(\d+)(?=/|\?|#|$)")

    def __init__(self, app, db_path):
        super().__init__(app)
        self.db_path = db_path

    def request(self, method, url, *args, **kwargs):
        if isinstance(url, str) and url.startswith("/projects/"):
            url = self.ID_PATH.sub(self._uid, url, count=1)
        return super().request(method, url, *args, **kwargs)

    def _uid(self, match):
        with closing(connect(self.db_path)) as conn:
            row = conn.execute("SELECT uid FROM projects WHERE id = ?", (int(match.group(2)),)).fetchone()
        return match.group(1) + (row["uid"] if row else match.group(2))


@pytest.fixture(autouse=True)
def test_host(monkeypatch):
    """TestClient sends `Host: testserver`; the same-origin check (PA2) only
    knows loopback names and the phone address."""
    monkeypatch.setattr(same_origin, "EXTRA_HOSTS", {"testserver"})


@pytest.fixture(autouse=True)
def no_phone_bot(monkeypatch, tmp_path_factory):
    """Tests never start the real Telegram bot (PA4), even when Dan's
    config/telegram.local.yaml exists, and leave no event listeners behind."""
    from app import events
    from app.phone import bot
    monkeypatch.setattr(bot, "LOCAL_FILE", tmp_path_factory.mktemp("phone") / "missing.yaml")
    monkeypatch.setattr(events, "_listeners", [])


@pytest.fixture(autouse=True)
def no_real_backups(monkeypatch, tmp_path_factory):
    """Backups in tests never hold Dan's local files or go to his folder (RV2)."""
    from app import backup
    monkeypatch.setattr(backup, "CONFIG_DIR", tmp_path_factory.mktemp("backup-config"))
    monkeypatch.setattr(backup, "load_config", lambda *a: (None, backup.KEEP))
    monkeypatch.setattr(backup, "_problem", "")


@pytest.fixture(autouse=True)
def no_keep_awake(monkeypatch):
    """The hub's lifespan never asks the test machine to stay awake (PA7);
    tests/test_keep_awake.py calls app.keep_awake itself."""
    from types import SimpleNamespace
    monkeypatch.setattr(main, "keep_awake", SimpleNamespace(start=lambda *args, **kwargs: None))
