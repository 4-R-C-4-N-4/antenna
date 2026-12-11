"""Practice progress across finished sessions (spec section 23).

Outcomes come only from sessions that are complete and verify cleanly, the
same rule as `analyze` without --peek. Unfinished sessions are counted, never
scored. Nothing here writes to the data directory.
"""

from __future__ import annotations

import math

from antenna.analysis import load_session
from antenna.store import DataDir
from antenna.verify import verify_session

LUCK_Z = 1.96  # the "usual range" luck gives: 95% around one half


def luck_range(n_bits: int) -> tuple[float, float]:
    half = LUCK_Z * math.sqrt(0.25 / n_bits)
    return 0.5 - half, 0.5 + half


def _tally(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    m = sum(r["matches"] for r in rows)
    n = sum(r["bits"] for r in rows)
    lo, hi = luck_range(n)
    return {
        "sessions": len(rows),
        "holds": sum(r["holds"] for r in rows),
        "matches": m,
        "bits": n,
        "rate": m / n,
        "luck": [lo, hi],
        "minutes": round(sum(r["minutes"] for r in rows), 1),
    }


def progress(dd: DataDir, session_ids: list[str]) -> dict:
    """Per-session and running practice summary over ``session_ids``.

    Each finished session gives the share of target bits that went the way
    the cue asked (ones for HI, zeros for LO). ``kind`` is ``measured`` for
    plans without feedback and ``practice`` for plans with delayed feedback;
    the two are totalled separately. May raise OSError.
    """
    sessions: list[dict] = []
    unfinished = 0
    unreadable = 0
    for sid in sorted(session_ids):
        chk = verify_session(dd, sid)
        if chk.errors or chk.needs or not chk.public.exists:
            unreadable += 1
            continue
        sd = load_session(chk)
        if not sd.complete:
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
        if n == 0:
            continue
        settings = sd.plan["settings"]
        end = next(r for r in chk.public.good_records if r["type"] == "session_end")
        notes = []
        if sd.peeks:
            notes.append("peeked")
        if sd.recovered:
            notes.append("repaired")
        lo, hi = luck_range(n)
        sessions.append(
            {
                "id": sid,
                "date": end["at"][:10],
                "kind": "measured" if sd.feedback == "none" else "practice",
                "notes": notes,
                "holds": holds,
                "aborted": len(sd.aborted),
                "hold_seconds": round(settings["hold_bits"] / settings["bits_per_second"], 1),
                "matches": m,
                "bits": n,
                "rate": m / n,
                "luck": [lo, hi],
                "minutes": round(
                    sum(h["n_bits"] for h in sd.holds) / settings["bits_per_second"] / 60, 1
                ),
            }
        )
    sessions.sort(key=lambda r: (r["date"], r["id"]))
    running: dict[str, list[dict]] = {"measured": [], "practice": []}
    for r in sessions:
        running[r["kind"]].append(r)
        r["running_rate"] = _tally(running[r["kind"]])["rate"]
    return {
        "sessions": sessions,
        "totals": {kind: _tally(rows) for kind, rows in running.items()},
        "unfinished": unfinished,
        "unreadable": unreadable,
    }


def _scale(rate: float, width: int = 21, span: float = 0.03) -> str:
    """A text strip from 50%-span to 50%+span: '|' marks 50%, '●' the rate."""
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


def text_lines(data: dict, short_id) -> list[str]:
    """Plain-language lines for the terminal."""
    rows = data["sessions"]
    out: list[str] = []
    if not rows:
        out.append("No finished sessions yet. Progress shows up once a session is complete.")
    else:
        out.append("Share of bits that went the way you asked, per finished session (luck gives 50%).")
        out.append("")
        head = ("DATE", "SESSION", "KIND", "HOLDS", "YOUR WAY", "LUCK RANGE", "47%      50%      53%")
        table: list[tuple[str, ...]] = [head]
        for r in rows:
            kind = r["kind"] + (" (" + ", ".join(r["notes"]) + ")" if r["notes"] else "")
            table.append(
                (
                    r["date"],
                    short_id(r["id"]),
                    kind,
                    f"{r['holds']} x {r['hold_seconds']:g}s",
                    f"{100 * r['rate']:.1f}%",
                    f"{100 * r['luck'][0]:.1f}-{100 * r['luck'][1]:.1f}%",
                    _scale(r["rate"]),
                )
            )
        widths = [max(len(t[i]) for t in table) for i in range(len(head) - 1)]
        for t in table:
            out.append("  ".join(c.ljust(w) for c, w in zip(t, widths)) + "  " + t[-1])
        for kind in ("measured", "practice"):
            tot = data["totals"][kind]
            if not tot:
                continue
            out.append("")
            out.append(
                f"All {kind} sessions: {100 * tot['rate']:.2f}% of {tot['bits']:,} bits went your way "
                f"over {tot['sessions']} session{'s' if tot['sessions'] != 1 else ''} "
                f"({tot['minutes']:g} minutes of holding)."
            )
            out.append(
                f"  Luck alone usually lands between {100 * tot['luck'][0]:.2f}% and {100 * tot['luck'][1]:.2f}% "
                f"for this many bits: {verdict(tot['rate'], tot['luck'])}."
            )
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
