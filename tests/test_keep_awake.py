"""PA7: keep the laptop awake while busy and plugged in (Windows calls faked)."""

import ctypes
import time

from app import events, keep_awake, main, settings as settings_module
from app import core
from app.keep_awake import ES_CONTINUOUS, ES_SYSTEM_REQUIRED, KeepAwake


class FakePower:
    def __init__(self, plugged=True):
        self.plugged, self.calls = plugged, []

    def plugged_in(self):
        return self.plugged

    def hold(self, on):
        self.calls.append(on)
        return True


def keeper(busy=True, plugged=True, mode="plugged_in"):
    state = {"busy": busy}
    power = FakePower(plugged)
    return KeepAwake(lambda: state["busy"], power, mode), power, state


def test_held_while_busy_and_plugged_in():
    awake, power, _ = keeper()
    assert awake.check() and power.calls == [True]
    awake.check()
    assert power.calls == [True]                # asked once, not every check


def test_not_held_on_battery():
    awake, power, _ = keeper(plugged=False)
    assert not awake.check() and power.calls == []


def test_let_go_when_unplugged_mid_run():
    awake, power, _ = keeper()
    awake.check()
    power.plugged = False
    awake.check()
    assert power.calls == [True, False] and not awake.held


def test_let_go_when_idle():
    awake, power, state = keeper()
    awake.check()
    state["busy"] = False
    awake.check()
    assert power.calls == [True, False]


def test_off_never_holds():
    awake, power, _ = keeper(mode="off")
    assert not awake.check() and power.calls == []
    assert keep_awake.start("off", lambda: True, FakePower()) is None


def test_a_failing_check_lets_go():
    power = FakePower()
    calls = {"n": 0}

    def busy():
        calls["n"] += 1
        if calls["n"] > 1:
            raise OSError("database is locked")
        return True
    awake = KeepAwake(busy, power)
    awake.check()
    awake.check()
    assert power.calls == [True, False]


def test_the_watcher_checks_when_a_run_ends_and_lets_go_when_stopped():
    power, state = FakePower(), {"busy": True}
    stop = keep_awake.start("plugged_in", lambda: state["busy"], power)
    wait_for(lambda: power.calls == [True])
    state["busy"] = False
    events.emit("run_finished", run={}, folder=None)    # a nudge, not the 15 s wait
    wait_for(lambda: power.calls == [True, False])
    state["busy"] = True
    events.emit("plan_settled", project_id=1)
    wait_for(lambda: power.calls == [True, False, True])
    stop()
    assert power.calls == [True, False, True, False] and events._listeners == []


def wait_for(check, seconds=5):
    for _ in range(int(seconds / 0.01)):
        if check():
            return
        time.sleep(0.01)
    raise AssertionError("never happened")


# --- the Windows calls ------------------------------------------------------

class FakeKernel32:
    def __init__(self, ac_line, answer=ES_CONTINUOUS):
        self.ac_line, self.flags, self.answer = ac_line, [], answer

    def GetSystemPowerStatus(self, pointer):
        status = ctypes.cast(pointer, ctypes.POINTER(keep_awake._SystemPowerStatus)).contents
        status.ACLineStatus = self.ac_line
        return 1

    def SetThreadExecutionState(self, flags):
        self.flags.append(flags.value)
        return self.answer


def test_windows_power_reads_the_charger():
    assert keep_awake.WindowsPower(FakeKernel32(1)).plugged_in() is True
    assert keep_awake.WindowsPower(FakeKernel32(0)).plugged_in() is False
    assert keep_awake.WindowsPower(FakeKernel32(255)).plugged_in() is False     # unknown


def test_windows_power_asks_for_and_releases_the_system():
    kernel = FakeKernel32(1)
    power = keep_awake.WindowsPower(kernel)
    power.hold(True)
    power.hold(False)
    assert kernel.flags == [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS]


def test_not_windows_does_nothing():
    power = keep_awake.NoPower()
    assert power.plugged_in() is False
    power.hold(True)


