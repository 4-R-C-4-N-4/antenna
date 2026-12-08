"""Reports (spec section 21.8). Reads the vault; appends only `peek` audit records."""

from __future__ import annotations

from dataclasses import dataclass, field

from antenna.clock import Clock
from antenna.protocol import append_checkpoint
from antenna.stats import (
    N_PERMUTATIONS,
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
        fr, lab = [], []
        for h in self.holds:
            d = self.declared(h["slot"])
            if d is None:
                continue
            fr.append(h["bits"].count("1") / h["n_bits"])
            lab.append(d)
        return Stratum(fr, lab)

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
        d, p = permutation_test([st], seed_from(sd.session))
        out["d"], out["p"] = d, p
        L.append(
            f"  Primary  HI-LO separation d = {d:+.5f} (HI {st.n_hi} holds, LO {st.n_lo} holds); "
            f"permutation p = {p:.4f} ({N_PERMUTATIONS:,} within-session relabellings)"
        )
    else:
        out["d"] = out["p"] = None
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
    for sid in session_ids:
        chk = verify_session(dd, sid)
        if chk.errors:
            rep.ineligible[sid] = "verification failed: " + chk.errors[0]
            continue
        if chk.needs:
            rep.ineligible[sid] = "needs recovery: " + chk.needs[0]
            continue
        sd = load_session(chk)
        if not sd.complete:
            if not peek:
                by_reason: dict[str, int] = {}
                for r in sd.aborted:
                    by_reason[r["reason"]] = by_reason.get(r["reason"], 0) + 1
                rep.sessions[sid] = {"label": "in progress", "progress_only": True}
                rep.lines.append(
                    f"Session {sid}  [in progress] attempted {sd.attempted}/{len(sd.slots)}, "
                    f"completed {len(sd.holds)}, aborted {len(sd.aborted)} {by_reason or ''}"
                    " - outcomes hidden until complete (use --peek; it is recorded)"
                )
                continue
            # Record the peek and checkpoint it BEFORE any outcome is computed or shown.
            log = ChainLog(dd.public_path(sid), sid, clock)
            log.append("peek", slots_attempted=sd.attempted, command="analyze --peek")
            append_checkpoint(dd, sid, clock)
            chk = verify_session(dd, sid)
            sd = load_session(chk)
        datas.append(sd)

    for sd in datas:
        out, lines = session_report(sd)
        rep.sessions[sd.session] = out
        rep.lines += lines + [""]

    if len(datas) > 1:
        strata = [sd.stratum() for sd in datas]
        ids = ",".join(sorted(sd.session for sd in datas))
        res = permutation_test(strata, seed_from(ids))
        pooled: dict = {"sessions": [sd.session for sd in datas]}
        rep.lines.append(f"Pooled across {len(datas)} sessions  [exploratory]")
        if res is None:
            pooled["D"] = pooled["p"] = None
            rep.lines.append("  Stratified HI-LO separation: n/a (no session has both completed arms)")
        else:
            pooled["D"], pooled["p"] = res
            rep.lines.append(
                f"  Stratified HI-LO separation D = {res[0]:+.5f}; permutation p = {res[1]:.4f} "
                f"({N_PERMUTATIONS:,} relabellings within each session)"
            )
        groups: dict[tuple[str, tuple[int, int]], list[int]] = {}
        for sd in datas:
            g = groups.setdefault((sd.key, sd.prior), [0, 0])
            for h in sd.holds:
                d = sd.declared(h["slot"])
                if d is None:
                    continue
                k, n = h["bits"].count("1"), h["n_bits"]
                g[0] += k if d == 1 else n - k
                g[1] += n
        pooled["lean"] = {}
        for (key, prior), (m, n) in sorted(groups.items()):
            if n == 0:
                rep.lines.append(f"  Lean {key} prior Beta{prior}: n/a")
                continue
            ls = lean_summary(m, n, prior)
            pooled["lean"][key] = ls
            rep.lines.append(
                f"  Lean {key} prior Beta{prior}: matches {m}/{n}, q = {ls['mean']:.5f} "
                f"[{ls['ci'][0]:.5f}, {ls['ci'][1]:.5f}], strength {ls['strength']}, lean {ls['lean']}"
            )
        rep.pooled = pooled
        rep.lines.append("")

    for sid, why in rep.ineligible.items():
        rep.lines.append(f"Session {sid}: not analysed ({why})")
    if datas:
        rep.lines.append(INTERPRETATION)
    return rep
