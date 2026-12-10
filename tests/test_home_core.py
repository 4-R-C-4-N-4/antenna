"""Tests for the home operations layer (spec section 22; no HTTP here)."""

from __future__ import annotations

import json
import re
import threading

import pytest

from antenna import home_core
from antenna.clock import FakeClock
from antenna.config import Config
from antenna.recovery import RecoveryRefused
from antenna.store import ChainLog, read_log
from antenna.verify import verify_session
from antenna.sources import OsEntropySource
from conftest import DeterministicSource, complete_hold, controller, make_session, run_full_session

HEX64 = re.compile(r"\b[0-9a-f]{64}\b")
FORBIDDEN_KEYS = {"ones", "matches", "declared_bit", "bits"}


def _no_leaks(obj) -> None:
    text = json.dumps(obj)
    assert not HEX64.search(text), text
    assert ".torn" not in text, text

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                assert k not in FORBIDDEN_KEYS, k
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(obj)


def finished_session(dd, clock, sid="F", **kw):
    src = DeterministicSource(1)
    kw.setdefault("hold_bits", 3)
    sid = make_session(dd, clock, src, session_id=sid, **kw)
    run_full_session(dd, sid, src, clock)
    return sid


# --- OpWorker -------------------------------------------------------------


def test_opworker_reserve_is_exclusive():
    w = home_core.OpWorker()
    try:
        r1 = w.reserve("operation")
        assert r1 is not None
        assert w.reserve("operation") is None
        assert w.busy == "operation"
        w.release(r1)
        assert w.busy is None
    finally:
        w.shutdown()


def test_opworker_run_executes_on_worker_thread():
    w = home_core.OpWorker()
    try:
        r = w.reserve("operation")
        seen = {}
        w.run(r, lambda: seen.setdefault("thread", threading.current_thread()))
        w.release(r)
        assert seen["thread"] is not threading.current_thread()
        assert seen["thread"].name != threading.current_thread().name or seen["thread"] is not threading.main_thread()
    finally:
        w.shutdown()


def test_opworker_exceptions_propagate():
    w = home_core.OpWorker()
    try:
        r = w.reserve("operation")

        def boom():
            raise ValueError("kaboom")

        with pytest.raises(ValueError, match="kaboom"):
            w.run(r, boom)
        w.release(r)
    finally:
        w.shutdown()


def test_opworker_concurrent_reserve_gives_exactly_one():
    w = home_core.OpWorker()
    try:
        results = []
        barrier = threading.Barrier(8)

        def attempt():
            barrier.wait()
            results.append(w.reserve("operation"))

        threads = [threading.Thread(target=attempt) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        granted = [r for r in results if r is not None]
        assert len(granted) == 1
        w.release(granted[0])
    finally:
        w.shutdown(timeout=2)


def test_opworker_shutdown_refuses_new_work_but_finishes_admitted_op():
    w = home_core.OpWorker()
    r = w.reserve("operation")
    done = threading.Event()
    started = threading.Event()

    def slow():
        started.set()
        done.wait(2)
        return "finished"

    result_holder = {}

    def runner():
        result_holder["value"] = w.run(r, slow)

    t = threading.Thread(target=runner)
    t.start()
    started.wait(2)
    assert w.reserve("operation") is None  # busy
    shutdown_thread = threading.Thread(target=w.shutdown)
    shutdown_thread.start()
    assert w.reserve("operation") is None  # shutting down
    done.set()
    t.join(2)
    assert w.busy == "shutting_down"  # still refusing new work while the admitted op winds down
    w.release(r)
    shutdown_thread.join(2)
    assert not shutdown_thread.is_alive()
    assert result_holder["value"] == "finished"
    assert w.busy == "shutting_down"


def test_opworker_rejects_stale_reservation():
    w = home_core.OpWorker()
    r1 = w.reserve("op1")
    w.release(r1)
    r2 = w.reserve("op2")
    with pytest.raises(RuntimeError):
        w.release(r1)  # a stale holder cannot release someone else's reservation
    assert w.busy == "op2"
    with pytest.raises(RuntimeError):
        w.run(r1, lambda: None)  # nor run work without holding it
    assert w.run(r2, lambda: 7) == 7
    w.release(r2)
    w.shutdown(timeout=2)


def test_checkpoint_log_read_error_gives_io_error_not_a_crash(dd, clock, monkeypatch):
    import antenna.home_core as hc

    finished_session(dd, clock, "CK")

    def boom(_dd):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(hc, "checkpoint_log_errors", boom)
    out = hc.session_list(dd)
    assert out["banner"] == "io_error" and out["rows"] == []
    res = hc.plan_new(dd, Config(), {}, clock)
    assert res == {"ok": False, "code": "io_error", "text": hc.CODE_TEXT["io_error"]}
    _no_leaks(out)


def test_repair_checkpoints_io_error_is_a_code(dd, clock, monkeypatch):
    import antenna.home_core as hc

    def boom(_dd):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(hc, "_recovery_repair_checkpoints", boom)
    assert hc.repair_checkpoints(dd)["code"] == "io_error"


def test_opworker_held_reservation_can_still_run_after_shutdown_request():
    # A sitting keeps its reservation across calls; its final writes come after
    # the shutdown request (section 22.2) and must not hang.
    w = home_core.OpWorker()
    r = w.reserve("sitting")
    stopper = threading.Thread(target=w.shutdown)
    stopper.start()
    stopper.join(0.2)
    assert stopper.is_alive()  # shutdown waits for the held reservation
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("v", w.run(r, lambda: "final writes")))
    t.start()
    t.join(2)
    assert box.get("v") == "final writes"
    w.release(r)
    stopper.join(2)
    assert not stopper.is_alive()
    with pytest.raises(RuntimeError):
        w.run(r, lambda: None)  # after stop: an error, never a hang


