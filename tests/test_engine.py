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


def test_early_mouse_release_aborts_with_partial_bits(dd, clock):
    sid, c = setup(dd, clock, hold_bits=10)
    c.show_next()
    c.mouse_press()
    step_to_next(c, clock)
    step_to_next(c, clock)
    r = c.mouse_release()
    assert r is not None and not r.completed and r.reason == "release"
    ab = records(dd, sid, "aborted")[0]
    assert ab["n_bits"] == 3 and len(ab["bits"]) == 3 and ab["input"] == "mouse"
    assert c.next_slot == 1  # slot consumed
    assert verify_session(dd, sid).ok


def test_release_before_last_read_aborts_after_is_ignored(dd, clock):
    sid, c = setup(dd, clock, hold_bits=3)
    c.show_next()
    c.mouse_press()
    step_to_next(c, clock)  # bit 1
    clock.set_ns(c.next_wakeup_ns() - 1)  # just before the last deadline
    r = c.mouse_release()
    assert r is not None and r.reason == "release"
    assert records(dd, sid, "aborted")[0]["n_bits"] == 2
    # next slot: release after the last read is ignored
    clock.advance_ms(500)
    c.show_next()
    c.mouse_press()
    step_to_next(c, clock)
    r = step_to_next(c, clock)
    assert r is not None and r.completed
    assert c.mouse_release() is None
    assert len(records(dd, sid, "hold")) == 1


def test_x11_autorepeat_pair_is_coalesced(dd, clock):
    sid, c = setup(dd, clock, hold_bits=4)
    c.show_next()
    c.space_press(1000)
    step_to_next(c, clock)
    clock.advance_ms(5)
    c.space_release(1030)
    c.space_press(1030)  # same X time: auto-repeat
    assert c.state == SAMPLING
    r = None
    while r is None:
        r = step_to_next(c, clock)
    assert r.completed and records(dd, sid, "hold")[0]["input"] == "space"


def test_genuine_quick_repress_aborts(dd, clock):
    sid, c = setup(dd, clock, hold_bits=4)
    c.show_next()
    c.space_press(1000)
    step_to_next(c, clock)
    clock.advance_ms(5)
    c.space_release(1030)
    clock.advance_ms(3)
    r = c.space_press(1033)  # different time: real release then new press
    assert r is not None and r.reason == "release"


def test_no_reads_while_release_pending(dd, clock):
    sid, c = setup(dd, clock, hold_bits=6, rate=20)
    c.show_next()
    c.space_press(1000)
    deadline = c.next_wakeup_ns()
    clock.set_ns(deadline - 10 * MS)
    c.space_release(1040)  # pending; settle 30 ms
    clock.set_ns(deadline + 5 * MS)
    c.tick()
    assert c.progress[0] == 1  # blocked: no read while pending
    c.space_press(1040)  # coalesced
    c.tick()
    assert c.progress[0] == 2  # deferred read now happens, 5 ms late (allowed)


def test_pending_release_across_last_deadline_then_accepted(dd, clock):
    sid, c = setup(dd, clock, hold_bits=2)
    c.show_next()
    c.space_press(1000)
    last = c.next_wakeup_ns()
    clock.set_ns(last - 1 * MS)
    c.space_release(1049)
    clock.set_ns(last + 1 * MS)
    assert c.tick() is None  # final read deferred
    clock.set_ns(last + 40 * MS)  # settle expired
    r = c.tick()
    assert r is not None and r.reason == "release"
    assert records(dd, sid, "aborted")[0]["n_bits"] == 1


def test_pending_release_across_last_deadline_coalesced_completes(dd, clock):
    sid, c = setup(dd, clock, hold_bits=2)
    c.show_next()
    c.space_press(1000)
    last = c.next_wakeup_ns()
    clock.set_ns(last - 1 * MS)
    c.space_release(1049)
    clock.set_ns(last + 2 * MS)
    c.space_press(1049)
    r = c.tick()
    assert r is not None and r.completed


def test_holding_past_completion_starts_nothing(dd, clock):
    sid, c = setup(dd, clock, hold_bits=2)
    c.show_next()
    c.space_press(1000)
    r = step_to_next(c, clock)
    assert r.completed
    clock.advance_ms(2000)
    assert c.tick() is None and c.machine is None
    c.show_next()
    c.space_press(None)  # Windows/macOS repeat of the key still held
    assert c.state == ARMED
    c.space_release(5000)
    clock.advance_ms(40)
    c.tick()
    c.space_press(6000)
    assert c.state == SAMPLING


