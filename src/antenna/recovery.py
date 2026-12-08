"""Additive recovery and torn-tail repair (spec section 21.6). Caller holds the lock."""

from __future__ import annotations

from dataclasses import dataclass, field

from antenna.canonical import ZERO_HASH, CanonicalError, parse_line, record_hash, sha256_hex
from antenna.clock import Clock
from antenna.engine import session_end_fields
from antenna.protocol import append_checkpoint
from antenna.store import ChainLog, DataDir, LogState, chain_errors, read_log
from antenna.verify import (
    CHECKPOINT_SCHEMAS,
    public_schemas,
    VAULT_SCHEMAS,
    SchemaError,
    check_schema,
    checkpoint_log_errors,
    latest_checkpoint,
    verify_session,
)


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
    schemas = public_schemas(recs[0]["v"]) if stream == "public" and recs else VAULT_SCHEMAS
    for r in recs:
        if r.get("session") != session:
            raise RecoveryRefused(f"{path.name} ({stream}): seq {r.get('seq')} belongs to another session")
        try:
            check_schema(r, schemas, f"{stream} seq {r.get('seq')}", redact=(stream == "vault"))
        except SchemaError as exc:
            raise RecoveryRefused(f"{exc}; nothing changed") from exc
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
        errs = checkpoint_log_errors(dd)
        if errs:
            raise RecoveryRefused(f"{errs[0]}; the checkpoint log is damaged, not torn: inspect it by hand")
        return rep
    if st.parse_errors or not _chain_ok(st.good_records):
        raise RecoveryRefused("checkpoints.jsonl is damaged before its tail; inspect it by hand")
    for r in st.good_records:
        try:
            check_schema(r, CHECKPOINT_SCHEMAS, f"checkpoints seq {r.get('seq')}")
        except SchemaError as exc:
            raise RecoveryRefused(f"{exc}; inspect it by hand") from exc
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


def _pending_quarantine(dd: DataDir, session: str, stream: str, kept: int) -> list[tuple[int, object]]:
    """Quarantine files at or beyond the retained length: audits not yet appended."""
    return sorted((k, q) for k, q in dd.quarantine_files(session, stream) if k >= kept)


def _apply(dd: DataDir, session: str, plans: list["_Plan"], clock: Clock, rep: RecoveryReport) -> bool:
    truncated = False
    for p in plans:
        path = dd.stream_path(session, p.stream)
        if p.action == "newline":
            dd.append_raw(path, b"\n")
            rep.actions.append(f"{path.name} ({p.stream}): restored a missing final newline")
        elif p.action == "truncate":
            torn = p.state.torn
            digest = sha256_hex(torn)
            kept = len(p.prospective)
            pending = _pending_quarantine(dd, session, p.stream, kept)
            same = [q for _, q in pending if q.read_bytes() == torn]
            if same:
                q = same[0]  # this exact tail was already published by an interrupted repair
                k_new = None
            else:
                # earlier pending audits keep their seqs; this tail's audit comes after them
                k_new = kept + len(pending)
                q = dd.quarantine_path(session, p.stream, k_new, digest)
                dd.write_atomic(q, torn, exclusive=True)
            dd.sync_dir_chain(q)  # durable before we truncate, also on retry
            dd.truncate(path, p.state.retained_length)
            log = ChainLog(path, session, clock)
            for k, pq in _pending_quarantine(dd, session, p.stream, kept):
                if k != log.next_seq:
                    raise RecoveryRefused(f"{pq.name}: pending audits do not continue the log")
                data = pq.read_bytes()
                log.append("recovered", torn_bytes=len(data), torn_sha256=sha256_hex(data))
            rep.actions.append(f"{path.name} ({p.stream}): quarantined {len(torn)} torn bytes to {q.name}")
            truncated = True
    return truncated


def repair_torn(dd: DataDir, session: str, clock: Clock) -> RecoveryReport:
    """Validate both session files and their checkpoint first, then rehearse the repair on
    a scratch copy and verify it; only then write, or write nothing."""
    rep = RecoveryReport()
    ck_state = read_log(dd.checkpoints_path)
    if ck_state.torn is not None:
        raise RecoveryRefused("checkpoints.jsonl is torn; run `antenna recover --checkpoints` first")
    if ck_state.exists and (chain_errors(ck_state, "*") or checkpoint_log_errors(dd)):
        raise RecoveryRefused("checkpoints.jsonl is damaged")
    ck = latest_checkpoint(ck_state, session) if ck_state.exists else None
    plans = [_plan_stream(dd, session, s, ck) for s in ("public", "vault")]  # may raise; nothing written yet
    if all(p.action == "none" for p in plans):
        return rep

    # rehearsal: apply to a scratch copy and require a semantically valid result
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory(prefix="antenna-rehearsal-") as tmp:
        scratch = DataDir(tmp)
        scratch.ensure()
        for stream in ("public", "vault"):
            shutil.copyfile(dd.stream_path(session, stream), scratch.stream_path(session, stream))
        if dd.checkpoints_path.exists():
            shutil.copyfile(dd.checkpoints_path, scratch.checkpoints_path)
        if dd.quarantine_dir.exists():
            shutil.copytree(dd.quarantine_dir, scratch.quarantine_dir)
        scratch_plans = [_plan_stream(scratch, session, s, ck) for s in ("public", "vault")]
        _apply(scratch, session, scratch_plans, clock, RecoveryReport())
        chk = verify_session(scratch, session)
        if chk.errors:
            raise RecoveryRefused(f"repair would leave the session invalid ({chk.errors[0]}); nothing changed")

    if _apply(dd, session, plans, clock, rep):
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

    # 1. audit records for interrupted truncations (quarantine files continuing the log)
    for stream, log in logs.items():
        for k, q in _pending_quarantine(dd, session, stream, log.next_seq):
            if k != log.next_seq:
                raise RecoveryRefused(f"{q.name}: pending audits do not continue the log")
            data = q.read_bytes()
            log.append("recovered", torn_bytes=len(data), torn_sha256=sha256_hex(data))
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
                **({"ui": None} if P[0]["v"] == 2 else {}),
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
