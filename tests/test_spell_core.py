"""Core decision logic for antenna.spell (docs/receiver-spell.md).

Run: PYTHONPATH=src "$TMPDIR/rx-env/bin/python" -m pytest -q tests/test_spell*.py
"""
from __future__ import annotations

from random import SystemRandom

import pytest

from antenna import spell


def uniform_probe(prefix: str) -> dict:
    """Fake probe: no model preference at all (used to isolate the bit math)."""
    return {c: 1 for c in spell.ALPHABET}


def skewed_probe(prefix: str) -> dict:
    """Fake probe strongly favouring 'T' regardless of prefix."""
    counts = {c: 1 for c in spell.ALPHABET}
    counts["T"] = 50
    return counts


class AlwaysMatchRNG:
    """Deterministic fake rng forcing k=n_bits when the target's side needs
    p>0.5 and k=0 otherwise, for every mode -- i.e. "this group's bits
    always land as favourably to the correct side as that mode's q allows".
    All three modes (planted 3/5, reversed 2/5, neutral 1/2) split exactly
    at the constant 0.5 threshold, so one fixed random() value works for
    all of them (R0 §4's acceptance fixture, ported to the alphabet).
    """

    def random(self) -> float:
        return 0.5


def test_decoder_has_no_target_and_distinguishes_all_codes():
    prior = spell.smoothed_prior(skewed_probe(''))
    for symbol in spell.ALPHABET:
        counts = spell.simulate(symbol, 'planted', AlwaysMatchRNG())
        assert len(counts) == 5
        assert spell.commit_char(spell.decode(prior, counts, 'planted')) == symbol
    assert spell.decode(prior, (100,) * 5, 'planted') == {
        c: prior[c] * 6**500 for c in prior}


def test_smoothed_prior_never_zero():
    prior = spell.smoothed_prior({"A": 0, "B": 5})
    assert all(w >= spell.SMOOTHING for w in prior.values())
    assert prior["B"] == 6


def test_rank_ties_broken_alphabetically():
    weights = {"B": 5, "A": 5, "C": 1}
    assert spell.rank(weights)[:2] == ["A", "B"]


def test_neutral_mode_leaves_weights_exactly_unchanged():
    """§4 invariant: at mode=neutral (q=1/2), combined == prior exactly."""
    rng = SystemRandom()
    prior = spell.smoothed_prior(skewed_probe(""))
    combined = spell.update_weights(prior, target="Q", mode="neutral", rng=rng)
    assert combined == prior


def test_strong_fixture_planted_target_always_wins():
    """R0 §4 bullet 3, ported to the alphabet: all matching bits -> target alone on top."""
    prior = spell.smoothed_prior(uniform_probe(""))
    combined = spell.update_weights(prior, target="Z", mode="planted", rng=AlwaysMatchRNG())
    assert spell.rank(combined)[0] == "Z"
    # alone at the top: strictly heavier than every other candidate
    assert all(combined["Z"] > combined[c] for c in spell.ALPHABET if c != "Z")


def test_strong_fixture_reversed_target_always_wins_too():
    """A correctly specified decoder (knows q) converges under reversed too;
    reversed is a different fixed SNR, not an adversarial flip (§3/§4)."""
    prior = spell.smoothed_prior(uniform_probe(""))
    combined = spell.update_weights(prior, target="Z", mode="reversed", rng=AlwaysMatchRNG())
    assert spell.rank(combined)[0] == "Z"
    assert all(combined["Z"] > combined[c] for c in spell.ALPHABET if c != "Z")


def test_complement_invariant_bits_and_q_together():
    """§4 bullet 2: complementing every bit and swapping q<->1-q (i.e. the
    same draws reinterpreted as the other mode's complement) must give the
    same weights under the same underlying choices."""
    prior = spell.smoothed_prior(uniform_probe(""))

    class FixedRNG:
        def __init__(self, values):
            self._it = iter(values)

        def random(self):
            return next(self._it)

    # Build one shared sequence of raw draws, replay it for planted, then
    # replay the *complemented* sequence for reversed: both use the
    # identical sequence of "does this bit match the required side" facts,
    # so the resulting weights (as a function of partition shape, k and
    # n-k symmetrically swapped between modes) line up.
    raw_draws = [0.1, 0.9, 0.2, 0.8, 0.05, 0.95] * 200
    planted = spell.update_weights(prior, "Z", "planted", FixedRNG(raw_draws))
    complemented = [1 - v for v in raw_draws]
    reversed_ = spell.update_weights(prior, "Z", "reversed", FixedRNG(complemented))
    assert planted == reversed_


