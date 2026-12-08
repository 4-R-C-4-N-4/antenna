import pytest

from antenna.engine import ARMED, SAMPLING, EngineError, SessionController
from antenna.sources import OsEntropySource
from antenna.store import read_log
from antenna.verify import verify_session
from conftest import DeterministicSource, complete_hold, controller, make_session

MS = 1_000_000


def setup(dd, clock, **kw):
    src = DeterministicSource(7)
    kw.setdefault("hold_bits", 4)
    sid = make_session(dd, clock, src, **kw)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    return sid, c


def records(dd, sid, rtype=None):
    recs = read_log(dd.public_path(sid)).good_records
    return [r for r in recs if rtype is None or r["type"] == rtype]


def step_to_next(c, clock, extra_ns=0):
    clock.set_ns(c.next_wakeup_ns() + extra_ns)
    return c.tick()


def run_to_end(c, clock, first=None):
    r = first
    while r is None:
        clock.set_ns(c.next_wakeup_ns())
        r = c.tick()
    return r


def test_no_bits_before_press(dd, clock):
    sid, c = setup(dd, clock)
    c.show_next()
    clock.advance_ms(10_000)
    assert c.tick() is None
    assert c.progress[0] == 0 and c.state == ARMED
    assert c.next_wakeup_ns() is None


def test_full_hold_exact_bits_and_schedule(dd, clock):
    sid, c = setup(dd, clock, hold_bits=5, rate=20)
    r = complete_hold(c, clock)
    assert r.completed
    hold = records(dd, sid, "hold")[0]
    assert hold["n_bits"] == 5 and len(hold["bits"]) == 5
    assert hold["offsets_us"] == [0, 50_000, 100_000, 150_000, 200_000]
    assert hold["max_lateness_us"] == 0


def test_shown_written_before_any_bits(dd, clock):
    sid, c = setup(dd, clock)
    complete_hold(c, clock)
    types = [r["type"] for r in records(dd, sid)]
    assert types.index("shown") < types.index("hold")


def test_press_reads_nothing_until_tick(dd, clock):
    sid, c = setup(dd, clock)
    c.show_next()
    assert c.press("pointer") is None
    assert c.progress[0] == 0 and c.state == SAMPLING
    assert c.next_wakeup_ns() == clock.monotonic_ns()  # bit 0 is due at t0
    c.tick()
    assert c.progress[0] == 1


def test_release_queued_with_press_aborts_with_zero_bits(dd, clock):
    # the runner processes every queued event before reading: press then release
    sid, c = setup(dd, clock)
    c.show_next()
    c.press("key")
    r = c.release("key")
    assert r is not None and r.reason == "release"
    ab = records(dd, sid, "aborted")[0]
    assert ab["n_bits"] == 0 and ab["bits"] == "" and ab["ui"] == "web"


def test_early_release_aborts_with_partial_bits(dd, clock):
    sid, c = setup(dd, clock, hold_bits=10)
    c.show_next()
    c.press("pointer")
    c.tick()
    step_to_next(c, clock)
    step_to_next(c, clock)
    r = c.release("pointer")
    assert r is not None and not r.completed and r.reason == "release"
    ab = records(dd, sid, "aborted")[0]
    assert ab["n_bits"] == 3 and len(ab["bits"]) == 3 and ab["input"] == "pointer"
    assert c.next_slot == 1  # slot consumed
    assert verify_session(dd, sid).ok


def test_release_before_last_read_aborts_after_is_ignored(dd, clock):
    sid, c = setup(dd, clock, hold_bits=3)
    c.show_next()
    c.press("pointer")
    c.tick()  # bit 0
    step_to_next(c, clock)  # bit 1
    clock.set_ns(c.next_wakeup_ns() - 1)  # just before the last deadline
    r = c.release("pointer")
    assert r is not None and r.reason == "release"
    assert records(dd, sid, "aborted")[0]["n_bits"] == 2
    clock.advance_ms(500)
    c.show_next()
    r = run_to_end(c, clock, c.press("pointer"))
    assert r.completed
    assert c.release("pointer") is None
    assert len(records(dd, sid, "hold")) == 1


def test_full_hold_with_key(dd, clock):
    sid, c = setup(dd, clock, hold_bits=4)
    c.show_next()
    r = run_to_end(c, clock, c.press("key"))
    assert r.completed
    h = records(dd, sid, "hold")[0]
    assert h["input"] == "key" and h["ui"] == "web"


def test_quick_release_and_repress_aborts(dd, clock):
    sid, c = setup(dd, clock, hold_bits=4)
    c.show_next()
    c.press("key")
    c.tick()
    clock.advance_ms(5)
    r = c.release("key")
    assert r is not None and r.reason == "release"
    assert c.press("key") is None and c.machine is None