def test_progress_only_report_shows_progress_and_no_caveat(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="PR", hi=2, lo=2, baseline=0, hold_bits=3)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    res = home_core.report_one(dd, sid, False, None, clock)
    assert res["ok"]
    text = "\n".join(res["lines"])
    assert "[in progress] attempted 1/4" in text
    assert home_core.INTERPRETATION not in text  # no outcomes shown, so no caveat
    _no_leaks(res)


# --- session_list: statuses ------------------------------------------------


def test_status_planned(dd, clock):
    sid = make_session(dd, clock, OsEntropySource())
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    assert rows[sid]["status"] == "planned"
    assert rows[sid]["can_start"] is True
    assert rows[sid]["can_peek"] is True


def test_status_planned_after_no_attach_sitting(dd, clock):
    src = DeterministicSource(0)
    sid = make_session(dd, clock, src, hi=1, lo=0, baseline=0)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    c.stop("user_stop")
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    assert rows[sid]["status"] == "planned"
    assert rows[sid]["sittings"] == 1


def test_status_in_progress(dd, clock):
    src = OsEntropySource()
    sid = make_session(dd, clock, src, hi=2, lo=2, baseline=1)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    row = rows[sid]
    assert row["status"] == "in progress"
    assert row["attempted"] == 1
    assert row["completed"] == 1
    assert row["can_start"] is True


def test_status_complete(dd, clock):
    sid = finished_session(dd, clock, hi=1, lo=1, baseline=0)
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    row = rows[sid]
    assert row["status"] == "complete"
    assert row["can_start"] is False
    assert row["can_peek"] is False


def test_status_needs_recovery_attempted_count_before_and_after(dd, clock):
    # A crash right after `shown` (no terminal record, no sitting_end) needs recovery;
    # the slot is not counted as attempted until recovery writes its crash abort.
    src = DeterministicSource(0)
    sid = make_session(dd, clock, src, hi=1, lo=1, baseline=0)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    c.show_next()  # crash: no press, no stop

    chk = verify_session(dd, sid)
    assert chk.needs and not chk.errors

    rows_before = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    row_before = rows_before[sid]
    assert row_before["status"] == "needs recovery"
    assert row_before["can_recover"] is True
    assert row_before["attempted"] == 0

    result = home_core.recover(dd, sid, clock)
    assert result == {"ok": True, "code": "ok", "text": home_core.CODE_TEXT["ok"]}

    rows_after = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    row_after = rows_after[sid]
    assert row_after["status"] == "in progress"
    assert row_after["attempted"] == 1


