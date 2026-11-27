import os
from datetime import datetime, timezone

import pytest

from app import heavy_lock
from app.adapters.base import RunResult
from app.heavy_lock import EXIT_LOCK_TIMEOUT, HeavyLock, LockConfig, LockTimeout, load_config, run_with_lock


class Runner:
    name = "fakeheavy"
    heavy_job = "comfy"

    def __init__(self, lock_dir=None):
        self.lock_dir = lock_dir
        self.saw_lock = None

    def run(self, text, workdir):
        if self.lock_dir is not None:
            self.saw_lock = (self.lock_dir / "heavy.lockdir").is_dir()
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=0,
                         exit_code=0, stdout="done", stderr="")


class FakeClock:
    """Time moves only when the lock sleeps."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def config(tmp_path):
    return LockConfig(lock_dir=tmp_path / "agent-kit", wait_s=10)


def test_lock_held_during_run_and_released_after(config, tmp_path):
    runner = Runner(config.lock_dir)
    result = run_with_lock(runner, "", tmp_path, config)
    assert runner.saw_lock is True
    assert result.stdout == "done"
    assert not (config.lock_dir / "heavy.lockdir").exists()
    assert "comfy (Agent Hub" in (config.lock_dir / "heavy.info").read_text(encoding="utf-8")


def test_hub_never_writes_pid_file(config):
    # ak-* scripts would read a Windows pid as a dead Git Bash pid and take the lock.
    with HeavyLock("blender", config) as lock:
        assert not (lock.dir / "pid").exists()
        assert (lock.dir / "hub.pid").read_text(encoding="utf-8") == str(os.getpid())


def test_not_heavy_or_disabled_runs_without_lock(config, tmp_path):
    light = Runner(config.lock_dir)
    light.heavy_job = ""
    run_with_lock(light, "", tmp_path, config)
    assert light.saw_lock is False
    config.enabled = False
    heavy = Runner(config.lock_dir)
    run_with_lock(heavy, "", tmp_path, config)
    assert heavy.saw_lock is False


def test_waits_for_an_agent_kit_lock_then_gives_up(config):
    lockdir = config.lock_dir / "heavy.lockdir"
    lockdir.mkdir(parents=True)
    (lockdir / "pid").write_text("1036", encoding="utf-8")        # a Git Bash pid
    (config.lock_dir / "heavy.info").write_text("qwen (pid 1036, since 10:00:00)\n", encoding="utf-8")
    clock = FakeClock()
    with pytest.raises(LockTimeout, match="qwen"):
        with HeavyLock("comfy", config, sleep=clock.sleep, clock=clock):
            pass
    assert lockdir.is_dir()                                       # never taken from an ak-* script


def test_timeout_fails_the_run_without_running_it(config, tmp_path, monkeypatch):
    (config.lock_dir / "heavy.lockdir").mkdir(parents=True)
    clock = FakeClock()
    monkeypatch.setattr(heavy_lock.time, "sleep", clock.sleep)
    monkeypatch.setattr(heavy_lock.time, "monotonic", clock)
    runner = Runner(config.lock_dir)
    result = run_with_lock(runner, "", tmp_path, config)
    assert result.exit_code == EXIT_LOCK_TIMEOUT
    assert "Not run" in result.stderr
    assert runner.saw_lock is None


def test_reports_the_wait(config, tmp_path, monkeypatch):
    lockdir = config.lock_dir / "heavy.lockdir"
    lockdir.mkdir(parents=True)
    (config.lock_dir / "heavy.info").write_text("blender (pid 7)\n", encoding="utf-8")
    clock = FakeClock()

    def sleep(seconds):                 # the other job finishes after one poll
        clock.sleep(seconds)
        lockdir.rmdir()

    monkeypatch.setattr(heavy_lock.time, "sleep", sleep)
    monkeypatch.setattr(heavy_lock.time, "monotonic", clock)
    result = run_with_lock(Runner(), "", tmp_path, config)
    assert result.stdout.startswith("Waited 2 s for the local GPU lock (held by: blender (pid 7))")
    assert "done" in result.stdout


def test_clears_a_lock_left_by_a_dead_hub(config, monkeypatch):
    lockdir = config.lock_dir / "heavy.lockdir"
    lockdir.mkdir(parents=True)
    (lockdir / "hub.pid").write_text("424242", encoding="utf-8")
    monkeypatch.setattr(heavy_lock, "pid_alive", lambda pid: False)
    with HeavyLock("qwen", config, sleep=lambda s: pytest.fail("should not wait")):
        assert (lockdir / "hub.pid").read_text(encoding="utf-8") == str(os.getpid())


def test_pid_alive():
    assert heavy_lock.pid_alive(os.getpid())


def test_load_config(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("heavy_jobs:\n  enabled: false\n  lock_dir: ~/locks\n  wait_minutes: 2\n"
                    "  comfyui_url: http://comfy:9/\n", encoding="utf-8")
    config = load_config(path)      # imported before conftest patches the module's name
    assert config.enabled is False
    assert config.wait_s == 120
    assert config.lock_dir.name == "locks"
    assert config.comfyui_url == "http://comfy:9"
    assert config.ollama_url == "http://localhost:11434"

