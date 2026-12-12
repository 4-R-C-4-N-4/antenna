"""Pure decision/update core for `antenna spell` (docs/receiver-spell.md).

No network, no storage. Accepts a probe function so tests never touch a
real model; spell_llm.probe_prior is the one real implementation plumbed
in by run()/main().
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from random import SystemRandom
from typing import Callable, Protocol, Sequence


class RandomLike(Protocol):
    def random(self) -> float: ...


EXIT_OK, EXIT_USAGE, EXIT_LLM = 0, 2, 3

ALPHABET = tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZ ")
MODES = {
    "planted": (3, 5),
    "reversed": (2, 5),
    "neutral": (1, 2),
}
BITS_PER_QUESTION = 100  # same default as R0's bits_per_hold
QUESTIONS_PER_CHAR = 6  # log2(27) ~= 4.75; 6 splits give ample margin
SMOOTHING = 1  # Laplace +1 per symbol, fixed (docs/receiver-spell.md §2)
SIM_LABEL = "Simulation · synthetic evidence, real model probe, no measurement"

ProbeFn = Callable[[str], dict]


class SpellError(Exception):
    """Raised on probe/pin failure. run()/main() turn this into EXIT_LLM."""


@dataclass(frozen=True)
class CharStep:
    prefix: str
    prior: dict  # symbol -> exact integer weight (unnormalized)
    combined: dict  # symbol -> exact integer weight (unnormalized)
    committed: str
    target: str


def smoothed_prior(raw_counts: dict) -> dict:
    """Fixed +1-per-symbol smoothing over the fixed alphabet (§2)."""
    return {c: raw_counts.get(c, 0) + SMOOTHING for c in ALPHABET}


def partition(weights: dict, tiebreak_order: Sequence[str]) -> tuple[list[str], list[str]]:
    """Split candidates into HI/LO by cumulative weight (R0 §3's partition step).

    Sort by decreasing weight, then by a fixed tie-break order (here: the
    fixed alphabet order, used only for scoring/partitioning, never to
    name a unique winner on a true tie -- same rule as R0 §3/§4).
    """
    order = sorted(weights, key=lambda c: (-weights[c], tiebreak_order.index(c)))
    total = sum(weights.values())
    half = total / 2
    hi: list[str] = []
    acc = 0
    for c in order:
        if acc < half:
            hi.append(c)
            acc += weights[c]
        else:
            break
    lo = [c for c in order if c not in hi]
    return hi, lo


def draw_question_bits(side: int, q: tuple, n: int, rng: "RandomLike") -> int:
    """Simulator-only draw (§3): count of ones in one shared bitstream.

    `side` is 1 if the sealed target sits in the HI group this question,
    else 0. Real randomness (SystemRandom), never derived from the model.
    """
    a, b = q
    p_one = a / b if side == 1 else 1 - a / b
    return sum(1 for _ in range(n) if rng.random() < p_one)


def update_weights(
    prior: dict,
    target: str,
    mode: str,
    rng: "RandomLike",
    n_bits: int = BITS_PER_QUESTION,
    n_questions: int = QUESTIONS_PER_CHAR,
    tiebreak_order: Sequence[str] = ALPHABET,
) -> dict:
    """Combine prior weights with synthetic evidence (§3), R0's exact scheme.

    Runs `n_questions` binary splits over one shared bitstream each (not
    independent per-candidate draws -- that construction let a hostile
    group look falsely like the target under reversed, since the sign of
    `q` away from 1/2 does not by itself make a correctly-specified
    Bayesian update favour the wrong side; only the *shared* HI/LO split
    plus the swapped HI/LO multiplier, as in R0, reproduces §4's
    complement/neutral invariants faithfully).
    """
    a, b = MODES[mode]
    weights = dict(prior)
    for _ in range(n_questions):
        hi, lo = partition(weights, tiebreak_order)
        side = 1 if target in hi else 0
        k = draw_question_bits(side, (a, b), n_bits, rng)
        for c in hi:
            weights[c] = weights[c] * (a ** k) * ((b - a) ** (n_bits - k))
        for c in lo:
            weights[c] = weights[c] * (a ** (n_bits - k)) * ((b - a) ** k)
    return weights


def rank(weights: dict) -> list[str]:
    """Descending weight, ties broken alphabetically."""
    return sorted(weights, key=lambda c: (-weights[c], c))


def commit_char(weights: dict) -> str:
    return rank(weights)[0]


def spell_text(
    text: str,
    mode: str,
    probe: ProbeFn,
    rng: "RandomLike" | None = None,
) -> list[CharStep]:
    """Spell `text` one character at a time against a sealed target string.

    `probe(prefix)` must return raw mapped sample counts over ALPHABET
    (spell_llm.probe_prior's contract). Raises SpellError if the probe
    does, or if `text` contains a character outside ALPHABET.
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    upper = text.upper()
    for ch in upper:
        if ch not in ALPHABET:
            raise SpellError(f"character {ch!r} is outside the fixed alphabet A-Z/space")
    rng = rng or SystemRandom()
    steps: list[CharStep] = []
    committed = ""
    for target in upper:
        try:
            raw = probe(committed)
        except Exception as exc:  # noqa: BLE001 - re-wrap any probe failure
            raise SpellError(f"probe failed at prefix {committed!r}: {exc}") from exc
        prior = smoothed_prior(raw)
        combined = update_weights(prior, target, mode, rng)
        chosen = commit_char(combined)
        steps.append(CharStep(prefix=committed, prior=prior, combined=combined, committed=chosen, target=target))
        committed += chosen
    return steps


def format_step(step: CharStep, top: int = 3) -> str:
    def fmt(weights: dict) -> str:
        total = sum(weights.values())
        order = rank(weights)[:top]
        parts = [f"{c.strip() or '<space>'} {weights[c] * 100 // total}%" for c in order]
        return "  ".join(parts)

    lines = [
        f'prefix: "{step.prefix}"',
        f"prior    (model, no evidence): {fmt(step.prior)}",
        f"combined (model + evidence):   {fmt(step.combined)}",
        f"-> commits: {step.committed.strip() or '<space>'}",
    ]
    return "\n".join(lines)


def run(
    text: str | None,
    mode: str,
    out=None,
    err=None,
    probe: ProbeFn | None = None,
    rng: "RandomLike" | None = None,
) -> int:
    """Required entry point: antenna.spell.run(text, mode) -> exit code.

    text=None runs the interactive line-oriented loop (docs/receiver-spell.md
    §6); text='...' spells it automatically with no interaction, used by
    tests and scripted CI runs.
    """
    out = out or sys.stdout
    err = err or sys.stderr

    if mode not in MODES:
        print(f"unknown mode {mode!r}; choose one of {sorted(MODES)}", file=err)
        return EXIT_USAGE

    if probe is None:
        from antenna import spell_llm

        try:
            spell_llm.check_pin()
        except spell_llm.SpellLLMError as exc:
            print(f"model pin check failed: {exc}", file=err)
            return EXIT_LLM
        probe = spell_llm.probe_prior

    print(SIM_LABEL, file=out)

    if text is not None:
        if text == "":
            print("--text must be non-empty", file=err)
            return EXIT_USAGE
        try:
            steps = spell_text(text, mode, probe, rng=rng)
        except SpellError as exc:
            print(f"spell failed: {exc}", file=err)
            return EXIT_LLM
        except ValueError as exc:
            print(str(exc), file=err)
            return EXIT_USAGE
        for step in steps:
            print(format_step(step), file=out)
        result = "".join(s.committed for s in steps)
        print(f"result: {result}", file=out)
        return EXIT_OK

    return _interactive(mode, probe, out, err, rng=rng)


def _interactive(mode: str, probe: ProbeFn, out, err, rng: "RandomLike" | None = None) -> int:
    committed = ""
    rng = rng or SystemRandom()
    print('enter a letter, "space", "undo" or "quit", one per line', file=out)
    while True:
        print(f'current: "{committed}" > ', end="", file=out)
        try:
            line = input().strip()
        except EOFError:
            break
        if line == "quit":
            break
        if line == "undo":
            committed = committed[:-1]
            continue
        target = " " if line == "space" else line.upper()
        if len(target) != 1 or target not in ALPHABET:
            print("enter exactly one A-Z letter, or the words space/undo/quit", file=err)
            continue
        try:
            raw = probe(committed)
        except Exception as exc:  # noqa: BLE001
            print(f"probe failed at prefix {committed!r}: {exc}", file=err)
            return EXIT_LLM
        prior = smoothed_prior(raw)
        combined = update_weights(prior, target, mode, rng)
        chosen = commit_char(combined)
        step = CharStep(prefix=committed, prior=prior, combined=combined, committed=chosen, target=target)
        print(format_step(step), file=out)
        committed += chosen
    print(f"result: {committed}", file=out)
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="antenna spell")
    parser.add_argument("--text", default=None)
    parser.add_argument("--mode", choices=sorted(MODES), default="planted")
    args = parser.parse_args(argv)
    return run(args.text, args.mode)


if __name__ == "__main__":
    raise SystemExit(main())