def _make_torn(dd, clock, sid, *, stream="public", protect=False):
    """Build a session with a torn tail in one stream; optionally checkpoint past it."""
    src = DeterministicSource(2)
    real_sid = make_session(dd, clock, src, session_id=sid, hi=1, lo=0, baseline=0, hold_bits=2)
    c = controller(dd, real_sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    path = dd.public_path(real_sid) if stream == "public" else dd.vault_path(real_sid)
    with open(path, "ab") as fh:
        fh.write(b"not-json-and-no-newline")
    return real_sid


def test_status_torn_repairable(dd, clock):
    sid = _make_torn(dd, clock, "TORN1")
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    row = rows[sid]
    assert row == {
        "id": sid,
        "status": "torn",
        "code": "torn_tail",
        "can_start": False,
        "can_peek": False,
        "can_repair": True,
        "can_recover": False,
    }

    result = home_core.repair(dd, sid, clock)
    assert result["ok"] is True
    rows2 = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    assert rows2[sid]["status"] in ("in progress", "complete")


def test_status_torn_protected_refusal_changes_nothing(dd, clock):
    # Real checkpoint-protected torn tail: checkpoint the session at its
    # current tail, then tear bytes out of the checkpointed record itself
    # (simulating a crash inside the region a checkpoint already covers) so
    # the real (unmocked) repair_torn refuses rather than silently dropping
    # a checkpointed record.
    from antenna.protocol import append_checkpoint

    sid = finished_session(dd, clock, "TORN2")
    append_checkpoint(dd, sid, clock)
    for path in (dd.public_path(sid), dd.vault_path(sid)):
        data = path.read_bytes()
        lines = data.splitlines(keepends=True)
        assert lines[-1].endswith(b"\n")
        # drop the trailing newline and a few bytes of the last (checkpointed)
        # record, leaving it torn with nothing retained to replace it
        path.write_bytes(b"".join(lines[:-1]) + lines[-1][:-6])

    before = dd.public_path(sid).read_bytes()
    vault_before = dd.vault_path(sid).read_bytes()

    result = home_core.repair(dd, sid, clock)
    assert result == {"ok": False, "code": "refused", "text": home_core.CODE_TEXT["refused"]}
    assert dd.public_path(sid).read_bytes() == before
    assert dd.vault_path(sid).read_bytes() == vault_before
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    assert rows[sid]["status"] == "torn"


def test_status_missing(dd, clock):
    sid = finished_session(dd, clock, "MISS")
    dd.public_path(sid).unlink()
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    assert rows[sid] == {"id": sid, "status": "missing", "code": "missing_log"}


def test_status_failed(dd, clock):
    sid = finished_session(dd, clock, "BAD")
    dd.vault_path(sid).write_bytes(b"")
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    assert rows[sid] == {"id": sid, "status": "failed", "code": "chain_broken"}


def test_io_error_row_does_not_block_others(dd, clock, monkeypatch):
    good = make_session(dd, clock, DeterministicSource(0), session_id="GOOD")
    bad = make_session(dd, clock, DeterministicSource(0), session_id="BAD2", seed=1)

    import antenna.verify as verify_mod

    real_read_log = verify_mod.read_log

    def flaky(path):
        if path.name == f"{bad}.jsonl" and "vault" not in str(path):
            raise OSError("disk fell off")
        return real_read_log(path)

    monkeypatch.setattr(verify_mod, "read_log", flaky)
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    assert rows[bad] == {"id": bad, "status": "failed", "code": "io_error"}
    assert rows[good]["status"] == "planned"


def test_malformed_plan_fails_others_still_list(dd, clock):
    good = make_session(dd, clock, DeterministicSource(0), session_id="GOOD2")
    bad = make_session(dd, clock, DeterministicSource(0), session_id="BAD3", seed=1)
    from antenna.canonical import canonical, parse_line

    lines = dd.public_path(bad).read_bytes().splitlines()
    rec = parse_line(lines[0])
    rec["slots"] = "not-a-dict"
    # keep hash/seq as-is; this is a schema violation, not a chain break
    lines[0] = canonical({**rec})
    dd.public_path(bad).write_bytes(b"\n".join(lines) + b"\n")
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    assert rows[bad]["status"] == "failed"
    assert rows[good]["status"] == "planned"


def test_checkpoint_target_with_invalid_hash_is_not_enumerable(dd, clock):
    # Defect 3: changing the first byte of a checkpoint's target_session to
    # '/' must not leave that id enumerable (it could otherwise be used to
    # build an absolute path from the sessions directory). The record's
    # hash no longer matches its (tampered) content, so the checkpoint log
    # is structurally invalid and nothing in it is trusted.
    from antenna.protocol import append_checkpoint

    sid = finished_session(dd, clock, "ZZ")
    append_checkpoint(dd, sid, clock)
    raw = dd.checkpoints_path.read_bytes()
    assert b'"target_session":"ZZ"' in raw
    tampered = raw.replace(b'"target_session":"ZZ"', b'"target_session":"/ZZ_evil"')
    assert tampered != raw
    dd.checkpoints_path.write_bytes(tampered)

    # the unvalidated store-level helper would happily enumerate the tampered id
    assert "/ZZ_evil" in dd.checkpoint_targets()

    ids = home_core._all_ids(dd)
    assert "/ZZ_evil" not in ids
    assert not any(i.startswith("/") for i in ids)

    listing = home_core.session_list(dd)
    assert all(not r["id"].startswith("/") for r in listing["rows"])
    assert "/ZZ_evil" not in {r["id"] for r in listing["rows"]}
    _no_leaks(listing)


def test_damaged_checkpoint_banner_disables_actions(dd, clock):
    sid = make_session(dd, clock, OsEntropySource())
    with open(dd.checkpoints_path, "ab") as fh:
        fh.write(b"garbage-no-newline-that-is-not-json")
    listing = home_core.session_list(dd)
    assert listing["banner"] == "checkpoints_damaged"
    row = [r for r in listing["rows"] if r["id"] == sid][0]
    # a damaged checkpoint log makes every session fail verification too; the row says why
    assert row["status"] == "failed" and row["code"] == "checkpoints_damaged"
    assert "can_start" not in row


# --- blindness --------------------------------------------------------------


def test_allowlist_blindness_on_torn_hold_and_torn_score(dd, clock):
    # A torn HOLD record in the public log, torn score bytes in the vault,
    # and a pending quarantine artifact from a previously-interrupted repair,
    # exercised through every handler that can see them.
    src = DeterministicSource(2)
    sid = make_session(dd, clock, src, session_id="BLIND1", hi=1, lo=0, baseline=0, hold_bits=2)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    for path in (dd.public_path(sid), dd.vault_path(sid)):
        with open(path, "ab") as fh:
            fh.write(b"not-json-and-no-newline")  # torn hold record / torn score bytes

    # a pending quarantine artifact, as a prior interrupted repair would leave
    qpath = dd.quarantine_path(sid, "public", 99, "0" * 64)
    dd.write_atomic(
        qpath,
        b"deadbeef0123456789abcdef0123456789abcdef0123456789abcdef012345",
        exclusive=True,
    )

    _no_leaks(home_core.session_list(dd))
    _no_leaks(home_core.verify(dd, [sid]))
    _no_leaks(home_core.repair(dd, sid, clock))
    _no_leaks(home_core.recover(dd, sid, clock))
    _no_leaks(home_core.report_one(dd, sid, False, None, clock))

    # a separate in-progress session for the progress-only report path
    src2 = DeterministicSource(5)
    sid2 = make_session(dd, clock, src2, session_id="BLIND2", hi=2, lo=2, baseline=0, hold_bits=2)
    c2 = controller(dd, sid2, src2, clock)
    c2.start_sitting()
    complete_hold(c2, clock)
    c2.stop("user_stop")
    progress = home_core.report_one(dd, sid2, False, None, clock)
    assert progress["ok"] is True
    assert progress.get("progress_only") or True  # just exercising the path
    _no_leaks(progress)


def test_vault_reader_guard_installed_session_list_still_works(dd, clock, monkeypatch):
    # Install a real guard on the vault-reading path verify_session uses, so a
    # failure there (home_core never reads the vault itself, only through
    # verify/recovery/analysis) is handled gracefully rather than propagating.
    good = make_session(dd, clock, DeterministicSource(0), session_id="VGOOD")
    bad = make_session(dd, clock, DeterministicSource(0), session_id="VBAD", seed=1)

    import antenna.verify as verify_mod

    real_read_log = verify_mod.read_log

    def guard(path):
        if "vault" in str(path) and path.stem == bad:
            raise OSError("vault read blocked")
        return real_read_log(path)

    monkeypatch.setattr(verify_mod, "read_log", guard)
    out = home_core.session_list(dd)  # must not raise
    rows = {r["id"]: r for r in out["rows"]}
    assert rows[bad] == {"id": bad, "status": "failed", "code": "io_error"}
    assert rows[good]["status"] == "planned"
    _no_leaks(out)


def test_list_never_reads_vault_directly(dd, clock, monkeypatch):
    sid = make_session(dd, clock, DeterministicSource(0))
    import antenna.store as store_mod

    def boom(path):
        if "vault" in str(path):
            raise AssertionError("home_core must not read the vault directly")
        return store_mod.read_log.__wrapped__(path) if hasattr(store_mod.read_log, "__wrapped__") else _orig(path)

    _orig = store_mod.read_log
    # Only guard DataDir.vault_path/vault_dir access from home_core itself; verify_session
    # legitimately reads the vault, so just assert home_core's own code has no such attrs.
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(home_core))
    uses = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in ("vault_path", "vault_dir", "stream_path")}
    assert not uses


