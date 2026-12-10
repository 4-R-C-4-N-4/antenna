"""Reports (spec section 21.8). Reads the vault; appends only `peek` audit records."""

from __future__ import annotations

from dataclasses import dataclass, field

from antenna.clock import Clock
from antenna.protocol import append_checkpoint
from antenna.stats import (
    Stratum,
    beta_interval,
    jeffreys_interval,
    lean_sign,
    min_detectable_lean,
    permutation_test,
    seed_from,
    strength_label,
)
from antenna.store import ChainLog, DataDir
from antenna.verify import SessionCheck, verify_session

INTERPRETATION = (
    "A separation means the completed holds' bits differed by assigned arm. Reading it as an "
    "effect on the bits alone assumes acquisition and completion did not depend on the arm; "
    "the aborts-by-arm line lets you check that."
)


@dataclass
class SessionData:
    session: str
    plan: dict
    slots: list[dict]
    holds: list[dict]  # completed public hold records
    aborted: list[dict]
    attempted: int
    complete: bool
    peeks: int
    recovered: bool

    @property
    def feedback(self) -> str:
        return self.plan["settings"]["feedback"]

    @property
    def prior(self) -> tuple[int, int]:
        return self.plan["prior"]["alpha"], self.plan["prior"]["beta"]

    @property
    def key(self) -> str:
        s = self.plan["settings"]
        return f"explicit|-|{s['feedback']}|{s['source']}"

    def declared(self, slot: int) -> int | None:
        return self.slots[slot]["declared_bit"]

    def stratum(self) -> Stratum:
        ones, lab = [], []
        for h in self.holds:
            d = self.declared(h["slot"])
            if d is None:
                continue
            ones.append(h["bits"].count("1"))
            lab.append(d)
        return Stratum(ones, self.plan["settings"]["hold_bits"], lab)

    def label(self) -> tuple[str, list[str]]:
        reasons = []
        if not self.complete:
            reasons.append("incomplete (peek)")
        if self.feedback != "none":
            reasons.append(f"feedback {self.feedback}")
        if self.peeks:
            reasons.append(f"{self.peeks} peek(s)")
        if self.recovered:
            reasons.append("truncation repair")
        return ("exploratory" if reasons else "confirmatory"), reasons


def load_session(chk: SessionCheck) -> SessionData:
    P = chk.public.good_records
    V = chk.vault.good_records
    return SessionData(
        session=chk.session,
        plan=P[0],
        slots=V[0]["slots"],
        holds=[r for r in P if r["type"] == "hold"],
        aborted=[r for r in P if r["type"] == "aborted"],
        attempted=sum(1 for r in P if r["type"] in ("hold", "aborted")),
        complete=any(r["type"] == "session_end" for r in P),
        peeks=sum(1 for r in P if r["type"] == "peek"),
        recovered=any(r["type"] == "recovered" for r in P + V),
    )


def _fmt_p(res) -> str:
    return (
        f"{res.p:.6f} = (1 + {res.hits}) / (1 + {res.n_perm:,}) "
        f"(within-session relabellings)"
    )


def _fmt_rate(k: int, n: int) -> str:
    if n == 0:
        return f"{k}/{n} = n/a"
    ci = jeffreys_interval(k, n)
    return f"{k}/{n} = {k / n:.4f} [{ci[0]:.4f}, {ci[1]:.4f}]"


def lean_summary(m: int, n: int, prior: tuple[int, int]) -> dict:
    a, b = prior[0] + m, prior[1] + (n - m)
    mean = a / (a + b)
    lo, hi = beta_interval(a, b)
    return {
        "matches": m,
        "bits": n,
        "alpha": a,
        "beta": b,
        "mean": mean,
        "ci": (lo, hi),
        "strength": strength_label(lo, hi, mean),
        "lean": lean_sign(mean),
    }


@dataclass
class Report:
    lines: list[str] = field(default_factory=list)
    sessions: dict[str, dict] = field(default_factory=dict)
    pooled: dict | None = None
    ineligible: dict[str, str] = field(default_factory=dict)
    session_lines: dict[str, list[str]] = field(default_factory=dict)
    pooled_lines: list[str] = field(default_factory=list)
    # Structured codes for home_core (never shown via CLI text): set at the same
    # places ``ineligible`` is. ``peeked`` holds sessions whose peek record was
    # actually written during this analyze call.
    ineligible_codes: dict[str, str] = field(default_factory=dict)
    peeked: set[str] = field(default_factory=set)

    def text(self) -> str:
        return "\n".join(self.lines)


