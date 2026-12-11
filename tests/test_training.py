"""Training mode (spec section 24)."""

from __future__ import annotations

import json
import threading
import time

import pytest

from antenna import cli, home_core
from antenna.canonical import canonical, record_hash
from antenna.clock import FakeClock, SystemClock
from antenna.engine import EngineError
from antenna.runner import View
from antenna.sources import DeterministicSource
from antenna.store import DataDir, read_log
from antenna.training import (
    MAX_HOLD_BITS,
    TrainingController,
    TrainingRunner,
    read_training,
    training_ids,
    training_path,
    training_progress,
)
from conftest import REALTIME_LATENESS_MS, REALTIME_RATE


def make(dd, clock, seed=0, *, rate=20, lateness=40, max_hold_bits=MAX_HOLD_BITS, source=None):
    c = TrainingController(
        dd,
        source or DeterministicSource(seed),
        clock,
        bits_per_second=rate,
        max_lateness_ms=lateness,
        input_modes=["key", "pointer"],
        max_hold_bits=max_hold_bits,
        test_mode=True,
    )
    c.start_sitting()
    return c


def hold(c, clock, bits, inp="pointer", target=1):
    """Press, read ``bits`` bits on time, release. Returns the result."""
    c.set_target(target)
    assert c.press(inp) is None
    for _ in range(bits):
        clock.set_ns(c.next_wakeup_ns())
        r = c.tick()
        if r is not None:
            assert c.release(inp) is None  # the hold already ended; the input still goes up
            return r
    return c.release(inp)


def recs(dd, c, rtype=None):
    out = read_log(training_path(dd, c.tid)).good_records
    return [r for r in out if rtype is None or r["type"] == rtype]


# --- controller ---------------------------------------------------------------


def test_holds_of_any_length_record_every_bit(dd, clock):
    c = make(dd, clock)
    for n in (1, 7, 250):
        r = hold(c, clock, n)
        assert r.n == n and r.end == "release"
    c.stop("user_stop")
    holds = recs(dd, c, "training_hold")
    assert [h["n_bits"] for h in holds] == [1, 7, 250]
    for h in holds:
        ones = h["bits"].count("1")
        assert h["ones"] == ones and h["matches"] == ones and h["target"] == 1
    end = recs(dd, c, "training_end")[0]
    assert end["holds"] == 3 and end["bits"] == 258 and end["reason"] == "user_stop"
    log = read_training(dd, c.tid)
    assert log.valid and not log.warnings


def test_first_hold_needs_a_target_and_target_is_pinned_at_press(dd, clock):
    c = make(dd, clock)
    assert c.press("key") is None and c.machine is None  # no target yet
    c.release("key")
    c.set_target(0)
    c.press("key")
    clock.set_ns(c.next_wakeup_ns())
    c.tick()
    assert c.set_target(1) is False  # ignored while sampling
    r = c.release("key")
    assert r.target == 0
    assert recs(dd, c, "training_hold")[0]["target"] == 0


def test_lo_matches_count_zeros(dd, clock):
    c = make(dd, clock, seed=3)
    r = hold(c, clock, 40, target=0)
    h = recs(dd, c, "training_hold")[0]
    assert h["matches"] == 40 - h["ones"] == r.matches


def test_zero_bit_hold_writes_nothing(dd, clock):
    c = make(dd, clock)
    c.set_target(1)
    c.press("key")
    r = c.release("key")  # released before bit 0 was read
    assert r is not None and r.seq is None and r.n == 0
    assert recs(dd, c, "training_hold") == []


def test_no_write_while_sampling(dd, clock, monkeypatch):
    c = make(dd, clock)
    c.set_target(1)
    c.press("pointer")
    writes = []
    real = c.log.append
    monkeypatch.setattr(c.log, "append", lambda *a, **k: writes.append(a) or real(*a, **k))
    for _ in range(30):
        clock.set_ns(c.next_wakeup_ns())
        assert c.tick() is None
    assert writes == []
    c.release("pointer")
    assert len(writes) == 1


