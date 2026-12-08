"""Per-hold scoring (spec section 9)."""

from __future__ import annotations

import math


def ones(bits: str) -> int:
    return bits.count("1")


def matches(bits: str, declared_bit: int) -> int:
    k = ones(bits)
    return k if declared_bit == 1 else len(bits) - k


def llr(m: int, n: int, q: float) -> float:
    """Log-likelihood ratio of lean q against chance for m matches in n bits."""
    return m * math.log(q / 0.5) + (n - m) * math.log((1 - q) / 0.5)
