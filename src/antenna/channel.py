"""Channel model fit and frozen channel file (spec sections 9, 21.8)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path

from antenna.analysis import lean_summary, load_session
from antenna.canonical import canonical, sha256_hex
from antenna.clock import Clock, utc_iso
from antenna.store import DataDir
from antenna.verify import verify_session


class CalibrationError(RuntimeError):
    def __init__(self, msg: str, skipped: dict[str, str] | None = None):
        super().__init__(msg)
        self.skipped = skipped or {}


@dataclass
class CalibrationResult:
    path: Path
    payload: dict
    skipped: dict[str, str]
    summaries: dict[str, dict]


def _parse_utc(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


def calibrate(dd: DataDir, until: date, prior: tuple[int, int], clock: Clock) -> CalibrationResult:
    cutoff = datetime.combine(until, time(0, 0), tzinfo=timezone.utc)
    keys: dict[str, dict] = {}
    inputs = []
    skipped: dict[str, str] = {}
    for sid in dd.session_ids():
        chk = verify_session(dd, sid)
        if chk.errors:
            skipped[sid] = "verification failed"
            continue
        if chk.needs:
            skipped[sid] = "needs recovery"
            continue
        sd = load_session(chk)
        ends = [r for r in chk.public.good_records if r["type"] == "session_end"]
        if not ends:
            skipped[sid] = "incomplete"
            continue
        if not _parse_utc(ends[0]["at"]) < cutoff:
            skipped[sid] = "completed on or after the cutoff"
            continue
        if sd.prior != prior:
            skipped[sid] = f"different prior Beta{sd.prior}"
            continue
        g = keys.setdefault(sd.key, {"m": 0, "n": 0, "holds": 0})
        for h in sd.holds:
            d = sd.declared(h["slot"])
            if d is None:
                continue
            k, n = h["bits"].count("1"), h["n_bits"]
            g["m"] += k if d == 1 else n - k
            g["n"] += n
            g["holds"] += 1
        P, V = chk.public.good_records, chk.vault.good_records
        inputs.append(
            {
                "session": sid,
                "public_head": {"seq": P[-1]["seq"], "hash": P[-1]["hash"]},
                "vault_head": {"seq": V[-1]["seq"], "hash": V[-1]["hash"]},
            }
        )
    if not inputs:
        raise CalibrationError("no eligible sessions before the cutoff", skipped)
    if sum(g["holds"] for g in keys.values()) == 0:
        raise CalibrationError("eligible sessions have zero completed target holds", skipped)
    a0, b0 = prior
    payload = {
        "v": 1,
        "created_at": utc_iso(clock.utc_now()),
        "cutoff": utc_iso(cutoff),
        "prior": {"alpha": a0, "beta": b0},
        "keys": {
            k: {"alpha": a0 + g["m"], "beta": b0 + g["n"] - g["m"], "holds": g["holds"], "bits": g["n"]}
            for k, g in sorted(keys.items())
        },
        "inputs": sorted(inputs, key=lambda x: x["session"]),
    }
    data = canonical(payload)
    h = sha256_hex(data)
    path = dd.channel_dir / f"channel-{h[:12]}.json"
    # compute summaries first: a numerical failure must not leave an artifact behind
    summaries = {k: lean_summary(g["m"], g["n"], prior) for k, g in keys.items() if g["n"] > 0}
    if not path.exists() or path.read_bytes() != data:
        dd.write_atomic(path, data)  # complete file under its final name, or a damaged one replaced
    return CalibrationResult(path, payload, skipped, summaries)