def test_limit_and_late_final_bit(dd, clock):
    c = make(dd, clock, max_hold_bits=5)
    r = hold(c, clock, 10)
    assert r.end == "limit" and r.n == 5
    c.set_target(1)
    c.press("pointer")
    for i in range(5):
        clock.set_ns(c.next_wakeup_ns() + (10**9 if i == 4 else 0))  # the final bit is late
        r = c.tick()
    assert r.end == "timing" and r.n == 5
    assert [h["end"] for h in recs(dd, c, "training_hold")] == ["limit", "timing"]


def test_stop_and_close_during_a_hold_seal_it_first(dd, clock):
    for reason in ("user_stop", "window_closed"):
        c = make(dd, clock, seed=1)
        c.set_target(1)
        c.press("key")
        for _ in range(9):
            clock.set_ns(c.next_wakeup_ns())
            c.tick()
        r = c.stop(reason)
        assert r.end == reason and r.n == 9 and r.sitting_over
        types = [x["type"] for x in recs(dd, c)]
        assert types[-2:] == ["training_hold", "training_end"]
        assert recs(dd, c, "training_end")[0]["reason"] == reason
        clock.advance_ms(2000)


def test_source_error_keeps_earlier_bits_then_ends_failed(dd, clock):
    class Flaky(DeterministicSource):
        calls = 0

        def read_bits(self, n):
            self.calls += 1
            if self.calls == 6:
                raise OSError("entropy failed")
            return super().read_bits(n)

    c = make(dd, clock, source=Flaky(0))
    c.set_target(1)
    c.press("key")
    r = None
    while r is None:
        clock.set_ns(c.next_wakeup_ns())
        r = c.tick()
    assert r.end == "source_error" and r.n == 5 and r.sitting_over
    assert recs(dd, c, "training_hold")[0]["n_bits"] == 5
    assert recs(dd, c, "training_end")[0]["reason"] == "failed"


def test_marks_latest_hold_once_with_valid_note(dd, clock):
    c = make(dd, clock)
    hold(c, clock, 3)
    second = hold(c, clock, 3)
    first_seq = recs(dd, c, "training_hold")[0]["seq"]
    assert c.mark(first_seq, "old") is False  # not the latest
    assert c.mark(second.seq, "x" * 201) is False
    assert c.mark(second.seq, "\ud800") is False  # cannot be encoded
    assert c.mark(second.seq, "warm <b>chest</b>") is True
    assert c.mark(second.seq, "again") is False
    marks = recs(dd, c, "mark")
    assert len(marks) == 1 and marks[0]["hold"] == second.seq and marks[0]["note"] == "warm <b>chest</b>"
    assert c.last["note"] == "warm <b>chest</b>"


def test_mark_during_hold_and_target_change_during_hold_are_ignored(dd, clock):
    c = make(dd, clock)
    first = hold(c, clock, 3)
    c.press("pointer")
    clock.set_ns(c.next_wakeup_ns())
    c.tick()
    assert c.mark(first.seq, "") is False
    assert c.set_target(0) is False
    c.release("pointer")
    assert recs(dd, c, "mark") == []


def test_failed_append_stops_all_writes(dd, clock, monkeypatch):
    c = make(dd, clock)
    c.set_target(1)
    c.press("pointer")
    clock.set_ns(c.next_wakeup_ns())
    c.tick()

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(c.log, "append", broken)
    with pytest.raises(EngineError):
        c.release("pointer")
    assert c.failed is not None
    assert c.stop("user_stop") is None
    monkeypatch.undo()
    assert [r["type"] for r in recs(dd, c)] == ["training_start"]


