"""R2 persistent blind round engine (docs/receiver-real.md). Owns command
dispatch, live acquisition state machine and reporting. All record parsing,
schema checking and recovery logic lives in antenna.verify_r2.
"""

from __future__ import annotations

import secrets
from pathlib import Path

from antenna.canonical import canonical, parse_line, CanonicalError, sha256_hex
from antenna.clock import Clock, SystemClock
from antenna.r2_checkpoint import append_checkpoint, validate
from antenna.store import ChainLog, DataDir
from antenna import verify_r2 as vr2

RID_ATTEMPTS = 8


class RoundError(Exception):
    def __init__(self, message: str, exit_code: int = 1):
        super().__init__(message)
        self.exit_code = exit_code


def _rounds_dd(dd: DataDir) -> DataDir:
    return DataDir(Path(dd.root) / "rounds")


def _vault_file(rdd: DataDir, rid: str) -> Path:
    return rdd.root / "vault" / f"{rid}.jsonl"


def _pin_bytes() -> tuple[str, bytes]:
    data = canonical(vr2.PIN_OBJ)
    return sha256_hex(data), data


def _pin_path(rdd: DataDir, pin_hash: str) -> Path:
    return rdd.root / "pins" / f"{pin_hash}.json"


def pin(dd: DataDir) -> str:
    """Create (or reuse) the only v1 pin: the explicit neutral pin."""
    rdd = _rounds_dd(dd)
    h, data = _pin_bytes()
    path = _pin_path(rdd, h)
    if not path.exists():
        rdd.write_atomic(path, data, exclusive=True)
    rdd.sync_dir_chain(path)
    existing = path.read_bytes()
    if existing != data:
        raise RoundError(f"pin {h} on disk does not match the canonical v1 pin", 1)
    return h


def _load_pin(dd: DataDir, pin_hash: str) -> dict:
    if not vr2.HEX64.match(pin_hash):
        raise RoundError(f"not a full lowercase sha256 hex: {pin_hash!r}", 2)
    rdd = _rounds_dd(dd)
    path = _pin_path(rdd, pin_hash)
    if not path.exists():
        raise RoundError(f"pin {pin_hash} not found", 1)
    data = path.read_bytes()
    if sha256_hex(data) != pin_hash:
        raise RoundError(f"pin {pin_hash} is altered on disk", 1)
    try:
        obj = parse_line(data)
    except CanonicalError as exc:
        raise RoundError(f"pin {pin_hash} is malformed: {exc}", 1) from exc
    if obj != vr2.PIN_OBJ:
        raise RoundError(f"pin {pin_hash} is not the v1 neutral pin; unsupported", 1)
    return obj


def _allocate_rid(rdd: DataDir) -> str:
    targets = set(rdd.checkpoint_targets())
    for _ in range(RID_ATTEMPTS):
        rid = "r2-" + secrets.token_hex(16)
        if not rdd.public_path(rid).exists() and not _vault_file(rdd, rid).exists() and rid not in targets:
            return rid
    raise RoundError("could not allocate a unique round id", 1)


def new(dd: DataDir, pin_hash: str | None = None) -> str:
    rdd = _rounds_dd(dd)
    rdd.ensure()
    if pin_hash is None:
        pin_hash = pin(dd)
    else:
        _load_pin(dd, pin_hash)
    clock = SystemClock()
    rid = _allocate_rid(rdd)
    validate(rdd, rid, repair=True)
    rdd.sync_dir_chain(_pin_path(rdd, pin_hash))

    nonce = secrets.token_hex(32)
    target = secrets.randbelow(32)
    rng = secrets.SystemRandom()
    permutations = []
    for _ in range(10):
        p = list(range(32))
        rng.shuffle(p)
        permutations.append(p)
    coins = [secrets.randbelow(2) for _ in range(10)]
    tie_order = list(range(32))
    rng.shuffle(tie_order)

    plan = {
        "pin_hash": pin_hash,
        "book_hash": vr2.book_hash(),
        "settings": vr2.SETTINGS,
        "commitment": vr2.commitment_hash(nonce, target),
        "permutations": permutations,
        "coins": coins,
        "tie_order": tie_order,
    }
    vault = ChainLog(_vault_file(rdd, rid), rid, clock)
    vault.append("r2_seal", nonce=nonce, target=target, plan=plan)
    rdd.sync_dir_chain(_vault_file(rdd, rid))
    public = ChainLog(rdd.public_path(rid), rid, clock)
    public.append("r2_plan", **plan)
    rdd.sync_dir_chain(rdd.public_path(rid))
    append_checkpoint(rdd, rid, clock)
    return rid


