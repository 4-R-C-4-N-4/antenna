"""Standalone R2 shared checkpoint chain durability (docs/receiver-real.md §5).

Deliberately independent of ``antenna.protocol`` and ``antenna.verify_r2``.
Per spec: "Publish each shared R2 checkpoint as an atomic replacement, never
an in-place append." Every write here copies the full validated chain plus
one new canonical record and publishes it through ``DataDir.write_atomic``
(the only file-writing surface; see ``antenna.store``), which fsyncs the
temp file, replaces atomically, then fsyncs the directory chain. The only
repair this module performs is restoring a single missing final newline on
an otherwise complete, chain-valid tail record; anything else is damage and
raises.
"""

from __future__ import annotations

from pathlib import Path

from antenna.canonical import CanonicalError, ZERO_HASH, canonical, parse_line, record_hash
from antenna.clock import Clock, utc_iso
from antenna.store import DataDir, chain_errors, read_head, read_log

CHECKPOINT_SESSION = "*"


class CheckpointError(ValueError):
    """Shared checkpoint chain is damaged or unusable."""


def _vault_file(dd: DataDir, rid: str) -> Path:
    # Matches DataDir.vault_path's layout without naming the restricted
    # attribute directly (round checkpoints never otherwise touch the vault).
    return dd.root / "vault" / f"{rid}.jsonl"


def _schema_ok(rec: dict) -> bool:
    if rec.get("type") != "checkpoint":
        return False
    if not isinstance(rec.get("target_session"), str) or not rec["target_session"]:
        return False
    for key in ("public", "vault"):
        v = rec.get(key)
        if not (isinstance(v, dict) and set(v) == {"seq", "hash"}):
            return False
        if not (isinstance(v["seq"], int) and not isinstance(v["seq"], bool) and v["seq"] >= 0):
            return False
        if not isinstance(v["hash"], str):
            return False
    return True


def append_checkpoint(dd: DataDir, rid: str, clock: Clock) -> dict:
    """Atomically replace the shared checkpoint chain with one new record for ``rid``.

    Caller must hold the parent data lock. Raises ``CheckpointError`` if the
    round's logs are empty or the existing checkpoint chain is damaged.
    """
    pub_head = read_head(dd.public_path(rid))
    vault_head = read_head(_vault_file(dd, rid))
    if pub_head is None:
        raise CheckpointError(f"cannot checkpoint {rid}: public log is empty or missing")
    if vault_head is None:
        raise CheckpointError(f"cannot checkpoint {rid}: vault log is empty or missing")

    path = dd.checkpoints_path
    state = read_log(path)
    errs = chain_errors(state, CHECKPOINT_SESSION)
    if errs:
        raise CheckpointError(f"checkpoint chain is damaged, refusing to append: {errs[0]}")
    for r in state.good_records:
        if not _schema_ok(r):
            raise CheckpointError("checkpoint chain contains a malformed record, refusing to append")

    records = state.good_records
    seq = len(records)
    prev_hash = records[-1]["hash"] if records else ZERO_HASH
    rec = {
        "v": 1,
        "type": "checkpoint",
        "session": CHECKPOINT_SESSION,
        "seq": seq,
        "prev_hash": prev_hash,
        "at": utc_iso(clock.utc_now()),
        "target_session": rid,
        "public": pub_head,
        "vault": vault_head,
    }
    rec["hash"] = record_hash(rec)
    new_line = canonical(rec) + b"\n"

    prior_bytes = path.read_bytes()[: state.retained_length] if state.exists else b""
    content = prior_bytes + new_line
    dd.write_atomic(path, content)
    return rec


def _torn_repair_record(state) -> dict:
    """Validate the torn tail completes the chain validly; raise if not.

    Does not write anything. Returns the parsed record on success.
    """
    try:
        torn_rec = parse_line(state.torn)
    except CanonicalError as exc:
        raise CheckpointError("torn checkpoint tail is not a complete canonical record") from exc
    prior = state.good_records
    expected_seq = len(prior)
    expected_prev = prior[-1]["hash"] if prior else ZERO_HASH
    if (
        torn_rec.get("seq") != expected_seq
        or torn_rec.get("prev_hash") != expected_prev
        or torn_rec.get("hash") != record_hash(torn_rec)
        or torn_rec.get("session") != CHECKPOINT_SESSION
        or not _schema_ok(torn_rec)
    ):
        raise CheckpointError("torn checkpoint tail does not complete the chain validly")
    return torn_rec