def test_ids_are_created_exclusively(dd, clock, monkeypatch):
    import antenna.training as training_mod

    ids = iter(["20261209-150000-aaaa", "20261209-150000-aaaa", "20261209-150000-bbbb"])
    monkeypatch.setattr(training_mod, "new_session_id", lambda _clock: next(ids))
    a = make(dd, clock)
    b = make(dd, clock)
    assert (a.tid, b.tid) == ("20261209-150000-aaaa", "20261209-150000-bbbb")
    assert recs(dd, a)[0]["type"] == "training_start"


# --- reader -------------------------------------------------------------------


def _rewrite(dd, tid, records):
    out = b""
    prev = "0" * 64
    for i, r in enumerate(records):
        r = dict(r, seq=i, prev_hash=prev)
        r.pop("hash", None)
        r["hash"] = record_hash(r)
        prev = r["hash"]
        out += canonical(r) + b"\n"
    training_path(dd, tid).write_bytes(out)


def _finished_log(dd, clock):
    c = make(dd, clock, seed=5)
    hold(c, clock, 10)
    hold(c, clock, 10, target=0)
    c.stop("user_stop")
    return c.tid, recs(dd, c)


@pytest.mark.parametrize("mutate", [
    lambda rs: rs[1].update(n_bits=rs[1]["n_bits"] + 1),
    lambda rs: rs[1].update(ones=rs[1]["ones"] + 1),
    lambda rs: rs[1].update(matches=rs[1]["matches"] + 1),
    lambda rs: rs[1].update(offsets_us=list(reversed(rs[1]["offsets_us"]))),
    lambda rs: rs[1].update(end="slept"),
    lambda rs: rs[1].update(target=2),
    lambda rs: rs[2].update(bits=rs[2]["bits"] + "1"),
    lambda rs: rs.insert(1, dict(rs[0])),
])
def test_reader_rejects_bad_records_before_the_last(dd, clock, mutate):
    tid, rs = _finished_log(dd, clock)
    mutate(rs)
    _rewrite(dd, tid, rs)
    log = read_training(dd, tid)
    assert not log.valid and log.error


def test_reader_rejects_mark_of_unknown_hold_and_wrong_end_totals(dd, clock):
    tid, rs = _finished_log(dd, clock)
    end = rs.pop()
    rs.append({**rs[1], "type": "mark", "hold": 99, "note": ""})
    for k in ("target", "input", "started_at", "ended_at", "end", "n_bits", "bits", "offsets_us",
              "max_lateness_us", "ones", "matches"):
        rs[-1].pop(k)
    rs.append(end)
    _rewrite(dd, tid, rs)
    assert not read_training(dd, tid).valid
    tid, rs = _finished_log(dd, clock)
    rs[-1]["bits"] += 1
    rs.append(dict(rs[-1]))  # keep a bad end away from the last line
    _rewrite(dd, tid, rs)
    assert not read_training(dd, tid).valid


def test_reader_warnings_keep_the_prefix(dd, clock):
    tid, rs = _finished_log(dd, clock)
    path = training_path(dd, tid)
    data = path.read_bytes()
    lines = data.split(b"\n")[:-1]
    # ended without close
    path.write_bytes(b"\n".join(lines[:-1]) + b"\n")
    log = read_training(dd, tid)
    assert log.valid and log.warnings == ["ended without close"] and len(log.holds) == 2
    # torn tail
    path.write_bytes(b"\n".join(lines[:-1]) + b"\n" + lines[-1][:20])
    log = read_training(dd, tid)
    assert log.valid and "torn tail" in log.warnings and len(log.holds) == 2
    # damaged last record: a newline-terminated partial hold after a durable one
    path.write_bytes(b"\n".join(lines[:2]) + b"\n" + lines[2][:30] + b"\n")
    log = read_training(dd, tid)
    assert log.valid and "damaged last record" in log.warnings and len(log.holds) == 1
    data = training_progress(dd)
    assert data["sittings"][0]["bits"] == 10
    # empty
    path.write_bytes(b"")
    log = read_training(dd, tid)
    assert log.valid and log.warnings == ["empty"]


