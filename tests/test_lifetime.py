"""The desktop window's job: what the hub starts ends with it (Dan, 2026-12-06)."""

import subprocess
import sys
import time

import pytest

from app import launch
from app.settings import ROOT

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")

# A stand-in hub: joins the job, starts a long-running "agent" and a program
# started the way Play-menu launches are, prints both pids, then exits.
HUB = """
import pathlib, subprocess, sys
from app import desktop, launch
assert desktop.end_children_with_hub()
agent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
folder = pathlib.Path(sys.argv[1])
launch.start([sys.executable, "-c", "import os, pathlib, time; "
              "pathlib.Path('game.pid').write_text(str(os.getpid())); time.sleep(60)"], folder)
print(agent.pid, flush=True)
"""


def _alive(pid: int) -> bool:
    found = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                           capture_output=True, text=True).stdout
    return str(pid) in found


@windows
def test_an_agent_ends_with_the_hub_and_a_game_does_not(tmp_path):
    done = subprocess.run([sys.executable, "-c", HUB, str(tmp_path)], cwd=ROOT,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    agent = int(done.stdout.split()[0])
    marker = tmp_path / "game.pid"      # the Play-menu launch says who it is
    for _ in range(40):
        if marker.is_file() and marker.read_text():
            break
        time.sleep(0.25)
    game = int(marker.read_text())
    try:
        for _ in range(40):
            if not _alive(agent):
                break
            time.sleep(0.25)
        assert not _alive(agent)        # the hub ended: so did its agent
        assert _alive(game)             # launch.start broke away from the job
    finally:
        subprocess.run(["taskkill", "/PID", str(game), "/F"], capture_output=True)


@windows
def test_a_launch_still_starts_where_no_breakaway_is_allowed(monkeypatch, tmp_path):
    calls = []

    def popen(args, creationflags=0, **options):
        calls.append(creationflags)
        if creationflags & subprocess.CREATE_BREAKAWAY_FROM_JOB:
            raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(launch.subprocess, "Popen", popen)
    launch.start(["game.exe"], tmp_path)
    assert len(calls) == 2 and not calls[1] & subprocess.CREATE_BREAKAWAY_FROM_JOB


@windows
def test_no_system_folder_means_no_bare_rundll32(monkeypatch):
    import ctypes
    from app import desktop

    started = []
    monkeypatch.setattr(ctypes.windll.kernel32, "GetSystemDirectoryW", lambda buffer, size: 0)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(a))
    with pytest.raises(OSError):
        desktop.open_outside_job("https://example.com/")
    assert started == []
