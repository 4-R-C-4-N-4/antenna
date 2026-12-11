"""Plans, slot assignment, commitments and checkpoints (spec sections 21.2-21.3)."""

from __future__ import annotations

import random
import secrets
from dataclasses import asdict, dataclass
from os.path import lexists

from antenna import __version__
from antenna.canonical import commitment
from antenna.clock import Clock
from antenna.config import Config
from antenna.store import ChainLog, DataDir, StoreError, read_head

PRIMARY_METRIC = "hi_lo_separation_within_session_permutation"
STOPPING_RULE = "all_slots_attempted"
SESSION_ID_ATTEMPTS = 8


class SessionIdCollision(StoreError):
    """No unused session ID was available."""


@dataclass(frozen=True)
class Slot:
    slot: int
    condition: str  # "target" | "baseline"
    declared_bit: int | None  # 1 HI, 0 LO, None baseline


def build_slots(hi: int, lo: int, baseline: int, rng: random.Random) -> list[Slot]:
    hi_kind: tuple[str, int | None] = ("target", 1)
    lo_kind: tuple[str, int | None] = ("target", 0)
    base_kind: tuple[str, int | None] = ("baseline", None)
    kinds = [hi_kind] * hi + [lo_kind] * lo + [base_kind] * baseline
    rng.shuffle(kinds)
    return [Slot(i, c, b) for i, (c, b) in enumerate(kinds)]


def new_session_id(clock: Clock) -> str:
    return clock.utc_now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)


def _allocate_session_id(dd: DataDir, clock: Clock, session_id: str | None) -> str:
    for _ in range(1 if session_id else SESSION_ID_ATTEMPTS):
        sid = session_id or new_session_id(clock)
        if not lexists(dd.public_path(sid)) and not lexists(dd.vault_path(sid)):
            return sid
    if session_id:
        raise SessionIdCollision(f"session id collision: {session_id}")
    raise SessionIdCollision("could not allocate a unique session id")


def plan_settings(cfg: Config, source_name: str, generation: str) -> dict:
    return {
        "hold_bits": cfg.hold_bits,
        "bits_per_second": cfg.bits_per_second,
        "max_lateness_ms": cfg.max_lateness_ms,
        "input_modes": list(cfg.input_modes),
        "feedback": cfg.feedback,
        "source": source_name,
        "generation": generation,
        "channel": "explicit",
        "mental_mode": None,
    }


def append_checkpoint(dd: DataDir, session: str, clock: Clock) -> dict:
    heads = {}
    for stream in ("public", "vault"):
        h = read_head(dd.stream_path(session, stream))
        if h is None:
            raise StoreError(f"cannot checkpoint empty {stream} log for {session}")
        heads[stream] = h
    log = ChainLog(dd.checkpoints_path, "*", clock)
    return log.append("checkpoint", target_session=session, public=heads["public"], vault=heads["vault"])


def new_session(
    dd: DataDir,
    cfg: Config,
    clock: Clock,
    *,
    source_name: str = "os_entropy",
    generation: str = "csprng_on_demand",
    rng: random.Random | None = None,
    session_id: str | None = None,
) -> str:
    """Create a session: vault assignment, then public plan, then checkpoint.

    Caller must hold the data lock.
    """
    cfg.validate()
    dd.ensure()
    sid = _allocate_session_id(dd, clock, session_id)
    slots = build_slots(cfg.target_hi, cfg.target_lo, cfg.baseline, rng or random.SystemRandom())
    slot_dicts = [asdict(s) for s in slots]
    nonce = secrets.token_hex(32)
    vault = ChainLog(dd.vault_path(sid), sid, clock)
    vault.append("assignment", nonce=nonce, slots=slot_dicts)
    public = ChainLog(dd.public_path(sid), sid, clock, version=2)
    public.append(
        "plan",
        app_version=__version__,
        settings=plan_settings(cfg, source_name, generation),
        slots={
            "total": len(slots),
            "target_hi": cfg.target_hi,
            "target_lo": cfg.target_lo,
            "baseline": cfg.baseline,
        },
        assignment_commitment=commitment(nonce, slot_dicts),
        primary_metric=PRIMARY_METRIC,
        stopping_rule=STOPPING_RULE,
        prior={"alpha": cfg.prior_alpha, "beta": cfg.prior_beta},
    )
    append_checkpoint(dd, sid, clock)
    return sid


def slots_from_assignment(assignment: dict) -> list[Slot]:
    return [Slot(s["slot"], s["condition"], s["declared_bit"]) for s in assignment["slots"]]
