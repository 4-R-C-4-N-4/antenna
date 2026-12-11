"""Practice progress across finished sessions (spec section 23).

Outcomes come only from sessions that are complete and verify cleanly, the
same rule as `analyze` without --peek. Completion is read from the public
log first; unfinished sessions are counted, never verified for scores and
never scored. Nothing here writes to the data directory.
"""

from __future__ import annotations

import math

from pathlib import Path

from antenna.analysis import load_session
from antenna.store import DataDir, chain_errors, read_log
from antenna.verify import latest_checkpoint, verify_session

LUCK_LEVEL = 0.95
EXACT_UP_TO = 5000  # bits; beyond this the normal approximation is used


def _binomial_quantile(n: int, prob: float) -> int:
    """Smallest k with P(X <= k) >= prob for X ~ Binomial(n, 1/2)."""
    log_half_n = n * math.log(0.5)
    total = 0.0
    for k in range(n + 1):
        total += math.exp(math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1) + log_half_n)
        if total >= prob - 1e-12:
            return k
    return n


def luck_range(n_bits: int) -> tuple[float, float]:
    """Central 95% range of the share of matches that chance alone gives.

    Exact fair-binomial quantiles up to EXACT_UP_TO bits, then the normal
    approximation; always within [0, 1]."""
    tail = (1 - LUCK_LEVEL) / 2
    if n_bits <= EXACT_UP_TO:
        return _binomial_quantile(n_bits, tail) / n_bits, _binomial_quantile(n_bits, 1 - tail) / n_bits
    half = 1.959963984540054 * math.sqrt(0.25 / n_bits)
    return max(0.0, 0.5 - half), min(1.0, 0.5 + half)


