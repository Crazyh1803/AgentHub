import threading

from app.autoclose import Presence, watch


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_a_window_that_was_never_opened_is_not_gone():
    presence = Presence(grace_s=5, clock=Clock())
    assert not presence.window_is_gone()


def test_the_window_is_gone_only_after_the_grace_time():
    clock = Clock()
    presence = Presence(grace_s=5, clock=clock)
    presence.opened()
    presence.closed()
    clock.now = 4
    assert not presence.window_is_gone()
    clock.now = 5
    assert presence.window_is_gone()


def test_moving_to_another_page_keeps_the_window_open():
    clock = Clock()
    presence = Presence(grace_s=5, clock=clock)
    presence.opened()
    presence.closed()       # leaving one page...
    clock.now = 1
    presence.opened()       # ...and arriving on the next
    clock.now = 60
    assert not presence.window_is_gone()


def test_a_second_tab_keeps_the_window_open():
    clock = Clock()
    presence = Presence(grace_s=5, clock=clock)
    presence.opened()
    presence.opened()
    presence.closed()
    clock.now = 60
    assert not presence.window_is_gone()


def test_an_extra_close_does_not_go_below_zero():
    presence = Presence(grace_s=5, clock=Clock())
    presence.closed()
    presence.opened()
    assert presence.open_pages == 1
    assert not presence.window_is_gone()


def test_the_watcher_waits_for_a_run_to_finish_before_stopping():
    presence = Presence(grace_s=0)
    presence.opened()
    presence.closed()
    busy = threading.Event()
    busy.set()
    stopped = threading.Event()

    thread = watch(presence, busy.is_set, stop=stopped.set, interval_s=0.01)
    assert not stopped.wait(0.1)    # a run is in progress: keep going
    busy.clear()
    assert stopped.wait(2)
    thread.join(2)
    assert not thread.is_alive()


def test_work_that_starts_after_the_idle_check_keeps_the_hub_running():
    """The race: busy() says idle, then a POST that was already past its own
    busy check starts a run before the stop. The gate's re-check sees it."""
    from app import instance

    presence = Presence(grace_s=0)
    presence.opened()
    presence.closed()
    working = threading.Event()
    stopped = threading.Event()
    cancelled = threading.Event()
    gate_shut = []

    def begin():
        ok = instance.claim("autoclose")
        if not gate_shut:
            working.set()           # the first time, a run lands just as the quit begins
        return ok

    def settle():
        gate_shut.append(instance.quitting.is_set())
        return not working.is_set()

    def cancel():
        instance.release("autoclose")
        cancelled.set()

    calls = [0]

    def busy():                     # idle at the first check only
        calls[0] += 1
        return calls[0] > 1 and working.is_set()

    watch(presence, busy, stop=stopped.set, interval_s=0.01,
          begin=begin, cancel=cancel, settle=settle)
    assert cancelled.wait(2)
    assert not stopped.wait(0.1)            # the hub keeps running
    assert gate_shut and gate_shut[0]       # new work was refused while it decided
    assert not instance.quitting.is_set()   # and is allowed again afterwards
    working.clear()                         # the run ends: now it stops
    assert stopped.wait(2)
    instance.release("autoclose")


def test_the_watcher_leaves_the_stop_to_one_already_under_way():
    presence = Presence(grace_s=0)
    presence.opened()
    presence.closed()
    stopped = threading.Event()
    refused = threading.Event()
    given_up = threading.Event()

    def begin():                    # another stop holds the gate, then gives up
        if given_up.is_set():
            return True
        refused.set()
        return False

    thread = watch(presence, lambda: False, stop=stopped.set, interval_s=0.01, begin=begin)
    assert refused.wait(2)
    assert not stopped.wait(0.1)    # refused: it leaves the stop to the other
    given_up.set()
    assert stopped.wait(2)          # then stops on its own later attempt
    thread.join(2)
    assert not thread.is_alive()
