"""Strict acquisition replay validation for verify_r2 (review 15).

These tests exercise antenna.verify_r2 directly against hand-built public
and vault streams so they do not depend on the live writer (antenna.rounds),
which still emits the old sitting_end/closing order and is owned by the
parent track. Round-trip through antenna.rounds for the parts that are not
order-sensitive (pin creation, plan/seal writing).
"""
from __future__ import annotations

import pytest

from antenna import rounds, speller, verify_r2 as vr2
from antenna.canonical import canonical, sha256_hex
from antenna.clock import SystemClock
from antenna.store import ChainLog, DataDir


def _new_round(dd: DataDir) -> tuple[str, DataDir, dict]:
    rid = rounds.new(dd)
    rdd = rounds._rounds_dd(dd)
    vault = ChainLog(rounds._vault_file(rdd, rid), rid, SystemClock())
    plan = vault.records[0]["plan"]
    return rid, rdd, plan


def _append_correct_question(public: ChainLog, plan: dict, weights: list[int], q: int, attempt: int = 0):
    side_a, side_b = speller.split(weights, plan["permutations"][q])
    hi, lo = speller.label_hi_lo(side_a, side_b, plan["coins"][q])
    public.append("r2_question", q_index=q, attempt_id=attempt, hi=hi, lo=lo)
    return hi, lo


# --- pin integrity ----------------------------------------------------------