def _tally(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    m = sum(r["matches"] for r in rows)
    n = sum(r["bits"] for r in rows)
    out = {
        "sessions": len(rows),
        "holds": sum(r["holds"] for r in rows),
        "aborted": sum(r["aborted"] for r in rows),
        "matches": m,
        "bits": n,
        "rate": m / n if n else None,
        "luck": list(luck_range(n)) if n else None,
        "minutes": round(sum(r["_seconds"] for r in rows) / 60, 1),
    }
    return out


def _public_status(dd: DataDir, sid: str, checkpoints) -> str:
    """``complete``, ``unfinished`` or ``attention`` from public records alone.

    A missing, torn or broken public log, or one that no longer extends its
    latest checkpoint, needs attention rather than counting as unfinished."""
    log = read_log(dd.public_path(sid))
    if not log.exists or log.torn is not None or not log.good_records or chain_errors(log, sid):
        return "attention"
    ck = latest_checkpoint(checkpoints, sid) if checkpoints.exists else None
    if ck is not None:
        s, recs = ck["public"]["seq"], log.good_records
        if s >= len(recs) or recs[s]["hash"] != ck["public"]["hash"]:
            return "attention"
    return "complete" if any(r.get("type") == "session_end" for r in log.good_records) else "unfinished"


def _shared(dd: DataDir, exc: OSError) -> bool:
    name = getattr(exc, "filename", None)
    return name is not None and Path(name) == dd.checkpoints_path


def progress(dd: DataDir, session_ids: list[str]) -> dict:
    """Per-session and running practice summary over ``session_ids``.

    Each finished session gives the share of target bits that went the way
    the cue asked (ones for HI, zeros for LO). ``kind`` is ``measured`` for
    plans without feedback and ``practice`` for plans with delayed feedback;
    the two are totalled separately. Session-local read errors are counted
    under ``unreadable``; other I/O errors propagate.
    """
    sessions: list[dict] = []
    unfinished = 0
    unreadable = 0
    checkpoints = read_log(dd.checkpoints_path)  # shared: an I/O error here fails the request
    for sid in sorted(session_ids):
        try:
            status = _public_status(dd, sid, checkpoints)
            if status == "unfinished":
                unfinished += 1
                continue
            if status == "attention":
                unreadable += 1
                continue
            chk = verify_session(dd, sid)
        except OSError as exc:
            if _shared(dd, exc):
                raise
            unreadable += 1
            continue
        if chk.errors or chk.needs or not chk.public.exists:
            unreadable += 1
            continue
        sd = load_session(chk)
        if not sd.complete:  # cannot happen after _is_complete, kept as a guard
            unfinished += 1
            continue
        m = n = holds = 0
        for h in sd.holds:
            d = sd.declared(h["slot"])
            if d is None:
                continue
            k, nb = h["bits"].count("1"), h["n_bits"]
            m += k if d == 1 else nb - k
            n += nb
            holds += 1
        settings = sd.plan["settings"]
        end = next(r for r in chk.public.good_records if r["type"] == "session_end")
        notes = []
        if sd.peeks:
            notes.append("peeked")
        if sd.recovered:
            notes.append("repaired")
        # Time spent holding includes holds that were released early.
        seconds = sum(h["n_bits"] for h in sd.holds + sd.aborted) / settings["bits_per_second"]
        sessions.append(
            {
                "id": sid,
                "ended_at": end["at"],
                "date": end["at"][:10],
                "kind": "measured" if sd.feedback == "none" else "practice",
                "notes": notes,
                "holds": holds,
                "aborted": len(sd.aborted),
                "hold_seconds": round(settings["hold_bits"] / settings["bits_per_second"], 1),
                "matches": m,
                "bits": n,
                "rate": m / n if n else None,
                "luck": list(luck_range(n)) if n else None,
                "minutes": round(seconds / 60, 1),
                "_seconds": seconds,
            }
        )
    sessions.sort(key=lambda r: (r["ended_at"], r["id"]))
    running: dict[str, list[dict]] = {"measured": [], "practice": []}
    for r in sessions:
        running[r["kind"]].append(r)
        r["running_rate"] = _tally(running[r["kind"]])["rate"]
    totals = {kind: _tally(rows) for kind, rows in running.items()}
    for r in sessions:
        del r["_seconds"]
    return {"sessions": sessions, "totals": totals, "unfinished": unfinished, "unreadable": unreadable}


def _scale(rate: float | None, width: int = 21, span: float = 0.03) -> str:
    """A text strip from 50%-span to 50%+span: '|' marks 50%, '●' the rate."""
    if rate is None:
        return ""
    cells = ["·"] * width
    mid = width // 2
    cells[mid] = "|"
    pos = round(mid + (rate - 0.5) / span * mid)
    cells[min(max(pos, 0), width - 1)] = "●"
    return "".join(cells)


def verdict(rate: float, luck: list[float]) -> str:
    if rate > luck[1]:
        return "above the luck range"
    if rate < luck[0]:
        return "below the luck range"
    return "within the luck range"


def _pct(x: float | None, digits: int = 1) -> str:
    return "n/a" if x is None else f"{100 * x:.{digits}f}%"


def text_lines(data: dict, short_id) -> list[str]:
    """Plain-language lines for the terminal."""
    rows = data["sessions"]
    out: list[str] = []
    if not rows:
        out.append("No finished test sessions yet. They show up here once a session is complete.")
    else:
        out.append("Share of bits that went the way you asked, per finished session (luck gives 50%).")
        out.append("")
        head = ("DATE", "SESSION", "KIND", "HOLDS", "ABORTED", "MINUTES", "YOUR WAY", "LUCK RANGE", "RUNNING",
                "47%      50%      53%")
        table: list[tuple[str, ...]] = [head]
        for r in rows:
            kind = r["kind"] + (" (" + ", ".join(r["notes"]) + ")" if r["notes"] else "")
            luck = "n/a" if r["luck"] is None else f"{_pct(r['luck'][0])}-{_pct(r['luck'][1])}"
            table.append(
                (
                    r["date"],
                    short_id(r["id"]),
                    kind,
                    f"{r['holds']} x {r['hold_seconds']:g}s",
                    str(r["aborted"]),
                    f"{r['minutes']:g}",
                    _pct(r["rate"]),
                    luck,
                    _pct(r["running_rate"]),
                    _scale(r["rate"]),
                )
            )
        widths = [max(len(t[i]) for t in table) for i in range(len(head) - 1)]
        for t in table:
            out.append(("  ".join(c.ljust(w) for c, w in zip(t, widths)) + "  " + t[-1]).rstrip())
        for kind in ("measured", "practice"):
            tot = data["totals"][kind]
            if not tot:
                continue
            out.append("")
            n_s = tot["sessions"]
            if tot["rate"] is None:
                out.append(f"All {kind} sessions: {n_s} finished, no completed HI or LO holds to score yet.")
                continue
            out.append(
                f"All {kind} sessions: {_pct(tot['rate'], 2)} of {tot['bits']:,} bits went your way "
                f"over {n_s} session{'s' if n_s != 1 else ''} ({tot['minutes']:g} minutes of holding)."
            )
            out.append(
                f"  Luck alone usually lands between {_pct(tot['luck'][0], 2)} and {_pct(tot['luck'][1], 2)} "
                f"for this many bits: {verdict(tot['rate'], tot['luck'])}."
            )
        out.append("")
        out.append(f"Luck ranges are exact up to {EXACT_UP_TO:,} bits and a normal approximation above.")
        if data["totals"]["practice"]:
            out.append("")
            out.append("Practice sessions showed results as you went, so they are totalled separately.")
    extra = []
    if data["unfinished"]:
        extra.append(f"{data['unfinished']} unfinished (scored once complete)")
    if data["unreadable"]:
        extra.append(f"{data['unreadable']} need attention (see `antenna list`)")
    if extra:
        out.append("")
        out.append("Not included: " + "; ".join(extra) + ".")
    return out
