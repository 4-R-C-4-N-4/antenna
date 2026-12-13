"""Standalone tests for antenna.r2_checkpoint (docs/receiver-real.md §5).

Fault matrix: up-to-date, stale, absent, repairable missing-LF, and
unrepairable damage, plus atomic-replacement and isolation guarantees.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from antenna.clock import FakeClock
from antenna.r2_checkpoint import CheckpointError, append_checkpoint, validate
from antenna.store import ChainLog, DataDir


def make_round(rdd: DataDir, rid: str, clock) -> None:
    rdd.ensure()
    public = ChainLog(rdd.public_path(rid), rid, clock)
    public.append("r2_plan", pin_hash="a" * 64)
    vault = ChainLog(rdd.vault_path(rid), rid, clock)
    vault.append("r2_seal", nonce="b" * 64)


def add_hold(rdd: DataDir, rid: str, clock) -> None:
    public = ChainLog(rdd.public_path(rid), rid, clock)
    public.append("r2_hold", q_index=0)


@pytest.fixture
def rdd(tmp_path: Path) -> DataDir:
    return DataDir(tmp_path / "rounds")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def test_append_then_validate_up_to_date(rdd, clock):
    rid = "r2-" + "1" * 32
    make_round(rdd, rid, clock)
    append_checkpoint(rdd, rid, clock)
    assert validate(rdd, rid) is True


def test_absent_checkpoint_returns_false(rdd, clock):
    rid = "r2-" + "2" * 32
    make_round(rdd, rid, clock)
    assert validate(rdd, rid) is False


def test_no_checkpoint_file_at_all_returns_false(tmp_path):
    rdd = DataDir(tmp_path / "rounds")
    rid = "r2-" + "3" * 32
    assert validate(rdd, rid) is False


def test_stale_after_log_advances_past_checkpoint(rdd, clock):
    rid = "r2-" + "4" * 32
    make_round(rdd, rid, clock)
    append_checkpoint(rdd, rid, clock)
    add_hold(rdd, rid, clock)
    assert validate(rdd, rid) is False
    append_checkpoint(rdd, rid, clock)
    assert validate(rdd, rid) is True


def test_append_checkpoint_requires_nonempty_logs(rdd, clock):
    rid = "r2-" + "5" * 32
    rdd.ensure()
    with pytest.raises(CheckpointError):
        append_checkpoint(rdd, rid, clock)


def test_append_checkpoint_requires_vault(rdd, clock):
    rid = "r2-" + "6" * 32
    rdd.ensure()
    public = ChainLog(rdd.public_path(rid), rid, clock)
    public.append("r2_plan", pin_hash="a" * 64)
    with pytest.raises(CheckpointError):
        append_checkpoint(rdd, rid, clock)


def test_multiple_rounds_isolated_in_shared_chain(rdd, clock):
    rid_a = "r2-" + "7" * 32
    rid_b = "r2-" + "8" * 32
    make_round(rdd, rid_a, clock)
    make_round(rdd, rid_b, clock)
    append_checkpoint(rdd, rid_a, clock)
    append_checkpoint(rdd, rid_b, clock)
    assert validate(rdd, rid_a) is True
    assert validate(rdd, rid_b) is True
    add_hold(rdd, rid_a, clock)
    assert validate(rdd, rid_a) is False
    assert validate(rdd, rid_b) is True  # untouched round stays unaffected


def test_missing_final_lf_is_repairable_not_damage(rdd, clock):
    rid = "r2-" + "9" * 32
    make_round(rdd, rid, clock)
    append_checkpoint(rdd, rid, clock)
    path = rdd.checkpoints_path
    data = path.read_bytes()
    assert data.endswith(b"\n")
    path.write_bytes(data[:-1])  # tear off exactly one trailing LF

    assert validate(rdd, rid, repair=False) is False

    assert validate(rdd, rid, repair=True) is True
    assert path.read_bytes() == data  # byte-identical after repair

    # idempotent: a second repair pass on an already-clean chain is a no-op
    assert validate(rdd, rid, repair=True) is True
    assert path.read_bytes() == data


def test_missing_lf_repair_leaves_other_rounds_readable(rdd, clock):
    rid_a = "r2-" + "a" * 32
    rid_b = "r2-" + "b" * 32
    make_round(rdd, rid_a, clock)
    make_round(rdd, rid_b, clock)
    append_checkpoint(rdd, rid_a, clock)
    append_checkpoint(rdd, rid_b, clock)
    path = rdd.checkpoints_path
    data = path.read_bytes()
    path.write_bytes(data[:-1])

    assert validate(rdd, rid_a, repair=True) is True
    assert validate(rdd, rid_b) is True


def test_torn_partial_write_is_not_lf_repairable(rdd, clock):
    rid = "r2-" + "c" * 32
    make_round(rdd, rid, clock)
    append_checkpoint(rdd, rid, clock)
    path = rdd.checkpoints_path
    data = path.read_bytes()
    # Simulate a short write: chop off more than just the trailing newline.
    path.write_bytes(data[:-10])

    with pytest.raises(CheckpointError):
        validate(rdd, rid, repair=False)
    with pytest.raises(CheckpointError):
        validate(rdd, rid, repair=True)


def test_corrupted_hash_is_damage_not_stale(rdd, clock):
    rid = "r2-" + "d" * 32
    make_round(rdd, rid, clock)
    append_checkpoint(rdd, rid, clock)
    path = rdd.checkpoints_path
    data = path.read_bytes()
    corrupted = data.replace(b'"hash":"', b'"hash":"f', 1)
    assert corrupted != data
    path.write_bytes(corrupted)

    with pytest.raises(CheckpointError):
        validate(rdd, rid, repair=False)
    with pytest.raises(CheckpointError):
        validate(rdd, rid, repair=True)


def test_bad_sequence_number_is_damage(rdd, clock):
    rid = "r2-" + "e" * 32
    make_round(rdd, rid, clock)
    append_checkpoint(rdd, rid, clock)
    path = rdd.checkpoints_path
    data = path.read_bytes()
    corrupted = data.replace(b'"seq":0', b'"seq":7', 1)
    assert corrupted != data
    path.write_bytes(corrupted)

    with pytest.raises(CheckpointError):
        validate(rdd, rid)


def test_missing_previously_checkpointed_bytes_is_damage(rdd, clock):
    rid = "r2-" + "f" * 32
    make_round(rdd, rid, clock)
    add_hold(rdd, rid, clock)
    append_checkpoint(rdd, rid, clock)  # checkpoint now claims seq=1 for public
    # Truncate the public log back to just the plan record (lose a checkpointed append).
    public_path = rdd.public_path(rid)
    lines = public_path.read_bytes().splitlines(keepends=True)
    public_path.write_bytes(lines[0])

    with pytest.raises(CheckpointError):
        validate(rdd, rid)


def test_diverged_head_at_same_seq_is_damage(rdd, clock):
    rid = "r2-" + "1a" + "0" * 30
    make_round(rdd, rid, clock)
    append_checkpoint(rdd, rid, clock)
    vault_path = rdd.vault_path(rid)
    original = vault_path.read_bytes()
    # Rewrite the vault log with a different (but still self-consistent) record
    # at seq 0, diverging from what the checkpoint recorded.
    other = ChainLog(rdd.vault_path(rid.replace("1a", "1b", 1)), rid, clock)
    other.append("r2_seal", nonce="c" * 64)
    diverged = other.path.read_bytes()
    assert diverged != original
    vault_path.write_bytes(diverged.replace(rid.replace("1a", "1b", 1).encode(), rid.encode()))

    with pytest.raises(CheckpointError):
        validate(rdd, rid)


def test_round_without_vault_but_with_public_is_absent_or_damaged(rdd, clock):
    rid = "r2-" + "2" * 32 + "x"[:0]  # keep well-formed, unique rid not reused elsewhere
    rid = "r2-" + ("2c" * 16)
    rdd.ensure()
    public = ChainLog(rdd.public_path(rid), rid, clock)
    public.append("r2_plan", pin_hash="a" * 64)
    assert validate(rdd, rid) is False


def test_atomic_replacement_preserves_prior_rounds_on_crash_simulation(rdd, clock, monkeypatch):
    rid_a = "r2-" + "3d" * 16
    rid_b = "r2-" + "4e" * 16
    make_round(rdd, rid_a, clock)
    append_checkpoint(rdd, rid_a, clock)
    before = rdd.checkpoints_path.read_bytes()

    make_round(rdd, rid_b, clock)

    real_replace = os.replace
    calls = {"n": 0}

    def flaky_replace(src, dst):
        calls["n"] += 1
        raise OSError("simulated crash before replace")

    monkeypatch.setattr(os, "replace", flaky_replace)
    with pytest.raises(OSError):
        append_checkpoint(rdd, rid_b, clock)
    monkeypatch.setattr(os, "replace", real_replace)

    # Previous round's checkpoint is untouched and still valid.
    assert rdd.checkpoints_path.read_bytes() == before
    assert validate(rdd, rid_a) is True
    assert validate(rdd, rid_b) is False  # never got a checkpoint

    # Retry succeeds and recognizes the valid new head without duplication.
    append_checkpoint(rdd, rid_b, clock)
    assert validate(rdd, rid_b) is True
    assert validate(rdd, rid_a) is True


def test_no_temp_files_left_after_successful_append(rdd, clock):
    rid = "r2-" + "5f" * 16
    make_round(rdd, rid, clock)
    append_checkpoint(rdd, rid, clock)
    leftovers = [p for p in rdd.checkpoints_path.parent.glob(".*.tmp-*") if p.is_file()]
    assert leftovers == []