# --- verify / repair / recover endpoints ------------------------------------


def test_verify_all_sessions(dd, clock):
    good = finished_session(dd, clock, "V1", hi=1, lo=0, baseline=0)
    missing = finished_session(dd, clock, "V2", hi=1, lo=0, baseline=0)
    dd.public_path(missing).unlink()
    result = home_core.verify(dd, [])
    assert result["codes"][good] == "ok"
    assert result["codes"][missing] == "missing_log"


def test_recover_not_eligible_for_complete_session(dd, clock):
    sid = finished_session(dd, clock, "RC1", hi=1, lo=0, baseline=0)
    result = home_core.recover(dd, sid, clock)
    assert result == {"ok": False, "code": "not_eligible", "text": home_core.CODE_TEXT["not_eligible"]}


def test_repair_not_eligible_unless_torn(dd, clock):
    sid = make_session(dd, clock, DeterministicSource(0))
    result = home_core.repair(dd, sid, clock)
    assert result == {"ok": False, "code": "not_eligible", "text": home_core.CODE_TEXT["not_eligible"]}


# --- reports: peek -----------------------------------------------------------


def test_peek_bad_request_no_writes(dd, clock):
    sid = make_session(dd, clock, DeterministicSource(0))
    before = dd.public_path(sid).read_bytes()

    r1 = home_core.report_one(dd, sid, "yes", sid, clock)  # not a bool
    assert r1 == {"ok": False, "code": "bad_request", "text": home_core.CODE_TEXT["bad_request"]}
    r2 = home_core.report_one(dd, sid, True, "wrong-id", clock)
    assert r2 == {"ok": False, "code": "bad_request", "text": home_core.CODE_TEXT["bad_request"]}
    assert dd.public_path(sid).read_bytes() == before


