from __future__ import annotations

import pytest

from antenna import rounds, verify_r2 as vr2
from antenna.store import DataDir


def always_complete(bits_value="0"):
    def capture(target_word, hi, lo, q_index, attempt_id):
        return bits_value * 100, list(range(0, 5000000, 50000)), None
    return capture


def abort_then_complete(reasons):
    """reasons: list consumed one per attempt; "" means complete this attempt."""
    state = {"i": 0}

    def capture(target_word, hi, lo, q_index, attempt_id):
        i = state["i"]
        state["i"] += 1
        reason = reasons[i] if i < len(reasons) else None
        if reason:
            return "0" * 10, list(range(0, 500000, 50000)), reason
        return "0" * 100, list(range(0, 5000000, 50000)), None

    return capture


# --- pin ----------------------------------------------------------------


def test_pin_is_deterministic_and_idempotent(dd: DataDir):
    h1 = rounds.pin(dd)
    h2 = rounds.pin(dd)
    assert h1 == h2
    path = dd.root / "rounds" / "pins" / f"{h1}.json"
    assert path.exists()


def test_pin_rejects_altered_file(dd: DataDir):
    h = rounds.pin(dd)
    path = dd.root / "rounds" / "pins" / f"{h}.json"
    path.write_bytes(b'{"tampered":true}')
    with pytest.raises(rounds.RoundError):
        rounds.pin(dd)


def test_new_rejects_missing_pin(dd: DataDir):
    with pytest.raises(rounds.RoundError):
        rounds.new(dd, pin_hash="0" * 64)


def test_new_rejects_malformed_pin_hash(dd: DataDir):
    with pytest.raises(rounds.RoundError):
        rounds.new(dd, pin_hash="not-hex")


def test_new_rejects_pin_with_wrong_content(dd: DataDir):
    rdd = rounds._rounds_dd(dd)
    rdd.ensure()
    bad = b'{"channel":"explicit|-|question|os_entropy","generation":"csprng_on_demand","profile":"none","q":[1,3],"v":1}'
    from antenna.canonical import sha256_hex

    h = sha256_hex(bad)
    (rdd.root / "pins").mkdir(parents=True, exist_ok=True)
    (rdd.root / "pins" / f"{h}.json").write_bytes(bad)
    with pytest.raises(rounds.RoundError):
        rounds.new(dd, pin_hash=h)


# --- new / id format ------------------------------------------------------


def test_new_creates_valid_round_id(dd: DataDir):
    rid = rounds.new(dd)
    assert vr2.RID_RE.match(rid)
    rdd = rounds._rounds_dd(dd)
    assert rdd.public_path(rid).exists()
    assert rdd.vault_path(rid).exists()


def test_new_two_rounds_get_different_ids(dd: DataDir):
    r1 = rounds.new(dd)
    r2 = rounds.new(dd)
    assert r1 != r2


def test_verify_rejects_bad_id_format(dd: DataDir):
    with pytest.raises(ValueError):
        rounds.verify(dd, "not-a-round-id")


def test_verify_unknown_round(dd: DataDir):
    rid = "r2-" + "0" * 32
    out = rounds.verify(dd, rid)
    assert "INVALID" in out


# --- running a round to completion ---------------------------------------


def test_run_completes_ten_questions(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, always_complete())
    out = rounds.verify(dd, rid)
    assert out == f"{rid}: OK (terminal)"
    rep = rounds.report(dd, rid)
    assert "status: complete" in rep
    assert "completed=10 aborted=0" in rep
    assert "final rank:" in rep


def test_run_is_idempotent_on_terminal_round(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, always_complete())
    with pytest.raises(rounds.RoundError):
        rounds.run(dd, rid, always_complete())


def test_run_exhausts_after_three_aborts_at_same_question():
    pass  # covered below with a real dd fixture


def test_exhaustion_closes_round(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, abort_then_complete(["early", "late", "pause"]))
    # "pause" above would pause, not exhaust; use early/late/early to force exhaustion instead
    rid2 = rounds.new(dd)
    rounds.run(dd, rid2, abort_then_complete(["early", "late", "early"]))
    out = rounds.verify(dd, rid2)
    assert out == f"{rid2}: OK (terminal)"
    rep = rounds.report(dd, rid2)
    assert "status: exhausted" in rep
    assert "completed=0 aborted=3" in rep


