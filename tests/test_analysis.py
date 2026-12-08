import random
from datetime import date

import pytest

from antenna.analysis import analyze
from antenna.canonical import check_no_floats
from antenna.channel import CalibrationError, calibrate
from antenna.stats import Stratum, permutation_test
from antenna.store import read_log
from conftest import (
    DeterministicSource,
    SimulatedSenderSource,
    complete_hold,
    controller,
    make_session,
    run_full_session,
)


class BiasedSource:
    """Ones with probability p, independent of any intention (source drift)."""

    generation = "biased"
    experimental = False

    def __init__(self, p: float, seed: int):
        self.name = f"biased:{p}"
        self._rng = random.Random(seed)
        self.p = p

    def read_bits(self, n):
        return [1 if self._rng.random() < self.p else 0 for _ in range(n)]


def test_incomplete_without_peek_shows_progress_only(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, hi=3, lo=3, baseline=0, hold_bits=4)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    n_before = len(read_log(dd.public_path(sid)).good_records)
    rep = analyze(dd, [sid], peek=False, clock=clock)
    assert rep.sessions[sid] == {"label": "in progress", "progress_only": True}
    assert "outcomes hidden" in rep.text()
    assert "separation" not in rep.text()
    assert len(read_log(dd.public_path(sid)).good_records) == n_before


def test_peek_is_recorded_and_checkpointed_before_outcomes(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, hi=3, lo=3, baseline=0, hold_bits=4)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    rep = analyze(dd, [sid], peek=True, clock=clock)
    recs = read_log(dd.public_path(sid)).good_records
    assert recs[-1]["type"] == "peek"
    ck = read_log(dd.checkpoints_path).good_records[-1]
    assert ck["target_session"] == sid and ck["public"]["seq"] == recs[-1]["seq"]
    assert rep.sessions[sid]["label"] == "exploratory"
    # the peek follows the session forever, even once complete
    c2 = controller(dd, sid, src, clock)
    c2.start_sitting()
    while not c2.finished:
        complete_hold(c2, clock)
    rep2 = analyze(dd, [sid], peek=False, clock=clock)
    assert rep2.sessions[sid]["label"] == "exploratory"
    assert "1 peek" in rep2.text()


def test_confirmatory_label_and_delayed_is_exploratory(dd, clock):
    src = DeterministicSource(1)
    a = make_session(dd, clock, src, session_id="A", hold_bits=4)
    run_full_session(dd, a, src, clock)
    b = make_session(dd, clock, src, session_id="B", hold_bits=4, feedback="delayed")
    run_full_session(dd, b, src, clock)
    rep = analyze(dd, [a, b], peek=False, clock=clock)
    assert rep.sessions["A"]["label"] == "confirmatory"
    assert rep.sessions["B"]["label"] == "exploratory"
    assert "Pooled across 2 sessions  [exploratory]" in rep.text()


@pytest.mark.parametrize("q,lean", [(0.7, "toward"), (0.3, "away")])
def test_positive_control_simulated_sender(dd, clock, q, lean):
    src = SimulatedSenderSource(q, seed=5)
    sid = make_session(dd, clock, src, hi=10, lo=10, baseline=2, hold_bits=50, session_id=f"S{q}")
    run_full_session(dd, sid, src, clock)
    rep = analyze(dd, [sid], peek=False, clock=clock)
    s = rep.sessions[sid]
    assert s["p"] < 0.001
    assert (s["d"] > 0) == (q > 0.5)
    assert s["lean"]["strength"] == "moderate" and s["lean"]["lean"] == lean
    assert s["min_detectable_lean"] == pytest.approx(1.401 / (1000**0.5))


def test_null_source_gives_no_signal(dd, clock):
    src = DeterministicSource(11)
    sid = make_session(dd, clock, src, hi=15, lo=15, baseline=0, hold_bits=100, session_id="N")
    run_full_session(dd, sid, src, clock)
    s = analyze(dd, [sid], peek=False, clock=clock).sessions[sid]
    assert s["p"] > 0.01
    assert s["lean"]["strength"] == "none"


def test_drift_with_opposite_allocation_gives_no_pooled_signal(dd, clock):
    """Two sessions: different source bias, opposite HI/LO allocation, no effect within
    sessions. Within-session relabelling finds nothing; global relabelling would."""
    a_src, b_src = BiasedSource(0.7, 1), BiasedSource(0.3, 2)
    a = make_session(dd, clock, a_src, hi=12, lo=3, baseline=0, hold_bits=100, session_id="DA")
    run_full_session(dd, a, a_src, clock)
    b = make_session(dd, clock, b_src, hi=3, lo=12, baseline=0, hold_bits=100, session_id="DB")
    run_full_session(dd, b, b_src, clock)
    rep = analyze(dd, [a, b], peek=False, clock=clock)
    assert rep.pooled["p"] > 0.05
    assert abs(rep.pooled["D"]) < 0.05
    # the trap the spec avoids: pooling all holds into one stratum
    strata = []
    for sid in (a, b):
        recs = read_log(dd.public_path(sid)).good_records
        slots = read_log(dd.vault_path(sid)).good_records[0]["slots"]
        for r in recs:
            if r["type"] == "hold":
                strata.append((r["bits"].count("1") / r["n_bits"], slots[r["slot"]]["declared_bit"]))
    one = Stratum([f for f, _ in strata], [l for _, l in strata])
    d_global, p_global = permutation_test([one], seed=1, n_perm=2000)
    assert d_global > 0.15 and p_global < 0.01


def test_pooled_na_without_both_arms(dd, clock):
    src = DeterministicSource(1)
    a = make_session(dd, clock, src, hi=2, lo=0, baseline=0, hold_bits=4, session_id="H1")
    run_full_session(dd, a, src, clock)
    b = make_session(dd, clock, src, hi=0, lo=2, baseline=1, hold_bits=4, session_id="L1")
    run_full_session(dd, b, src, clock)
    rep = analyze(dd, [a, b], peek=False, clock=clock)
    assert rep.pooled["D"] is None and rep.pooled["p"] is None
    assert rep.sessions["H1"]["p"] is None


def test_calibrate_cutoff_and_stable_hash(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, hold_bits=4, session_id="K")
    run_full_session(dd, sid, src, clock)
    # FakeClock starts 2026-12-09T15:00Z, so a 2026-12-09 cutoff (midnight) excludes it
    with pytest.raises(CalibrationError):
        calibrate(dd, date(2026, 12, 9), (100, 100), clock)
    r1 = calibrate(dd, date(2026, 12, 10), (100, 100), clock)
    data1 = r1.path.read_bytes()
    r2 = calibrate(dd, date(2026, 12, 10), (100, 100), clock)
    assert r1.path == r2.path and r2.path.read_bytes() == data1
    key = f"explicit|-|none|{src.name}"
    k = r1.payload["keys"][key]
    assert k["holds"] == 4 and k["bits"] == 16
    check_no_floats(r1.payload)
    assert r1.payload["inputs"][0]["session"] == "K"


def test_calibrate_zero_target_holds(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, hi=0, lo=0, baseline=2, hold_bits=4, session_id="Z")
    run_full_session(dd, sid, src, clock)
    with pytest.raises(CalibrationError, match="zero completed target"):
        calibrate(dd, date(2026, 12, 10), (100, 100), clock)


def test_calibrate_skips_other_prior(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, hold_bits=4, session_id="P1", prior=(50, 50))
    run_full_session(dd, sid, src, clock)
    with pytest.raises(CalibrationError):
        calibrate(dd, date(2026, 12, 10), (100, 100), clock)