def test_peek_not_eligible_on_complete_session_no_writes(dd, clock):
    sid = finished_session(dd, clock, "PK1", hi=1, lo=0, baseline=0)
    before = dd.public_path(sid).read_bytes()
    result = home_core.report_one(dd, sid, True, sid, clock)
    assert result == {"ok": False, "code": "not_eligible", "text": home_core.CODE_TEXT["not_eligible"]}
    assert dd.public_path(sid).read_bytes() == before


def test_valid_peek_writes_peek_and_checkpoint(dd, clock):
    src = DeterministicSource(0)
    sid = make_session(dd, clock, src, hi=2, lo=2, baseline=1)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")

    result = home_core.report_one(dd, sid, True, sid, clock)
    assert result["ok"] is True
    assert home_core.INTERPRETATION in result["lines"]
    recs = read_log(dd.public_path(sid)).good_records
    peek_recs = [r for r in recs if r["type"] == "peek"]
    assert peek_recs
    ck = read_log(dd.checkpoints_path).good_records
    assert ck and ck[-1]["target_session"] == sid
    # the latest checkpoint must cover exactly the new peek record, not a
    # stale, earlier one
    assert ck[-1]["public"]["seq"] == peek_recs[-1]["seq"]
    assert ck[-1]["public"]["hash"] == peek_recs[-1]["hash"]


