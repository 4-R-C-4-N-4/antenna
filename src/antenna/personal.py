"""Pure halves-v1 math. Only the scorer and fitter take a direction."""
from __future__ import annotations

import math
from collections.abc import Iterable

Model = dict[str, list[int]]
Row = tuple[str, int]


def windows(bits: str) -> tuple[str, str, str]:
    mid = len(bits) // 2
    return bits, bits[:mid], bits[mid:]


def fit(rows: Iterable[Row], prior: tuple[int, int]) -> Model:
    counts = {key: list(prior) for key in ('whole', 'early', 'late')}
    for bits, label in rows:
        for pair, part in zip(counts.values(), windows(bits), strict=True):
            matches = part.count(str(label))
            pair[0] += matches
            pair[1] += len(part) - matches
    return counts


def odds(model: Model, bits: str) -> tuple[float, float]:
    """Return whole and two-window log odds of HI, with equal prior odds."""
    def evidence(name: str, part: str) -> float:
        a, b = model[name]
        return (2 * part.count('1') - len(part)) * (math.log(a) - math.log(b))

    whole, early, late = windows(bits)
    return evidence('whole', whole), evidence('early', early) + evidence('late', late)


def loss(z: float, label: int) -> float:
    return max(0., -z if label else z) + math.log1p(math.exp(-abs(z)))
