"""Pure ordered-bits pattern math (R1.5). No storage, no activation.

See docs/receiver-patterns.md. Additive sibling to antenna.personal: same
regularized log-odds/loss shape, extended with early/middle/late thirds,
lag-neighbor agreement, run/clustering, and a learned (deterministic) sign
for each derived feature.
"""
from __future__ import annotations

import math
import random
from collections.abc import Iterable

Model = dict
Row = tuple[str, int]

WINDOWS = ('whole', 'early', 'middle', 'late')


def thirds(bits: str) -> tuple[str, str, str]:
    """Split into early/middle/late thirds; any remainder goes to the middle."""
    n = len(bits)
    a = n // 3
    late_start = n - n // 3
    return bits[:a], bits[a:late_start], bits[late_start:]


def lag_matches(bits: str) -> str:
    """Pseudo-bits: '1' where adjacent bits agree, '0' where they differ. Length n-1."""
    return ''.join('1' if bits[i] == bits[i + 1] else '0' for i in range(len(bits) - 1))


def run_marks(bits: str, min_run: int = 2) -> str:
    """Pseudo-bits: '1' inside a run of >= min_run identical bits, else '0'. Length n."""
    n = len(bits)
    marks = ['0'] * n
    i = 0
    while i < n:
        j = i
        while j < n and bits[j] == bits[i]:
            j += 1
        if j - i >= min_run:
            for k in range(i, j):
                marks[k] = '1'
        i = j
    return ''.join(marks)


def _parts(bits: str) -> dict[str, str]:
    early, middle, late = thirds(bits)
    return {'whole': bits, 'early': early, 'middle': middle, 'late': late}


def _beta_update(pair: list[int], part: str, label: int) -> None:
    matches = part.count(str(label))
    pair[0] += matches
    pair[1] += len(part) - matches


def fit(rows: Iterable[Row], prior: tuple[int, int]) -> Model:
    """Regularized integer Beta counts for ordered windows plus a learned,
    deterministic sign for each derived (lag/runs) feature: whichever
    orientation (direct label, or inverted) has at least as many matches
    on these training rows wins; ties keep the direct orientation."""
    rows = list(rows)
    counts = {name: list(prior) for name in WINDOWS}
    for bits, label in rows:
        for name, part in _parts(bits).items():
            _beta_update(counts[name], part, label)

    signs: dict[str, int] = {}
    for name, deriver in (('lag', lag_matches), ('runs', run_marks)):
        direct, inverted = list(prior), list(prior)
        direct_hits = inverted_hits = 0
        for bits, label in rows:
            part = deriver(bits)
            _beta_update(direct, part, label)
            _beta_update(inverted, part, 1 - label)
            direct_hits += part.count(str(label))
            inverted_hits += part.count(str(1 - label))
        signs[name] = 1 if direct_hits >= inverted_hits else -1
        counts[name] = direct if signs[name] == 1 else inverted
    return {'counts': counts, 'signs': signs}


def odds(model: Model, bits: str) -> dict[str, float]:
    """Log odds of HI (equal prior odds) per named score, plus their sum."""
    counts, signs = model['counts'], model['signs']

    def evidence(name: str, part: str, sign: int = 1) -> float:
        a, b = counts[name]
        return sign * (2 * part.count('1') - len(part)) * (math.log(a) - math.log(b))

    parts = _parts(bits)
    tally = evidence('whole', parts['whole'])
    thirds_z = evidence('early', parts['early']) + evidence('middle', parts['middle']) + evidence('late', parts['late'])
    lag_z = evidence('lag', lag_matches(bits), signs['lag'])
    runs_z = evidence('runs', run_marks(bits), signs['runs'])
    return {
        'tally': tally,
        'thirds': thirds_z,
        'lag_runs': lag_z + runs_z,
        'combined': tally + thirds_z + lag_z + runs_z,
    }


def loss(z: float, label: int) -> float:
    return max(0., -z if label else z) + math.log1p(math.exp(-abs(z)))


def synthetic_rows(n_rows: int, n_bits: int, *, tally: float | None = None, seed: int = 0) -> list[Row]:
    """Deterministic, repeatable synthetic rows for a held-out benchmark.

    No measured writes: never touches a DataDir or a real session. tally=None
    draws uniform-random bits (the null, no structure). tally=0.5 forces an
    exact half-ones/half-zeros bitstring per row (shuffled placement), the
    exact-50%-tally edge case; n_bits must then be even.
    """
    if tally == 0.5 and n_bits % 2:
        raise ValueError('exact 50% tally needs an even bit length')
    rng = random.Random(seed)
    rows = []
    for i in range(n_rows):
        label = i % 2
        if tally == 0.5:
            bits_list = ['1'] * (n_bits // 2) + ['0'] * (n_bits // 2)
            rng.shuffle(bits_list)
            bits = ''.join(bits_list)
        else:
            bits = ''.join(rng.choice('01') for _ in range(n_bits))
        rows.append((bits, label))
    return rows