# --- the setting and the hub's own idea of busy -----------------------------

def test_the_setting_defaults_to_plugged_in(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("projects_root: p\ndb_path: d.db\ndefault_theme: comfy\n", encoding="utf-8")
    assert settings_module.load_settings(path, tmp_path).keep_awake == "plugged_in"
    path.write_text("projects_root: p\ndb_path: d.db\ndefault_theme: comfy\nphone:\n  keep_awake: off\n",
                    encoding="utf-8")
    assert settings_module.load_settings(path, tmp_path).keep_awake == "off"


def test_an_unknown_mode_is_off(capsys):
    assert keep_awake.start("always", lambda: True, FakePower()) is None
    assert "using off" in capsys.readouterr().err


def test_the_hub_is_working_while_a_run_is_in_progress(client, settings):
    from contextlib import closing
    from app.db import connect
    from app.runs import create_task, start_run
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    assert core.hub_working() is False
    with closing(connect(settings.db_path)) as conn:
        start_run(conn, create_task(conn, 1, "Slow one", "", "code", "auto"), "claude_code")
    assert core.hub_working() is True


def test_a_run_starting_wakes_the_watcher_at_once(client, settings):
    """Review 2026-12-08: from idle, the hold comes with the run, not up to
    15 s later."""
    from contextlib import closing
    from app.db import connect
    from app.runs import create_task, start_run
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    power = FakePower()
    keeper_ = KeepAwake(core.hub_working, power, interval_s=3600)
    events.subscribe(keeper_.nudge)
    thread = __import__("threading").Thread(target=keeper_.run, daemon=True)
    thread.start()
    time.sleep(0.1)
    assert power.calls == []
    with closing(connect(settings.db_path)) as conn:
        start_run(conn, create_task(conn, 1, "Slow one", "", "code", "auto"), "claude_code")
    wait_for(lambda: power.calls == [True], seconds=2)
    keeper_.stop()
    thread.join(5)


def test_a_late_let_go_is_caught_by_the_second_check(monkeypatch):
    """A plan's last event comes just before it lets go of its project: the
    check 2 s later sees it idle."""
    monkeypatch.setattr(keep_awake, "SETTLE_S", 0.2)
    power, state = FakePower(), {"busy": True}
    awake = KeepAwake(lambda: state["busy"], power, interval_s=3600)
    thread = __import__("threading").Thread(target=awake.run, daemon=True)
    thread.start()
    wait_for(lambda: power.calls == [True])
    awake.nudge()                               # plan_settled: still busy at this moment
    time.sleep(0.05)
    state["busy"] = False                       # ...then the plan lets go
    wait_for(lambda: power.calls == [True, False], seconds=2)
    awake.stop()
    thread.join(5)


def test_a_refused_hold_is_tried_again(capsys):
    kernel = FakeKernel32(1, answer=0)
    awake = KeepAwake(lambda: True, keep_awake.WindowsPower(kernel))
    assert awake.check() is False and not awake.held
    assert "Windows refused" in capsys.readouterr().err
    kernel.answer = ES_CONTINUOUS
    assert awake.check() is True and len(kernel.flags) == 2


def test_a_refused_release_is_tried_again():
    state = {"busy": True}
    kernel = FakeKernel32(1)
    awake = KeepAwake(lambda: state["busy"], keep_awake.WindowsPower(kernel))
    awake.check()
    state["busy"], kernel.answer = False, 0
    awake.check()
    assert awake.held
    kernel.answer = ES_CONTINUOUS
    awake.check()
    assert not awake.held and kernel.flags[-1] == ES_CONTINUOUS


def test_a_phone_line_that_is_not_a_section_is_ignored(tmp_path, capsys):
    path = tmp_path / "settings.yaml"
    path.write_text("projects_root: p\ndb_path: d.db\ndefault_theme: comfy\nphone: yes\n", encoding="utf-8")
    assert settings_module.load_settings(path, tmp_path).keep_awake == "plugged_in"
    assert "phone: should hold keep_awake" in capsys.readouterr().err