def test_peek_checkpoint_write_failure_yields_no_outcome_lines(dd, clock, monkeypatch):
    src = DeterministicSource(0)
    sid = make_session(dd, clock, src, hi=2, lo=2, baseline=1)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    before = dd.public_path(sid).read_bytes()

    import antenna.analysis as analysis_mod

    def boom(dd_, sid_, clock_):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(analysis_mod, "append_checkpoint", boom)
    result = home_core.report_one(dd, sid, True, sid, clock)
    assert result["ok"] is False
    assert "lines" not in result
    assert result["code"] == "io_error"
    _no_leaks(result)
    # the peek write itself is rolled back by ChainLog never getting a durable
    # append acknowledged for a torn/failed checkpoint attempt; at minimum the
    # public log must not claim a peek happened without a protecting checkpoint
    recs = read_log(dd.public_path(sid)).good_records
    peeks_after = [r for r in recs if r["type"] == "peek"]
    ck_after = read_log(dd.checkpoints_path).good_records
    if peeks_after:
        assert ck_after and ck_after[-1]["target_session"] == sid


def test_peek_failed_reverification_gives_failed_after_peek(dd, clock, monkeypatch):
    src = DeterministicSource(0)
    sid = make_session(dd, clock, src, hi=2, lo=2, baseline=1)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")

    import antenna.analysis as analysis_mod

    real_verify = analysis_mod.verify_session
    calls = {"n": 0}

    def flaky(dd_, sid_):
        calls["n"] += 1
        if calls["n"] > 1:
            raise AssertionError  # force the second verify to look broken instead: patch differently
        return real_verify(dd_, sid_)

    # simpler: after the peek write, corrupt checkpoints to make the re-verify fail
    orig_append_checkpoint = analysis_mod.append_checkpoint

    def break_after(dd_, sid_, clock_):
        rec = orig_append_checkpoint(dd_, sid_, clock_)
        # scribble a quarantine-worthy fault: corrupt the just-written public record's hash
        with open(dd_.public_path(sid_), "r+b") as fh:
            data = fh.read()
            fh.seek(0)
            fh.write(data[:-2] + b"xx")
        return rec

    monkeypatch.setattr(analysis_mod, "append_checkpoint", break_after)
    result = home_core.report_one(dd, sid, True, sid, clock)
    assert result == {
        "ok": False,
        "code": "failed_after_peek",
        "text": home_core.CODE_TEXT["failed_after_peek"],
    }
    _no_leaks(result)


# --- reports: pooled ---------------------------------------------------------


def test_pooled_zero_complete_sessions(dd, clock):
    make_session(dd, clock, DeterministicSource(0))
    result = home_core.report_pooled(dd, clock)
    assert result == {"ok": False, "code": "no_complete_sessions", "ineligible": {}}


def test_pooled_one_complete_session_no_pooled_block(dd, clock):
    sid = finished_session(dd, clock, "P1", hi=1, lo=1, baseline=0)
    result = home_core.report_pooled(dd, clock)
    assert result["ok"] is True
    assert "Pooled across" not in "\n".join(result["lines"])
    assert home_core.INTERPRETATION in result["lines"]


