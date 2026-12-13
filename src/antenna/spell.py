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
BITS_PER_POSITION = 200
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
    """Split by cumulative mass with exact integer comparisons."""
    order = sorted(weights, key=lambda c: (-weights[c], tiebreak_order.index(c)))
    total = sum(weights.values())
    hi: list[str] = []
    acc = 0
    for c in order:
        # Exact integer comparison (review 16): `2 * acc < total` is
        # equivalent to `acc < total / 2` but never loses precision to
        # float division on large integer weights (e.g. 97 ones after
        # several accumulated updates), unlike comparing against a float
        # half computed once with `total / 2`.
        if 2 * acc < total:
            hi.append(c)
            acc += weights[c]
        else:
            break
    lo = [c for c in order if c not in hi]
    return hi, lo


def draw_question_bits(side: int, q: tuple, n: int, rng: "RandomLike") -> int:
    """Simulator-only draw (§3): count of ones in one shared bitstream.

    `side` is 1 if the sealed target sits in the HI group, else 0. Real
    randomness (SystemRandom), never derived from the model.
    """
    a, b = q
    p_one = a / b if side == 1 else 1 - a / b
    return sum(1 for _ in range(n) if rng.random() < p_one)


def simulate(target: str, mode: str, rng: RandomLike) -> tuple[int, ...]:
    index = ALPHABET.index(target)
    return tuple(draw_question_bits((index >> bit) & 1, MODES[mode], BITS_PER_POSITION, rng)
                 for bit in range(5))


def decode(prior: dict, counts: Sequence[int], mode: str) -> dict:
    """Five fixed questions. Only the simulator knows the intended symbol."""
    if len(counts) != 5 or any(type(k) is not int or not 0 <= k <= BITS_PER_POSITION for k in counts):
        raise ValueError("invalid simulated counts")
    a, b = MODES[mode]
    weights = dict(prior)
    for bit, k in enumerate(counts):
        factors = tuple(a**n * (b-a)**(BITS_PER_POSITION-n) for n in (BITS_PER_POSITION-k, k))
        for i, symbol in enumerate(ALPHABET):
            weights[symbol] *= factors[(i >> bit) & 1]
    return weights


def update_weights(prior: dict, target: str, mode: str, rng: RandomLike) -> dict:
    return decode(prior, simulate(target, mode, rng), mode)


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
        from functools import partial

        from antenna import spell_llm

        try:
            pin = spell_llm.check_pin()
        except spell_llm.SpellLLMError as exc:
            print(f"model pin check failed: {exc}", file=err)
            return EXIT_LLM
        # Review 16: bind generation to the exact tag just verified, not to
        # spell_llm.MODEL_TAG re-read at call time. On this local-only
        # daemon nothing should change MODEL_TAG mid-run, but binding the
        # verified value removes the possibility entirely rather than
        # trusting that nothing does.
        probe = partial(spell_llm.probe_prior, model=pin.tag)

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
