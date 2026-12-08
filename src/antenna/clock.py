"""Clocks. Monotonic nanoseconds for timing, UTC ISO strings for records."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Protocol


def utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


class Clock(Protocol):
    def monotonic_ns(self) -> int: ...
    def utc_now(self) -> datetime: ...


class SystemClock:
    def monotonic_ns(self) -> int:
        return time.monotonic_ns()

    def utc_now(self) -> datetime:
        return datetime.now(timezone.utc)


class FakeClock:
    """Deterministic clock for tests. Advance it explicitly."""

    def __init__(self, start_utc: datetime | None = None, start_ns: int = 1_000_000_000):
        self._ns = start_ns
        self._t0_ns = start_ns
        self._utc0 = start_utc or datetime(2026, 12, 9, 15, 0, 0, tzinfo=timezone.utc)

    def monotonic_ns(self) -> int:
        return self._ns

    def utc_now(self) -> datetime:
        from datetime import timedelta

        return self._utc0 + timedelta(microseconds=(self._ns - self._t0_ns) // 1000)

    def advance_ns(self, ns: int) -> None:
        self._ns += ns

    def advance_ms(self, ms: float) -> None:
        self._ns += int(ms * 1_000_000)

    def set_ns(self, ns: int) -> None:
        self._ns = ns
