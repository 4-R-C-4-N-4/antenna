import math
import random

import pytest

from antenna.stats import (
    Stratum,
    beta_cdf,
    beta_interval,
    beta_ppf,
    jeffreys_interval,
    lean_sign,
    min_detectable_lean,
    permutation_test,
    strength_label,
)


@pytest.mark.parametrize("x", [0.01, 0.1, 0.37, 0.5, 0.9, 0.999])
def test_beta_cdf_closed_forms(x):
    assert beta_cdf(x, 1, 1) == pytest.approx(x, abs=1e-12)
    assert beta_cdf(x, 2, 1) == pytest.approx(x * x, abs=1e-12)
    assert beta_cdf(x, 1, 2) == pytest.approx(1 - (1 - x) ** 2, abs=1e-12)


@pytest.mark.parametrize("p", [0.025, 0.2, 0.5, 0.8, 0.975])
def test_beta_ppf_closed_forms(p):
    assert beta_ppf(p, 1, 1) == pytest.approx(p, abs=1e-9)
    assert beta_ppf(p, 2, 1) == pytest.approx(math.sqrt(p), abs=1e-9)
    assert beta_ppf(p, 1, 2) == pytest.approx(1 - math.sqrt(1 - p), abs=1e-9)


@pytest.mark.parametrize("a", [0.5, 3, 100, 10_100])
def test_symmetric_quantiles(a):
    assert beta_ppf(0.5, a, a) == pytest.approx(0.5, abs=1e-9)
    lo, hi = beta_interval(a, a)
    assert lo + hi == pytest.approx(1.0, abs=1e-9)


def test_large_parameters_match_normal_approximation():
    a = b = 10_100
    sd = math.sqrt(a * b / ((a + b) ** 2 * (a + b + 1)))
    lo, hi = beta_interval(a, b)
    assert hi - 0.5 == pytest.approx(1.959964 * sd, rel=1e-3)


def test_jeffreys_interval():
    assert jeffreys_interval(0, 0) is None
    lo, hi = jeffreys_interval(104, 200)
    assert lo < 0.52 < hi and 0 < lo and hi < 1
    lo0, hi0 = jeffreys_interval(0, 10)  # equal-tailed: lower bound tiny but not zero
    assert 0 < lo0 < 1e-3 and 0.1 < hi0 < 0.3


def test_labels():
    assert strength_label(0.49, 0.53, 0.51) == "none"
    assert strength_label(0.501, 0.53, 0.515) == "weak"
    assert strength_label(0.51, 0.55, 0.53) == "moderate"
    assert strength_label(0.45, 0.49, 0.47) == "moderate"
    assert lean_sign(0.51) == "toward" and lean_sign(0.49) == "away" and lean_sign(0.5) == "neutral"


def test_min_detectable_lean():
    assert min_detectable_lean(0) is None
    assert min_detectable_lean(20_000) == pytest.approx(0.009906, abs=1e-6)
    # consistent with the 1.96 / delta^2 rule of thumb
    assert min_detectable_lean(4900) == pytest.approx(0.02, abs=2e-4)


def test_permutation_known_answer():
    # perfect separation, 3 HI and 3 LO: exactly 2 of C(6,3)=20 labellings are as extreme
    s = Stratum([1.0, 1.0, 1.0, 0.0, 0.0, 0.0], [1, 1, 1, 0, 0, 0])
    d, p = permutation_test([s], seed=1)
    assert d == 1.0
    assert 0.09 < p < 0.11


def test_permutation_reproducible_and_null():
    rng = random.Random(4)
    s = Stratum([rng.random() for _ in range(40)], [1] * 20 + [0] * 20)
    a = permutation_test([s], seed=9)
    b = permutation_test([s], seed=9)
    assert a == b
    assert a[1] > 0.01


def test_permutation_requires_both_arms():
    assert permutation_test([Stratum([0.5, 0.6], [1, 1])], seed=1) is None
