"""Log verification (spec section 21.6).

``verify_session`` separates hard failures (exit 3) from conditions that
additive recovery repairs. Every record is schema-checked before use.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from antenna.canonical import commitment, sha256_hex
from antenna.config import MAX_PRIOR
from antenna.engine import ABORT_REASONS, session_end_fields
from antenna.store import DataDir, LogState, chain_errors, read_log

PUBLIC_ANCHORS = ("plan", "sitting_end", "peek", "session_end", "recovered")
VAULT_ANCHORS = ("assignment", "recovered")
SITTING_END_REASONS = ("user_stop", "window_closed", "session_complete", "crash")
ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")


class SchemaError(ValueError):
    pass


# --- schema helpers -----------------------------------------------------------


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _nonneg(v) -> bool:
    return _int(v) and v >= 0


def _str(v) -> bool:
    return isinstance(v, str)


def _iso(v) -> bool:
    if not (isinstance(v, str) and ISO_RE.match(v)):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        return False
    return True


def _iso_or_none(v) -> bool:
    return v is None or _iso(v)


def _bit_or_none(v) -> bool:
    return v is None or (_int(v) and v in (0, 1))


def _head(v) -> bool:
    return isinstance(v, dict) and set(v) == {"seq", "hash"} and _nonneg(v["seq"]) and _str(v["hash"]) and bool(HEX64.match(v["hash"]))


def _bits(v) -> bool:
    return isinstance(v, str) and all(c in "01" for c in v)


def _int_list(v) -> bool:
    return isinstance(v, list) and all(_int(x) for x in v)


COMMON = {"v": _int, "type": _str, "session": _str, "seq": _nonneg, "prev_hash": _str, "hash": _str, "at": _iso}

PUBLIC_SCHEMAS = {
    "plan": {
        "app_version": _str,
        "settings": lambda v: isinstance(v, dict),
        "slots": lambda v: isinstance(v, dict),
        "assignment_commitment": _str,
        "primary_metric": _str,
        "stopping_rule": _str,
        "prior": lambda v: isinstance(v, dict),
    },
    "sitting_start": {"sitting": _nonneg, "next_slot": _nonneg},
    "shown": {"slot": _nonneg, "condition": lambda v: v in ("target", "baseline")},
    "hold": {
        "slot": _nonneg,
        "ui": lambda v: v in ("web", "term"),
        "input": lambda v: v in ("key", "pointer"),
        "started_at": _iso,
        "ended_at": _iso,
        "n_bits": _nonneg,
        "bits": _bits,
        "offsets_us": _int_list,
        "max_lateness_us": _int,
        "source": _str,
        "generation": _str,
    },
    "aborted": {
        "slot": _nonneg,
        "reason": lambda v: v in ABORT_REASONS,
        "ui": lambda v: v is None or v in ("web", "term"),
        "input": lambda v: v is None or v in ("key", "pointer"),
        "started_at": _iso_or_none,
        "n_bits": _nonneg,
        "bits": _bits,
        "offsets_us": _int_list,
        "source": _str,
        "generation": _str,
    },
    "reveal": {"slot": _nonneg},
    "peek": {"slots_attempted": _nonneg, "command": _str},
    "sitting_end": {"sitting": _nonneg, "reason": lambda v: v in SITTING_END_REASONS},
    "session_end": {
        "completed": _nonneg,
        "aborted": _nonneg,
        "aborted_by_reason": lambda v: isinstance(v, dict) and all(_str(k) and _nonneg(x) for k, x in v.items()),
    },
    "recovered": {"torn_bytes": _nonneg, "torn_sha256": lambda v: _str(v) and bool(HEX64.match(v))},
}

VAULT_SCHEMAS = {
    "assignment": {"nonce": lambda v: _str(v) and bool(HEX64.match(v)), "slots": lambda v: isinstance(v, list)},
    "score": {
        "slot": _nonneg,
        "declared_bit": _bit_or_none,
        "n_bits": _nonneg,
        "ones": _nonneg,
        "matches": lambda v: v is None or _nonneg(v),
        "recovered": lambda v: isinstance(v, bool),
    },
    "recovered": PUBLIC_SCHEMAS["recovered"],
}

CHECKPOINT_SCHEMAS = {
    "checkpoint": {"target_session": _str, "public": _head, "vault": _head},
    "recovered": PUBLIC_SCHEMAS["recovered"],
}

SETTINGS_SCHEMA = {
    "hold_bits": lambda v: _int(v) and 1 <= v <= 10_000,
    "bits_per_second": lambda v: _int(v) and 1 <= v <= 500,
    "max_lateness_ms": lambda v: _int(v) and v >= 1,
    "input_modes": lambda v: isinstance(v, list)
    and len(v) > 0
    and all(isinstance(m, str) and m in ("key", "pointer") for m in v)  # before set(): elements must be hashable
    and len(set(v)) == len(v),
    "feedback": lambda v: v in ("none", "delayed"),
    "source": _str,
    "generation": _str,
    "channel": lambda v: v == "explicit",
    "mental_mode": lambda v: v is None,
}


def public_schemas(version: int) -> dict:
    if version == 2:
        return PUBLIC_SCHEMAS
    legacy = dict(PUBLIC_SCHEMAS)
    for kind in ("hold", "aborted"):
        fields = dict(legacy[kind])
        del fields["ui"]
        fields["input"] = (lambda v: v in ("mouse", "space")) if kind == "hold" else (
            lambda v: v is None or v in ("mouse", "space")
        )
        legacy[kind] = fields
    return legacy


def check_schema(rec: dict, schemas: dict, where: str, *, redact: bool = False) -> None:
    for k, ok in COMMON.items():
        if k not in rec or not ok(rec[k]):
            raise SchemaError(f"{where}: missing or invalid common field {k!r}")
    t = rec["type"]
    sch = schemas.get(t)
    if sch is None:
        raise SchemaError(f"{where}: unknown record type {t!r}")
    extra = set(rec) - set(COMMON) - set(sch)
    if extra:
        raise SchemaError(f"{where}: unexpected fields {sorted(extra)}")
    for k, ok in sch.items():
        if k not in rec:
            raise SchemaError(f"{where}: missing field {k!r}")
        if not ok(rec[k]):
            shown = "<redacted>" if redact else repr(rec[k])
            raise SchemaError(f"{where}: invalid {k!r}: {shown}")


@dataclass
class SessionCheck:
    session: str
    errors: list[str] = field(default_factory=list)
    needs: list[str] = field(default_factory=list)  # repairable by additive recovery
    warnings: list[str] = field(default_factory=list)
    public: LogState | None = None
    vault: LogState | None = None

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def clean(self) -> bool:
        return not self.errors and not self.needs

    @property
    def torn(self) -> bool:
        return any(s is not None and s.torn is not None for s in (self.public, self.vault))


def latest_checkpoint(checkpoints: LogState, session: str) -> dict | None:
    found = None
    for r in checkpoints.good_records:
        if r.get("type") == "checkpoint" and r.get("target_session") == session:
            found = r
    return found


def checkpoint_log_errors(dd: DataDir) -> list[str]:
    st = read_log(dd.checkpoints_path)
    if not st.exists:
        return []
    errs = chain_errors(st, "*")
    for r in st.good_records:
        try:
            check_schema(r, CHECKPOINT_SCHEMAS, f"checkpoints seq {r.get('seq')}")
        except SchemaError as exc:
            errs.append(str(exc))
    return [f"checkpoints.jsonl: {e}" for e in errs]


def _timing_ok(rec: dict, rate: int, max_lateness_ms: int) -> list[str]:
    """Completed holds must match the absolute schedule within the plan's lateness limit.

    With offset = (t - t0) // 1000 and deadline_us = deadline_ns // 1000, an on-time
    read satisfies 0 <= offset - deadline_us <= limit_us exactly, and the recorded
    max_lateness_us (lateness_ns // 1000) is within one microsecond below the worst gap.
    """
    limit_us = max_lateness_ms * 1000
    worst = 0
    for i, off in enumerate(rec["offsets_us"]):
        late = off - ((i * 1_000_000_000) // rate) // 1000
        if late < 0 or late > limit_us:
            return [f"bit {i} offset {off} us is outside its deadline window"]
        worst = max(worst, late)
    m = rec["max_lateness_us"]
    if m > limit_us or not (worst - 1 <= m <= worst):
        return ["max_lateness_us inconsistent with offsets or above the plan limit"]
    return []


def _bits_ok(rec: dict, hold_bits: int, exact: bool) -> list[str]:
    errs = []
    n, bits, offs = rec["n_bits"], rec["bits"], rec["offsets_us"]
    if len(bits) != n or len(offs) != n:
        errs.append("len(bits)/len(offsets_us) != n_bits")
    if exact and n != hold_bits:
        errs.append(f"n_bits {n} != hold_bits {hold_bits}")
    if n > hold_bits:
        errs.append(f"n_bits {n} > hold_bits {hold_bits}")
    if offs and (offs[0] < 0 or any(b <= a for a, b in zip(offs, offs[1:]))):
        errs.append("offsets must be non-negative and strictly increasing")
    return errs


def verify_session(dd: DataDir, session: str) -> SessionCheck:
    chk = SessionCheck(session)
    try:
        _verify(dd, session, chk)
    except SchemaError as exc:
        chk.errors.append(str(exc))
    return chk


def _verify(dd: DataDir, session: str, chk: SessionCheck) -> None:
    pub = read_log(dd.public_path(session))
    vault = read_log(dd.vault_path(session))
    chk.public, chk.vault = pub, vault

    ck_state = read_log(dd.checkpoints_path)
    ck_errs = checkpoint_log_errors(dd) if ck_state.exists else []
    if ck_errs:
        chk.errors.append(f"checkpoint log damaged: {ck_errs[0]}")
        return
    ck = latest_checkpoint(ck_state, session) if ck_state.exists else None

    if not pub.exists:
        chk.errors.append("public log missing" + (" (it was checkpointed)" if ck else ""))
        return
    if not vault.exists:
        chk.errors.append("vault missing")
        return
    chk.errors += [f"public: {e}" for e in chain_errors(pub, session)]
    chk.errors += [f"vault: {e}" for e in chain_errors(vault, session)]
    if chk.errors:
        return
    P, V = pub.good_records, vault.good_records
    if not P:
        chk.errors.append("public log is empty")
        return
    if not V:
        chk.errors.append("vault is empty")
        return

    # --- checkpoint consistency -------------------------------------------
    if ck is not None:
        for name, recs in (("public", P), ("vault", V)):
            head = ck[name]
            s = head["seq"]
            if s >= len(recs) or recs[s]["hash"] != head["hash"]:
                chk.errors.append(
                    f"{name} log does not extend its latest checkpoint (seq {s}); records lost or rewritten"
                )
        if chk.errors:
            return

    # --- schemas -------------------------------------------------------------
    for r in P:
        if r["v"] != P[0]["v"]:
            raise SchemaError("public log mixes schema versions")
        check_schema(r, public_schemas(r["v"]), f"public seq {r['seq']}")
    for r in V:
        check_schema(r, VAULT_SCHEMAS, f"vault seq {r['seq']}", redact=True)

    # --- plan and assignment ---------------------------------------------
    plan, assignment = P[0], V[0]
    if plan["type"] != "plan":
        chk.errors.append("public seq 0 is not a plan")
        return
    if assignment["type"] != "assignment":
        chk.errors.append("vault seq 0 is not an assignment")
        return
    st = plan["settings"]
    settings_schema = SETTINGS_SCHEMA if plan["v"] == 2 else {
        **SETTINGS_SCHEMA,
        "input_modes": lambda v: isinstance(v, list) and bool(v) and all(m in ("mouse", "space") for m in v),
        "release_settle_ms": lambda v: _int(v) and 1 <= v <= 200,
    }
    if (
        set(st) != set(settings_schema)
        or not all(ok(st[k]) for k, ok in settings_schema.items())
        or st["max_lateness_ms"] > 1000 // st["bits_per_second"] - 1
    ):
        chk.errors.append("plan settings malformed or out of bounds")
        return
    counts = plan["slots"]
    if set(counts) != {"total", "target_hi", "target_lo", "baseline"} or not all(_nonneg(v) for v in counts.values()):
        chk.errors.append("plan slot counts malformed")
        return
    prior = plan["prior"]
    if set(prior) != {"alpha", "beta"} or not all(_int(v) and 1 <= v <= MAX_PRIOR for v in prior.values()):
        chk.errors.append("plan prior malformed")
        return
    slots = assignment["slots"]
    for s_ in slots:
        if not (
            isinstance(s_, dict)
            and set(s_) == {"slot", "condition", "declared_bit"}
            and _nonneg(s_["slot"])
            and s_["condition"] in ("target", "baseline")
            and _bit_or_none(s_["declared_bit"])
            and ((s_["condition"] == "baseline") == (s_["declared_bit"] is None))
        ):
            chk.errors.append("assignment slot entry malformed")
            return
    if commitment(assignment["nonce"], slots) != plan["assignment_commitment"]:
        chk.errors.append("assignment does not open the plan's commitment")
        return
    if [s_["slot"] for s_ in slots] != list(range(len(slots))) or counts["total"] != len(slots):
        chk.errors.append("assignment slot list malformed")
        return
    n_hi = sum(1 for s_ in slots if s_["declared_bit"] == 1)
    n_lo = sum(1 for s_ in slots if s_["declared_bit"] == 0)
    n_base = sum(1 for s_ in slots if s_["declared_bit"] is None)
    if (n_hi, n_lo, n_base) != (counts["target_hi"], counts["target_lo"], counts["baseline"]):
        chk.errors.append("assignment counts disagree with the plan")
        return
    hold_bits = st["hold_bits"]
    total = len(slots)

    # --- public lifecycle ---------------------------------------------------
    sitting = 0
    sitting_open = False
    pending_shown: int | None = None
    terminal: dict[int, dict] = {}
    reveals: set[int] = set()
    session_end = None
    for r in P[1:]:
        t = r["type"]
        where = f"public seq {r['seq']} ({t})"
        if session_end is not None and t != "recovered":
            chk.errors.append(f"{where}: record after session_end")
            continue
        if t == "sitting_start":
            if sitting_open:
                chk.errors.append(f"{where}: sitting started while another is open")
            if len(terminal) >= total:
                chk.errors.append(f"{where}: sitting started after every slot was attempted")
            if r["sitting"] != sitting + 1:
                chk.errors.append(f"{where}: sitting number {r['sitting']} != {sitting + 1}")
            if r["next_slot"] != len(terminal):
                chk.errors.append(f"{where}: next_slot {r['next_slot']} != {len(terminal)}")
            sitting = r["sitting"]
            sitting_open = True
        elif t == "shown":
            if not sitting_open:
                chk.errors.append(f"{where}: shown outside a sitting")
            if pending_shown is not None:
                chk.errors.append(f"{where}: slot {pending_shown} shown without a terminal record")
            if r["slot"] != len(terminal) or r["slot"] >= total:
                chk.errors.append(f"{where}: slot {r['slot']} is not the next planned slot")
                continue
            if r["condition"] != slots[r["slot"]]["condition"]:
                chk.errors.append(f"{where}: condition disagrees with the assignment")
            pending_shown = r["slot"]
        elif t in ("hold", "aborted"):
            if pending_shown is None or r["slot"] != pending_shown:
                chk.errors.append(f"{where}: terminal record without a matching shown")
                continue
            if r["slot"] in terminal:
                chk.errors.append(f"{where}: second terminal record for slot {r['slot']}")
            if (r["source"], r["generation"]) != (st["source"], st["generation"]):
                chk.errors.append(f"{where}: source/generation differ from the plan")
            bit_errs = _bits_ok(r, hold_bits, exact=(t == "hold"))
            chk.errors += [f"{where}: {e}" for e in bit_errs]
            if t == "hold" and not bit_errs:
                chk.errors += [f"{where}: {e}" for e in _timing_ok(r, st["bits_per_second"], st["max_lateness_ms"])]
            if t == "hold" and r["input"] not in st["input_modes"]:
                chk.errors.append(f"{where}: input {r['input']!r} not enabled")
            if r["input"] == "pointer" and r.get("ui") == "term":
                chk.errors.append(f"{where}: the terminal front end has no pointer input")
            if t == "aborted" and r["v"] == 2 and (r["reason"] == "crash") != (r["ui"] is None):
                chk.errors.append(f"{where}: ui must be null exactly for crash aborts")
            terminal[r["slot"]] = r
            pending_shown = None
        elif t == "reveal":
            s_ = r["slot"]
            ok = (
                s_ in terminal
                and terminal[s_]["type"] == "hold"
                and st["feedback"] == "delayed"
                and slots[s_]["condition"] == "target"
                and s_ not in reveals
            )
            if not ok:
                chk.errors.append(f"{where}: invalid reveal for slot {s_}")
            reveals.add(s_)
        elif t == "sitting_end":
            if not sitting_open or r["sitting"] != sitting:
                chk.errors.append(f"{where}: sitting_end without matching sitting_start")
            if r["reason"] == "session_complete" and len(terminal) != total:
                chk.errors.append(f"{where}: session_complete with unattempted slots")
            if len(terminal) == total and r["reason"] not in ("session_complete", "crash"):
                chk.errors.append(f"{where}: the final sitting must end with session_complete (or crash)")
            if pending_shown is not None:
                chk.errors.append(f"{where}: sitting ended with slot {pending_shown} open")
            sitting_open = False
        elif t == "session_end":
            if len(terminal) != total:
                chk.errors.append(f"{where}: session_end with unattempted slots")
            expected = session_end_fields(P[: r["seq"]])
            got = {k: r[k] for k in expected}
            if got != expected:
                chk.errors.append(f"{where}: counts {got} != {expected}")
            if sitting_open:
                chk.errors.append(f"{where}: session_end inside an open sitting")
            session_end = r
        elif t == "peek":
            if len(terminal) == total:
                chk.errors.append(f"{where}: peek after every slot was attempted")
            if r["slots_attempted"] != len(terminal):
                chk.errors.append(f"{where}: slots_attempted {r['slots_attempted']} != {len(terminal)}")
        elif t == "recovered":
            pass
        else:  # plan
            chk.errors.append(f"{where}: second plan")

    # --- vault scores -------------------------------------------------------
    scored: set[int] = set()
    for r in V[1:]:
        t = r["type"]
        where = f"vault seq {r['seq']} ({t})"
        if t == "score":
            s_ = r["slot"]
            h = terminal.get(s_)
            if h is None or h["type"] != "hold":
                chk.errors.append(f"{where}: score for slot {s_} without a completed hold")
                continue
            if s_ in scored:
                chk.errors.append(f"{where}: second score for slot {s_}")
            scored.add(s_)
            ones = h["bits"].count("1")
            n = h["n_bits"]
            d = slots[s_]["declared_bit"]
            matches = None if d is None else (ones if d == 1 else n - ones)
            exp = {"slot": s_, "declared_bit": d, "n_bits": n, "ones": ones, "matches": matches}
            if {k: r[k] for k in exp} != exp:
                chk.errors.append(f"{where}: score disagrees with recomputation")
        elif t == "assignment":
            chk.errors.append(f"{where}: second assignment")

    # --- repairable conditions ---------------------------------------------
    missing = [s_ for s_, h in terminal.items() if h["type"] == "hold" and s_ not in scored]
    if missing:
        chk.needs.append(f"missing vault score for slots {missing}")
    if pending_shown is not None:
        chk.needs.append(f"slot {pending_shown} shown without a terminal record (crash)")
    if sitting_open:
        chk.needs.append(f"sitting {sitting} has no sitting_end (crash)")
    if len(terminal) == total and session_end is None:
        chk.needs.append("all slots attempted but session_end missing")
    pub_anchor = max((r["seq"] for r in P if r["type"] in PUBLIC_ANCHORS), default=0)
    vault_anchor = max(
        (r["seq"] for r in V if r["type"] in VAULT_ANCHORS or (r["type"] == "score" and r["recovered"])),
        default=0,
    )
    if ck is None or ck["public"]["seq"] < pub_anchor or ck["vault"]["seq"] < vault_anchor:
        chk.needs.append("checkpoint missing after the latest plan/sitting_end/peek/session_end/recovered")
    for recs, stream in ((P, "public"), (V, "vault")):
        pending = []
        for k, q in dd.quarantine_files(session, stream):
            digest = sha256_hex(q.read_bytes())
            if k < len(recs):
                r = recs[k]
                if r["type"] != "recovered" or r["torn_sha256"] != digest:
                    chk.errors.append(f"quarantine file {q.name}: {stream} seq {k} is not its recovered record")
            else:
                pending.append(k)
        if pending:
            if sorted(pending) == list(range(len(recs), len(recs) + len(pending))):
                chk.needs.append(f"{stream}: {len(pending)} quarantine file(s) without recovered records (repair interrupted)")
            else:
                chk.errors.append(f"{stream}: quarantine files {sorted(pending)} do not continue the log")
    for q in dd.unrecognized_quarantine(session):
        chk.errors.append(f"unrecognized quarantine artifact {q.name}; inspect by hand")
