"""Log verification (spec section 21.6).

``verify_session`` separates hard failures (exit 3) from conditions that
additive recovery repairs.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from antenna.canonical import commitment, sha256_hex
from antenna.engine import ABORT_REASONS, session_end_fields
from antenna.store import DataDir, LogState, chain_errors, read_log

ANCHOR_TYPES = ("plan", "sitting_end", "peek", "session_end")
SITTING_END_REASONS = ("user_stop", "window_closed", "session_complete", "crash")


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
        if r.get("type") not in ("checkpoint", "recovered"):
            errs.append(f"checkpoints seq {r.get('seq')}: unexpected type {r.get('type')!r}")
    return [f"checkpoints.jsonl: {e}" for e in errs]


def _bits_ok(rec: dict, max_bits: int, exact: bool) -> list[str]:
    errs = []
    bits, n, offs = rec.get("bits"), rec.get("n_bits"), rec.get("offsets_us")
    if not isinstance(bits, str) or any(c not in "01" for c in bits):
        return ["bits must be a 0/1 string"]
    if not isinstance(n, int) or not isinstance(offs, list):
        return ["n_bits/offsets_us malformed"]
    if len(bits) != n or len(offs) != n:
        errs.append("len(bits)/len(offsets_us) != n_bits")
    if exact and n != max_bits:
        errs.append(f"n_bits {n} != hold_bits {max_bits}")
    if n > max_bits:
        errs.append(f"n_bits {n} > hold_bits {max_bits}")
    if any(not isinstance(o, int) for o in offs):
        errs.append("offsets must be integers")
    elif offs and (offs[0] < 0 or any(b <= a for a, b in zip(offs, offs[1:]))):
        errs.append("offsets must be non-negative and strictly increasing")
    return errs


def verify_session(dd: DataDir, session: str) -> SessionCheck:
    chk = SessionCheck(session)
    pub = read_log(dd.public_path(session))
    vault = read_log(dd.vault_path(session))
    chk.public, chk.vault = pub, vault
    if not pub.exists:
        chk.errors.append("public log missing")
        return chk
    if not vault.exists:
        chk.errors.append("vault missing")
        return chk
    chk.errors += [f"public: {e}" for e in chain_errors(pub, session)]
    chk.errors += [f"vault: {e}" for e in chain_errors(vault, session)]
    if chk.errors:
        return chk

    P, V = pub.good_records, vault.good_records

    # --- checkpoint consistency -------------------------------------------
    ck_state = read_log(dd.checkpoints_path)
    ck_errs = chain_errors(ck_state, "*") if ck_state.exists else []
    if ck_errs:
        chk.errors.append(f"checkpoints.jsonl damaged: {ck_errs[0]}")
        return chk
    ck = latest_checkpoint(ck_state, session) if ck_state.exists else None
    if ck is not None:
        for name, recs in (("public", P), ("vault", V)):
            head = ck[name]
            s = head["seq"]
            if s >= len(recs) or recs[s]["hash"] != head["hash"]:
                chk.errors.append(
                    f"{name} log does not extend its latest checkpoint (seq {s}); records lost or rewritten"
                )
        if chk.errors:
            return chk

    # --- plan and assignment ---------------------------------------------
    plan, assignment = P[0], V[0]
    if plan["type"] != "plan":
        chk.errors.append("public seq 0 is not a plan")
        return chk
    if assignment["type"] != "assignment":
        chk.errors.append("vault seq 0 is not an assignment")
        return chk
    if commitment(assignment["nonce"], assignment["slots"]) != plan["assignment_commitment"]:
        chk.errors.append("assignment does not open the plan's commitment")
        return chk
    slots = assignment["slots"]
    counts = plan["slots"]
    if [s["slot"] for s in slots] != list(range(len(slots))) or counts["total"] != len(slots):
        chk.errors.append("assignment slot list malformed")
        return chk
    n_hi = sum(1 for s in slots if s["condition"] == "target" and s["declared_bit"] == 1)
    n_lo = sum(1 for s in slots if s["condition"] == "target" and s["declared_bit"] == 0)
    n_base = sum(1 for s in slots if s["condition"] == "baseline" and s["declared_bit"] is None)
    if (n_hi, n_lo, n_base) != (counts["target_hi"], counts["target_lo"], counts["baseline"]):
        chk.errors.append("assignment counts disagree with the plan")
        return chk
    st = plan["settings"]
    hold_bits = st["hold_bits"]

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
        if session_end is not None and t not in ("recovered",):
            chk.errors.append(f"{where}: record after session_end")
            continue
        if t == "sitting_start":
            if sitting_open:
                chk.errors.append(f"{where}: sitting started while another is open")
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
            if r["slot"] != len(terminal):
                chk.errors.append(f"{where}: slot {r['slot']} out of order (expected {len(terminal)})")
            elif r["slot"] < len(slots) and r["condition"] != slots[r["slot"]]["condition"]:
                chk.errors.append(f"{where}: condition disagrees with the assignment")
            if "declared_bit" in r:
                chk.errors.append(f"{where}: public record reveals the declared bit")
            pending_shown = r["slot"]
        elif t in ("hold", "aborted"):
            if pending_shown is None or r["slot"] != pending_shown:
                chk.errors.append(f"{where}: terminal record without a matching shown")
            if r["slot"] in terminal:
                chk.errors.append(f"{where}: second terminal record for slot {r['slot']}")
            if r.get("source") != st["source"] or r.get("generation") != st["generation"]:
                chk.errors.append(f"{where}: source/generation differ from the plan")
            if t == "hold":
                chk.errors += [f"{where}: {e}" for e in _bits_ok(r, hold_bits, exact=True)]
                if r.get("input") not in st["input_modes"]:
                    chk.errors.append(f"{where}: input {r.get('input')!r} not enabled")
            else:
                chk.errors += [f"{where}: {e}" for e in _bits_ok(r, hold_bits, exact=False)]
                if r.get("reason") not in ABORT_REASONS:
                    chk.errors.append(f"{where}: unknown abort reason {r.get('reason')!r}")
            for forbidden in ("declared_bit", "matches", "ones"):
                if forbidden in r:
                    chk.errors.append(f"{where}: public record contains {forbidden!r}")
            terminal[r["slot"]] = r
            pending_shown = None
        elif t == "reveal":
            s = r["slot"]
            ok = (
                s in terminal
                and terminal[s]["type"] == "hold"
                and st["feedback"] == "delayed"
                and slots[s]["condition"] == "target"
                and s not in reveals
            )
            if not ok:
                chk.errors.append(f"{where}: invalid reveal for slot {s}")
            reveals.add(s)
        elif t == "sitting_end":
            if not sitting_open or r["sitting"] != sitting:
                chk.errors.append(f"{where}: sitting_end without matching sitting_start")
            if r["reason"] not in SITTING_END_REASONS:
                chk.errors.append(f"{where}: unknown reason {r['reason']!r}")
            if r["reason"] == "session_complete" and len(terminal) != len(slots):
                chk.errors.append(f"{where}: session_complete with unattempted slots")
            if pending_shown is not None:
                chk.errors.append(f"{where}: sitting ended with slot {pending_shown} open")
            sitting_open = False
        elif t == "session_end":
            if len(terminal) != len(slots):
                chk.errors.append(f"{where}: session_end with unattempted slots")
            expected = session_end_fields(P[: r["seq"]])
            got = {k: r.get(k) for k in expected}
            if got != expected:
                chk.errors.append(f"{where}: counts {got} != {expected}")
            if sitting_open:
                chk.errors.append(f"{where}: session_end inside an open sitting")
            session_end = r
        elif t in ("peek", "recovered"):
            pass
        elif t == "plan":
            chk.errors.append(f"{where}: second plan")
        else:
            chk.errors.append(f"{where}: unknown record type")

    # --- vault scores -------------------------------------------------------
    scored: set[int] = set()
    for r in V[1:]:
        t = r["type"]
        where = f"vault seq {r['seq']} ({t})"
        if t == "score":
            s = r["slot"]
            h = terminal.get(s)
            if h is None or h["type"] != "hold":
                chk.errors.append(f"{where}: score for slot {s} without a completed hold")
                continue
            if s in scored:
                chk.errors.append(f"{where}: second score for slot {s}")
            scored.add(s)
            ones = h["bits"].count("1")
            n = h["n_bits"]
            d = slots[s]["declared_bit"]
            matches = None if d is None else (ones if d == 1 else n - ones)
            exp = {"slot": s, "declared_bit": d, "n_bits": n, "ones": ones, "matches": matches}
            if {k: r.get(k) for k in exp} != exp or not isinstance(r.get("recovered"), bool):
                chk.errors.append(f"{where}: score disagrees with recomputation")
        elif t == "recovered":
            pass
        else:
            chk.errors.append(f"{where}: unexpected vault record type")

    # --- repairable conditions ---------------------------------------------
    missing = [s for s, h in terminal.items() if h["type"] == "hold" and s not in scored]
    if missing:
        chk.needs.append(f"missing vault score for slots {missing}")
    if pending_shown is not None:
        chk.needs.append(f"slot {pending_shown} shown without a terminal record (crash)")
    if sitting_open:
        chk.needs.append(f"sitting {sitting} has no sitting_end (crash)")
    if len(terminal) == len(slots) and session_end is None:
        chk.needs.append("all slots attempted but session_end missing")
    last_anchor = max((r["seq"] for r in P if r["type"] in ANCHOR_TYPES), default=0)
    if ck is None or ck["public"]["seq"] < last_anchor:
        chk.needs.append("checkpoint missing after the latest plan/sitting_end/peek/session_end")
    for state, fname in ((pub, dd.public_path(session).name), (vault, dd.vault_path(session).name)):
        audited = {r.get("torn_sha256") for r in state.good_records if r["type"] == "recovered"}
        for q in dd.quarantine_files(fname):
            if sha256_hex(q.read_bytes()) not in audited:
                chk.needs.append(f"quarantine file {q.name} has no recovered record")
    return chk


def session_state(chk: SessionCheck) -> dict:
    """Summary used by analysis: completion, peeks, recovered records."""
    P = chk.public.good_records if chk.public else []
    V = chk.vault.good_records if chk.vault else []
    plan = P[0] if P else {}
    return {
        "complete": any(r["type"] == "session_end" for r in P),
        "peeks": sum(1 for r in P if r["type"] == "peek"),
        "recovered": any(r["type"] == "recovered" for r in P + V),
        "plan": plan,
    }
