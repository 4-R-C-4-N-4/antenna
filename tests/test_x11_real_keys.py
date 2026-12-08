"""Real X11 key events via XTest: holding Space long enough to trigger the X
server's auto-repeat must not abort a hold, and a real early release must.

Skipped unless running on X11 (e.g. xvfb-run) with libXtst available.
"""

import ctypes
import ctypes.util
import time

import pytest

from antenna.clock import SystemClock
from antenna.store import read_log
from conftest import DeterministicSource, make_session

tk = pytest.importorskip("tkinter")


def _xtst():
    x11 = ctypes.util.find_library("X11")
    xtst = ctypes.util.find_library("Xtst")
    if not x11 or not xtst:
        return None
    X11 = ctypes.CDLL(x11)
    Xtst = ctypes.CDLL(xtst)
    X11.XOpenDisplay.restype = ctypes.c_void_p
    X11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    X11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    X11.XKeysymToKeycode.restype = ctypes.c_ubyte
    X11.XFlush.argtypes = [ctypes.c_void_p]
    Xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    return X11, Xtst


@pytest.fixture
def x11_root():
    try:
        r = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    if r.tk.call("tk", "windowingsystem") != "x11":
        r.destroy()
        pytest.skip("not X11")
    libs = _xtst()
    if libs is None:
        r.destroy()
        pytest.skip("libXtst not available")
    yield r, libs
    try:
        r.destroy()
    except tk.TclError:
        pass


def pump(root, seconds=None, until=None, timeout=5.0):
    end = time.monotonic() + (seconds if seconds is not None else timeout)
    while time.monotonic() < end:
        root.update()
        if until is not None and until():
            return True
        time.sleep(0.002)
    return until() if until is not None else True


def test_real_space_autorepeat_and_release(dd, x11_root):
    from antenna.engine import SessionController
    from antenna.ui_hold import HoldWindow

    root, (X11, Xtst) = x11_root
    disp = X11.XOpenDisplay(None)
    space = X11.XKeysymToKeycode(disp, 0x20)

    def key(down: bool):
        Xtst.XTestFakeKeyEvent(disp, space, 1 if down else 0, 0)
        X11.XFlush(disp)

    clock = SystemClock()
    src = DeterministicSource(5)
    # 40 bits at 20/s = 2 s, longer than the X server's auto-repeat delay
    sid = make_session(dd, clock, src, hi=1, lo=1, baseline=0, hold_bits=40, rate=20)
    c = SessionController(dd, sid, src, clock, test_mode=True)
    win = HoldWindow(c, clock, root=root)
    root.deiconify()
    root.focus_force()
    pump(root, seconds=0.3)

    seen = {"release": 0, "press": 0}
    events: list[tuple[str, int]] = []

    def note(kind, e):
        seen[kind] += 1
        events.append((kind, e.time))

    root.bind("<KeyRelease-space>", lambda e: note("release", e), add="+")
    root.bind("<KeyPress-space>", lambda e: note("press", e), add="+")

    win.on_next()
    pump(root, seconds=0.1)
    key(True)
    done = pump(root, until=lambda: c.machine is None, timeout=4.0)
    key(False)
    pump(root, seconds=0.1)
    assert done
    # while the key was still down: at least one release immediately followed by a press
    # carrying the same X event time (the auto-repeat signature the filter relies on)
    pairs = [
        (a, b) for a, b in zip(events, events[1:]) if a[0] == "release" and b[0] == "press" and a[1] == b[1]
    ]
    assert pairs, f"no equal-time X11 auto-repeat pair observed: {events[:6]}"
    recs = read_log(dd.public_path(sid)).good_records
    holds = [r for r in recs if r["type"] == "hold"]
    aborted = [r for r in recs if r["type"] == "aborted"]
    assert len(holds) == 1 and not aborted, (seen, aborted)
    assert holds[0]["input"] == "space"
    print(f"auto-repeat events while held: {seen}")

    # a real early release aborts
    win.on_next()
    pump(root, seconds=0.1)
    key(True)
    pump(root, seconds=0.5)
    key(False)
    pump(root, until=lambda: c.machine is None, timeout=2.0)
    recs = read_log(dd.public_path(sid)).good_records
    ab = [r for r in recs if r["type"] == "aborted"]
    assert len(ab) == 1 and ab[0]["reason"] == "release"