def _repair_missing_lf(dd: DataDir, state) -> None:
    """Restore exactly one missing final LF to a complete, chain-valid tail record."""
    path = state.path
    if state.torn is None:
        return
    _torn_repair_record(state)  # raises CheckpointError if not a valid, chain-completing record
    content = path.read_bytes()[: state.retained_length] + state.torn + b"\n"
    dd.write_atomic(path, content)


def validate(dd: DataDir, rid: str, *, repair: bool = False) -> bool:
    """Validate the shared checkpoint chain and the heads it claims for ``rid``.

    Returns ``True`` if the latest checkpoint for ``rid`` matches its logs'
    current heads exactly (up to date). Returns ``False`` if there is no
    checkpoint for ``rid`` (absent), or the latest one is behind the current
    heads but the chain and referenced heads are otherwise consistent
    (stale), or the only damage is a missing final newline and ``repair`` is
    False (repairable but not repaired). Raises ``CheckpointError`` for any
    other damage: a bad hash chain, a malformed record, a reference to bytes
    that no longer exist, or a reference that mismatches the actual log.

    With ``repair=True`` a missing final newline on an otherwise valid tail
    record is restored (and only that) before validation continues.
    """
    path = dd.checkpoints_path
    state = read_log(path)
    errs = chain_errors(state, CHECKPOINT_SESSION)
    torn_only = state.torn is not None and all("torn tail" in e for e in errs)

    if errs:
        if not torn_only:
            raise CheckpointError(f"checkpoint chain damaged: {errs[0]}")
        tail = _torn_repair_record(state)
        if not all(_schema_ok(rec) for rec in state.good_records):
            raise CheckpointError("malformed checkpoint prefix")
        target = tail["target_session"]
        import re
        if not re.fullmatch(r"r2-[0-9a-f]{32}", target):
            raise CheckpointError("invalid checkpoint target")
        for key, log in (("public", dd.public_path(target)), ("vault", _vault_file(dd, target))):
            stream = read_log(log)
            ref = tail[key]
            if (chain_errors(stream, target) or ref["seq"] >= len(stream.good_records)
                    or stream.good_records[ref["seq"]]["hash"] != ref["hash"]):
                raise CheckpointError("checkpoint tail references invalid heads")
        if not repair:
            return False
        _repair_missing_lf(dd, state)
        return validate(dd, rid)

    records = state.good_records
    for r in records:
        if not _schema_ok(r):
            raise CheckpointError("checkpoint chain contains a malformed record")

    rid_checkpoints = [r for r in records if r["target_session"] == rid]
    if not rid_checkpoints:
        return False  # absent
    last = rid_checkpoints[-1]
    claimed_pub, claimed_vault = last["public"], last["vault"]

    pub_head = read_head(dd.public_path(rid))
    vault_head = read_head(_vault_file(dd, rid))
    if pub_head is None or vault_head is None:
        raise CheckpointError(f"checkpoint for {rid} references a log that no longer exists")

    pub_records = read_log(dd.public_path(rid)).good_records
    vault_records = read_log(_vault_file(dd, rid)).good_records

    def check_ref(actual_records: list[dict], claimed: dict, name: str) -> None:
        seq = claimed["seq"]
        if seq < 0 or seq >= len(actual_records):
            raise CheckpointError(f"checkpoint for {rid} references an out-of-range {name} seq")
        actual = actual_records[seq]
        if actual["hash"] != claimed["hash"]:
            raise CheckpointError(f"checkpoint for {rid} references a mismatched {name} head")

    for checkpoint in rid_checkpoints:
        check_ref(pub_records, checkpoint["public"], "public")
        check_ref(vault_records, checkpoint["vault"], "vault")

    up_to_date = (
        pub_head["seq"] == claimed_pub["seq"]
        and pub_head["hash"] == claimed_pub["hash"]
        and vault_head["seq"] == claimed_vault["seq"]
        and vault_head["hash"] == claimed_vault["hash"]
    )
    return up_to_date


__all__ = ["CheckpointError", "append_checkpoint", "validate"]
