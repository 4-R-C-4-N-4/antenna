"""Additive recovery and torn-tail repair (spec section 21.6). Caller holds the lock."""

from __future__ import annotations

from dataclasses import dataclass, field

from antenna.canonical import ZERO_HASH, CanonicalError, parse_line, record_hash, sha256_hex
from antenna.clock import Clock, utc_iso
from antenna.engine import session_end_fields
from antenna.protocol import append_checkpoint
from antenna.store import ChainLog, DataDir, LogState, chain_errors, read_log
from antenna.verify import CHECKPOINT_SCHEMAS, SchemaError, check_schema, latest_checkpoint, verify_session


class RecoveryRefused(RuntimeError):
    """Recovery would lose protected data or the inputs are damaged; nothing written."""


@dataclass
class RecoveryReport:
    actions: list[str] = field(default_factory=list)


def _chain_ok(records: list[dict]) -> bool:
    prev = ZERO_HASH
    for i, r in enumerate(records):
        if r.get("seq") != i or r.get("prev_hash") != prev or r.get("hash") != record_hash(r):
            return False
        prev = r["hash"]
    return True


def _torn_record(state: LogState) -> dict | None:
    """The torn bytes as a record, if only the final newline was lost."""
    if state.torn is None:
        return None
    try:
        return parse_line(state.torn)
    except CanonicalError:
        return None


@dataclass
class _Plan:
    stream: str
    state: LogState
    action: str  # "none" | "newline" | "truncate"
    prospective: list[dict]


def _plan_stream(dd: DataDir, session: str, stream: str, ck: dict | None) -> _Plan:
    path = dd.stream_path(session, stream)
    st = read_log(path)
    if not st.exists:
        raise RecoveryRefused(f"{stream} log for {session} is missing; nothing changed")
    if st.parse_errors or len(st.good_records) != len(st.records):
        raise RecoveryRefused(f"{path.name} ({stream}): damaged before its tail; nothing changed")
    recs = list(st.good_records)
    action = "none"
    if st.torn is not None:
        rec = _torn_record(st)
        if rec is not None and _chain_ok(recs + [rec]):
            recs.append(rec)
            action = "newline"
        else:
            action = "truncate"
    if not _chain_ok(recs):
        raise RecoveryRefused(f"{path.name} ({stream}): hash chain broken; nothing changed")
    if stream == "public" and not recs:
        raise RecoveryRefused(
            f"{path.name}: the plan was never completely written; this session is an orphan "
            "and cannot be used (create a new plan)"
        )
    if ck is not None:
        head = ck[stream]
        if head["seq"] >= len(recs) or recs[head["seq"]]["hash"] != head["hash"]:
            raise RecoveryRefused(
                f"{path.name} ({stream}): repair would not preserve checkpointed record seq "
                f"{head['seq']}; nothing changed"
            )
    return _Plan(stream, st, action, recs)


def repair_checkpoints(dd: DataDir) -> RecoveryReport:
    rep = RecoveryReport()
    st = read_log(dd.checkpoints_path)
    if st.torn is None:
        return rep
    if st.parse_errors or not _chain_ok(st.good_records):
        raise RecoveryRefused("checkpoints.jsonl is damaged before its tail; inspect it by hand")
    rec = _torn_record(st)
    if rec is None or not _chain_ok(st.good_records + [rec]):
        raise RecoveryRefused(
            "checkpoints.jsonl has a torn tail that is not a complete record; it has no independent "
            "anchor, so it must be inspected by hand"
        )
    try:
        check_schema(rec, CHECKPOINT_SCHEMAS, "checkpoints tail")
    except SchemaError as exc:
        raise RecoveryRefused(str(exc)) from exc
    dd.append_raw(dd.checkpoints_path, b"\n")
    rep.actions.append("checkpoints.jsonl: restored a missing final newline")
    return rep


def repair_torn(dd: DataDir, session: str, clock: Clock) -> RecoveryReport:
    """Validate both session files and their checkpoint first; then write, or write nothing."""
    rep = RecoveryReport()
    ck_state = read_log(dd.checkpoints_path)
    if ck_state.torn is not None:
        raise RecoveryRefused("checkpoints.jsonl is torn; run `antenna recover --checkpoints` first")
    if ck_state.exists and chain_errors(ck_state, "*"):
        raise RecoveryRefused("checkpoints.jsonl is damaged")
    ck = latest_checkpoint(ck_state, session) if ck_state.exists else None
    plans = [_plan_stream(dd, session, s, ck) for s in ("public", "vault")]  # may raise; nothing written yet

    truncated = False
    for p in plans:
        path = dd.stream_path(session, p.stream)
        if p.action == "newline":
            dd.append_raw(path, b"\n")
            rep.actions.append(f"{path.name} ({p.stream}): restored a missing final newline")
        elif p.action == "truncate":
            torn = p.state.torn
            digest = sha256_hex(torn)
            existing = [q for q in dd.quarantine_files(session, p.stream) if sha256_hex(q.read_bytes()) == digest]
            if existing:
                q = existing[0]  # an earlier, interrupted repair already published it
            else:
                stamp = utc_iso(clock.utc_now()).replace(":", "").replace(".", "")
                q = dd.quarantine_path(session, p.stream, stamp)
                dd.write_atomic(q, torn)
            dd.truncate(path, p.state.retained_length)
            ChainLog(path, session, clock).append("recovered", torn_bytes=len(torn), torn_sha256=digest)
            rep.actions.append(f"{path.name} ({p.stream}): quarantined {len(torn)} torn bytes to {q.name}")
            truncated = True
    if truncated:
        append_checkpoint(dd, session, clock)
        rep.actions.append("appended checkpoint")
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
    logs = {"public": pub, "vault": vault}

    # 1. audit records for quarantined tails whose recovered record is missing
    for stream, log in logs.items():
        audited = {r.get("torn_sha256") for r in log.records if r["type"] == "recovered"}
        for q in dd.quarantine_files(session, stream):
            data = q.read_bytes()
            if sha256_hex(data) not in audited:
                log.append("recovered", torn_bytes=len(data), torn_sha256=sha256_hex(data))
                audited.add(sha256_hex(data))
                rep.actions.append(f"{stream}: appended missing recovered record for {q.name}")

    P = pub.records
    st = P[0]["settings"]
    slots = vault.records[0]["slots"]

    # 2. missing scores, recomputed from public bits and the assignment
    scored = {r["slot"] for r in vault.records if r["type"] == "score"}
    for r in list(P):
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

    # 6. checkpoint whenever something was appended or the latest one is behind
    after = verify_session(dd, session)
    if rep.actions or any(n.startswith("checkpoint missing") for n in after.needs):
        append_checkpoint(dd, session, clock)
        rep.actions.append("appended checkpoint")
    return rep
