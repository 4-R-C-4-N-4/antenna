"""Additive recovery and torn-tail repair (spec section 21.6). Caller holds the lock."""

from __future__ import annotations

from dataclasses import dataclass, field

from antenna.canonical import CanonicalError, ZERO_HASH, parse_line, record_hash, sha256_hex
from antenna.clock import Clock, utc_iso
from antenna.engine import session_end_fields
from antenna.protocol import append_checkpoint
from antenna.store import ChainLog, DataDir, LogState, read_log
from antenna.verify import latest_checkpoint, verify_session


class RecoveryRefused(RuntimeError):
    """Recovery would lose protected data or the inputs are damaged; nothing written."""


@dataclass
class RecoveryReport:
    actions: list[str] = field(default_factory=list)


def _newline_only(state: LogState) -> bool:
    """True if the torn bytes are a complete, correctly chained record missing only '\\n'."""
    if state.torn is None:
        return False
    try:
        rec = parse_line(state.torn)
    except CanonicalError:
        return False
    recs = state.good_records
    if len(recs) != len(state.records):
        return False
    prev = recs[-1]["hash"] if recs else ZERO_HASH
    return rec.get("seq") == len(recs) and rec.get("prev_hash") == prev and rec.get("hash") == record_hash(rec)


def repair_checkpoints(dd: DataDir) -> RecoveryReport:
    rep = RecoveryReport()
    st = read_log(dd.checkpoints_path)
    if st.torn is None:
        return rep
    if not _newline_only(st):
        raise RecoveryRefused(
            "checkpoints.jsonl has a torn tail that is not a complete record; it has no independent "
            "anchor, so it must be inspected by hand"
        )
    dd.append_raw(dd.checkpoints_path, b"\n")
    rep.actions.append("checkpoints.jsonl: restored a missing final newline")
    return rep


def repair_torn(dd: DataDir, session: str, clock: Clock) -> RecoveryReport:
    """Plan repairs of both session files, then apply them (or neither)."""
    rep = RecoveryReport()
    ck_state = read_log(dd.checkpoints_path)
    if ck_state.torn is not None:
        raise RecoveryRefused("checkpoints.jsonl is torn; run `antenna recover --checkpoints` first")
    from antenna.store import chain_errors

    if ck_state.exists and chain_errors(ck_state, "*"):
        raise RecoveryRefused("checkpoints.jsonl is damaged")
    ck = latest_checkpoint(ck_state, session) if ck_state.exists else None
    plans = []
    for name, path in (("public", dd.public_path(session)), ("vault", dd.vault_path(session))):
        st = read_log(path)
        if st.torn is None:
            continue
        if _newline_only(st):
            plans.append(("newline", name, path, st))
            continue
        kept = len(st.records)
        if name == "public" and kept == 0:
            raise RecoveryRefused(
                f"{path.name}: the plan was never completely written; this session is an orphan "
                "and cannot be used (create a new plan)"
            )
        if ck is not None and ck[name]["seq"] >= kept:
            raise RecoveryRefused(
                f"{path.name}: truncating the torn tail would drop checkpointed record seq "
                f"{ck[name]['seq']}; nothing changed"
            )
        if st.parse_errors:
            raise RecoveryRefused(f"{path.name}: damaged before its tail; nothing changed")
        plans.append(("truncate", name, path, st))
    for kind, name, path, st in plans:
        if kind == "newline":
            dd.append_raw(path, b"\n")
            rep.actions.append(f"{path.name}: restored a missing final newline")
            continue
        torn = st.torn
        stamp = utc_iso(clock.utc_now()).replace(":", "").replace(".", "")
        q = dd.quarantine_dir / f"{path.name}.{stamp}.torn"
        dd.write_new_file(q, torn)
        dd.truncate(path, st.retained_length)
        ChainLog(path, session, clock).append("recovered", torn_bytes=len(torn), torn_sha256=sha256_hex(torn))
        rep.actions.append(f"{path.name}: quarantined {len(torn)} torn bytes to {q.name}")
    return rep


def additive_recover(dd: DataDir, session: str, clock: Clock) -> RecoveryReport:
    """Idempotent appends that bring an interrupted session to a consistent state."""
    rep = RecoveryReport()
    chk = verify_session(dd, session)
    if chk.errors:
        raise RecoveryRefused("; ".join(chk.errors[:3]))
    if not chk.needs:
        return rep
    pub = ChainLog(dd.public_path(session), session, clock)
    vault = ChainLog(dd.vault_path(session), session, clock)

    # 1. audit records for quarantined tails whose recovered record is missing
    for log in (pub, vault):
        audited = {r.get("torn_sha256") for r in log.records if r["type"] == "recovered"}
        for q in dd.quarantine_files(log.path.name):
            data = q.read_bytes()
            if sha256_hex(data) not in audited:
                log.append("recovered", torn_bytes=len(data), torn_sha256=sha256_hex(data))
                rep.actions.append(f"{log.path.name}: appended missing recovered record for {q.name}")

    P = pub.records
    plan = P[0]
    st = plan["settings"]
    slots = vault.records[0]["slots"]

    # 2. missing scores, recomputed from public bits and the assignment
    scored = {r["slot"] for r in vault.records if r["type"] == "score"}
    for r in P:
        if r["type"] == "hold" and r["slot"] not in scored:
            ones = r["bits"].count("1")
            n = r["n_bits"]
            d = slots[r["slot"]]["declared_bit"]
            matches = None if d is None else (ones if d == 1 else n - ones)
            vault.append("score", slot=r["slot"], declared_bit=d, n_bits=n, ones=ones, matches=matches, recovered=True)
            rep.actions.append(f"recomputed missing score for slot {r['slot']}")

    # 3. shown without a terminal record -> crash abort
    terminal = {r["slot"] for r in P if r["type"] in ("hold", "aborted")}
    for r in list(P):
        if r["type"] == "shown" and r["slot"] not in terminal:
            pub.append(
                "aborted",
                slot=r["slot"],
                reason="crash",
                input=None,
                started_at=None,
                n_bits=0,
                bits="",
                offsets_us=[],
                source=st["source"],
                generation=st["generation"],
            )
            terminal.add(r["slot"])
            rep.actions.append(f"slot {r['slot']}: recorded crash abort")

    # 4. open sitting -> sitting_end crash
    open_sitting = None
    for r in P:
        if r["type"] == "sitting_start":
            open_sitting = r["sitting"]
        elif r["type"] == "sitting_end":
            open_sitting = None
    if open_sitting is not None:
        pub.append("sitting_end", sitting=open_sitting, reason="crash")
        rep.actions.append(f"closed sitting {open_sitting} (crash)")

    # 5. all slots attempted but no session_end
    if len(terminal) == len(slots) and not any(r["type"] == "session_end" for r in P):
        pub.append("session_end", **session_end_fields(P))
        rep.actions.append("appended session_end")

    # 6. checkpoint if behind
    chk2 = verify_session(dd, session)
    if any(n.startswith("checkpoint missing") for n in chk2.needs) or rep.actions:
        append_checkpoint(dd, session, clock)
        rep.actions.append("appended checkpoint")
    return rep
