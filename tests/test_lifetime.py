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
import subprocess, sys
from app import desktop
assert desktop.end_children_with_hub()
sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
agent = subprocess.Popen(sleeper)
game = subprocess.Popen(sleeper, creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB
                        | subprocess.DETACHED_PROCESS)
print(agent.pid, game.pid, flush=True)
"""


def _alive(pid: int) -> bool:
    found = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                           capture_output=True, text=True).stdout
    return str(pid) in found


@windows
def test_an_agent_ends_with_the_hub_and_a_game_does_not():
    done = subprocess.run([sys.executable, "-c", HUB], cwd=ROOT, capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    agent, game = (int(pid) for pid in done.stdout.split())
    try:
        for _ in range(40):
            if not _alive(agent):
                break
            time.sleep(0.25)
        assert not _alive(agent)        # the hub ended: so did its agent
        assert _alive(game)             # a launch broke away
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