# --- progress -----------------------------------------------------------------


def test_progress_pools_every_hold_once_and_marks_change_nothing(dd, clock):
    c = make(dd, clock, seed=9)
    a = hold(c, clock, 30, target=1)
    b = hold(c, clock, 50, target=0)
    before = training_progress(dd)
    c.mark(b.seq, "felt it")
    c.stop("user_stop")
    after = training_progress(dd)
    assert before["totals"] == after["totals"]
    tot = after["totals"]
    assert tot["bits"] == 80 and tot["matches"] == a.matches + b.matches
    assert tot["hi_bits"] == 30 and tot["lo_bits"] == 50
    assert tot["hi"] == a.matches / 30 and tot["lo"] == b.matches / 50
    assert [m["note"] for m in after["marks"]] == ["felt it"]
    (m,) = after["marks"]
    assert m["target"] == "LO" and m["n"] == 50 and m["share"] == b.matches / 50
    assert set(m) == {"id", "at", "target", "n", "share", "note"}  # a listing, no aggregate


def test_training_stays_out_of_sessions_and_measured_totals(dd, clock, capsys):
    c = make(dd, clock)
    hold(c, clock, 20)
    c.stop("user_stop")
    assert dd.session_ids() == [] and home_core._all_ids(dd) == []
    report = home_core.progress_report(dd)
    assert report["sessions"] == [] and report["totals"]["measured"] is None
    assert report["training"]["totals"]["bits"] == 20
    assert cli.main(["--data-dir", str(dd.root), "list"]) == 0
    assert c.tid not in capsys.readouterr().out
    assert cli.main(["--data-dir", str(dd.root), "progress"]) == 0
    out = capsys.readouterr().out
    assert "Training (live feedback" in out and "All training:" in out
    assert cli.main(["--data-dir", str(dd.root), "verify-log"]) == 0
    assert f"training {c.tid}: ok" in capsys.readouterr().out


def test_verify_log_fails_on_an_invalid_training_log(dd, clock, capsys):
    tid, rs = _finished_log(dd, clock)
    rs[1]["ones"] += 1
    _rewrite(dd, tid, rs)
    assert cli.main(["--data-dir", str(dd.root), "verify-log"]) == cli.EXIT_VERIFY
    assert f"training {tid}: FAIL" in capsys.readouterr().out


# --- runner ---------------------------------------------------------------------


class Recorder:
    def __init__(self):
        self.views = []
        self.cv = threading.Condition()

    def render(self, view, sync=False):
        with self.cv:
            self.views.append(view)
            self.cv.notify_all()
        return True

    def wait_for(self, pred, timeout=5.0):
        end = time.monotonic() + timeout
        with self.cv:
            while True:
                hits = [v for v in self.views if pred(v)]
                if hits:
                    return hits[-1]
                left = end - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"timed out; views: {[v.phase for v in self.views]}")
                self.cv.wait(left)


def run_training(dd, max_hold_bits=MAX_HOLD_BITS, **kw):
    clock = SystemClock()
    c = TrainingController(dd, DeterministicSource(4), clock, bits_per_second=REALTIME_RATE,
                           max_lateness_ms=REALTIME_LATENESS_MS, input_modes=["key", "pointer"],
                           max_hold_bits=max_hold_bits, test_mode=True)
    rec = Recorder()
    r = TrainingRunner(c, clock, rec.render, **kw)
    t = threading.Thread(target=r.run, daemon=True)
    t.start()
    return c, r, rec, t


