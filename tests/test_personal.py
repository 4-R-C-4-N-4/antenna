import math
import random

import pytest


def test_order():
    from antenna.personal import fit, odds, loss
    m = fit([('1100', 1), ('0011', 0)], (1, 1))
    assert m == {'whole': [5, 5], 'early': [5, 1], 'late': [1, 5]}
    assert odds(m, '1100')[0] == 0
    assert odds(m, '1100')[1] == pytest.approx(4 * math.log(5))
    assert odds(m, '0011')[1] == -odds(m, '1100')[1]
    assert loss(-10000, 1) == 10000
    assert loss(10000, 0) == 10000


def test_reversal():
    from antenna.personal import fit, odds, loss
    from statistics import fmean

    def draws(seed):
        rng = random.Random(seed)
        for i in range(200):
            y = i % 2
            early = ''.join(str(y if rng.random() < .58 else 1-y) for _ in range(50))
            late = [str(1-int(b)) for b in early]
            rng.shuffle(late)
            yield early + ''.join(late), y

    m = fit(draws(41), (100, 100))
    scored = [(loss(a, y), loss(b, y)) for bits, y in draws(42) for a,b in [odds(m, bits)]]
    tally, halves = map(fmean, zip(*scored))
    print(f'synthetic, 200 held out: neutral={math.log(2):.6f}, tally={tally:.6f}, halves={halves:.6f}')
    assert tally == pytest.approx(math.log(2))
    assert halves < tally


@pytest.mark.parametrize('bit,sign', [('11111', 1), ('00000', -1)])
def test_direct_and_inverse(bit, sign):
    from antenna.personal import fit, odds
    m = fit([(bit, 1)], (1, 1))
    assert sum(m['late']) == 5
    assert all(z*sign > 0 for z in odds(m, '11111'))
    assert odds(fit([], (1, 1)), bit) == (0., 0.)