def round_ids(dd: DataDir) -> list[str]:
    rdd = _rounds_dd(dd)
    if not rdd.root.exists():
        return []
    return sorted(set(rdd.session_ids()) | set(_jsonl_stems_vault(rdd)) | set(rdd.checkpoint_targets()))


def listing(dd: DataDir) -> str:
    rdd = _rounds_dd(dd)
    ids = round_ids(dd)
    if not ids:
        return "no rounds"
    lines = []
    for rid in ids:
        chk = vr2.verify_round(rdd, rid)
        if chk.errors:
            status = f"damaged: {chk.errors[0]}"
            nxt = f"antenna round recover {rid}"
        elif chk.needs:
            status = f"needs recovery: {chk.needs[0]}"
            nxt = f"antenna round recover {rid}"
        elif chk.terminal:
            status = "terminal"
            nxt = f"antenna round report {rid}"
        else:
            status = "in progress"
            nxt = f"antenna round run {rid}"
        if not chk.errors:
            from antenna.store import read_log
            done = sum(r["type"] == "r2_hold" for r in read_log(rdd.public_path(rid)).good_records)
            status += f"  {done}/10"
        lines.append(f"{rid}  {status}  next: {nxt}")
    return "\n".join(lines)


def _jsonl_stems_vault(rdd: DataDir) -> list[str]:
    try:
        return [p.stem for p in (rdd.root / "vault").glob("*.jsonl")]
    except FileNotFoundError:
        return []


def verify(dd: DataDir, rid: str) -> str:
    vr2.check_rid(rid)
    rdd = _rounds_dd(dd)
    chk = vr2.verify_round(rdd, rid)
    if chk.errors:
        return f"{rid}: INVALID\n" + "\n".join(chk.errors)
    if chk.needs:
        return f"{rid}: needs recovery\n" + "\n".join(chk.needs)
    return f"{rid}: OK ({'terminal' if chk.terminal else 'in progress'})"


def recover(dd: DataDir, rid: str) -> str:
    vr2.check_rid(rid)
    rdd = _rounds_dd(dd)
    clock = SystemClock()
    try:
        rep = vr2.additive_recover_round(rdd, rid, clock)
    except vr2.RecoveryRefused as exc:
        raise RoundError(f"recovery refused: {exc}", 1) from exc
    if not rep.actions:
        return f"{rid}: already clean, nothing to do"
    return f"{rid}: recovered\n" + "\n".join(rep.actions)


def _close(rdd: DataDir, rid: str, clock: Clock, reason: str) -> None:
    vr2.finalize(rdd, rid, clock, reason)


def stop(dd: DataDir, rid: str) -> str:
    vr2.check_rid(rid)
    rdd = _rounds_dd(dd)
    clock = SystemClock()
    try:
        vr2.additive_recover_round(rdd, rid, clock)
    except vr2.RecoveryRefused as exc:
        raise RoundError(f"cannot stop: {exc}", 1) from exc
    public = ChainLog(rdd.public_path(rid), rid, clock)
    if any(r["type"] == "r2_closing" for r in public.records):
        return f"{rid}: already stopped (idempotent no-op). data root: {rdd.root}"
    _close(rdd, rid, clock, "stop")
    return f"{rid}: stopped. data root: {rdd.root}"


