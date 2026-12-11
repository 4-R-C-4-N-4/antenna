from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from antenna.clock import FakeClock  # noqa: E402
from antenna.config import Config  # noqa: E402
from antenna.engine import SessionController  # noqa: E402
from antenna.protocol import new_session  # noqa: E402
from antenna.sources import DeterministicSource, SimulatedSenderSource  # noqa: E402
from antenna.store import DataDir  # noqa: E402


# Real-clock tests (runner, web, terminal) sample on wall time. GitHub's macOS
# runners oversleep a 50 ms timer by ~50 ms (up to ~90 ms), which aborts every
# hold at the default 20 bit/s with 40 ms tolerance. There, use 5 bit/s with
# 190 ms tolerance; everywhere else keep the default schedule.
if sys.platform == "darwin":
    REALTIME_RATE, REALTIME_LATENESS_MS = 5, 190
else:
    REALTIME_RATE, REALTIME_LATENESS_MS = 20, 40


@pytest.fixture(autouse=True)
def _isolated_default_data_dir(tmp_path_factory, monkeypatch):
    """No test may fall back to the real ~/.antenna."""
    monkeypatch.setenv("ANTENNA_DATA_DIR", str(tmp_path_factory.mktemp("default-data")))


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def dd(tmp_path) -> DataDir:
    d = DataDir(tmp_path / "data")
    d.ensure()
    return d


def make_session(
    dd: DataDir,
    clock: FakeClock,
    source,
    *,
    hi: int = 2,
    lo: int = 2,
    baseline: int = 1,
    hold_bits: int = 10,
    rate: int = 20,
    max_lateness_ms: int = 40,
    feedback: str = "none",
    seed: int = 0,
    session_id: str | None = None,
    input_modes: list[str] | None = None,
    prior: tuple[int, int] = (100, 100),
) -> str:
    cfg = Config(
        target_hi=hi,
        target_lo=lo,
        baseline=baseline,
        hold_bits=hold_bits,
        bits_per_second=rate,
        max_lateness_ms=max_lateness_ms,
        feedback=feedback,
        prior_alpha=prior[0],
        prior_beta=prior[1],
    )
    if input_modes is not None:
        cfg.input_modes = input_modes
    return new_session(
        dd,
        cfg,
        clock,
        source_name=source.name,
        generation=source.generation,
        rng=random.Random(seed),
        session_id=session_id,
    )


def controller(dd, sid, source, clock, ui: str = "web") -> SessionController:
    c = SessionController(dd, sid, source, clock, ui=ui, test_mode=True)
    if isinstance(source, SimulatedSenderSource):
        source.declared = lambda: c.current_declared_bit
    return c


def complete_hold(c: SessionController, clock: FakeClock, inp: str = "pointer"):
    """Show the next slot and hold it to completion on an on-time clock."""
    c.show_next()
    r = c.press(inp)
    while r is None:
        clock.set_ns(c.next_wakeup_ns())
        r = c.tick()
    c.after_display(r)  # what the runner does once the front end acknowledged the result
    c.release(inp)
    return r


def run_full_session(dd, sid, source, clock):
    c = controller(dd, sid, source, clock)
    c.start_sitting()
    while not c.finished:
        complete_hold(c, clock)
        clock.advance_ms(500)
    return c


__all__ = [
    "REALTIME_LATENESS_MS",
    "REALTIME_RATE",
    "DeterministicSource",
    "SimulatedSenderSource",
    "complete_hold",
    "controller",
    "make_session",
    "run_full_session",
]
