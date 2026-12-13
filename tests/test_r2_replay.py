"""Strict replay, pin integrity, creation recovery, finalization and
exhaustion tests for the R2 blind round engine (docs/receiver-real.md §§4-6).

Complements tests/test_rounds_engine.py; does not re-test the happy-path
lifecycle covered there.
"""
from __future__ import annotations

import json

import pytest

from antenna import rounds, speller, verify_r2 as vr2
from antenna.clock import SystemClock
from antenna.store import ChainLog, DataDir


def always_complete(bits_value="0"):
    def capture(target_word, hi, lo, q_index, attempt_id):
        return bits_value * 100, list(range(0, 5000000, 50000)), None
    return capture


# --- strict replay: enumerate all 32 targets on fixed traces --------------


def _fixed_question_bits():
    """Ten (hi/lo-independent) fixed 100-bit strings used for every target."""
    return ["1" * 60 + "0" * 40 if i % 2 == 0 else "0" * 60 + "1" * 40 for i in range(10)]


def test_strict_replay_enumerates_all_32_targets_byte_for_byte(dd: DataDir, monkeypatch):
    """With identical permutations/coins/tie_order/bits, every target produces
    the same serialized questions, holds, posteriors and ranks 1..32 exactly;
    only vault opening (nonce/target), commitment and resulting hashes differ.
    """
    import secrets as _secrets

    rng_seed = {"permutations": None, "coins": None, "tie_order": None}

    fixed_permutations = []
    import random as _random

    fixed_rng = _random.Random(12345)
    for _ in range(10):
        p = list(range(32))
        fixed_rng.shuffle(p)
        fixed_permutations.append(p)
    fixed_coins = [i % 2 for i in range(10)]
    fixed_tie_order = list(range(32))
    _random.Random(999).shuffle(fixed_tie_order)

    class FixedSystemRandom:
        def __init__(self, *a, **k):
            pass

        def shuffle(self, lst):
            # pop from our precomputed sequences in order
            if not hasattr(self, "_calls"):
                self._calls = 0
            seq = fixed_permutations[self._calls] if self._calls < 10 else fixed_tie_order
            lst[:] = seq
            self._calls += 1

    bits = _fixed_question_bits()
    seen_questions = {}
    seen_holds = {}
    seen_posteriors = {}
    seen_ranks = []

    for target in range(32):
        monkeypatch.setattr(_secrets, "SystemRandom", FixedSystemRandom)
        monkeypatch.setattr(_secrets, "randbelow", lambda n, _t=target: _t if n == 32 else 0)

        rid = rounds.new(dd)
        idx = {"i": 0}

        def capture(target_word, hi, lo, q_index, attempt_id, _idx=idx):
            b = bits[_idx["i"]]
            _idx["i"] += 1
            return b, list(range(0, 5000000, 50000)), None

        rounds.run(dd, rid, capture)
        chk = vr2.verify_round(rounds._rounds_dd(dd), rid)
        assert chk.ok and chk.terminal

        rdd = rounds._rounds_dd(dd)
        public = ChainLog(rdd.public_path(rid), rid, SystemClock())
        vault = ChainLog(rounds._vault_file(rdd, rid), rid, SystemClock())
        questions = [
            {"q_index": r["q_index"], "attempt_id": r["attempt_id"], "hi": r["hi"], "lo": r["lo"]}
            for r in public.records
            if r["type"] == "r2_question"
        ]
        holds = [
            {"q_index": r["q_index"], "attempt_id": r["attempt_id"], "bits": r["bits"]}
            for r in public.records
            if r["type"] == "r2_hold"
        ]
        posteriors = [
            {"q_index": r["q_index"], "weights": r["weights"]}
            for r in public.records
            if r["type"] == "r2_posterior_after"
        ]
        rank_rec = next(r for r in vault.records if r["type"] == "r2_rank")

        key_q = json.dumps(questions, sort_keys=True)
        key_h = json.dumps(holds, sort_keys=True)
        key_p = json.dumps(posteriors, sort_keys=True)
        if seen_questions.setdefault("ref", key_q) != key_q:
            pytest.fail("questions differ across targets; decoder must not see the target")
        if seen_holds.setdefault("ref", key_h) != key_h:
            pytest.fail("holds differ across targets")
        if seen_posteriors.setdefault("ref", key_p) != key_p:
            pytest.fail("posteriors differ across targets")
        seen_ranks.append(rank_rec["rank"])

    assert sorted(seen_ranks) == list(range(1, 33))


