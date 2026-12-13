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
from antenna.r2_checkpoint import append_checkpoint, validate, CheckpointError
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


def pin_fraction_of(pin_obj: dict) -> tuple[int, int]:
    """Derive the decoder's accept fraction from the pin's own q field.

    v1 is the only pin and hard-codes q=[1,2] (one of two), but this is
    derived from the pin object rather than hard-coded so a verifier never
    silently trusts an unexamined constant."""
    q = pin_obj.get("q")
    if not (isinstance(q, list) and len(q) == 2 and all(_int(x) and x > 0 for x in q) and q[0] <= q[1]):
        raise SchemaError(f"pin has no usable q fraction: {q!r}")
    return int(q[0]), int(q[1])


def recompute_weights(plan: dict, public_records: list[dict]) -> list[int]:
    """Replay accepted holds against the frozen questions to the uniform prior."""
    weights = [1] * 32
    by_q: dict[int, dict] = {}
    for r in public_records:
        if r["type"] == "r2_question":
            by_q[(r["q_index"], r["attempt_id"])] = r
    pin_fraction = pin_fraction_of(PIN_OBJ)
    holds = sorted((r for r in public_records if r["type"] == "r2_hold"), key=lambda r: r["q_index"])
    for h in holds:
        q = by_q.get((h["q_index"], h["attempt_id"]))
        if q is None:
            raise SchemaError(f"hold q={h['q_index']} attempt={h['attempt_id']} has no matching question")
        weights = speller.update(weights, q["hi"], q["lo"], pin_fraction, h["bits"])
    return weights


def _offsets_consistent(offsets_us: list[int], n_bits: int) -> bool:
    """One strictly increasing, non-negative timestamp per captured bit."""
    if len(offsets_us) != n_bits:
        return False
    if any(o < 0 for o in offsets_us):
        return False
    return all(offsets_us[i] < offsets_us[i + 1] for i in range(len(offsets_us) - 1))


