import math

import pytest

from antenna.patterns import fit, lag_matches, loss, odds, run_marks, synthetic_rows, thirds


def test_thirds_even_and_odd():
    assert thirds('000111') == ('00', '01', '11')
    assert thirds('0123456') == ('01', '234', '56')  # remainder goes to middle


def test_lag_matches():
    assert lag_matches('1100') == '101'
    assert lag_matches('11') == '1'
    assert lag_matches('10101') == '0000'


def test_run_marks_min_run():
    assert run_marks('1101110') == '1101110'  # every run here is len 1 ('0') or >=2 ('11','111')
    assert run_marks('1101110', min_run=3) == '0001110'
    assert run_marks('10') == '00'


def test_fit_learns_direct_sign_when_lag_tracks_label():
    # every lag-match position agrees with an all-HI label
    rows = [('1111', 1), ('0000', 1)]
    model = fit(rows, (1, 1))
    assert model['signs']['lag'] == 1


def test_fit_learns_inverted_sign():
    # lag string is mostly '0' (alternating bits) while label is HI (1):
    # treating '0' as evidence for HI needs the inverted orientation to win more matches
    rows = [('10101', 1)] * 3
    model = fit(rows, (1, 1))
    assert model['signs']['lag'] == -1


def test_fit_tie_keeps_direct_sign():
    rows = [('10', 1)]  # single lag pseudo-bit '0': direct hits=0, inverted hits=1 -> not a tie
    # construct an actual tie: two rows cancelling out
    rows = [('11', 1), ('10', 1)]  # lag('11')='1' matches label1 (1 hit); lag('10')='0' matches inverted (1 hit)
    model = fit(rows, (1, 1))
    assert model['signs']['lag'] == 1


def test_odds_neutral_at_uninformative_prior():
    rows = []
    model = fit(rows, (1, 1))
    scores = odds(model, '1010')
    assert all(abs(v) < 1e-12 for v in scores.values())


def test_odds_whole_tally_matches_hand_computed():
    rows = [('1111', 1), ('0000', 0)]
    model = fit(rows, (1, 1))
    a, b = model['counts']['whole']
    assert (a, b) == (1 + 8, 1 + 0)  # 8 matches across both rows, 0 mismatches
    z = odds(model, '1111')['tally']
    assert z == pytest.approx((2 * 4 - 4) * (math.log(a) - math.log(b)))


def test_loss_matches_neutral_at_zero():
    assert loss(0.0, 1) == pytest.approx(math.log(2))
    assert loss(0.0, 0) == pytest.approx(math.log(2))


def test_loss_rewards_correct_sign():
    assert loss(5.0, 1) < loss(-5.0, 1)
    assert loss(-5.0, 0) < loss(5.0, 0)


def test_synthetic_rows_deterministic_and_balanced_labels():
    a = synthetic_rows(10, 8, seed=1)
    b = synthetic_rows(10, 8, seed=1)
    assert a == b
    assert sorted({label for _, label in a}) == [0, 1]
    assert all(len(bits) == 8 for bits, _ in a)


def test_synthetic_rows_exact_tally_half():
    rows = synthetic_rows(20, 10, tally=0.5, seed=2)
    assert all(bits.count('1') == bits.count('0') for bits, _ in rows)


def test_synthetic_rows_exact_tally_requires_even_bits():
    with pytest.raises(ValueError):
        synthetic_rows(1, 5, tally=0.5)