def test_pin_integrity_rejects_pin_file_altered_on_disk(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    pin_path = rdd.root / "pins" / f"{plan['pin_hash']}.json"
    # Corrupt content bytes while leaving the filename (content-hash) alone.
    pin_path.write_bytes(canonical({**vr2.PIN_OBJ, "profile": "alice"}))
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    assert any("altered on disk" in e for e in chk.errors)


def test_pin_integrity_rejects_wrong_version_pin_even_if_hash_matches_itself(dd: DataDir):
    """A pin file that is internally self-consistent (its bytes hash to its
    own filename) but is not the v1 object must still be refused."""
    rid, rdd, plan = _new_round(dd)
    bad_pin = canonical({**vr2.PIN_OBJ, "v": 2})
    bad_hash = sha256_hex(bad_pin)
    (rdd.root / "pins" / f"{bad_hash}.json").write_bytes(bad_pin)

    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    vault = ChainLog(rounds._vault_file(rdd, rid), rid, SystemClock())
    # Point a fresh round's plan/seal at the bad pin hash by hand.
    new_plan = {**plan, "pin_hash": bad_hash}
    new_commitment_nonce = "a" * 64
    vault2 = ChainLog(rounds._vault_file(rdd, "r2-" + "1" * 32), "r2-" + "1" * 32, SystemClock())
    vault2.append("r2_seal", nonce=new_commitment_nonce, target=0, plan={
        **new_plan, "commitment": vr2.commitment_hash(new_commitment_nonce, 0),
    })
    public2 = ChainLog(rdd.public_path("r2-" + "1" * 32), "r2-" + "1" * 32, SystemClock())
    public2.append("r2_plan", **{**new_plan, "commitment": vr2.commitment_hash(new_commitment_nonce, 0)})

    chk = vr2.verify_round(rdd, "r2-" + "1" * 32)
    assert chk.errors
    assert any("not the v1 neutral pin" in e for e in chk.errors)


def test_verify_pin_integrity_helper_accepts_the_real_pin(dd: DataDir):
    h = rounds.pin(dd)
    rdd = rounds._rounds_dd(dd)
    assert vr2.verify_pin_integrity(rdd, h) is None


def test_verify_pin_integrity_helper_rejects_missing_pin_file(dd: DataDir):
    rdd = rounds._rounds_dd(dd)
    rdd.ensure()
    assert vr2.verify_pin_integrity(rdd, "0" * 64) is not None


# --- strict replay split ----------------------------------------------------


def test_hand_crafted_question_not_matching_deterministic_split_is_rejected(dd: DataDir):
    """A valid hi/lo partition that is NOT the deterministic split derived
    from weights/permutation/coin must be rejected, not merely checked for
    being a partition."""
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    # A legal partition of 0..31 that almost certainly disagrees with the
    # pinned greedy split for uniform weights.
    hi = list(range(16))
    lo = list(range(16, 32))
    public.append("r2_question", q_index=0, attempt_id=0, hi=hi, lo=lo)
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    assert any("does not match the deterministic split" in e for e in chk.errors)


def test_correctly_derived_question_is_accepted(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    weights = [1] * 32
    _append_correct_question(public, plan, weights, 0)
    chk = vr2.verify_round(rdd, rid)
    assert chk.ok


def test_retry_must_repeat_the_same_partition(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    weights = [1] * 32
    hi, lo = _append_correct_question(public, plan, weights, 0, attempt=0)
    public.append(
        "r2_aborted", q_index=0, attempt_id=0, bits="0" * 5, n_bits=5,
        offsets_us=[0, 1000, 2000, 3000, 4000], reason="early",
    )
    # attempt 1 swaps one index between hi/lo -- still a legal partition,
    # but not a repeat of the shown split.
    bad_hi = sorted(set(hi) - {hi[0]} | {lo[0]})
    bad_lo = sorted(set(lo) - {lo[0]} | {hi[0]})
    public.append("r2_question", q_index=0, attempt_id=1, hi=bad_hi, lo=bad_lo)
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    assert any(
        "retry did not repeat the same partition" in e or "does not match the deterministic split" in e
        for e in chk.errors
    )


# --- offsets -----------------------------------------------------------------


def test_hold_with_non_monotonic_offsets_is_rejected(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    weights = [1] * 32
    hi, lo = _append_correct_question(public, plan, weights, 0)
    public.append(
        "r2_hold", q_index=0, attempt_id=0, bits="0" * 100,
        n_bits=100, offsets_us=[0] + list(range(1000, 100000, 1000))[:98] + [500],
    )
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    assert any("offsets_us" in e for e in chk.errors)


def test_hold_with_offsets_length_mismatch_is_rejected(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    weights = [1] * 32
    _append_correct_question(public, plan, weights, 0)
    public.append(
        "r2_hold", q_index=0, attempt_id=0, bits="0" * 100,
        n_bits=100, offsets_us=list(range(0, 99000, 1000)),  # 99, not 100
    )
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    assert any("offsets_us" in e for e in chk.errors)


def test_aborted_with_duplicate_offsets_is_rejected(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    weights = [1] * 32
    _append_correct_question(public, plan, weights, 0)
    public.append(
        "r2_aborted", q_index=0, attempt_id=0, bits="0" * 5, n_bits=5,
        offsets_us=[0, 1000, 1000, 2000, 3000], reason="early",
    )
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    assert any("offsets_us" in e for e in chk.errors)


def test_hold_with_strictly_increasing_offsets_is_accepted(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    weights = [1] * 32
    _append_correct_question(public, plan, weights, 0)
    public.append(
        "r2_hold", q_index=0, attempt_id=0, bits="0" * 100,
        n_bits=100, offsets_us=list(range(0, 100000, 1000)),
    )
    chk = vr2.verify_round(rdd, rid)
    assert chk.ok


# --- terminal order / finalization prefix -----------------------------------


def _build_through_q9(public: ChainLog, plan: dict) -> list[int]:
    weights = [1] * 32
    for q in range(9):
        hi, lo = _append_correct_question(public, plan, weights, q)
        bits = "0" * 100
        public.append("r2_hold", q_index=q, attempt_id=0, bits=bits, n_bits=100, offsets_us=list(range(0, 100000, 1000)))
        weights = speller.update(weights, hi, lo, (1, 2), bits)
        public.append("r2_posterior_after", q_index=q, attempt_id=0, weights=[str(w) for w in weights])
    return weights


def test_closing_before_sitting_end_is_the_only_accepted_terminal_order(dd: DataDir):
    """receiver-real.md §5 step order: closing(reason), then (if a sitting
    is open) sitting_end(reason), then vault rank, then round_end."""
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    vault = ChainLog(rounds._vault_file(rdd, rid), rid, SystemClock())
    public.append("r2_sitting_start", sitting=1)
    weights = _build_through_q9(public, plan)
    hi, lo = _append_correct_question(public, plan, weights, 9)
    bits = "0" * 100
    public.append("r2_hold", q_index=9, attempt_id=0, bits=bits, n_bits=100, offsets_us=list(range(0, 100000, 1000)))
    weights = speller.update(weights, hi, lo, (1, 2), bits)
    public.append("r2_posterior_after", q_index=9, attempt_id=0, weights=[str(w) for w in weights])

    public.append("r2_closing", reason="complete")
    public.append("r2_sitting_end", sitting=1, reason="complete")
    target = vault.records[0]["target"]
    rank, ratio = vr2.compute_rank(weights, plan["tie_order"], target)
    vault.append("r2_rank", rank=rank, share_ratio={"num": ratio[0], "den": ratio[1]}, completed_count=10, aborted_count=0)
    public.append("r2_round_end", reason="complete", completed_count=10, aborted_count=0)

    chk = vr2.verify_round(rdd, rid)
    assert chk.ok and chk.terminal


def test_old_writer_order_sitting_end_then_closing_is_now_rejected(dd: DataDir):
    """The old (wrong) order -- sitting_end before closing -- must be
    rejected by strict verification even though antenna.rounds still
    produces it; the parent track owns fixing the live writer."""
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    vault = ChainLog(rounds._vault_file(rdd, rid), rid, SystemClock())
    public.append("r2_sitting_start", sitting=1)
    weights = _build_through_q9(public, plan)
    hi, lo = _append_correct_question(public, plan, weights, 9)
    bits = "0" * 100
    public.append("r2_hold", q_index=9, attempt_id=0, bits=bits, n_bits=100, offsets_us=list(range(0, 100000, 1000)))
    weights = speller.update(weights, hi, lo, (1, 2), bits)
    public.append("r2_posterior_after", q_index=9, attempt_id=0, weights=[str(w) for w in weights])

    # Wrong order: sitting_end BEFORE closing.
    public.append("r2_sitting_end", sitting=1, reason="complete")
    public.append("r2_closing", reason="complete")
    target = vault.records[0]["target"]
    rank, ratio = vr2.compute_rank(weights, plan["tie_order"], target)
    vault.append("r2_rank", rank=rank, share_ratio={"num": ratio[0], "den": ratio[1]}, completed_count=10, aborted_count=0)
    public.append("r2_round_end", reason="complete", completed_count=10, aborted_count=0)

    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    assert any("must come after closing" in e for e in chk.errors)


def test_round_end_before_closing_is_rejected(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    vault = ChainLog(rounds._vault_file(rdd, rid), rid, SystemClock())
    weights = _build_through_q9(public, plan)
    hi, lo = _append_correct_question(public, plan, weights, 9)
    bits = "0" * 100
    public.append("r2_hold", q_index=9, attempt_id=0, bits=bits, n_bits=100, offsets_us=list(range(0, 100000, 1000)))
    weights = speller.update(weights, hi, lo, (1, 2), bits)
    public.append("r2_posterior_after", q_index=9, attempt_id=0, weights=[str(w) for w in weights])
    public.append("r2_round_end", reason="complete", completed_count=10, aborted_count=0)
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    assert any("round_end before closing" in e for e in chk.errors)


def test_round_end_while_sitting_still_open_is_rejected(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    vault = ChainLog(rounds._vault_file(rdd, rid), rid, SystemClock())
    public.append("r2_sitting_start", sitting=1)
    weights = _build_through_q9(public, plan)
    hi, lo = _append_correct_question(public, plan, weights, 9)
    bits = "0" * 100
    public.append("r2_hold", q_index=9, attempt_id=0, bits=bits, n_bits=100, offsets_us=list(range(0, 100000, 1000)))
    weights = speller.update(weights, hi, lo, (1, 2), bits)
    public.append("r2_posterior_after", q_index=9, attempt_id=0, weights=[str(w) for w in weights])
    public.append("r2_closing", reason="complete")
    target = vault.records[0]["target"]
    rank, ratio = vr2.compute_rank(weights, plan["tie_order"], target)
    vault.append("r2_rank", rank=rank, share_ratio={"num": ratio[0], "den": ratio[1]}, completed_count=10, aborted_count=0)
    # No sitting_end for the still-open sitting before round_end.
    public.append("r2_round_end", reason="complete", completed_count=10, aborted_count=0)
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    assert any("round_end while sitting still open" in e for e in chk.errors)


def test_terminal_sitting_end_reason_must_match_closing_reason(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    vault = ChainLog(rounds._vault_file(rdd, rid), rid, SystemClock())
    public.append("r2_sitting_start", sitting=1)
    weights = _build_through_q9(public, plan)
    hi, lo = _append_correct_question(public, plan, weights, 9)
    bits = "0" * 100
    public.append("r2_hold", q_index=9, attempt_id=0, bits=bits, n_bits=100, offsets_us=list(range(0, 100000, 1000)))
    weights = speller.update(weights, hi, lo, (1, 2), bits)
    public.append("r2_posterior_after", q_index=9, attempt_id=0, weights=[str(w) for w in weights])
    public.append("r2_closing", reason="complete")
    public.append("r2_sitting_end", sitting=1, reason="exhausted")
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
    assert any("must match closing's reason" in e for e in chk.errors)


def test_duplicate_terminal_sitting_end_is_rejected(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    public.append("r2_sitting_start", sitting=1)
    weights = _build_through_q9(public, plan)
    hi, lo = _append_correct_question(public, plan, weights, 9)
    bits = "0" * 100
    public.append("r2_hold", q_index=9, attempt_id=0, bits=bits, n_bits=100, offsets_us=list(range(0, 100000, 1000)))
    weights = speller.update(weights, hi, lo, (1, 2), bits)
    public.append("r2_posterior_after", q_index=9, attempt_id=0, weights=[str(w) for w in weights])
    public.append("r2_closing", reason="complete")
    public.append("r2_sitting_end", sitting=1, reason="complete")
    public.append("r2_sitting_end", sitting=1, reason="complete")
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors


# --- schema / pin contract (control, no behavior overlap with test_r2_replay) --


def test_recompute_weights_uses_pin_fraction_not_a_hardcoded_half(monkeypatch, dd: DataDir):
    """Guards against regressing to a dead/hardcoded (1, 2) fraction: a
    non-1/2 fraction must actually bias recompute_weights' output."""
    assert vr2.pin_fraction_of(vr2.PIN_OBJ) == (1, 2)
    biased = speller.update([1] * 32, [0], list(range(1, 32)), (1, 4), "1")
    unbiased = speller.update([1] * 32, [0], list(range(1, 32)), (1, 2), "1")
    assert biased != unbiased


def test_schema_rejects_boolean_in_integer_field(dd: DataDir):
    rid, rdd, plan = _new_round(dd)
    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    public.append("r2_sitting_start", sitting=True)
    chk = vr2.verify_round(rdd, rid)
    assert chk.errors
