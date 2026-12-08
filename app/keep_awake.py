"""Keep the laptop awake while the hub works, on AC power only (PA7, Dan 2026-12-08).

While a run is in progress or a plan or pipeline is running, *and* the
laptop is plugged in, the hub asks Windows not to sleep
(`SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`). It lets go
when the hub is idle or the charger is unplugged: on battery the laptop
sleeps as usual. The screen may still turn off; only sleep is held off.

Windows ties that request to the thread that made it, so one watcher thread
makes every call. It checks every `INTERVAL_S` and at once when a run or a
plan ends (app/events.py). Setting `phone.keep_awake`: `plugged_in`
(default) or `off`. Not Windows: nothing happens.

Deleting this module and its line in the lifespan removes it.
"""

import ctypes
import sys
import threading
from collections.abc import Callable

from app import events

PLUGGED_IN, OFF = "plugged_in", "off"
MODES = (PLUGGED_IN, OFF)
INTERVAL_S = 15
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


class _SystemPowerStatus(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]


class WindowsPower:
    """The two Windows calls. `kernel32` can be a fake (tests)."""

    def __init__(self, kernel32=None):
        self._k = kernel32 if kernel32 is not None else ctypes.windll.kernel32

    def plugged_in(self) -> bool:
        """True only when Windows says the charger is connected (not unknown)."""
        status = _SystemPowerStatus()
        if not self._k.GetSystemPowerStatus(ctypes.byref(status)):
            return False
        return status.ACLineStatus == 1

    def hold(self, on: bool) -> None:
        """Ask Windows not to sleep (on), or let it again (off)."""
        flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED if on else ES_CONTINUOUS
        self._k.SetThreadExecutionState(ctypes.c_uint(flags))


class NoPower:
    """Not Windows: never plugged in as far as the hub knows, never holds."""

    def plugged_in(self) -> bool:
        return False

    def hold(self, on: bool) -> None:
        pass


class KeepAwake:
    """Holds sleep off while `busy()` and plugged in; lets go otherwise."""

    def __init__(self, busy: Callable[[], bool], power, mode: str = PLUGGED_IN,
                 interval_s: float = INTERVAL_S):
        self._busy, self._power, self._mode, self._interval = busy, power, mode, interval_s
        self.held = False
        self._stop = threading.Event()
        self._wake = threading.Event()

    def check(self) -> bool:
        """Hold or let go as things are now; whether it holds."""
        try:
            want = self._mode == PLUGGED_IN and self._busy() and self._power.plugged_in()
        except Exception as exc:        # a failed check never keeps the laptop up
            print(f"Agent Hub: keep-awake check failed ({type(exc).__name__})", file=sys.stderr)
            want = False
        if want != self.held:
            self._power.hold(want)
            self.held = want
        return want

    def nudge(self, event: str = "", data: dict | None = None) -> None:
        """Check now (a listener for run_finished and plan_settled)."""
        self._wake.set()

    def run(self) -> None:
        """The watcher thread: every Windows call is made here."""
        while not self._stop.is_set():
            self.check()
            self._wake.wait(self._interval)
            self._wake.clear()
        if self.held:
            self._power.hold(False)
            self.held = False

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()


def start(mode: str, busy: Callable[[], bool], power=None) -> Callable[[], None] | None:
    """Start the watcher unless `mode` is off; a function that stops it."""
    if mode not in MODES:
        print(f"Agent Hub: keep_awake {mode!r} is not plugged_in or off; using off", file=sys.stderr)
        return None
    if mode == OFF:
        return None
    if power is None:
        power = WindowsPower() if sys.platform == "win32" else NoPower()
    keeper = KeepAwake(busy, power, mode)
    events.subscribe(keeper.nudge)
    thread = threading.Thread(target=keeper.run, daemon=True, name="keep-awake")
    thread.start()

    def stop() -> None:
        events.unsubscribe(keeper.nudge)
        keeper.stop()
        thread.join(timeout=5)
    return stop
