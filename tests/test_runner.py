import threading
import time

from antenna.clock import SystemClock
from antenna.runner import Runner
from antenna.store import read_log
from conftest import REALTIME_LATENESS_MS, REALTIME_RATE, DeterministicSource, controller, make_session


class Recorder:
    """A front end that records views and lets a test act from inside render."""

    def __init__(self, displayed=True):
        self.views = []
        self.displayed = displayed
        self.on_render = None
        self.cv = threading.Condition()

    def render(self, view, sync=False):
        with self.cv:
            self.views.append(view)
            self.cv.notify_all()
        if self.on_render:
            self.on_render(view)
        return self.displayed

    def wait_for(self, pred, timeout=5.0):
        end = time.monotonic() + timeout
        with self.cv:
            while not any(pred(v) for v in self.views):
                left = end - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"timed out; views: {[v.phase for v in self.views]}")
                self.cv.wait(left)
            return [v for v in self.views if pred(v)][-1]


def start(dd, **kw):
    clock = SystemClock()
    src = DeterministicSource(2)
    plan = dict(hi=1, lo=1, baseline=0, hold_bits=4, rate=REALTIME_RATE, max_lateness_ms=REALTIME_LATENESS_MS,
                prior=(100, 100))
    plan.update({k: kw.pop(k) for k in list(kw) if k in ("hi", "lo", "baseline", "hold_bits", "rate", "feedback")})
    sid = make_session(dd, clock, src, **plan)
    c = controller(dd, sid, src, clock)
    rec = Recorder(kw.pop("displayed", True))
    r = Runner(c, clock, rec.render, **kw)
    t = threading.Thread(target=r.run, daemon=True)
    return sid, c, r, rec, t


def records(dd, sid, rtype):
    return [x for x in read_log(dd.public_path(sid)).good_records if x["type"] == rtype]


def test_full_sitting_through_runner(dd):
    sid, c, r, rec, t = start(dd)
    t.start()
    rec.wait_for(lambda v: v.phase == "ready")
    for _ in range(2):
        r.post("next")
        armed = rec.wait_for(lambda v: v.phase == "armed" and v.seq > max((x.seq for x in rec.views if x.phase == "sealed"), default=0))
        r.post("press", "pointer", armed.seq)
        rec.wait_for(lambda v: v.phase in ("sealed",) and v.seq > armed.seq)
        r.post("release", "pointer", armed.seq)
    t.join(5)
    assert r.end_reason == "complete"
    assert len(records(dd, sid, "hold")) == 2 and records(dd, sid, "session_end")


def test_press_made_before_the_cue_cannot_start(dd):
    sid, c, r, rec, t = start(dd)
    t.start()
    ready = rec.wait_for(lambda v: v.phase == "ready")
    r.post("next")
    armed = rec.wait_for(lambda v: v.phase == "armed")
    r.post("press", "key", ready.seq)  # stamped with the old view
    time.sleep(0.15)
    assert c.state == "armed"
    r.post("release", "key", armed.seq)
    r.post("press", "key", armed.seq)
    rec.wait_for(lambda v: v.phase == "sealed")
    r.post("stop")
    t.join(5)
    assert records(dd, sid, "hold")[0]["input"] == "key"


def test_release_queued_with_press_wins_before_bit_0(dd):
    sid, c, r, rec, t = start(dd)

    def on_render(view):  # runs on the runner thread: both events are queued before the next drain
        if view.phase == "armed":
            r.post("press", "pointer", view.seq)
            r.post("release", "pointer", view.seq)

    rec.on_render = on_render
    t.start()
    rec.wait_for(lambda v: v.phase == "ready")
    r.post("next")
    rec.wait_for(lambda v: v.phase == "sealed")
    rec.on_render = None
    r.post("stop")
    t.join(5)
    ab = records(dd, sid, "aborted")[0]
    assert ab["reason"] == "release" and ab["n_bits"] == 0


def test_silence_during_a_hold_ends_the_sitting(dd):
    sid, c, r, rec, t = start(dd, hold_bits=200, liveness_s=0.2)
    t.start()
    rec.wait_for(lambda v: v.phase == "ready")
    r.post("next")
    armed = rec.wait_for(lambda v: v.phase == "armed")
    r.post("press", "pointer", armed.seq)
    t.join(5)  # no further events: liveness expires
    assert r.end_reason == "window_closed"
    assert records(dd, sid, "aborted")[0]["reason"] == "window_closed"


def test_between_slots_silence_is_fine(dd):
    sid, c, r, rec, t = start(dd, liveness_s=0.1)
    t.start()
    rec.wait_for(lambda v: v.phase == "ready")
    time.sleep(0.4)
    assert not r.done
    r.post("stop")
    t.join(5)
    assert r.end_reason == "user_stop"


def test_overflow_and_interrupt_close(dd):
    sid, c, r, rec, t = start(dd)
    r.overflow = True
    t.start()
    t.join(5)
    assert r.end_reason == "window_closed"
    sid2, c2, r2, rec2, t2 = start(dd)
    t2.start()
    rec2.wait_for(lambda v: v.phase == "ready")
    r2.interrupted = True
    t2.join(5)
    assert r2.end_reason == "window_closed"


def test_delayed_feedback_delivery_attempt_is_audited(dd):
    sid, c, r, rec, t = start(dd, hi=1, lo=0, feedback="delayed", displayed=False)
    t.start()
    rec.wait_for(lambda v: v.phase == "ready")
    r.post("next")
    armed = rec.wait_for(lambda v: v.phase == "armed")
    r.post("press", "pointer", armed.seq)
    t.join(5)
    assert r.end_reason == "complete"
    assert records(dd, sid, "hold") and records(dd, sid, "reveal")


def test_displayed_delayed_feedback_records_reveal(dd):
    sid, c, r, rec, t = start(dd, hi=1, lo=0, feedback="delayed")
    t.start()
    rec.wait_for(lambda v: v.phase == "ready")
    r.post("next")
    armed = rec.wait_for(lambda v: v.phase == "armed")
    r.post("press", "pointer", armed.seq)
    t.join(5)
    sealed = [v for v in rec.views if v.phase == "sealed"][0]
    assert "matches" in sealed.status
    assert len(records(dd, sid, "reveal")) == 1


def test_views_never_carry_bits_or_scores_without_feedback(dd):
    sid, c, r, rec, t = start(dd)
    t.start()
    rec.wait_for(lambda v: v.phase == "ready")
    for _ in range(2):
        r.post("next")
        armed = rec.wait_for(lambda v: v.phase == "armed" and v.seq > max((x.seq for x in rec.views if x.phase == "sealed"), default=0))
        r.post("press", "pointer", armed.seq)
        rec.wait_for(lambda v: v.phase == "sealed" and v.seq > armed.seq)
        r.post("release", "pointer", armed.seq)
    t.join(5)
    for v in rec.views:
        text = " ".join([v.word, v.sub, v.status, v.hint, v.count])
        assert "match" not in text and not any(ch in "01" for ch in v.word)
