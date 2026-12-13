from __future__ import annotations

import pytest

from antenna import speller


def test_split_balances_mass_and_tie_breaks_by_permutation():
    weights = [1] * 4
    perm = [3, 2, 1, 0]
    a, b = speller.split(weights, perm)
    assert sorted(a + b) == [0, 1, 2, 3]
    assert set(a) & set(b) == set()
    # equal unit weights: greedy alternates by permutation order, first side on tie
    assert a == [1, 3]
    assert b == [0, 2]


def test_split_heavier_single_word_goes_alone():
    weights = [100, 1, 1, 1]
    a, b = speller.split(weights, [0, 1, 2, 3])
    heavy_side = a if 0 in a else b
    assert heavy_side == [0]


def test_label_hi_lo_heads_is_first_side():
    a, b = [1, 2], [3, 4]
    assert speller.label_hi_lo(a, b, 1) == (a, b)
    assert speller.label_hi_lo(a, b, 0) == (b, a)


def test_label_hi_lo_rejects_bad_coin():
    with pytest.raises(ValueError):
        speller.label_hi_lo([0], [1], 2)


def test_update_neutral_fraction_leaves_weights_unchanged():
    weights = [1] * 32
    hi, lo = list(range(16)), list(range(16, 32))
    out = speller.update(weights, hi, lo, (1, 2), "1" * 50 + "0" * 50)
    assert out == weights


def test_update_favours_hi_on_matching_bits_with_biased_fraction():
    weights = [1, 1]
    out = speller.update(weights, [0], [1], (3, 5), "1" * 10)
    assert out[0] > out[1]


def test_update_favours_lo_on_opposing_bits():
    weights = [1, 1]
    out = speller.update(weights, [0], [1], (3, 5), "0" * 10)
    assert out[1] > out[0]


def test_update_rejects_overlapping_sides():
    with pytest.raises(ValueError):
        speller.update([1, 1], [0, 1], [1], (1, 2), "1")


def test_update_rejects_bad_bits():
    with pytest.raises(ValueError):
        speller.update([1, 1], [0], [1], (1, 2), "012")
    with pytest.raises(ValueError):
        speller.update([1, 1], [0], [1], (1, 2), "")


def test_update_rejects_bad_fraction():
    with pytest.raises(ValueError):
        speller.update([1, 1], [0], [1], (2, 2), "1")
    with pytest.raises(ValueError):
        speller.update([1, 1], [0], [1], (0, 2), "1")


def test_update_preserves_all_words_and_is_exact_integers():
    weights = [1] * 32
    a, b = speller.split(weights, list(range(32)))
    hi, lo = speller.label_hi_lo(a, b, 1)
    out = speller.update(weights, hi, lo, (3, 5), "1" * 100)
    assert len(out) == 32
    assert all(isinstance(w, int) for w in out)
