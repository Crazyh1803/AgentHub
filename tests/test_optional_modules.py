"""RV18: each optional module can be deleted, and the hub still starts and serves its pages.

Each case copies the hub's tracked files to a new folder, deletes the module
there, and starts that copy in a process of its own: the real deletion, never
this checkout. The copy gets its own settings.local.yaml (a projects folder
under the test's temporary folder), and startup jobs that reach outside the hub (agent checks, the
quota reader, keep-awake, backups) are stubbed in that process.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

OPTIONAL = {
    "social": ["app/routes/social.py", "app/social_*.py", "app/publish_record.py"],
    "phone": ["app/phone", "app/phone_view.py"],
    "make it": ["app/build_targets.py"],
    "android version": ["app/android_version.py"],
    "fix buttons": ["app/fixes.py", "app/routes/fixes.py"],
    "fix buttons, the module alone": ["app/fixes.py"],
    "search": ["app/search.py", "app/routes/search.py"],
    "search, its module alone": ["app/search.py"],
    "search, its routes alone": ["app/routes/search.py"],
}

START = r'''
import sys
from contextlib import closing
from fastapi.testclient import TestClient
from app import backup, claude_quota, core, keep_awake, main, toolfinder
from app.db import connect, init_db

main.check_health = lambda *a, **k: {}
main.check_tools = lambda *a, **k: {}
if main.fixes:
    main.fixes.check_services = lambda: None
claude_quota.in_background = lambda *a, **k: None
keep_awake.start = lambda *a, **k: None
backup.start = lambda *a, **k: (lambda: None)
backup.before_start = lambda *a, **k: None
toolfinder.warm = lambda: None
with TestClient(main.app, base_url="http://127.0.0.1", headers={"Origin": "http://127.0.0.1"}) as client:
    home = client.get("/")
    assert home.status_code == 200, (home.status_code, home.text[:500])
    made = client.post("/projects", data={"name": "Kept", "type": "game"}, headers={"HX-Request": "true"})
    assert made.status_code == 200, made.text[:300]
    with closing(connect(core.settings.db_path)) as conn:
        kept = conn.execute("SELECT uid FROM projects WHERE name = 'Kept'").fetchone()
    assert kept is not None, made.text[:500]        # an error fragment comes back with 200
    uid = kept[0]
    assert client.get(f"/projects/{uid}").status_code == 200
    assert client.get("/settings").status_code == 200
print("STARTED")
'''


def _tracked_copy(dest: Path) -> None:
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
    for name in filter(None, files):
        source = ROOT / name
        if source.is_file() and not name.startswith(("assets/", "tests/")):
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest / name)


@pytest.mark.slow
@pytest.mark.parametrize("module", list(OPTIONAL))
def test_the_hub_starts_without(module, tmp_path, git_identity):
    copy = tmp_path / "hub"
    _tracked_copy(copy)
    gone = [path for pattern in OPTIONAL[module] for path in copy.glob(pattern)]
    assert gone, f"nothing matched for {module}"
    for path in gone:
        shutil.rmtree(path) if path.is_dir() else path.unlink()
    # This copy's own folders: never the real projects folder, data or keep-awake.
    (copy / "config" / "settings.local.yaml").write_text(
        f"projects_root: {(tmp_path / 'projects').as_posix()}\nclose_with_browser: false\n"
        "phone:\n  keep_awake: off\n", encoding="utf-8")
    result = subprocess.run([sys.executable, "-c", START], cwd=copy, capture_output=True, text=True,
                            encoding="utf-8", timeout=180, env={**__import__("os").environ, "PYTHONUTF8": "1"})
    assert result.returncode == 0 and "STARTED" in result.stdout, result.stderr[-3000:]
