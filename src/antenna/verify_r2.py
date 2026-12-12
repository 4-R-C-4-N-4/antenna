"""Verification and additive recovery for R2 round records (receiver-real.md).

The only module round commands may use for session parsing. Deliberately
separate from antenna.verify/antenna.recovery, which govern measurement
sessions in a different namespace and must never accept a round ID.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from antenna import speller
from antenna.canonical import CanonicalError, ZERO_HASH, parse_line, record_hash, sha256_hex
from antenna.clock import Clock
from antenna.protocol import append_checkpoint
from antenna.store import ChainLog, DataDir, LogState, chain_errors, read_log

HEX64 = re.compile(r"^[0-9a-f]{64}$")
RID_RE = re.compile(r"^r2-[0-9a-f]{32}$")

CODEBOOK = (
    "apple", "bell", "bird", "boat", "candle", "cloud", "door", "drum",
    "fern", "fire", "glass", "hill", "key", "kite", "leaf", "moon",
    "ocean", "pearl", "pine", "rain", "river", "shell", "snow", "star",
    "stone", "sun", "tide", "tower", "tree", "wave", "wind", "wolf",
)

SETTINGS = {
    "questions": 10,
    "hold_bits": 100,
    "bits_per_second": 20,
    "max_lateness_ms": 40,
    "retry_limit": 2,
    "feedback": "question",
    "source": "os_entropy",
    "generation": "csprng_on_demand",
    "channel": "explicit",
    "condition": "target",
    "input_modes": ["keyboard"],
}

PIN_OBJ = {
    "channel": "explicit|-|question|os_entropy",
    "generation": "csprng_on_demand",
    "profile": "none",
    "q": [1, 2],
    "v": 1,
}

ABORT_REASONS = ("early", "late", "pause", "crash", "stop", "focus_lost")
SITTING_END_REASONS = ("pause", "crash", "stop", "complete", "exhausted")
CLOSING_REASONS = ("complete", "exhausted", "stop")


class SchemaError(ValueError):
    pass


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _nonneg(v):
    return _int(v) and v >= 0


def _str(v):
    return isinstance(v, str)


def _hex64(v):
    return isinstance(v, str) and bool(HEX64.match(v))


def _bits(v):
    return isinstance(v, str) and len(v) > 0 and all(c in "01" for c in v)


def _int_list(v):
    return isinstance(v, list) and all(_int(x) for x in v)


def _index_list(v, n=32):
    return (
        isinstance(v, list)
        and all(_int(x) and 0 <= x < n for x in v)
        and v == sorted(v)
        and len(set(v)) == len(v)
    )


def _permutation(v, n=32):
    return isinstance(v, list) and sorted(v) == list(range(n))


def _weights_list(v):
    if not (isinstance(v, list) and len(v) == 32):
        return False
    for w in v:
        if not (isinstance(w, str) and w.isdigit() and (w == "0" or w[0] != "0") and int(w) > 0):
            return False
    return True


def _decimal_str(v):
    return isinstance(v, str) and v.isdigit() and (v == "0" or v[0] != "0")


COMMON = {"v": _int, "type": _str, "session": _str, "seq": _nonneg, "prev_hash": _str, "hash": _str, "at": _str}

PUBLIC_SCHEMAS = {
    "r2_plan": {
        "pin_hash": _hex64,
        "book_hash": _hex64,
        "settings": lambda v: v == SETTINGS,
        "commitment": _hex64,
        "permutations": lambda v: isinstance(v, list) and len(v) == 10 and all(_permutation(p) for p in v),
        "coins": lambda v: isinstance(v, list) and len(v) == 10 and all(c in (0, 1) for c in v),
        "tie_order": _permutation,
    },
    "r2_sitting_start": {"sitting": lambda v: _int(v) and v >= 1},
    "r2_sitting_end": {"sitting": lambda v: _int(v) and v >= 1, "reason": lambda v: v in SITTING_END_REASONS},
    "r2_question": {
        "q_index": lambda v: _int(v) and 0 <= v < 10,
        "attempt_id": _nonneg,
        "hi": _index_list,
        "lo": _index_list,
    },
    "r2_hold": {
        "q_index": lambda v: _int(v) and 0 <= v < 10,
        "attempt_id": _nonneg,
        "bits": lambda v: _bits(v) and len(v) == SETTINGS["hold_bits"],
        "n_bits": lambda v: v == SETTINGS["hold_bits"],
        "offsets_us": _int_list,
    },
    "r2_aborted": {
        "q_index": lambda v: _int(v) and 0 <= v < 10,
        "attempt_id": _nonneg,
        "bits": lambda v: isinstance(v, str) and all(c in "01" for c in v),
        "n_bits": _nonneg,
        "offsets_us": _int_list,
        "reason": lambda v: v in ABORT_REASONS,
    },
    "r2_posterior_after": {
        "q_index": lambda v: _int(v) and 0 <= v < 10,
        "attempt_id": _nonneg,
        "weights": _weights_list,
    },
    "r2_closing": {"reason": lambda v: v in CLOSING_REASONS},
    "r2_round_end": {
        "reason": lambda v: v in CLOSING_REASONS,
        "completed_count": _nonneg,
        "aborted_count": _nonneg,
    },
    "r2_recovered": {"torn_bytes": _nonneg, "torn_sha256": _hex64},
}

VAULT_SCHEMAS = {
    "r2_seal": {
        "nonce": _hex64,
        "target": lambda v: _int(v) and 0 <= v < 32,
        "plan": lambda v: isinstance(v, dict),
    },
    "r2_rank": {
        "rank": lambda v: _int(v) and 1 <= v <= 32,
        "share_ratio": lambda v: isinstance(v, dict) and set(v) == {"num", "den"} and all(
            _decimal_str(v[k]) for k in ("num", "den")
        ),
        "completed_count": _nonneg,
        "aborted_count": _nonneg,
    },
    "r2_recovered": PUBLIC_SCHEMAS["r2_recovered"],
}

CHECKPOINT_SCHEMAS = {
    "checkpoint": {
        "target_session": _str,
        "public": lambda v: isinstance(v, dict) and set(v) == {"seq", "hash"},
        "vault": lambda v: isinstance(v, dict) and set(v) == {"seq", "hash"},
    },
    "recovered": PUBLIC_SCHEMAS["r2_recovered"],
}


def check_schema(rec: dict, schemas: dict, where: str) -> None:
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
            raise SchemaError(f"{where}: invalid field {k!r}")


def _vault_file(rdd: DataDir, rid: str) -> Path:
    return rdd.root / "vault" / f"{rid}.jsonl"


def book_hash() -> str:
    from antenna.canonical import canonical

    return sha256_hex(canonical(list(CODEBOOK)))


def commitment_hash(nonce: str, target: int) -> str:
    from antenna.canonical import canonical

    return sha256_hex(canonical({"nonce": nonce, "target": target}))


def check_rid(rid: str) -> None:
    if not RID_RE.match(rid):
        raise ValueError(f"not a round id: {rid!r}")


def recompute_weights(plan: dict, public_records: list[dict]) -> list[int]:
    """Replay accepted holds against the frozen questions to the uniform prior."""
    weights = [1] * 32
    by_q: dict[int, dict] = {}
    for r in public_records:
        if r["type"] == "r2_question":
            by_q[(r["q_index"], r["attempt_id"])] = r
    pin_fraction = (1, 2) if plan["pin_hash"] else (1, 2)
    holds = sorted((r for r in public_records if r["type"] == "r2_hold"), key=lambda r: r["q_index"])
    for h in holds:
        q = by_q.get((h["q_index"], h["attempt_id"]))
        if q is None:
            raise SchemaError(f"hold q={h['q_index']} attempt={h['attempt_id']} has no matching question")
        weights = speller.update(weights, q["hi"], q["lo"], pin_fraction, h["bits"])
    return weights


def sitting_open(public_records: list[dict]) -> bool:
    open_ = False
    for r in public_records:
        if r["type"] == "r2_sitting_start":
            open_ = True
        elif r["type"] == "r2_sitting_end":
            open_ = False
    return open_


def current_sitting(public_records: list[dict]) -> int:
    n = 0
    for r in public_records:
        if r["type"] == "r2_sitting_start":
            n = r["sitting"]
    return n


@dataclass
class RoundCheck:
    rid: str
    errors: list[str] = field(default_factory=list)
    needs: list[str] = field(default_factory=list)
    public: LogState | None = None
    vault: LogState | None = None
    terminal: bool = False

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def clean(self) -> bool:
        return not self.errors and not self.needs


def verify_round(rdd: DataDir, rid: str) -> RoundCheck:
    chk = RoundCheck(rid)
    try:
        _verify(rdd, rid, chk)
    except (SchemaError, ValueError) as exc:
        chk.errors.append(str(exc))
    return chk


def _verify(rdd: DataDir, rid: str, chk: RoundCheck) -> None:
    check_rid(rid)
    pub = read_log(rdd.public_path(rid))
    vault = read_log(_vault_file(rdd, rid))
    chk.public, chk.vault = pub, vault
    if not pub.exists and not vault.exists:
        chk.errors.append(f"round {rid} does not exist")
        return
    if not vault.exists:
        chk.errors.append("vault missing")
        return
    chk.errors += [f"vault: {e}" for e in chain_errors(vault, rid)]
    if chk.errors:
        return
    V = vault.good_records
    if not V or V[0]["type"] != "r2_seal":
        chk.errors.append("vault has no seal")
        return
    check_schema(V[0], VAULT_SCHEMAS, "vault seq 0")
    seal = V[0]
    plan = seal["plan"]

    if not pub.exists:
        # vault-only creation: recoverable (recreate plan from seal), never runnable as-is
        chk.needs.append("public plan missing; recreatable from the vault seal")
        return
    chk.errors += [f"public: {e}" for e in chain_errors(pub, rid)]
    if chk.errors:
        return
    P = pub.good_records
    if not P:
        chk.needs.append("public log empty; an unpublished orphan with a seal is recreatable")
        return
    if P[0]["type"] != "r2_plan":
        chk.errors.append("public seq 0 is not r2_plan")
        return
    check_schema(P[0], PUBLIC_SCHEMAS, "public seq 0")
    plan_pub = {k: P[0][k] for k in ("pin_hash", "book_hash", "settings", "commitment", "permutations", "coins", "tie_order")}
    if plan_pub != plan:
        chk.errors.append("public plan does not match the vault seal's plan")
        return
    if plan["book_hash"] != book_hash():
        chk.errors.append("book_hash does not match the current codebook")
        return
    if plan["commitment"] != commitment_hash(seal["nonce"], seal["target"]):
        chk.errors.append("vault seal does not open the plan's commitment")
        return

    for r in V[1:]:
        check_schema(r, VAULT_SCHEMAS, f"vault seq {r['seq']}")
    for r in P[1:]:
        check_schema(r, PUBLIC_SCHEMAS, f"public seq {r['seq']}")

    # --- replay the public lifecycle --------------------------------------
    q = 0
    attempt = 0
    sitting = 0
    sitting_is_open = False
    questions: dict[tuple[int, int], dict] = {}
    holds: dict[int, dict] = {}
    aborted: list[dict] = []
    posteriors: dict[tuple[int, int], dict] = {}
    pending_q: tuple[int, int] | None = None
    closing = None
    round_end = None
    for r in P[1:]:
        t = r["type"]
        where = f"public seq {r['seq']} ({t})"
        if closing is not None and t not in ("r2_recovered", "r2_round_end"):
            chk.errors.append(f"{where}: record after closing")
            continue
        if round_end is not None and t != "r2_recovered":
            chk.errors.append(f"{where}: record after round_end")
            continue
        if t == "r2_sitting_start":
            if sitting_is_open:
                chk.errors.append(f"{where}: sitting started while another open")
            sitting = r["sitting"]
            sitting_is_open = True
        elif t == "r2_sitting_end":
            if not sitting_is_open or r["sitting"] != sitting:
                chk.errors.append(f"{where}: no matching open sitting")
            sitting_is_open = False
        elif t == "r2_question":
            if r["q_index"] != q or r["attempt_id"] != attempt:
                chk.errors.append(f"{where}: out of sequence (expected q={q} attempt={attempt})")
                continue
            if set(r["hi"]) & set(r["lo"]) or sorted(r["hi"] + r["lo"]) != list(range(32)):
                chk.errors.append(f"{where}: hi/lo do not partition the codebook")
            questions[(q, attempt)] = r
            pending_q = (q, attempt)
        elif t == "r2_hold":
            if pending_q != (r["q_index"], r["attempt_id"]):
                chk.errors.append(f"{where}: hold without matching pending question")
                continue
            holds[r["q_index"]] = r
            pending_q = None
            q += 1
            attempt = 0
        elif t == "r2_aborted":
            if pending_q != (r["q_index"], r["attempt_id"]):
                chk.errors.append(f"{where}: aborted without matching pending question")
                continue
            aborted.append(r)
            pending_q = None
            if r["reason"] in ("pause", "focus_lost", "crash", "stop"):
                pass  # consumes the attempt, round pauses or is closed next
            attempt += 1
        elif t == "r2_posterior_after":
            if r["q_index"] not in holds or r["attempt_id"] != holds[r["q_index"]]["attempt_id"]:
                chk.errors.append(f"{where}: posterior without matching hold")
            posteriors[(r["q_index"], r["attempt_id"])] = r
        elif t == "r2_closing":
            closing = r
        elif t == "r2_round_end":
            round_end = r
        elif t == "r2_recovered":
            pass
        else:
            chk.errors.append(f"{where}: unexpected record type")

    if chk.errors:
        return

    try:
        weights = recompute_weights(plan, P)
    except SchemaError as exc:
        chk.errors.append(str(exc))
        return
    for (qi, ai), post in posteriors.items():
        want = [str(w) for w in weights] if qi == max(holds, default=-1) and holds.get(qi, {}).get("attempt_id") == ai else None
    # verify each posterior against weights replayed up to and including that hold
    w = [1] * 32
    for qi in sorted(holds):
        h = holds[qi]
        qrec = questions[(qi, h["attempt_id"])]
        w = speller.update(w, qrec["hi"], qrec["lo"], (1, 2), h["bits"])
        post = posteriors.get((qi, h["attempt_id"]))
        if post is None:
            chk.needs.append(f"missing posterior for q={qi}")
        elif post["weights"] != [str(x) for x in w]:
            chk.errors.append(f"posterior for q={qi} disagrees with recomputation")
    if chk.errors:
        return

    completed = len(holds)
    n_aborted = len(aborted)
    third_abort_exhausts = attempt >= 3 and q < 10

    if pending_q is not None:
        chk.needs.append(f"q={pending_q[0]} attempt={pending_q[1]} shown without a terminal record (crash)")
    if sitting_is_open and closing is None:
        chk.needs.append(f"sitting {sitting} has no sitting_end")

    if closing is None:
        if q == 10 or third_abort_exhausts:
            chk.needs.append("round finished acquisition but is not closed")
    else:
        expected_reason = "complete" if q == 10 else ("exhausted" if third_abort_exhausts else closing["reason"])
        if q == 10 and closing["reason"] != "complete":
            chk.errors.append("closing reason must be complete once all ten questions are answered")
        if closing["reason"] not in CLOSING_REASONS:
            chk.errors.append("closing reason invalid")
        chk.terminal = True
        if round_end is None:
            chk.needs.append("closing recorded but round_end missing")
        else:
            if (round_end["completed_count"], round_end["aborted_count"]) != (completed, n_aborted):
                chk.errors.append("round_end counts disagree with recomputation")
            if round_end["reason"] != closing["reason"]:
                chk.errors.append("round_end reason disagrees with closing")
        rank_rec = next((r for r in V[1:] if r["type"] == "r2_rank"), None)
        if rank_rec is None:
            chk.needs.append("vault rank missing")
        else:
            want_rank, want_ratio = compute_rank(weights, plan["tie_order"], seal["target"])
            if rank_rec["rank"] != want_rank:
                chk.errors.append("vault rank disagrees with recomputation")
            if (rank_rec["share_ratio"]["num"], rank_rec["share_ratio"]["den"]) != want_ratio:
                chk.errors.append("vault share_ratio disagrees with recomputation")
            if (rank_rec["completed_count"], rank_rec["aborted_count"]) != (completed, n_aborted):
                chk.errors.append("vault rank counts disagree with recomputation")


def compute_rank(weights: list[int], tie_order: list[int], target: int) -> tuple[int, tuple[str, str]]:
    pos = {idx: i for i, idx in enumerate(tie_order)}
    order = sorted(range(32), key=lambda i: (-weights[i], pos[i]))
    rank = order.index(target) + 1
    total = sum(weights)
    num = 32 * weights[target]
    den = total
    g = math.gcd(num, den) or 1
    return rank, (str(num // g), str(den // g))


# --- recovery -----------------------------------------------------------------


@dataclass
class RecoveryReport:
    actions: list[str] = field(default_factory=list)


class RecoveryRefused(RuntimeError):
    pass


def _torn_record(state: LogState) -> dict | None:
    if state.torn is None:
        return None
    try:
        return parse_line(state.torn)
    except CanonicalError:
        return None


def _chain_ok(records: list[dict]) -> bool:
    prev = ZERO_HASH
    for i, r in enumerate(records):
        if r.get("seq") != i or r.get("prev_hash") != prev or r.get("hash") != record_hash(r):
            return False
        prev = r["hash"]
    return True


def repair_torn_round(dd: DataDir, rid: str, clock: Clock) -> RecoveryReport:
    rep = RecoveryReport()
    for stream in ("public", "vault"):
        path = dd.public_path(rid) if stream == "public" else _vault_file(dd, rid)
        st = read_log(path)
        if not st.exists or st.torn is None:
            continue
        rec = _torn_record(st)
        prior = st.good_records
        if rec is None or st.parse_errors or not _chain_ok(prior + [rec]):
            raise RecoveryRefused(f"{path.name} ({stream}): torn tail is not a complete record; inspect by hand")
        dd.append_raw(path, b"\n")
        rep.actions.append(f"{path.name} ({stream}): restored a missing final newline")
    return rep


def additive_recover_round(rdd: DataDir, rid: str, clock: Clock) -> RecoveryReport:
    rep = RecoveryReport()
    rep.actions += repair_torn_round(rdd, rid, clock).actions
    chk = verify_round(rdd, rid)
    if chk.errors:
        raise RecoveryRefused("; ".join(chk.errors[:3]))

    pub = read_log(rdd.public_path(rid))
    vault = read_log(_vault_file(rdd, rid))
    if not pub.exists and vault.exists:
        seal = vault.good_records[0]
        public = ChainLog(rdd.public_path(rid), rid, clock, version=1)
        plan = seal["plan"]
        public.append("r2_plan", **plan)
        rep.actions.append("recreated public plan from the vault seal")
        append_checkpoint(rdd, rid, clock)
        rep.actions.append("appended checkpoint")
        return rep
    if not pub.exists or not pub.good_records:
        return rep  # unpublished orphan with no seal match, or nothing to do

    if not chk.needs:
        return rep

    public = ChainLog(rdd.public_path(rid), rid, clock)
    vaultlog = ChainLog(_vault_file(rdd, rid), rid, clock)
    P = public.records
    V = vaultlog.records
    seal = V[0]
    plan = seal["plan"]

    # replay state (mirrors _verify's happy path, trusted since chk.errors is empty)
    q = 0
    attempt = 0
    sitting = 0
    sitting_is_open = False
    questions: dict[tuple[int, int], dict] = {}
    holds: dict[int, dict] = {}
    pending_q = None
    closing = None
    for r in P[1:]:
        t = r["type"]
        if t == "r2_sitting_start":
            sitting = r["sitting"]
            sitting_is_open = True
        elif t == "r2_sitting_end":
            sitting_is_open = False
        elif t == "r2_question":
            questions[(r["q_index"], r["attempt_id"])] = r
            pending_q = (r["q_index"], r["attempt_id"])
        elif t == "r2_hold":
            holds[r["q_index"]] = r
            pending_q = None
            q += 1
            attempt = 0
        elif t == "r2_aborted":
            pending_q = None
            attempt += 1
        elif t == "r2_closing":
            closing = r

    changed = False

    # missing posterior for an accepted hold
    for qi in sorted(holds):
        h = holds[qi]
        if (qi, h["attempt_id"]) not in [(r["q_index"], r["attempt_id"]) for r in public.records if r["type"] == "r2_posterior_after"]:
            w = [1] * 32
            for qj in sorted(k for k in holds if k <= qi):
                hh = holds[qj]
                qrec = questions[(qj, hh["attempt_id"])]
                w = speller.update(w, qrec["hi"], qrec["lo"], (1, 2), hh["bits"])
            public.append("r2_posterior_after", q_index=qi, attempt_id=h["attempt_id"], weights=[str(x) for x in w])
            rep.actions.append(f"appended missing posterior for q={qi}")
            changed = True

    # shown (pending) question without a terminal record -> crash abort
    if pending_q is not None:
        qi, ai = pending_q
        public.append(
            "r2_aborted",
            q_index=qi,
            attempt_id=ai,
            bits="",
            n_bits=0,
            offsets_us=[],
            reason="crash",
        )
        attempt += 1
        pending_q = None
        changed = True
        rep.actions.append(f"recorded crash abort for q={qi} attempt={ai}")

    exhausted = attempt >= 3 and q < 10
    if sitting_is_open and closing is None:
        public.append("r2_sitting_end", sitting=sitting, reason="crash")
        sitting_is_open = False
        changed = True
        rep.actions.append(f"closed sitting {sitting} (crash)")

    if closing is None and (q == 10 or exhausted):
        if sitting_is_open:
            public.append("r2_sitting_end", sitting=sitting, reason="crash")
            sitting_is_open = False
        reason = "complete" if q == 10 else "exhausted"
        public.append("r2_closing", reason=reason)
        rep.actions.append(f"appended closing({reason})")
        weights = recompute_weights(plan, public.records)
        rank, ratio = compute_rank(weights, plan["tie_order"], seal["target"])
        completed = len(holds)
        n_aborted = sum(1 for r in public.records if r["type"] == "r2_aborted")
        vaultlog.append(
            "r2_rank",
            rank=rank,
            share_ratio={"num": ratio[0], "den": ratio[1]},
            completed_count=completed,
            aborted_count=n_aborted,
        )
        public.append("r2_round_end", reason=reason, completed_count=completed, aborted_count=n_aborted)
        rep.actions.append("appended vault rank and round_end")
        changed = True
    elif closing is not None and not any(r["type"] == "r2_round_end" for r in public.records):
        weights = recompute_weights(plan, public.records)
        rank, ratio = compute_rank(weights, plan["tie_order"], seal["target"])
        completed = len(holds)
        n_aborted = sum(1 for r in public.records if r["type"] == "r2_aborted")
        if not any(r["type"] == "r2_rank" for r in vaultlog.records):
            vaultlog.append(
                "r2_rank",
                rank=rank,
                share_ratio={"num": ratio[0], "den": ratio[1]},
                completed_count=completed,
                aborted_count=n_aborted,
            )
        public.append("r2_round_end", reason=closing["reason"], completed_count=completed, aborted_count=n_aborted)
        rep.actions.append("appended missing vault rank/round_end for an already-closed round")
        changed = True

    if changed:
        append_checkpoint(rdd, rid, clock)
        rep.actions.append("appended checkpoint")
    return rep


__all__ = [
    "CODEBOOK",
    "SETTINGS",
    "PIN_OBJ",
    "RID_RE",
    "SchemaError",
    "RoundCheck",
    "RecoveryReport",
    "RecoveryRefused",
    "verify_round",
    "additive_recover_round",
    "repair_torn_round",
    "recompute_weights",
    "compute_rank",
    "sitting_open",
    "current_sitting",
    "check_rid",
    "book_hash",
    "commitment_hash",
]
