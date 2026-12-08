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


def controller(dd, sid, source, clock) -> SessionController:
    c = SessionController(dd, sid, source, clock, test_mode=True)
    if isinstance(source, SimulatedSenderSource):
        source.declared = lambda: c.current_declared_bit
    return c


def complete_hold(c: SessionController, clock: FakeClock, inp: str = "mouse"):
    """Show the next slot and hold it to completion on an on-time clock."""
    c.show_next()
    r = c.mouse_press() if inp == "mouse" else c.space_press(1000)
    while r is None:
        clock.set_ns(c.next_wakeup_ns())
        r = c.tick()
    c.after_display(r)  # what the UI does once the result is on screen
    if inp == "mouse":
        c.mouse_release()
    else:
        c.space_release(2000)
        clock.advance_ms(100)
        c.tick()
    return r


def run_full_session(dd, sid, source, clock):
    c = controller(dd, sid, source, clock)
    c.start_sitting()
    while not c.finished:
        complete_hold(c, clock)
        clock.advance_ms(500)
    return c


__all__ = [
    "DeterministicSource",
    "SimulatedSenderSource",
    "complete_hold",
    "controller",
    "make_session",
    "run_full_session",
]
