"""Held-out synthetic benchmark for antenna.patterns. No measured writes:
these fixtures never touch a DataDir or a real session."""
import math
from statistics import fmean

from antenna.patterns import fit, loss, odds, synthetic_rows


def _score(rows_train, rows_eval, prior=(1, 1)):
    model = fit(rows_train, prior)
    losses = [{k: loss(z, label) for k, z in odds(model, bits).items()} for bits, label in rows_eval]
    return {k: fmean(d[k] for d in losses) for k in losses[0]}


def test_null_benchmark_is_close_to_chance():
    train = synthetic_rows(200, 16, seed=10)
    held_out = synthetic_rows(200, 16, seed=11)  # disjoint seed, still null
    means = _score(train, held_out)
    for v in means.values():
        assert abs(v - math.log(2)) < 0.15


def test_null_benchmark_is_repeatable():
    train = synthetic_rows(200, 16, seed=10)
    held_out = synthetic_rows(200, 16, seed=11)
    a = _score(train, held_out)
    b = _score(synthetic_rows(200, 16, seed=10), synthetic_rows(200, 16, seed=11))
    assert a == b


def test_exact_tally_benchmark_boundary():
    rows = synthetic_rows(50, 10, tally=0.5, seed=5)
    assert all(bits.count('1') == 5 for bits, _ in rows)
    model = fit(rows, (1, 1))
    # the whole-window posterior must reflect an exactly even split across
    # all rows sharing the same label parity structure (tally is an edge case,
    # not a crash or a degenerate posterior)
    a, b = model['counts']['whole']
    assert a > 1 and b > 1


def test_held_out_candidate_beats_chance_on_seeded_structure():
    """A fixed, strongly early/late-reversed structure: the candidate's
    combined loss on held-out rows must be lower than the neutral log(2)
    chance baseline, while the plain whole-tally count stays near chance
    (constant whole count on disjoint early/late draws)."""
    def make(seed):
        rng_rows = []
        import random
        rng = random.Random(seed)
        for i in range(100):
            label = i % 2
            early = ['1' if rng.random() < (0.65 if label else 0.35) else '0' for _ in range(32)]
            middle = list('10' * 16)
            late = ['1' if bit == '0' else '0' for bit in early]
            rng.shuffle(middle)
            rng.shuffle(late)
            bits = ''.join(early + middle + late)
            rng_rows.append((bits, label))
        return rng_rows

    train = make(1)
    held_out = make(2)
    assert not {x for x, _ in train} & {x for x, _ in held_out}
    means = _score(train, held_out)
    assert means['combined'] < math.log(2)
    assert means['tally'] == math.log(2)  # whole string is always half/half: zero evidence