def session_report(sd: SessionData) -> tuple[dict, list[str]]:
    out: dict = {}
    L: list[str] = []
    label, reasons = sd.label()
    out["label"] = label
    L.append(f"Session {sd.session}  [{label}{': ' + ', '.join(reasons) if reasons else ''}]")
    total = len(sd.slots)
    L.append(
        f"  feedback {sd.feedback}; slots {total}: attempted {sd.attempted}, "
        f"completed {len(sd.holds)}, aborted {len(sd.aborted)}"
    )
    st = sd.stratum()
    out["n_hi"], out["n_lo"] = st.n_hi, st.n_lo
    if st.n_hi >= 2 and st.n_lo >= 2:
        res = permutation_test([st], seed_from(sd.session))
        out["d"], out["p"], out["hits"] = float(res.statistic), res.p, res.hits
        L.append(
            f"  Primary  HI-LO separation d = {float(res.statistic):+.5f} (HI {st.n_hi} holds, "
            f"LO {st.n_lo} holds); permutation p = {_fmt_p(res)}"
        )
    else:
        out["d"] = out["p"] = None
        out["hits"] = None
        L.append(f"  Primary  HI-LO separation: n/a (needs >= 2 completed HI and LO holds; have {st.n_hi}/{st.n_lo})")
    counts = {"HI": [0, 0], "LO": [0, 0], "baseline": [0, 0]}
    m = n_t = 0
    for h in sd.holds:
        d = sd.declared(h["slot"])
        k, n = h["bits"].count("1"), h["n_bits"]
        arm = "baseline" if d is None else ("HI" if d == 1 else "LO")
        counts[arm][0] += k
        counts[arm][1] += n
        if d is not None:
            m += k if d == 1 else n - k
            n_t += n
    out["ones"] = {k: tuple(v) for k, v in counts.items()}
    L.append("  Ones fraction (Jeffreys 95%):")
    for arm in ("HI", "LO", "baseline"):
        L.append(f"    {arm:<8} {_fmt_rate(*counts[arm])}")
    if n_t:
        ls = lean_summary(m, n_t, sd.prior)
        out["lean"] = ls
        a0, b0 = sd.prior
        L.append(
            f"  Lean (secondary, IID model, prior Beta({a0},{b0})): matches {m}/{n_t}, "
            f"q = {ls['mean']:.5f} [{ls['ci'][0]:.5f}, {ls['ci'][1]:.5f}], "
            f"strength {ls['strength']}, lean {ls['lean']}"
        )
    else:
        out["lean"] = None
        L.append("  Lean: n/a (no completed target holds)")
    mdl = min_detectable_lean(n_t)
    out["min_detectable_lean"] = mdl
    L.append(
        "  Minimum detectable lean (IID approximation): "
        + ("n/a" if mdl is None else f"{mdl:.4f} over {n_t} target bits")
    )
    by_reason: dict[str, int] = {}
    by_arm = {"HI": 0, "LO": 0, "baseline": 0}
    for r in sd.aborted:
        by_reason[r["reason"]] = by_reason.get(r["reason"], 0) + 1
        d = sd.declared(r["slot"])
        by_arm["baseline" if d is None else ("HI" if d == 1 else "LO")] += 1
    out["aborts_by_reason"], out["aborts_by_arm"] = by_reason, by_arm
    reasons_txt = ", ".join(f"{k} {v}" for k, v in sorted(by_reason.items())) or "none"
    L.append(
        f"  Aborts: {reasons_txt}; by arm HI {by_arm['HI']}, LO {by_arm['LO']}, "
        f"baseline {by_arm['baseline']}"
    )
    L.append(f"  Peeks {sd.peeks}; truncation repair {'yes' if sd.recovered else 'no'}")
    return out, L


