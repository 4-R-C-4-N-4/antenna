"""Smoke test of the real Tk window, driven with event_generate.

Runs only where a display is available (e.g. under xvfb-run). Real-key
behaviour (auto-repeat, drag-off, focus) is a manual checklist in PROGRESS.md.
"""

import time

import pytest

from antenna.clock import SystemClock
from antenna.store import read_log
from conftest import DeterministicSource, make_session

tk = pytest.importorskip("tkinter")


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    yield r
    try:
        r.destroy()
    except tk.TclError:
        pass


def pump(root, until, timeout=3.0):
    end = time.monotonic() + timeout
    while not until() and time.monotonic() < end:
        root.update()
        time.sleep(0.002)
    return until()


def test_window_mouse_hold_space_hold_and_close(dd, root):
    from antenna.engine import SessionController
    from antenna.ui_hold import HoldWindow

    clock = SystemClock()
    src = DeterministicSource(3)
    sid = make_session(dd, clock, src, hi=1, lo=1, baseline=1, hold_bits=4, rate=20)
    c = SessionController(dd, sid, src, clock, test_mode=True)
    win = HoldWindow(c, clock, root=root)
    root.update()

    # slot 0: mouse hold to completion
    win.on_next()
    win.hold.event_generate("<ButtonPress-1>", x=5, y=5)
    assert pump(root, lambda: c.machine is None)
    win.hold.event_generate("<ButtonRelease-1>", x=5, y=5)
    holds = [r for r in read_log(dd.public_path(sid)).good_records if r["type"] == "hold"]
    assert len(holds) == 1 and holds[0]["n_bits"] == 4 and holds[0]["input"] == "mouse"

    # slot 1: space hold, released early -> abort
    win.on_next()
    root.event_generate("<KeyPress-space>", when="now")
    pump(root, lambda: c.progress[0] >= 2)
    root.event_generate("<KeyRelease-space>", when="now")
    assert pump(root, lambda: c.machine is None)
    ab = [r for r in read_log(dd.public_path(sid)).good_records if r["type"] == "aborted"]
    assert len(ab) == 1 and ab[0]["reason"] == "release" and ab[0]["input"] == "space"

    # slot 2: close the window while armed
    win.on_next()
    win.on_close()
    recs = read_log(dd.public_path(sid)).good_records
    assert recs[-1]["type"] in ("sitting_end", "session_end")
    reasons = [r["reason"] for r in recs if r["type"] == "aborted"]
    assert reasons == ["release", "window_closed"]


def test_window_focus_loss_aborts_in_callback_and_stale_timer_ignored(dd, root):
    from types import SimpleNamespace

    from antenna.engine import SessionController
    from antenna.ui_hold import HoldWindow

    clock = SystemClock()
    src = DeterministicSource(4)
    sid = make_session(dd, clock, src, hi=2, lo=0, baseline=0, hold_bits=40, rate=20)
    c = SessionController(dd, sid, src, clock, test_mode=True)
    win = HoldWindow(c, clock, root=root)
    root.update()
    win.on_next()
    win.hold.event_generate("<ButtonPress-1>", x=5, y=5)
    pump(root, lambda: c.progress[0] >= 2)
    old_token = win._token
    # focus moving to a child widget is not a loss
    win._on_focus_out(SimpleNamespace(widget=win.hold))
    assert c.machine is not None
    # the toplevel losing focus aborts immediately, inside the callback
    win._on_focus_out(SimpleNamespace(widget=root))
    assert c.machine is None
    ab = [r for r in read_log(dd.public_path(sid)).good_records if r["type"] == "aborted"]
    assert ab[-1]["reason"] == "focus_lost"
    # a stale timer from the aborted hold does nothing to the next hold
    win.on_next()
    win.hold.event_generate("<ButtonPress-1>", x=5, y=5)
    n = c.progress[0]
    win._on_timer(old_token)
    assert c.progress[0] == n
    win.on_close()


def test_window_final_slot_delayed_feedback_is_shown_and_revealed(dd, root):
    from antenna.engine import SessionController
    from antenna.ui_hold import HoldWindow

    clock = SystemClock()
    src = DeterministicSource(4)
    sid = make_session(dd, clock, src, hi=1, lo=0, baseline=0, hold_bits=3, rate=20, feedback="delayed")
    c = SessionController(dd, sid, src, clock, test_mode=True)
    win = HoldWindow(c, clock, root=root)
    root.update()
    win.on_next()
    win.hold.event_generate("<ButtonPress-1>", x=5, y=5)
    assert pump(root, lambda: c.finished)
    assert "matches:" in win.status.cget("text")
    types = [r["type"] for r in read_log(dd.public_path(sid)).good_records]
    assert types[-4:] == ["hold", "reveal", "sitting_end", "session_end"]
