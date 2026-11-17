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