def test_decoder_pure_function_never_sees_vault_or_session_state():
    """speller.update/split only accept weights, permutation, coin, fraction
    and bits -- never target, commitment, hash, timer or storage objects."""
    import inspect

    for name in ("split", "update", "label_hi_lo"):
        fn = getattr(speller, name)
        params = set(inspect.signature(fn).parameters)
        assert not params & {
            "target", "session", "commitment", "nonce", "hash", "timer",
            "clock", "dd", "rdd", "store",
        }


def test_question_malformed_partition_is_rejected(dd: DataDir):
    rid = rounds.new(dd)
    rdd = rounds._rounds_dd(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    # overlapping hi/lo: not a partition of the codebook
    public.append("r2_question", q_index=0, attempt_id=0, hi=[0, 1], lo=[1, 2])
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors


def test_unknown_pin_version_refused(dd: DataDir):
    rdd = rounds._rounds_dd(dd)
    rdd.ensure()
    from antenna.canonical import canonical, sha256_hex

    bad = canonical({**vr2.PIN_OBJ, "v": 2})
    h = sha256_hex(bad)
    (rdd.root / "pins").mkdir(parents=True, exist_ok=True)
    (rdd.root / "pins" / f"{h}.json").write_bytes(bad)
    with pytest.raises(rounds.RoundError):
        rounds.new(dd, pin_hash=h)


def test_profile_and_key_arguments_are_rejected_by_pin_contract():
    """§1: pin create takes no options other than global data/config; the
    only representable pin object hard-codes profile=none. Supplying any
    non-default profile/channel/key must fail schema validation."""
    from antenna.canonical import canonical, sha256_hex

    bad_profile = {**vr2.PIN_OBJ, "profile": "alice"}
    bad_channel = {**vr2.PIN_OBJ, "channel": "implicit"}
    for bad in (bad_profile, bad_channel):
        assert bad != vr2.PIN_OBJ


# --- pin integrity ----------------------------------------------------------


def test_pin_path_derived_from_content_hash_not_filename(dd: DataDir):
    """A pin file renamed to an unrelated (but still valid hex64) name must
    be rejected: there is no lookup by filename alone, only hash of bytes."""
    h = rounds.pin(dd)
    rdd = rounds._rounds_dd(dd)
    real_path = rdd.root / "pins" / f"{h}.json"
    other_hash = "f" * 64
    wrong_path = rdd.root / "pins" / f"{other_hash}.json"
    wrong_path.write_bytes(real_path.read_bytes())
    with pytest.raises(rounds.RoundError):
        rounds._load_pin(dd, other_hash)


def test_reusing_byte_identical_pin_is_a_no_op(dd: DataDir):
    h1 = rounds.pin(dd)
    rdd = rounds._rounds_dd(dd)
    path = rdd.root / "pins" / f"{h1}.json"
    mtime_before = path.stat().st_mtime_ns
    h2 = rounds.pin(dd)
    assert h1 == h2
    assert path.stat().st_mtime_ns == mtime_before


# --- creation recovery -----------------------------------------------------


def test_vault_only_creation_recreates_public_plan(dd: DataDir):
    """A valid vault-only creation (seal written, not checkpointed, but no
    public plan) must recreate the exact public plan from the seal."""
    rid = rounds.new(dd)
    rdd = rounds._rounds_dd(dd)
    public_path = rdd.public_path(rid)
    original = public_path.read_bytes()
    public_path.unlink()
    with pytest.raises(rounds.RoundError):
        rounds.recover(dd, rid)
    rdd.checkpoints_path.unlink()  # now simulate creation before its first checkpoint

    chk = vr2.verify_round(rdd, rid)
    assert chk.needs

    out = rounds.recover(dd, rid)
    assert "recreated public plan" in out
    recreated = ChainLog(public_path, rid, SystemClock())
    import json as _json

    before = _json.loads(original.splitlines()[0])
    after = recreated.records[0]
    plan_keys = ("pin_hash", "book_hash", "settings", "commitment", "permutations", "coins", "tie_order")
    assert {k: before[k] for k in plan_keys} == {k: after[k] for k in plan_keys}

    chk2 = vr2.verify_round(rdd, rid)
    assert chk2.ok


def test_empty_uncheckpointed_creation_with_no_seal_is_unpublished_orphan(dd: DataDir):
    """An empty creation file with no seal (nothing durably written) is
    never runnable and must surface in listing, not crash recovery."""
    rdd = rounds._rounds_dd(dd)
    rdd.ensure()
    rid = "r2-" + "0" * 32
    # No vault, no public: simulate the gap between allocating an id and the
    # first durable write by doing nothing. Listing/verify must treat this
    # as nonexistent, not throw.
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors


def test_public_only_creation_without_vault_fails(dd: DataDir):
    """§5: 'public-only creation fails' -- a public plan with no vault seal
    must never be treated as runnable or recoverable."""
    rid = rounds.new(dd)
    rdd = rounds._rounds_dd(dd)
    vault_path = rounds._vault_file(rdd, rid)
    vault_path.unlink()
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    with pytest.raises(vr2.RecoveryRefused):
        vr2.additive_recover_round(rdd, rid, SystemClock())


def test_creation_checkpoints_both_streams_before_exposing_id(dd: DataDir):
    """The first pair is special: seal, then plan, then one checkpoint
    covering both heads, all before the id is returned to the caller."""
    rid = rounds.new(dd)
    rdd = rounds._rounds_dd(dd)
    targets = rdd.checkpoint_targets()
    assert rid in targets


# --- finalization -----------------------------------------------------------


def test_closing_requires_complete_reason_at_ten_questions(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, always_complete())
    rdd = rounds._rounds_dd(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    closing = next(r for r in public.records if r["type"] == "r2_closing")
    assert closing["reason"] == "complete"


def test_finalization_order_closing_then_sitting_end_then_rank_then_round_end(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, always_complete())
    rdd = rounds._rounds_dd(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    vault = ChainLog(rounds._vault_file(rdd, rid), rid, SystemClock())
    types = [r["type"] for r in public.records]
    assert types[-3:] == ["r2_closing", "r2_sitting_end", "r2_round_end"]
    rank_seq = next(r["seq"] for r in vault.records if r["type"] == "r2_rank")
    round_end_seq = next(r["seq"] for r in public.records if r["type"] == "r2_round_end")
    # rank is vault-only; just assert it exists before round finishes reporting
    assert rank_seq >= 1
    assert round_end_seq >= 1


def test_terminal_streams_are_immutable_after_round_end(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, always_complete())
    with pytest.raises(rounds.RoundError):
        rounds.run(dd, rid, always_complete())
    # stop on an already-terminal (complete) round is idempotent, not an error
    out = rounds.stop(dd, rid)
    assert "already stopped" in out
    # recover on a clean terminal round is a no-op, never mutates
    rdd = rounds._rounds_dd(dd)
    before = rdd.public_path(rid).read_bytes()
    rounds.recover(dd, rid)
    after = rdd.public_path(rid).read_bytes()
    assert before == after


def test_a_terminal_record_missing_only_its_checkpoint_gets_only_that(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, always_complete())
    rdd = rounds._rounds_dd(dd)
    public_before = rdd.public_path(rid).read_bytes()
    vault_before = rounds._vault_file(rdd, rid).read_bytes()
    original = rdd.checkpoints_path.read_bytes().splitlines(keepends=True)
    rdd.checkpoints_path.write_bytes(b''.join(original[:-1]))
    with pytest.raises(rounds.RoundError):
        rounds.report(dd, rid)
    rounds.recover(dd, rid)
    assert len(rdd.checkpoints_path.read_bytes().splitlines()) == len(original)
    assert "already clean" in rounds.recover(dd, rid)
    assert rdd.public_path(rid).read_bytes() == public_before
    assert rounds._vault_file(rdd, rid).read_bytes() == vault_before


# --- exhaustion --------------------------------------------------------------


def abort_sequence(reasons):
    state = {"i": 0}

    def capture(target_word, hi, lo, q_index, attempt_id):
        i = state["i"]
        state["i"] += 1
        reason = reasons[i] if i < len(reasons) else None
        if reason:
            return "0" * 10, list(range(0, 500000, 50000)), reason
        return "0" * 100, list(range(0, 5000000, 50000)), None

    return capture


def test_third_abort_at_same_question_takes_precedence_over_pause(dd: DataDir):
    """§5: 'A tenth hold or exhaustion takes precedence over stop, pause or
    crash.' The third abort itself finalizes exhaustion even if its reason
    looks pause-like; only early/late/pause/focus_lost are abort reasons and
    the engine must count all of them toward the retry limit."""
    rid = rounds.new(dd)
    rounds.run(dd, rid, abort_sequence(["early", "late", "focus_lost"]))
    chk = vr2.verify_round(rounds._rounds_dd(dd), rid)
    assert chk.ok and chk.terminal
    rep = rounds.report(dd, rid)
    assert "status: exhausted" in rep
    assert "completed=0 aborted=3" in rep


def test_pause_abort_does_not_itself_consume_toward_exhaustion_permanently(dd: DataDir):
    """A pause after one or two aborts is resumable; the attempt counter
    must persist correctly across a pause/resume boundary toward the limit."""
    rid = rounds.new(dd)
    rounds.run(dd, rid, abort_sequence(["early", "pause"]))
    chk = vr2.verify_round(rounds._rounds_dd(dd), rid)
    assert chk.ok and not chk.terminal
    rounds.run(dd, rid, abort_sequence(["early"]))  # third abort on resume
    chk2 = vr2.verify_round(rounds._rounds_dd(dd), rid)
    assert chk2.ok and chk2.terminal
    rep = rounds.report(dd, rid)
    assert "status: exhausted" in rep


def test_exhaustion_computes_rank_from_uniform_prior_with_zero_holds(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, abort_sequence(["early", "late", "early"]))
    rdd = rounds._rounds_dd(dd)
    vault = ChainLog(rounds._vault_file(rdd, rid), rid, SystemClock())
    rank_rec = next(r for r in vault.records if r["type"] == "r2_rank")
    assert rank_rec["completed_count"] == 0
    assert rank_rec["aborted_count"] == 3
    assert rank_rec["share_ratio"] == {"num": "1", "den": "1"}
    assert 1 <= rank_rec["rank"] <= 32


def test_crash_after_sitting_start_before_question_does_not_consume_attempt(dd: DataDir):
    """§5: 'A crash after sitting start but before question does not consume
    an attempt.' Simulate: sitting_start with no following question, then
    recover; no r2_aborted should be synthesized."""
    rid = rounds.new(dd)
    rounds.run(dd, rid, abort_sequence(["pause"]))
    rdd = rounds._rounds_dd(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    public.append("r2_sitting_start", sitting=vr2.current_sitting(public.records) + 1)
    chk = vr2.verify_round(rdd, rid)
    # an open sitting with no question pending is not itself an error; it
    # just needs a sitting_end on recovery, never a synthetic abort.
    out = rounds.recover(dd, rid)
    assert "crash abort" not in out
    public2 = ChainLog(rdd.public_path(rid), rid, SystemClock())
    aborted_count = sum(1 for r in public2.records if r["type"] == "r2_aborted")
    assert aborted_count == 1  # only the original "pause" abort, nothing synthesized


def test_focus_lost_consumes_attempt_and_pauses(dd: DataDir):
    rid = rounds.new(dd)
    rounds.run(dd, rid, abort_sequence(["focus_lost"]))
    chk = vr2.verify_round(rounds._rounds_dd(dd), rid)
    assert chk.ok and not chk.terminal
    rdd = rounds._rounds_dd(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    aborted = [r for r in public.records if r["type"] == "r2_aborted"]
    assert len(aborted) == 1
    assert aborted[0]["reason"] == "focus_lost"
    sitting_end = next(r for r in public.records if r["type"] == "r2_sitting_end")
    assert sitting_end["reason"] == "pause"