def test_runner_streams_raw_tally_per_bit_and_rearms(dd):
    c, r, rec, t = run_training(dd)
    armed = rec.wait_for(lambda v: v.phase == "armed")
    assert armed.target == "" and armed.last is None
    r.post("target", 1, armed.seq)
    armed = rec.wait_for(lambda v: v.phase == "armed" and v.target == "HI")
    r.post("press", "pointer", armed.seq)
    rec.wait_for(lambda v: v.phase == "holding" and v.n >= 6)
    r.post("release", "pointer", armed.seq)
    rearmed = rec.wait_for(lambda v: v.phase == "armed" and v.last is not None)
    assert rearmed.seq > armed.seq and rearmed.target == "HI"
    r.post("stop")
    t.join(5)
    h = recs(dd, c, "training_hold")[0]
    holding = [v for v in rec.views if v.phase == "holding" and v.n > 0]
    assert [v.n for v in holding] == list(range(1, h["n_bits"] + 1))  # one view per bit, final bit included
    for v in holding:
        bits = h["bits"][: v.n]
        assert v.walk == bits.count("1") - bits.count("0")
    final = max(i for i, v in enumerate(rec.views) if v.phase == "holding")
    assert rec.views.index(rearmed) > final
    assert rearmed.last["seq"] == h["seq"] and rearmed.sitting["bits"] == h["n_bits"]


def test_runner_stale_press_starts_nothing_and_mark_flows_through(dd):
    c, r, rec, t = run_training(dd)
    first = rec.wait_for(lambda v: v.phase == "armed")
    r.post("target", 0, first.seq)
    armed = rec.wait_for(lambda v: v.phase == "armed" and v.target == "LO")
    r.post("press", "key", first.seq)  # stamped with the view before the target choice
    time.sleep(0.2)
    assert c.state is None
    r.post("release", "key", armed.seq)
    r.post("press", "key", armed.seq)
    rec.wait_for(lambda v: v.phase == "holding" and v.n >= 3)
    r.post("release", "key", armed.seq)
    after = rec.wait_for(lambda v: v.phase == "armed" and v.last is not None)
    r.post("mark", (after.last["seq"], "steady"), after.seq)
    marked = rec.wait_for(lambda v: v.phase == "armed" and v.last is not None and v.last["note"] == "steady")
    assert marked.seq > after.seq
    r.post("stop")
    t.join(5)
    assert recs(dd, c, "mark")[0]["note"] == "steady"
    assert recs(dd, c, "training_end")[0]["reason"] == "user_stop"


def test_measured_views_still_carry_no_tallies():
    assert not {"walk", "n", "bits", "matches"} & set(View("holding").as_dict())


# --- web validation -------------------------------------------------------------


def test_training_payload_validation():
    from antenna.web import _training_payload

    assert _training_payload("target", {"n": 1, "kind": "target", "input": None, "seq": 1, "target": 1}) == (True, 1)
    for bad in (2, "1", True, None):
        assert _training_payload("target", {"target": bad})[0] is False
    ok = {"n": 1, "kind": "mark", "input": None, "seq": 1, "hold": 3, "note": "é" * 200}
    assert _training_payload("mark", ok) == (True, (3, "é" * 200))
    assert _training_payload("mark", {**ok, "note": "x" * 201})[0] is False
    assert _training_payload("mark", {**ok, "note": "\ud800"})[0] is False
    assert _training_payload("mark", {**ok, "hold": -1})[0] is False
    assert _training_payload("mark", {**ok, "extra": 1})[0] is False
    assert _training_payload("next", {"n": 1})[0] is False


def test_training_page_renders_notes_as_text_only():
    from antenna.web import page_bytes

    html = page_bytes("training.html").decode()
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html
    assert not __import__("re").search(r"(src|href)\s*=", html)


def test_runner_sends_the_bit_that_ended_the_hold_before_rearming(dd):
    c, r, rec, t = run_training(dd, max_hold_bits=4)
    armed = rec.wait_for(lambda v: v.phase == "armed")
    r.post("target", 1, armed.seq)
    armed = rec.wait_for(lambda v: v.phase == "armed" and v.target == "HI")
    r.post("press", "key", armed.seq)
    rearmed = rec.wait_for(lambda v: v.phase == "armed" and v.last is not None)
    holding = [v for v in rec.views if v.phase == "holding" and v.n > 0]
    assert [v.n for v in holding] == [1, 2, 3, 4]
    assert rec.views.index(holding[-1]) < rec.views.index(rearmed)
    assert rearmed.last["end"] == "limit"
    r.post("release", "key", rearmed.seq)
    r.post("stop")
    t.join(5)