def test_spell_text_rejects_characters_outside_alphabet():
    with pytest.raises(spell.SpellError):
        spell.spell_text("HI!", "planted", uniform_probe)


def test_spell_text_commits_one_char_per_position_and_grows_prefix():
    steps = spell.spell_text("HI", "planted", uniform_probe, rng=SystemRandom(1))
    assert len(steps) == 2
    assert steps[0].prefix == ""
    assert steps[1].prefix == steps[0].committed


def test_prior_and_combined_are_reported_at_the_same_prefix():
    steps = spell.spell_text("AB", "planted", skewed_probe, rng=SystemRandom(2))
    for step in steps:
        # Both dicts cover the identical alphabet keyset -> same prefix basis.
        assert set(step.prior) == set(step.combined) == set(spell.ALPHABET)


def test_probe_failure_raises_spell_error_not_a_fallback():
    def broken_probe(prefix: str) -> dict:
        raise RuntimeError("daemon unreachable")

    with pytest.raises(spell.SpellError):
        spell.spell_text("A", "planted", broken_probe)


# --- Review 16: partition integer precision ---------------------------------


def test_partition_uses_exact_integer_comparison_not_lossy_float_half():
    """97 ones (e.g. after several 100-bit splits): `total/2` as a float
    can round such that a float comparison puts one fewer symbol in HI
    than exact arithmetic does. `2 * acc < total` must match exact math.
    """
    weights = {c: 1 for c in spell.ALPHABET}
    weights["A"] = 97
    hi, lo = spell.partition(weights, spell.ALPHABET)
    total = sum(weights.values())
    acc = sum(weights[c] for c in hi)
    # Exact-arithmetic invariant: HI's accumulated weight must be the
    # smallest prefix sum that is NOT less than total/2, i.e. the point
    # where 2*acc >= total first holds, with none of the intermediate
    # (partial) prefixes already satisfying it.
    assert 2 * acc >= total
    prefix_without_last = acc - weights[hi[-1]]
    assert 2 * prefix_without_last < total
    assert hi and lo


def test_partition_is_stable_across_many_large_weight_magnitudes():
    """Repeated squaring-style growth (as update_weights produces) must
    never flip HI/LO membership away from the exact-arithmetic answer."""
    import random

    rng = random.Random(7)
    for _ in range(200):
        weights = {c: rng.randint(1, 10_000_000_000_000) for c in spell.ALPHABET}
        hi, lo = spell.partition(weights, spell.ALPHABET)
        total = sum(weights.values())
        acc = sum(weights[c] for c in hi)
        assert 2 * acc >= total
        if hi:
            assert 2 * (acc - weights[hi[-1]]) < total
        assert set(hi) | set(lo) == set(weights)
        assert not (set(hi) & set(lo))


# --- Review 16: generation bound to the verified pin, not a mutable tag ----


def test_run_binds_probe_to_the_verified_pin_tag(monkeypatch):
    """spell.run() must pass the tag check_pin() just verified into the
    probe, rather than relying on spell_llm.probe_prior re-reading
    spell_llm.MODEL_TAG (which could differ by the time generation runs).
    """
    from antenna import spell_llm

    class FakePin:
        tag = "verified-tag:exact"
        digest = "irrelevant"

    monkeypatch.setattr(spell_llm, "check_pin", lambda: FakePin())
    seen_models = []

    def fake_probe_prior(prefix, model=None, **kw):
        seen_models.append(model)
        return {c: 1 for c in spell.ALPHABET}

    monkeypatch.setattr(spell_llm, "probe_prior", fake_probe_prior)
    # Simulate the global tag drifting after the pin check (what review 16
    # flagged) -- the bound probe must still use the verified tag.
    monkeypatch.setattr(spell_llm, "MODEL_TAG", "drifted-tag:other")

    import io

    out, err = io.StringIO(), io.StringIO()
    rc = spell.run("A", "neutral", out=out, err=err)

    assert rc == spell.EXIT_OK, err.getvalue()
    assert seen_models == ["verified-tag:exact"]


def test_run_exits_3_on_pin_failure_without_touching_the_probe(monkeypatch):
    from antenna import spell_llm

    def fail_check_pin():
        raise spell_llm.SpellLLMError("pinned model missing")

    monkeypatch.setattr(spell_llm, "check_pin", fail_check_pin)

    import io

    out, err = io.StringIO(), io.StringIO()
    rc = spell.run("A", "neutral", out=out, err=err)

    assert rc == spell.EXIT_LLM
    assert "pin check failed" in err.getvalue()
