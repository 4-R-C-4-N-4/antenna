"""Antenna bit sources (spec section 6)."""

from __future__ import annotations

import random
import secrets
from typing import Callable, Protocol


class BitSource(Protocol):
    name: str
    generation: str
    experimental: bool

    def read_bits(self, n: int) -> list[int]: ...


class OsEntropySource:
    """Each bit is the MSB of one fresh byte from the OS CSPRNG."""

    name = "os_entropy"
    generation = "csprng_on_demand"
    experimental = True

    def read_bits(self, n: int) -> list[int]:
        return [b >> 7 for b in secrets.token_bytes(n)]


class DeterministicSource:
    """Reproducible bits for tests. Not experimental."""

    generation = "deterministic"
    experimental = False

    def __init__(self, seed: int = 0):
        self.name = f"deterministic:{seed}"
        self._rng = random.Random(seed)

    def read_bits(self, n: int) -> list[int]:
        return [self._rng.getrandbits(1) for _ in range(n)]


class ReplaySource:
    """Replays a recorded bit list (sham feedback, re-analysis)."""

    name = "replay"
    generation = "replay"
    experimental = False

    def __init__(self, bits: list[int]):
        self._bits = list(bits)
        self._i = 0

    def read_bits(self, n: int) -> list[int]:
        if self._i + n > len(self._bits):
            raise ValueError("replay source exhausted")
        out = self._bits[self._i : self._i + n]
        self._i += n
        return out


class SimulatedSenderSource:
    """Test-only positive control: matches the current declared bit with probability q.

    `declared` is a hook returning the declared bit (0/1) or None for baseline.
    Baseline bits are fair coins.
    """

    generation = "simulated"
    experimental = False

    def __init__(self, q: float, seed: int = 0, declared: Callable[[], int | None] | None = None):
        self.q = q
        self.name = f"simulated_sender:q={q}"
        self._rng = random.Random(seed)
        self.declared = declared or (lambda: None)

    def read_bits(self, n: int) -> list[int]:
        out = []
        for _ in range(n):
            d = self.declared()
            if d is None:
                out.append(self._rng.getrandbits(1))
            else:
                match = self._rng.random() < self.q
                out.append(d if match else 1 - d)
        return out


class HardwareRngSource:
    """USB serial noise-diode device. Interface only in v1."""

    generation = "hardware"
    experimental = True

    def __init__(self, device_id: str):
        self.name = f"hardware:{device_id}"

    def read_bits(self, n: int) -> list[int]:
        raise NotImplementedError("hardware RNG source is a later-phase feature")


def make_source(kind: str) -> BitSource:
    if kind == "os_entropy":
        return OsEntropySource()
    raise ValueError(f"unknown source kind {kind!r}")