def report(dd: DataDir, rid: str) -> str:
    vr2.check_rid(rid)
    rdd = _rounds_dd(dd)
    chk = vr2.verify_round(rdd, rid)
    if chk.errors:
        raise RoundError(f"cannot report: {chk.errors[0]}", 1)
    if chk.needs:
        raise RoundError(f"cannot report: needs recovery first ({chk.needs[0]})", 1)
    if not chk.terminal:
        raise RoundError("round is not terminal yet; no peeking", 2)

    public = ChainLog(rdd.public_path(rid), rid, SystemClock())
    vault = ChainLog(_vault_file(rdd, rid), rid, SystemClock())
    P, V = public.records, vault.records
    seal = V[0]
    plan = seal["plan"]
    _load_pin(dd, plan["pin_hash"])
    closing = next(r for r in P if r["type"] == "r2_closing")
    round_end = next(r for r in P if r["type"] == "r2_round_end")
    rank_rec = next(r for r in V if r["type"] == "r2_rank")
    target = seal["target"]
    weights = vr2.recompute_weights(plan, P)
    total = sum(weights)
    pos = {idx: i for i, idx in enumerate(plan["tie_order"])}
    order = sorted(range(32), key=lambda i: (-weights[i], pos[i]))
    label_rank = {}
    for i, idx in enumerate(order):
        label_rank[idx] = 1 + sum(1 for j in range(32) if weights[j] > weights[idx])

    lines = [
        "No preference · neutral decoder",
        "All words tied. Rank is a random tie break, not a prediction.",
        f"round {rid}",
        f"status: {closing['reason']}  completed={round_end['completed_count']} aborted={round_end['aborted_count']}",
    ]
    sides = {"HI": [], "LO": []}
    lines.append(f"assigned word: {vr2.CODEBOOK[target]}")
    lines.append("words (label rank, exact mass):")
    for i in order:
        lines.append(f"  {vr2.CODEBOOK[i]}: rank {label_rank[i]}, mass {weights[i]}/{total}")
    lines.append(f"target rank before/after each accepted question for {vr2.CODEBOOK[target]}:")
    w = [1] * 32
    questions = {(r["q_index"], r["attempt_id"]): r for r in P if r["type"] == "r2_question"}
    for r in P:
        if r["type"] != "r2_hold":
            continue
        before_rank = _rank_of(w, plan["tie_order"], target)
        q = questions[(r["q_index"], r["attempt_id"])]
        sides["HI" if target in q["hi"] else "LO"].append(r["bits"])
        w = _apply(w, q, r)
        after_rank = _rank_of(w, plan["tie_order"], target)
        lines.append(f"  q{r['q_index']+1}: {before_rank} -> {after_rank}")
    lines.append(f"final rank: {rank_rec['rank']}")
    num, den = int(rank_rec["share_ratio"]["num"]), int(rank_rec["share_ratio"]["den"])
    lines.append(f"share ratio: {num}/{den}")
    if num > 0:
        import math

        lines.append(f"log2(ratio): {math.log2(num / den):.6f}")
    else:
        lines.append("log2(ratio): -inf")
    lines.append("condition=target, channel=explicit, feedback=question · accepted holds only")
    for side, rows in sides.items():
        bits = "".join(rows)
        matches = bits.count("1" if side == "HI" else "0")
        score = f"{matches}/{len(bits)}" if bits else "unavailable"
        lines.append(f"{side}: {len(rows)} holds; matched bits: {score}")
    lines.append("Descriptive only. The 16.5 rank reference assumes uniform independent assignment "
                 "and target-independent decoding, acquisition, stopping and inclusion.")
    return "\n".join(lines)


def _rank_of(weights: list[int], tie_order: list[int], target: int) -> int:
    pos = {idx: i for i, idx in enumerate(tie_order)}
    order = sorted(range(32), key=lambda i: (-weights[i], pos[i]))
    return order.index(target) + 1


