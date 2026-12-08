"""Statistics: Beta quantiles and permutation tests (spec section 21.8). Stdlib only."""

from __future__ import annotations

import hashlib
import math
import random
from dataclasses import dataclass
from fractions import Fraction

N_PERMUTATIONS = 20_000
Z_POWER_CONST = 1.401  # (1.96 + 0.842) / 2


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (modified Lentz)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, 10_000):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            return h
    raise ArithmeticError("incomplete beta continued fraction did not converge")


def beta_cdf(x: float, a: float, b: float) -> float:
    """Regularized incomplete beta I_x(a, b)."""
    if a <= 0 or b <= 0:
        raise ValueError("a and b must be positive")
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_front = (
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    )
    front = math.exp(ln_front)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


NORMAL_APPROX_ABOVE = 10_000_000  # a + b beyond this: normal approximation (error < 1e-7)


def beta_ppf(p: float, a: float, b: float, tol: float = 1e-10) -> float:
    """Quantile of Beta(a, b) by bisection (normal approximation for huge a + b)."""
    if not 0.0 <= p <= 1.0:
        raise ValueError("p must be in [0, 1]")
    if p == 0.0:
        return 0.0
    if p == 1.0:
        return 1.0
    if a + b > NORMAL_APPROX_ABOVE:
        from statistics import NormalDist

        mean = a / (a + b)
        sd = math.sqrt(a * b / ((a + b) ** 2 * (a + b + 1)))
        return min(1.0, max(0.0, NormalDist(mean, sd).inv_cdf(p)))
    lo, hi = 0.0, 1.0
    while hi - lo > tol:
        mid = (lo + hi) / 2.0
        if beta_cdf(mid, a, b) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def beta_interval(a: float, b: float, level: float = 0.95) -> tuple[float, float]:
    tail = (1.0 - level) / 2.0
    return beta_ppf(tail, a, b), beta_ppf(1.0 - tail, a, b)


def jeffreys_interval(k: int, n: int) -> tuple[float, float] | None:
    if n <= 0:
        return None
    return beta_interval(k + 0.5, n - k + 0.5)


def strength_label(lo: float, hi: float, mean: float) -> str:
    if lo <= 0.5 <= hi:
        return "none"
    return "weak" if abs(mean - 0.5) < 0.02 else "moderate"


def lean_sign(mean: float) -> str:
    if mean > 0.5:
        return "toward"
    if mean < 0.5:
        return "away"
    return "neutral"


def min_detectable_lean(bits: int) -> float | None:
    return None if bits <= 0 else Z_POWER_CONST / math.sqrt(bits)


def seed_from(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)


@dataclass
class Stratum:
    """One session's completed target holds: ones per hold, bits per hold, labels.

    All completed holds of a session have the same number of bits (the plan's
    hold_bits), so contrasts can be computed exactly with integers.
    """

    ones: list[int]
    n_bits: int
    labels: list[int]  # 1 = HI, 0 = LO

    @property
    def n_hi(self) -> int:
        return sum(self.labels)

    @property
    def n_lo(self) -> int:
        return len(self.labels) - self.n_hi


def _weighted_contrast(s: Stratum, labels: list[int]) -> Fraction:
    """w_s * d_s with w_s = h*l/(h+l): exact, as a Fraction."""
    h, l = s.n_hi, s.n_lo
    s_hi = sum(o for o, lab in zip(s.ones, labels) if lab == 1)
    s_lo = sum(o for o, lab in zip(s.ones, labels) if lab == 0)
    return Fraction(l * s_hi - h * s_lo, (h + l) * s.n_bits)


def _weight(s: Stratum) -> Fraction:
    return Fraction(s.n_hi * s.n_lo, s.n_hi + s.n_lo)


def usable_strata(strata: list[Stratum]) -> list[Stratum]:
    return [s for s in strata if s.n_hi >= 1 and s.n_lo >= 1]


def stratified_statistic(strata: list[Stratum]) -> Fraction | None:
    """D = sum(w_s d_s) / sum(w_s), d_s = mean HI ones-fraction - mean LO ones-fraction."""
    usable = usable_strata(strata)
    if not usable:
        return None
    return sum((_weighted_contrast(s, s.labels) for s in usable), Fraction(0)) / sum(
        (_weight(s) for s in usable), Fraction(0)
    )


@dataclass
class PermutationResult:
    statistic: Fraction
    hits: int  # relabellings at least as extreme as observed
    n_perm: int

    @property
    def p(self) -> float:
        return (1 + self.hits) / (1 + self.n_perm)


def permutation_test(strata: list[Stratum], seed: int, n_perm: int = N_PERMUTATIONS) -> PermutationResult | None:
    """Two-sided test of the (stratified) HI-LO separation, exact comparisons.

    Labels are relabelled within each stratum only, preserving its HI/LO
    counts; strata are processed in the given order (callers sort them).
    """
    usable = usable_strata(strata)
    observed = stratified_statistic(usable)
    if observed is None:
        return None
    total_w = sum((_weight(s) for s in usable), Fraction(0))
    obs_abs = abs(observed * total_w)  # compare numerators; the denominator is fixed
    rng = random.Random(seed)
    hits = 0
    shuffled = [list(s.labels) for s in usable]
    for _ in range(n_perm):
        acc = Fraction(0)
        for s, lab in zip(usable, shuffled):
            rng.shuffle(lab)
            acc += _weighted_contrast(s, lab)
        if abs(acc) >= obs_abs:
            hits += 1
    return PermutationResult(observed, hits, n_perm)