def test_closing_the_page_mid_hold_writes_the_hold_then_ends(dd):
    c, r, rec, t = run_training(dd)
    armed = rec.wait_for(lambda v: v.phase == "armed")
    r.post("target", 0, armed.seq)
    armed = rec.wait_for(lambda v: v.phase == "armed" and v.target == "LO")
    r.post("press", "pointer", armed.seq)
    rec.wait_for(lambda v: v.phase == "holding" and v.n >= 3)
    r.post("closed")
    t.join(5)
    assert r.end_reason == "window_closed"
    types = [x["type"] for x in recs(dd, c)]
    assert types[-2:] == ["training_hold", "training_end"]
    assert recs(dd, c, "training_hold")[0]["end"] == "window_closed"


# --- home -----------------------------------------------------------------------


def _home(dd, clock, monkeypatch):
    from antenna.config import Config
    from antenna.home import HomeServer

    class Listener:
        def __init__(self, _address, handler):
            self.server_address = ("127.0.0.1", 12345)
            self.handler = handler

        def serve_forever(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr("antenna.home._BoundedServer", Listener)
    return HomeServer(dd, Config(), clock)


def test_home_train_refused_with_damaged_checkpoints_and_on_bind_failure(dd, clock, monkeypatch):
    from test_home_http import _local_request

    h = _home(dd, clock, monkeypatch)
    try:
        dd.checkpoints_path.write_bytes(b"not json\n")
        status, data, _ = _local_request(h, "POST", "/api/train", {})
        assert status == 409 and data["code"] == "not_eligible"
        dd.checkpoints_path.unlink()

        import antenna.home as home_mod

        def no_port(*a, **k):
            raise OSError("no port")

        monkeypatch.setattr(home_mod, "WebFrontEnd", no_port)
        status, data, _ = _local_request(h, "POST", "/api/train", {})
        assert status == 500 and data["code"] == "bind_failed"
        assert training_ids(dd) == []
        assert h.worker.busy is None
        assert _local_request(h, "POST", "/api/train", {"x": 1})[0] == 400
    finally:
        h.request_shutdown()
        assert h.worker.shutdown(timeout=2)
        h.close()


def test_home_train_hands_off_and_attach_timeout_leaves_no_file(dd, clock, monkeypatch):
    import antenna.home as home_mod
    from test_home_http import _local_request

    monkeypatch.setattr(home_mod, "ATTACH_TIMEOUT_S", 0.3)
    h = _home(dd, clock, monkeypatch)
    try:
        status, data, _ = _local_request(h, "POST", "/api/train", {})
        assert status == 200 and data["ok"] and "#" in data["url"]
        status, busy, _ = _local_request(h, "POST", "/api/train", {})
        assert status == 409 and busy["code"] == "busy"
        deadline = time.monotonic() + 5
        while h.worker.busy is not None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert h.worker.busy is None
        assert training_ids(dd) == []  # nobody attached: no training log
    finally:
        h.request_shutdown()
        assert h.worker.shutdown(timeout=2)
        h.close()


@pytest.mark.parametrize("page", ["training.html", "index.html"])
def test_every_element_a_page_script_uses_exists(page):
    import re

    from antenna.home import _home_page_bytes
    from antenna.web import page_bytes

    for html in (page_bytes(page).decode(), _home_page_bytes().decode()):
        ids = set(re.findall(r'id="([^"]+)"', html))
        used = set(re.findall(r'\$\("([^"]+)"\)', html))
        assert used <= ids, sorted(used - ids)


def test_silence_or_overflow_during_a_hold_closes_and_keeps_the_bits(dd):
    for trigger in ("silence", "overflow"):
        sub = DataDir(dd.root / trigger)
        c, r, rec, t = run_training(sub, liveness_s=0.3)
        armed = rec.wait_for(lambda v: v.phase == "armed")
        r.post("target", 1, armed.seq)
        armed = rec.wait_for(lambda v: v.phase == "armed" and v.target == "HI")
        r.post("press", "key", armed.seq)
        rec.wait_for(lambda v: v.phase == "holding" and v.n >= 2)
        if trigger == "overflow":
            r.overflow = True
            r.post("alive")
        t.join(5)
        assert r.end_reason == "window_closed", trigger
        holds = recs(sub, c, "training_hold")
        assert len(holds) == 1 and holds[0]["end"] == "window_closed" and holds[0]["n_bits"] >= 2
        assert recs(sub, c, "training_end")[0]["reason"] == "window_closed"


def test_one_unreadable_training_log_does_not_hide_the_others(dd, clock, monkeypatch, capsys):
    import antenna.training as training_mod

    a = make(dd, clock, seed=1)
    hold(a, clock, 10)
    a.stop("user_stop")
    clock.advance_ms(2000)
    b = make(dd, clock, seed=2)
    hold(b, clock, 12)
    b.stop("user_stop")
    real = training_mod.read_training

    def failing(dd_, tid):
        if tid == a.tid:
            raise PermissionError(13, "denied")
        return real(dd_, tid)

    monkeypatch.setattr(training_mod, "read_training", failing)
    data = training_progress(dd)
    assert [s["id"] for s in data["sittings"]] == [b.tid] and data["invalid"] == [a.tid]
    assert home_core.progress_report(dd)["ok"] is True
    assert cli.main(["--data-dir", str(dd.root), "verify-log"]) == cli.EXIT_VERIFY
    out = capsys.readouterr().out
    assert f"training {a.tid}: FAIL" in out and f"training {b.tid}: ok" in out


def test_training_input_endpoint_validates_over_http(dd, clock):
    import http.client

    from antenna.web import TRAINING_MAX_BODY, WebFrontEnd

    fe = WebFrontEnd(0, training=True)
    posted = []
    fe.runner = type("R", (), {"post": lambda self, *a: posted.append(a)})()
    fe.client_id = "client"
    fe.start()
    try:
        def post(body, raw=None):
            conn = http.client.HTTPConnection("127.0.0.1", fe.port, timeout=5)
            data = raw if raw is not None else json.dumps(body).encode()
            conn.request("POST", "/input", body=data, headers={
                "Host": fe.host, "Origin": fe.origin, "X-Antenna-Token": fe.token,
                "X-Antenna-Client": "client", "Content-Type": "application/json"})
            return conn.getresponse().status

        assert post({"n": 1, "kind": "target", "input": None, "seq": 0, "target": 1}) == 204
        assert post({"n": True, "kind": "target", "input": None, "seq": 0, "target": 1}) == 400
        assert post({"n": 2, "kind": "target", "input": None, "seq": False, "target": 1}) == 400
        assert post({"n": 2, "kind": "mark", "input": None, "seq": 0, "hold": 1, "note": "x" * 201}) == 400
        assert post({"n": 2, "kind": "next", "input": None, "seq": 0}) == 400
        # 200 code points, each JSON-escaped to six bytes, still fits the body limit
        big = json.dumps({"n": 2, "kind": "mark", "input": None, "seq": 0, "hold": 1, "note": "\u00e9" * 200})
        assert "\\u00e9" in big and len(big) <= TRAINING_MAX_BODY and post(None, big.encode()) == 204
        assert post(None, b" " * (TRAINING_MAX_BODY + 1)) == 413
        assert posted == [("target", 1, 0), ("mark", (1, "\u00e9" * 200), 0)]
    finally:
        fe.close()