def _apply(weights: list[int], q: dict, h: dict) -> list[int]:
    from antenna import speller

    return speller.update(weights, q["hi"], q["lo"], (1, 2), h["bits"])


def run(dd: DataDir, rid: str, capture):
    """Drive one sitting to completion, pause or exhaustion.

    ``capture(target_word, hi_words, lo_words, q_index, attempt_id)`` is
    invoked once per attempt, after the question is durably persisted, and
    returns ``(bits, offsets_us, reason)`` with ``reason`` ``None`` on a
    completed hold or one of "early"/"late"/"pause"/"focus_lost" otherwise.
    """
    vr2.check_rid(rid)
    rdd = _rounds_dd(dd)
    clock = SystemClock()

    try:
        vr2.additive_recover_round(rdd, rid, clock)
    except vr2.RecoveryRefused as exc:
        raise RoundError(f"cannot run: {exc}", 1) from exc

    public = ChainLog(rdd.public_path(rid), rid, clock)
    vault = ChainLog(_vault_file(rdd, rid), rid, clock)
    P = public.records
    if any(r["type"] == "r2_closing" for r in P):
        raise RoundError(f"round {rid} is already terminal", 2)
    seal = vault.records[0]
    plan = seal["plan"]
    target = seal["target"]
    permutations, coins, tie_order = plan["permutations"], plan["coins"], plan["tie_order"]

    holds = {r["q_index"]: r for r in P if r["type"] == "r2_hold"}
    q = len(holds)
    weights = vr2.recompute_weights(plan, P)
    attempt = sum(1 for r in P if r["type"] == "r2_aborted" and r["q_index"] == q)

    sitting = vr2.current_sitting(P)
    if not vr2.sitting_open(P):
        sitting += 1
        public.append("r2_sitting_start", sitting=sitting)

    while True:
        if q == 10:
            _close(rdd, rid, clock, "complete")
            return rid

        from antenna import speller as _sp

        side_a, side_b = _sp.split(weights, permutations[q])
        hi, lo = _sp.label_hi_lo(side_a, side_b, coins[q])
        existing = next(
            (r for r in public.records if r["type"] == "r2_question" and r["q_index"] == q and r["attempt_id"] == attempt),
            None,
        )
        if existing is None:
            public.append("r2_question", q_index=q, attempt_id=attempt, hi=hi, lo=lo)
        else:
            hi, lo = existing["hi"], existing["lo"]

        append_checkpoint(rdd, rid, clock)
        target_word = vr2.CODEBOOK[target]
        hi_words = sorted(vr2.CODEBOOK[i] for i in hi)
        lo_words = sorted(vr2.CODEBOOK[i] for i in lo)
        bits, offsets_us, reason = capture(target_word, hi_words, lo_words, q, attempt)

        if reason is None:
            public.append(
                "r2_hold",
                q_index=q,
                attempt_id=attempt,
                bits=bits,
                n_bits=len(bits),
                offsets_us=offsets_us,
            )
            weights = _sp.update(weights, hi, lo, (1, 2), bits)
            public.append(
                "r2_posterior_after",
                q_index=q,
                attempt_id=attempt,
                weights=[str(w) for w in weights],
            )
            q += 1
            attempt = 0
            append_checkpoint(rdd, rid, clock)
            continue

        public.append(
            "r2_aborted",
            q_index=q,
            attempt_id=attempt,
            bits=bits,
            n_bits=len(bits),
            offsets_us=offsets_us,
            reason=reason,
        )
        if attempt < 2 and reason in ("pause", "focus_lost"):
            public.append("r2_sitting_end", sitting=sitting, reason="pause")
            append_checkpoint(rdd, rid, clock)
            return rid
        attempt += 1
        if attempt >= 3:
            append_checkpoint(rdd, rid, clock)
            _close(rdd, rid, clock, "exhausted")
            return rid
        append_checkpoint(rdd, rid, clock)


__all__ = ["RoundError", "pin", "new", "listing", "verify", "recover", "stop", "report", "run"]