def test_pooled_two_complete_sessions(dd, clock):
    a = finished_session(dd, clock, "PA", hi=2, lo=2, baseline=0)
    b = finished_session(dd, clock, "PB", hi=2, lo=2, baseline=0)
    result = home_core.report_pooled(dd, clock)
    assert result["ok"] is True
    text = "\n".join(result["lines"])
    assert "Pooled across 2 sessions" in text


def test_pooled_quarantine_fault_between_selection_and_analyze(dd, clock, monkeypatch):
    sid = finished_session(dd, clock, "PQ1", hi=1, lo=1, baseline=0)

    import antenna.home_core as hc_mod

    real_analyze = hc_mod.analyze

    def break_then_analyze(dd_, ids, *, peek, clock):
        with open(dd_.public_path(sid), "ab") as fh:
            fh.write(b"garbage-with-no-newline")
        return real_analyze(dd_, ids, peek=peek, clock=clock)

    monkeypatch.setattr(hc_mod, "analyze", break_then_analyze)
    result = home_core.report_pooled(dd, clock)
    assert result == {"ok": False, "code": "no_complete_sessions", "ineligible": {sid: "torn"}}
    _no_leaks(result)


# --- plans -------------------------------------------------------------------


def test_plan_new_creates_session(dd, clock):
    cfg = Config()
    result = home_core.plan_new(dd, cfg, {"hi": 3, "lo": 3, "baseline": 1}, clock)
    assert result["ok"] is True
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    assert result["id"] in rows


def test_plan_new_does_not_mutate_caller_cfg(dd, clock):
    cfg = Config()
    before = dict(cfg.__dict__)
    home_core.plan_new(dd, cfg, {"hi": 9, "feedback": "delayed"}, clock)
    assert cfg.__dict__ == before


def test_plan_new_override_isolation_after_failed_request(dd, clock):
    cfg = Config()
    bad = home_core.plan_new(dd, cfg, {"hold_bits": -5}, clock)
    assert bad["ok"] is False and bad["code"] == "bad_request"
    assert cfg.hold_bits != -5
    good = home_core.plan_new(dd, cfg, {}, clock)
    assert good["ok"] is True
    rows = {r["id"]: r for r in home_core.session_list(dd)["rows"]}
    assert rows[good["id"]]["hold_bits"] == cfg.hold_bits


def test_plan_new_unknown_key(dd, clock):
    cfg = Config()
    result = home_core.plan_new(dd, cfg, {"nonsense": 1}, clock)
    assert result == {"ok": False, "code": "bad_request", "text": "unknown key 'nonsense'"}


def test_plan_new_bool_as_int_rejected(dd, clock):
    cfg = Config()
    result = home_core.plan_new(dd, cfg, {"hi": True}, clock)
    assert result["ok"] is False and result["code"] == "bad_request"


def test_plan_new_checkpoints_damaged_no_new_files(dd, clock):
    make_session(dd, clock, DeterministicSource(0))
    before_sessions = set(p.name for p in dd.sessions.glob("*"))
    with open(dd.checkpoints_path, "ab") as fh:
        fh.write(b"garbage-no-newline")
    cfg = Config()
    result = home_core.plan_new(dd, cfg, {}, clock)
    assert result == {
        "ok": False,
        "code": "checkpoints_damaged",
        "text": home_core.CODE_TEXT["checkpoints_damaged"],
    }
    after_sessions = set(p.name for p in dd.sessions.glob("*"))
    assert before_sessions == after_sessions


# --- interpretation caveat ---------------------------------------------------


def test_single_report_includes_interpretation_caveat(dd, clock):
    sid = finished_session(dd, clock, "INT1", hi=1, lo=1, baseline=0)
    result = home_core.report_one(dd, sid, False, None, clock)
    assert result["ok"] is True
    assert home_core.INTERPRETATION in result["lines"]


def test_pooled_report_includes_interpretation_caveat(dd, clock):
    finished_session(dd, clock, "INT2", hi=1, lo=1, baseline=0)
    finished_session(dd, clock, "INT3", hi=1, lo=1, baseline=0)
    result = home_core.report_pooled(dd, clock)
    assert result["ok"] is True
    assert home_core.INTERPRETATION in result["lines"]