def test_after_focus_loss_space_needs_release(dd, clock):
    sid, c = setup(dd, clock, hold_bits=2)
    complete_hold(c, clock)
    c.focus_out()  # between slots
    c.show_next()
    c.space_press(7000)
    assert c.state == ARMED
    c.space_release(7100)
    clock.advance_ms(40)
    c.tick()
    c.space_press(7200)
    assert c.state == SAMPLING


def test_focus_loss_aborts(dd, clock):
    sid, c = setup(dd, clock, hold_bits=5)
    c.show_next()
    c.mouse_press()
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
    c.mouse_press()
    c.stop("window_closed")
    ab = records(dd, sid, "aborted")[0]
    assert ab["reason"] == "window_closed"
    se = records(dd, sid, "sitting_end")[0]
    assert se["reason"] == "window_closed"
    assert verify_session(dd, sid).clean


def test_lateness_over_limit_aborts_with_timing(dd, clock):
    sid, c = setup(dd, clock, hold_bits=5, rate=20)
    c.show_next()
    c.mouse_press()
    r = step_to_next(c, clock, extra_ns=41 * MS)
    assert r is not None and r.reason == "timing"
    ab = records(dd, sid, "aborted")[0]
    assert ab["n_bits"] == 2  # the late bit is kept


def test_late_final_read_is_timing_abort_with_all_bits(dd, clock):
    sid, c = setup(dd, clock, hold_bits=2, rate=20)
    c.show_next()
    c.mouse_press()
    r = step_to_next(c, clock, extra_ns=45 * MS)
    assert r.reason == "timing"
    assert records(dd, sid, "aborted")[0]["n_bits"] == 2
    assert verify_session(dd, sid).ok


def test_second_input_ignored_while_held(dd, clock):
    sid, c = setup(dd, clock, hold_bits=3)
    c.show_next()
    c.mouse_press()
    c.space_press(1)
    c.space_release(2)
    clock.advance_ms(40)
    c.tick()
    assert c.state == SAMPLING
    r = None
    while r is None:
        r = step_to_next(c, clock)
    assert r.completed and records(dd, sid, "hold")[0]["input"] == "mouse"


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
    r = c.mouse_press()
    while r is None:
        clock.set_ns(c.next_wakeup_ns())
        r = c.tick()
    assert r.last and r.feedback_matches is not None
    assert not c.finished and not records(dd, sid, "session_end")  # waits for display
    c.after_display(r)
    types = [x["type"] for x in records(dd, sid)]
    assert types[-4:] == ["hold", "reveal", "sitting_end", "session_end"]
    assert c.finished and verify_session(dd, sid).clean


def test_stop_after_undisplayed_final_slot_still_finalizes(dd, clock):
    sid, c = setup(dd, clock, hi=1, lo=0, baseline=0, hold_bits=2)
    c.show_next()
    r = c.mouse_press()
    while r is None:
        clock.set_ns(c.next_wakeup_ns())
        r = c.tick()
    c.stop("window_closed")
    assert records(dd, sid, "session_end") and verify_session(dd, sid).clean


def test_write_failure_fails_closed_no_second_terminal_record(dd, clock, monkeypatch):
    from antenna.engine import EngineError

    sid, c = setup(dd, clock, hi=1, lo=1, baseline=0, hold_bits=2)
    c.show_next()
    c.mouse_press()
    real = c.vault.append

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(c.vault, "append", boom)
    clock.set_ns(c.next_wakeup_ns())
    with pytest.raises(EngineError):
        c.tick()
    monkeypatch.setattr(c.vault, "append", real)
    for call in (c.mouse_release, c.tick, lambda: c.space_press(1), c.focus_out):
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
    r = c.mouse_press()
    while r is None:
        clock.set_ns(c.next_wakeup_ns())
        r = c.tick()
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
    r = c.mouse_press()
    assert r is not None and r.reason == "timing"
    ab = records(dd, sid, "aborted")[0]
    assert ab["offsets_us"] == [45_000] and ab["n_bits"] == 1