def test_holding_past_completion_starts_nothing(dd, clock):
    sid, c = setup(dd, clock, hold_bits=2)
    c.show_next()
    r = run_to_end(c, clock, c.press("key"))
    assert r.completed
    clock.advance_ms(2000)
    assert c.tick() is None and c.machine is None
    c.show_next()
    c.press("key")  # the key is still down: a duplicate press cannot start a hold
    assert c.state == ARMED
    c.release("key")
    c.press("key")
    assert c.state == SAMPLING


def test_after_focus_loss_key_needs_release_pointer_does_not(dd, clock):
    sid, c = setup(dd, clock, hold_bits=2)
    complete_hold(c, clock)
    c.focus_out()  # between slots
    c.show_next()
    c.press("key")
    assert c.state == ARMED
    c.release("key")
    c.press("key")
    assert c.state == SAMPLING
    run_to_end(c, clock)
    c.release("key")
    c.focus_out()
    c.show_next()
    c.press("pointer")  # pointers do not auto-repeat: a pointer press is fresh
    assert c.state == SAMPLING


def test_press_before_cue_cannot_start(dd, clock):
    sid, c = setup(dd, clock, hold_bits=2)
    c.show_next()
    c.press("key", can_start=False)
    assert c.state == ARMED
    c.press("key")  # still down: ignored
    assert c.state == ARMED
    c.release("key")
    c.press("key")
    assert c.state == SAMPLING


def test_focus_loss_aborts(dd, clock):
    sid, c = setup(dd, clock, hold_bits=5)
    c.show_next()
    c.press("pointer")
    r = c.focus_out()
    assert r.reason == "focus_lost"
    c.show_next()
    r = c.focus_out()  # while armed
    assert r.reason == "focus_lost"
    ab = records(dd, sid, "aborted")
    assert ab[1]["n_bits"] == 0 and ab[1]["started_at"] is None


def test_close_aborts_and_ends_sitting(dd, clock):
    sid, c = setup(dd, clock, hold_bits=5)
    c.show_next()
    c.press("pointer")
    c.stop("window_closed")
    ab = records(dd, sid, "aborted")[0]
    assert ab["reason"] == "window_closed"
    se = records(dd, sid, "sitting_end")[0]
    assert se["reason"] == "window_closed"
    assert verify_session(dd, sid).clean


def test_lateness_over_limit_aborts_with_timing(dd, clock):
    sid, c = setup(dd, clock, hold_bits=5, rate=20)
    c.show_next()
    c.press("pointer")
    c.tick()
    r = step_to_next(c, clock, extra_ns=41 * MS)
    assert r is not None and r.reason == "timing"
    assert records(dd, sid, "aborted")[0]["n_bits"] == 2  # the late bit is kept


def test_late_final_read_is_timing_abort_with_all_bits(dd, clock):
    sid, c = setup(dd, clock, hold_bits=2, rate=20)
    c.show_next()
    c.press("pointer")
    c.tick()
    r = step_to_next(c, clock, extra_ns=45 * MS)
    assert r.reason == "timing"
    assert records(dd, sid, "aborted")[0]["n_bits"] == 2
    assert verify_session(dd, sid).ok


def test_second_input_ignored_while_held(dd, clock):
    sid, c = setup(dd, clock, hold_bits=3)
    c.show_next()
    c.press("pointer")
    c.press("key")
    c.release("key")
    assert c.state == SAMPLING
    r = run_to_end(c, clock)
    assert r.completed and records(dd, sid, "hold")[0]["input"] == "pointer"


def test_unknown_input_rejected(dd, clock):
    sid, c = setup(dd, clock)
    with pytest.raises(EngineError):
        c.press("mouse")


def test_stale_tick_and_no_machine(dd, clock):
    sid, c = setup(dd, clock)
    assert c.tick() is None
    complete_hold(c, clock)
    assert c.tick() is None


def test_session_end_after_last_slot(dd, clock):
    sid, c = setup(dd, clock, hi=1, lo=1, baseline=1, hold_bits=2)
    for _ in range(3):
        complete_hold(c, clock)
    assert c.finished
    types = [r["type"] for r in records(dd, sid)]
    assert types[-2:] == ["sitting_end", "session_end"]
    assert records(dd, sid, "sitting_end")[-1]["reason"] == "session_complete"
    end = records(dd, sid, "session_end")[0]
    assert end["completed"] == 3 and end["aborted"] == 0
    assert verify_session(dd, sid).clean
    with pytest.raises(EngineError):
        c.start_sitting()


def test_resume_in_second_sitting(dd, clock):
    src = DeterministicSource(3)
    sid = make_session(dd, clock, src, hi=1, lo=1, baseline=0, hold_bits=2)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    c2 = controller(dd, sid, src, clock)
    assert c2.next_slot == 1
    c2.start_sitting()
    complete_hold(c2, clock)
    assert c2.finished
    starts = records(dd, sid, "sitting_start")
    assert [s["sitting"] for s in starts] == [1, 2] and starts[1]["next_slot"] == 1
    assert verify_session(dd, sid).clean