def test_pause_leaves_round_resumable(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, abort_then_complete(["pause"]))
    chk = vr2.verify_round(rounds._rounds_dd(dd), rid)
    assert chk.ok
    assert not chk.terminal
    # resume and finish
    rounds.run(dd, rid, always_complete())
    chk2 = vr2.verify_round(rounds._rounds_dd(dd), rid)
    assert chk2.terminal


def test_retry_after_abort_repeats_same_partition(dd: DataDir):
    rid = rounds.new(dd)
    seen = []

    def capture(target_word, hi, lo, q_index, attempt_id):
        seen.append((q_index, attempt_id, tuple(hi), tuple(lo)))
        if attempt_id == 0:
            return "0" * 5, [0, 50000, 100000, 150000, 200000], "early"
        return "0" * 100, list(range(0, 5000000, 50000)), None

    rounds.run(dd, rid, capture)
    first_q0 = [s for s in seen if s[0] == 0]
    assert first_q0[0][2:] == first_q0[1][2:]  # same hi/lo on retry


def test_report_rejects_nonterminal_round(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, abort_then_complete(["pause"]))
    with pytest.raises(rounds.RoundError):
        rounds.report(dd, rid)


def test_stop_incomplete_round(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, abort_then_complete(["pause"]))
    out = rounds.stop(dd, rid)
    assert "stopped" in out
    rep = rounds.report(dd, rid)
    assert "status: stop" in rep


def test_stop_before_any_sitting(dd: DataDir):
    rid = rounds.new(dd)
    out = rounds.stop(dd, rid)
    assert "stopped" in out
    rep = rounds.report(dd, rid)
    assert "completed=0 aborted=0" in rep


def test_stop_on_terminal_round_is_idempotent_noop(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, always_complete())
    out = rounds.stop(dd, rid)
    assert "already stopped" in out


def test_recover_on_clean_terminal_round_is_noop(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, always_complete())
    out = rounds.recover(dd, rid)
    assert "already clean" in out


def test_listing_reports_all_rounds(dd: DataDir):
    r1 = rounds.new(dd)
    r2 = rounds.new(dd)
    rounds.run(dd, r2, always_complete())
    out = rounds.listing(dd)
    assert r1 in out
    assert r2 in out
    assert "in progress" in out
    assert "terminal" in out


def test_listing_empty(dd: DataDir):
    assert rounds.listing(dd) == "no rounds"


# --- recovery: simulated crash ------------------------------------------


def test_recover_repairs_shown_without_terminal_record(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, abort_then_complete(["pause"]))
    rdd = rounds._rounds_dd(dd)
    # simulate a crash: re-open a sitting and persist a question but never respond
    from antenna.clock import SystemClock
    from antenna.store import ChainLog

    clock = SystemClock()
    public = ChainLog(rdd.public_path(rid), rid, clock)
    public.append("r2_sitting_start", sitting=vr2.current_sitting(public.records) + 1)
    first = next(r for r in public.records if r['type'] == 'r2_question')
    public.append("r2_question", q_index=0, attempt_id=1, hi=first['hi'], lo=first['lo'])

    chk = vr2.verify_round(rdd, rid)
    assert chk.needs

    out = rounds.recover(dd, rid)
    assert "crash" in out
    chk2 = vr2.verify_round(rdd, rid)
    assert chk2.ok
    assert not chk2.needs


def test_recover_torn_tail_restores_newline(dd: DataDir):
    rid = rounds.new(dd)
    rdd = rounds._rounds_dd(dd)
    path = rdd.public_path(rid)
    data = path.read_bytes()
    assert data.endswith(b"\n")
    path.write_bytes(data[:-1])  # drop the final newline only
    out = rounds.recover(dd, rid)
    assert path.read_bytes() == data


def test_recover_refuses_genuinely_damaged_log(dd: DataDir):
    rid = rounds.new(dd)
    rdd = rounds._rounds_dd(dd)
    path = rdd.public_path(rid)
    data = path.read_bytes()
    path.write_bytes(data[:-5])  # truncate mid-record, not just the newline
    with pytest.raises(rounds.RoundError):
        rounds.recover(dd, rid)


# --- isolation from the parent measurement namespace ----------------------


def test_rounds_are_separate_datadir_under_parent(dd: DataDir):
    rid = rounds.new(dd)
    rdd = rounds._rounds_dd(dd)
    assert rdd.root == dd.root / "rounds"
    assert not (dd.root / f"{rid}.jsonl").exists()
    assert not dd.public_path(rid).exists()


def test_round_report_never_exposes_vault_without_terminal(dd: DataDir):
    rid = rounds.new(dd)
    with pytest.raises(rounds.RoundError):
        rounds.report(dd, rid)
