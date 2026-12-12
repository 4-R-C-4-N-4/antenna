"""Pure greedy bipartition and integer Bayesian update (receiver spec section 3).

No randomness, no I/O, no knowledge of the target, session, vault, commitments,
timers, scoring order, attempt counts, input events or storage. Tests may inject
arbitrary pin fractions into ``update`` directly.
"""

from __future__ import annotations


def split(weights: list[int], permutation: list[int]) -> tuple[list[int], list[int]]:
    """Greedy balanced bipartition over 0..len(weights)-1.

    Order words by decreasing weight, breaking ties by position in
    ``permutation``. Place each word, in that order, on the side with the
    smaller running total so far (the first side wins an exact tie).
    Both returned lists are ascending index arrays.
    """
    n = len(weights)
    rank = {idx: pos for pos, idx in enumerate(permutation)}
    order = sorted(range(n), key=lambda i: (-weights[i], rank[i]))
    side_a: list[int] = []
    side_b: list[int] = []
    total_a = total_b = 0
    for i in order:
        if total_a <= total_b:
            side_a.append(i)
            total_a += weights[i]
        else:
            side_b.append(i)
            total_b += weights[i]
    return sorted(side_a), sorted(side_b)


def label_hi_lo(side_a: list[int], side_b: list[int], coin: int) -> tuple[list[int], list[int]]:
    """``coin`` is a fair coin drawn before acquisition: heads (1) -> side_a is HI."""
    if coin not in (0, 1):
        raise ValueError(f"coin must be 0 or 1, got {coin!r}")
    return (side_a, side_b) if coin == 1 else (side_b, side_a)


def update(
    weights: list[int],
    hi: list[int],
    lo: list[int],
    pin_fraction: tuple[int, int],
    bits: str,
) -> list[int]:
    """Integer update on the shown split (never a newly generated one).

    For pin fraction a/b, with k ones among n bits: multiply every HI weight
    by a**k * (b-a)**(n-k) and every LO weight by a**(n-k) * (b-a)**k. At
    a/b == 1/2 both multipliers are 1, so weights are unchanged exactly.
    """
    a, b = pin_fraction
    if not (0 < a < b):
        raise ValueError(f"pin fraction must satisfy 0 < a < b, got {pin_fraction!r}")
    if not bits or any(c not in "01" for c in bits):
        raise ValueError("bits must be a non-empty string of '0'/'1'")
    n = len(bits)
    k = bits.count("1")
    hi_mult = a**k * (b - a) ** (n - k)
    lo_mult = a ** (n - k) * (b - a) ** k
    hi_set = set(hi)
    lo_set = set(lo)
    if hi_set & lo_set:
        raise ValueError("hi and lo overlap")
    if (not hi or not lo or len(hi) + len(lo) != len(weights)
            or any(type(i) is not int for i in hi + lo)
            or hi_set | lo_set != set(range(len(weights)))):
        raise ValueError("partition must cover each index exactly once")
    out = list(weights)
    for i in range(len(out)):
        if i in hi_set:
            out[i] *= hi_mult
        elif i in lo_set:
            out[i] *= lo_mult
    return out


__all__ = ["split", "label_hi_lo", "update"]