def test_non_experimental_source_refused(dd, clock):
    src = DeterministicSource(0)
    sid = make_session(dd, clock, src)
    with pytest.raises(EngineError):
        SessionController(dd, sid, src, clock)


def test_runtime_source_must_match_plan(dd, clock):
    src = DeterministicSource(0)
    sid = make_session(dd, clock, src)
    with pytest.raises(EngineError):
        SessionController(dd, sid, OsEntropySource(), clock)


def test_delayed_feedback_reveal(dd, clock):
    sid, c = setup(dd, clock, hi=1, lo=0, baseline=1, hold_bits=4, feedback="delayed")
    results = [complete_hold(c, clock) for _ in range(2)]
    target = [r for r in results if r.feedback_matches is not None]
    assert len(target) == 1 and target[0].feedback_n == 4
    assert sum(1 for r in results if r.feedback_matches is None) == 1  # baseline: no feedback
    assert len(records(dd, sid, "reveal")) == 1
    assert verify_session(dd, sid).clean


def test_final_slot_delayed_feedback_revealed_before_session_end(dd, clock):
    sid, c = setup(dd, clock, hi=1, lo=0, baseline=0, hold_bits=3, feedback="delayed")
    c.show_next()
    r = run_to_end(c, clock, c.press("pointer"))
    assert r.last and r.feedback_matches is not None
    assert not c.finished and not records(dd, sid, "session_end")  # waits for display
    c.after_display(r)
    types = [x["type"] for x in records(dd, sid)]
    assert types[-4:] == ["hold", "reveal", "sitting_end", "session_end"]
    assert c.finished and verify_session(dd, sid).clean


def test_stop_after_undisplayed_final_slot_still_finalizes(dd, clock):
    sid, c = setup(dd, clock, hi=1, lo=0, baseline=0, hold_bits=2)
    c.show_next()
    r = run_to_end(c, clock, c.press("pointer"))
    c.stop("window_closed")
    assert records(dd, sid, "session_end") and verify_session(dd, sid).clean


def test_write_failure_fails_closed_no_second_terminal_record(dd, clock, monkeypatch):
    from antenna.engine import EngineError

    sid, c = setup(dd, clock, hi=1, lo=1, baseline=0, hold_bits=2)
    c.show_next()
    c.press("pointer")
    c.tick()
    real = c.vault.append

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(c.vault, "append", boom)
    clock.set_ns(c.next_wakeup_ns())
    with pytest.raises(EngineError):
        c.tick()
    monkeypatch.setattr(c.vault, "append", real)
    for call in (lambda: c.release("pointer"), c.tick, lambda: c.press("key"), c.focus_out):
        with pytest.raises(EngineError):
            call()
    assert len(records(dd, sid, "hold")) == 1 and not records(dd, sid, "aborted")
    # recovery restores the missing score and closes the sitting
    from antenna.recovery import additive_recover

    additive_recover(dd, sid, clock)
    assert verify_session(dd, sid).clean


class SpySource:
    """Records how many records the public log had at each bit read."""

    name = "spy"
    generation = "spy"
    experimental = False

    def __init__(self, path):
        self.path = path
        self.at_read: list[int] = []

    def read_bits(self, n):
        self.at_read.append(len(read_log(self.path).good_records))
        return [1] * n


def test_shown_is_durable_before_the_first_read(dd, clock):
    probe = SpySource(None)
    sid = make_session(dd, clock, probe, hi=1, lo=0, baseline=0, hold_bits=2, session_id="SPY")
    probe.path = dd.public_path(sid)
    c = controller(dd, sid, probe, clock)
    c.start_sitting()
    c.show_next()
    n_before = len(read_log(probe.path).good_records)
    assert read_log(probe.path).good_records[-1]["type"] == "shown"
    run_to_end(c, clock, c.press("pointer"))
    assert probe.at_read[0] == n_before  # shown on disk before bit 0; no writes during the hold
    assert set(probe.at_read) == {n_before}


class SlowSource:
    name = "slow"
    generation = "slow"
    experimental = False

    def __init__(self, clock, ms):
        self.clock, self.ms = clock, ms

    def read_bits(self, n):
        self.clock.advance_ms(self.ms)
        return [0] * n


def test_acquisition_time_is_measured_after_the_read(dd, clock):
    src = SlowSource(clock, 45)  # slower than max_lateness_ms (40)
    sid = make_session(dd, clock, src, hi=1, lo=0, baseline=0, hold_bits=5, session_id="SLOW")
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    c.show_next()
    c.press("pointer")
    r = c.tick()
    assert r is not None and r.reason == "timing"
    ab = records(dd, sid, "aborted")[0]
    assert ab["offsets_us"] == [45_000] and ab["n_bits"] == 1