def verify_pin_integrity(rdd: DataDir, pin_hash: str) -> str | None:
    """Re-check the pin file on disk against receiver-real.md 1/3: content
    hash, canonical schema and the only allowed v1 values. Returns an error
    string, or None. Path is derived from the content hash only, never
    trusted by filename."""
    pin_path = rdd.root / "pins" / f"{pin_hash}.json"
    if not pin_path.exists():
        return f"pin file missing for pin_hash {pin_hash}"
    data = pin_path.read_bytes()
    if sha256_hex(data) != pin_hash:
        return f"pin file for {pin_hash} is altered on disk (hash mismatch)"
    try:
        obj = parse_line(data)
    except CanonicalError:
        return f"pin file for {pin_hash} is not valid canonical JSON"
    if obj != PIN_OBJ:
        return f"pin {pin_hash} is not the v1 neutral pin; unsupported"
    return None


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
        if not chk.errors and not validate(rdd, rid):
            chk.needs.append("checkpoint incomplete")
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

    if plan["book_hash"] != book_hash():
        chk.errors.append("book_hash does not match the current codebook")
        return
    if plan["commitment"] != commitment_hash(seal["nonce"], seal["target"]):
        chk.errors.append("vault seal does not open the plan's commitment")
        return
    pin_err = verify_pin_integrity(rdd, plan["pin_hash"])
    if pin_err is not None:
        chk.errors.append(pin_err)
        return
    if len(V) > 1 and not pub.good_records:
        chk.errors.append("vault contains records beyond an unpublished seal")
        return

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
    sitting_end_after_closing = False
    live_weights = [1] * 32
    for r in P[1:]:
        t = r["type"]
        where = f"public seq {r['seq']} ({t})"
        if closing is not None and t == "r2_sitting_end":
            if not sitting_is_open or r["sitting"] != sitting:
                chk.errors.append(f"{where}: terminal sitting_end has no matching open sitting")
            elif sitting_end_after_closing:
                chk.errors.append(f"{where}: duplicate sitting_end after closing")
            elif r["reason"] != closing["reason"]:
                chk.errors.append(f"{where}: terminal sitting_end reason must match closing's reason")
            else:
                sitting_end_after_closing = True
                sitting_is_open = False
            continue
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
            if r["reason"] in ("complete", "exhausted", "stop"):
                chk.errors.append(
                    f"{where}: terminal-reason sitting_end must come after closing, not before "
                    "(closing(reason) then sitting_end(reason), per receiver-real.md §5)"
                )
            sitting_is_open = False
        elif t == "r2_question":
            if r["q_index"] != q or r["attempt_id"] != attempt:
                chk.errors.append(f"{where}: out of sequence (expected q={q} attempt={attempt})")
                continue
            if set(r["hi"]) & set(r["lo"]) or sorted(r["hi"] + r["lo"]) != list(range(32)):
                chk.errors.append(f"{where}: hi/lo do not partition the codebook")
                continue
            if q < 10:
                perm = plan["permutations"][q]
                coin = plan["coins"][q]
                side_a, side_b = speller.split(live_weights, perm)
                exp_hi, exp_lo = speller.label_hi_lo(side_a, side_b, coin)
                if r["hi"] != exp_hi or r["lo"] != exp_lo:
                    chk.errors.append(
                        f"{where}: hi/lo does not match the deterministic split for q={q} "
                        "(shown split must come from weights/permutation/coin, never a fresh draw)"
                    )
                    continue
            if attempt > 0:
                first = questions.get((q, 0))
                if first is not None and (first["hi"], first["lo"]) != (r["hi"], r["lo"]):
                    chk.errors.append(f"{where}: retry did not repeat the same partition")
                    continue
            questions[(q, attempt)] = r
            pending_q = (q, attempt)
        elif t == "r2_hold":
            if pending_q != (r["q_index"], r["attempt_id"]):
                chk.errors.append(f"{where}: hold without matching pending question")
                continue
            if not _offsets_consistent(r["offsets_us"], r["n_bits"]):
                chk.errors.append(f"{where}: offsets_us not strictly increasing or inconsistent with n_bits")
                continue
            qrec = questions[(r["q_index"], r["attempt_id"])]
            live_weights = speller.update(
                live_weights, qrec["hi"], qrec["lo"], pin_fraction_of(PIN_OBJ), r["bits"]
            )
            holds[r["q_index"]] = r
            pending_q = None
            q += 1
            attempt = 0
        elif t == "r2_aborted":
            if pending_q != (r["q_index"], r["attempt_id"]):
                chk.errors.append(f"{where}: aborted without matching pending question")
                continue
            if not _offsets_consistent(r["offsets_us"], r["n_bits"]):
                chk.errors.append(f"{where}: offsets_us not strictly increasing or inconsistent with n_bits")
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
            if closing is None:
                chk.errors.append(f"{where}: round_end before closing")
                continue
            if sitting_is_open:
                chk.errors.append(f"{where}: round_end while sitting still open (missing terminal sitting_end)")
                continue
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
    # verify each posterior against weights replayed up to and including that hold
    w = [1] * 32
    pin_fraction = pin_fraction_of(PIN_OBJ)
    for qi in sorted(holds):
        h = holds[qi]
        qrec = questions[(qi, h["attempt_id"])]
        w = speller.update(w, qrec["hi"], qrec["lo"], pin_fraction, h["bits"])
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
    check_rid(rid)
    import os
    for path in (rdd.public_path(rid), _vault_file(rdd, rid), rdd.checkpoints_path):
        if path.exists():
            with path.open("rb+") as fh:
                os.fsync(fh.fileno())
            rdd.sync_dir_chain(path)
    rep.actions += repair_torn_round(rdd, rid, clock).actions
    try:
        validate(rdd, rid, repair=True)
    except CheckpointError as exc:
        raise RecoveryRefused(str(exc)) from exc
    chk = verify_round(rdd, rid)
    if chk.errors:
        raise RecoveryRefused("; ".join(chk.errors[:3]))

    pub = read_log(rdd.public_path(rid))
    vault = read_log(_vault_file(rdd, rid))
    if not pub.good_records and vault.good_records:
        seal = vault.good_records[0]
        public = ChainLog(rdd.public_path(rid), rid, clock, version=1)
        plan = seal["plan"]
        public.append("r2_plan", **plan)
        rdd.sync_dir_chain(rdd.public_path(rid))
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
    if closing is not None or q == 10 or exhausted:
        reason = closing["reason"] if closing else ("complete" if q == 10 else "exhausted")
        finalize(rdd, rid, clock, reason)
        rep.actions.append("completed finalization and checkpoint")
        return rep
    if sitting_is_open:
        public.append("r2_sitting_end", sitting=sitting, reason="crash")
        rep.actions.append(f"closed sitting {sitting} (crash)")
    if not validate(rdd, rid):
        append_checkpoint(rdd, rid, clock)
        rep.actions.append("appended checkpoint")
    return rep


def finalize(rdd, rid, clock, reason):
    public = ChainLog(rdd.public_path(rid), rid, clock)
    vault = ChainLog(_vault_file(rdd, rid), rid, clock)
    if not any(r["type"] == "r2_closing" for r in public.records):
        public.append("r2_closing", reason=reason)
    if sitting_open(public.records):
        public.append("r2_sitting_end", sitting=current_sitting(public.records), reason=reason)
    counts = dict(completed_count=sum(r["type"] == "r2_hold" for r in public.records),
                  aborted_count=sum(r["type"] == "r2_aborted" for r in public.records))
    if len(vault.records) == 1:
        seal = vault.records[0]
        plan = seal["plan"]
        rank, ratio = compute_rank(recompute_weights(plan, public.records), plan["tie_order"], seal["target"])
        vault.append("r2_rank", rank=rank, share_ratio=dict(num=ratio[0], den=ratio[1]), **counts)
    if public.records[-1]["type"] != "r2_round_end":
        public.append("r2_round_end", reason=reason, **counts)
    if not validate(rdd, rid):
        append_checkpoint(rdd, rid, clock)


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
    "pin_fraction_of",
    "verify_pin_integrity",
    "compute_rank",
    "sitting_open",
    "current_sitting",
    "check_rid",
    "book_hash",
    "commitment_hash",
]