def analyze(dd: DataDir, session_ids: list[str], *, peek: bool, clock: Clock) -> Report:
    rep = Report()
    datas: list[SessionData] = []
    session_ids = sorted(dict.fromkeys(session_ids))  # deduplicate; order-independent
    for sid in session_ids:
        chk = verify_session(dd, sid)
        if chk.errors:
            rep.ineligible[sid] = "verification failed: " + chk.errors[0]
            rep.ineligible_codes[sid] = "torn" if chk.torn else "failed"
            continue
        if chk.needs:
            rep.ineligible[sid] = "needs recovery: " + chk.needs[0]
            rep.ineligible_codes[sid] = "needs_recovery"
            continue
        sd = load_session(chk)
        if not sd.complete:
            if not peek:
                by_reason: dict[str, int] = {}
                for r in sd.aborted:
                    by_reason[r["reason"]] = by_reason.get(r["reason"], 0) + 1
                rep.sessions[sid] = {"label": "in progress", "progress_only": True, "peeks": sd.peeks}
                reasons = ", ".join(f"{k} {v}" for k, v in sorted(by_reason.items()))
                progress = (
                    f"Session {sid}  [in progress] attempted {sd.attempted}/{len(sd.slots)}, "
                    f"completed {len(sd.holds)}, aborted {len(sd.aborted)}"
                    + (f" ({reasons})" if reasons else "")
                    + f"; peeks {sd.peeks}"
                    + " - outcomes hidden until complete (use --peek; it is recorded)"
                )
                rep.lines.append(progress)
                rep.session_lines[sid] = [progress]
                continue
            # Record the peek and checkpoint it BEFORE any outcome is computed or shown.
            try:
                log = ChainLog(dd.public_path(sid), sid, clock)
                log.append("peek", slots_attempted=sd.attempted, command="analyze --peek")
                append_checkpoint(dd, sid, clock)
            except OSError as exc:
                rep.ineligible[sid] = "io error recording peek: " + str(exc)
                rep.ineligible_codes[sid] = "io_error"
                continue
            rep.peeked.add(sid)
            chk = verify_session(dd, sid)
            # Outcomes only from records that still verify after the peek was written.
            if chk.errors:
                rep.ineligible[sid] = "verification failed after peek: " + chk.errors[0]
                rep.ineligible_codes[sid] = "failed_after_peek"
                continue
            if chk.needs:
                rep.ineligible[sid] = "needs recovery after peek: " + chk.needs[0]
                rep.ineligible_codes[sid] = "needs_recovery"
                continue
            sd = load_session(chk)
        datas.append(sd)

    for sd in datas:
        out, lines = session_report(sd)
        rep.sessions[sd.session] = out
        rep.session_lines[sd.session] = lines
        rep.lines += lines + [""]

    if len(datas) > 1:
        strata = [sd.stratum() for sd in datas]  # datas are sorted by session id
        ids = ",".join(sd.session for sd in datas)
        res = permutation_test(strata, seed_from(ids))
        used = [(sd.session, st.n_hi, st.n_lo) for sd, st in zip(datas, strata) if st.n_hi and st.n_lo]
        pooled: dict = {"sessions": [sd.session for sd in datas], "strata_used": used}
        pl: list[str] = [f"Pooled across {len(datas)} sessions  [exploratory]"]
        if res is None:
            pooled["D"] = pooled["p"] = None
            pl.append("  Stratified HI-LO separation: n/a (no session has both completed arms)")
        else:
            pooled["D"], pooled["p"], pooled["hits"] = float(res.statistic), res.p, res.hits
            used_txt = ", ".join(f"{sid} HI {h}/LO {l}" for sid, h, l in used)
            pl.append(
                f"  Stratified HI-LO separation D = {float(res.statistic):+.5f} over {used_txt}; "
                f"permutation p = {_fmt_p(res)}"
            )
        groups: dict[tuple[str, tuple[int, int]], list[int]] = {}
        for sd in datas:
            g = groups.setdefault((sd.key, sd.prior), [0, 0, 0])
            for h in sd.holds:
                d = sd.declared(h["slot"])
                if d is None:
                    continue
                k, n = h["bits"].count("1"), h["n_bits"]
                g[0] += k if d == 1 else n - k
                g[1] += n
                g[2] += 1
        pooled["lean"] = {}
        for (key, prior), (m, n, holds) in sorted(groups.items()):
            label = f"{key} prior Beta({prior[0]},{prior[1]})"
            if n == 0:
                pl.append(f"  Lean {label}: n/a")
                continue
            ls = lean_summary(m, n, prior)
            ls["holds"] = holds
            pooled["lean"][label] = ls
            pl.append(
                f"  Lean {label}: {holds} holds, matches {m}/{n}, q = {ls['mean']:.5f} "
                f"[{ls['ci'][0]:.5f}, {ls['ci'][1]:.5f}], strength {ls['strength']}, lean {ls['lean']}"
            )
        rep.pooled = pooled
        rep.pooled_lines = pl
        rep.lines += pl
        rep.lines.append("")

    for sid, why in rep.ineligible.items():
        rep.lines.append(f"Session {sid}: not analysed ({why})")
    if datas:
        rep.lines.append(INTERPRETATION)
    return rep
