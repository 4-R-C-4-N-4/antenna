# Antenna spell · a local language prior over a committed prefix

**Prototype v1 · 2026-12-12 · not qualifying R3; extends [receiver-spec.md](receiver-spec.md) §7**

This is a throwaway prototype demonstrating the §7 shape — a committed-prefix
language prior combined with synthetic per-character evidence — with real
calls to a locally pinned Ollama model. It does **not** attempt R3's full
qualifying bar (sealed targets, canonical records, vault isolation, promotion
review). No storage imports, no config/user-log writes, no measured models,
no fine-tuning.

## 1. What it is

`antenna spell` spells one short message, one character at a time, from a
fixed alphabet `A-Z` and space. For each position it:

1. Takes the text **already committed** (prior characters only — the model
   is never shown the sealed target character or anything after it).
2. Asks the pinned local model for an empirical **prior** over the alphabet
   at that prefix (§2).
3. Draws synthetic per-character evidence according to `mode` (§3), exactly
   as R0 draws bits for a planted/reversed/neutral word round — this part
   is wholly synthetic and local, never derived from the model or from any
   stored/measured data.
4. Combines prior × evidence into a **combined** distribution over the same
   alphabet at the same prefix, displays prior vs combined side by side, and
   commits the arg-max character (ties broken alphabetically).

The CLI is explicitly labelled a simulator on every screen: evidence is
synthetic, not a real signal, and spelling says so before, during and after
a run.

## 2. Language prior: fixed template, pinned model, pinned mapping

- Model: pinned by tag **and** digest. `spell.py` calls `GET /api/tags` on
  `OLLAMA_HOST` (default `127.0.0.1:11434`), finds `qwen3.5:0.8b`, and
  requires its digest to equal the value frozen in `spell_llm.PINNED_DIGEST`.
  A mismatch, a missing model, or an unreachable daemon stops the run with
  exit code `EXIT_LLM` (3) and no fallback — never silently swap models,
  never fall back to a remote/cloud model, never retry with a different
  tag.
- Template (fixed, never built from user input beyond the committed
  prefix): `"Continue this exact text with ONE more character, nothing
  else. Text so far: {prefix!r}\nNext character:"`.
- Probe: `num_samples` (default 24) independent completions at
  `temperature=1.0, num_predict=1` through `/api/generate`, each seeded
  differently by Ollama. This is a real network probe of the real model —
  not a canned response.
- Mapping (fixed): take the first character of each completion; uppercase
  letters A–Z map to themselves, a literal space or any whitespace maps to
  `' '`; anything else (punctuation, empty completion, multi-byte, lower
  case that cannot be uppercased to A–Z) is dropped from the sample. If no
  samples map, treat the probe as failed (fail closed — no uniform
  fallback stands in for a real prior).
- The empirical prior `P_prior(c | prefix)` is the mapped sample
  frequency over the 27-symbol alphabet, Laplace-smoothed by `+1` per
  symbol so no character carries zero weight into the bit-update step
  (§3's exact-integer update cannot multiply a true zero back to life).
  The smoothing constant is part of the fixed template, not a tuned
  parameter.
- The probe only ever sees the committed prefix. It is never shown the
  sealed target character, the mode, or future characters. Each
  position's probe is independent of every other position.

## 3. Synthetic per-character evidence (same shape as R0 §3)

Reuses R0's exact-integer likelihood update, applied once per character
instead of once per word:

- `q = a/b`: planted `3/5`, reversed `2/5`, neutral `1/2` — identical to
  R0.
- For the sealed target character `t` at this position: draw `n=40`
  independent bits, each `1` (match) with probability `q` if the
  candidate `c == t`, else probability `1-q`. This is the same "simulator
  only" draw R0 performs: real randomness (`random.SystemRandom`), never
  derived from the model's output.
- Likelihood ratio per candidate: candidates matching `t` get weight
  `k` matches scaled by `a^k (b-a)^(n-k)`; non-matching candidates get
  `a^(n-k) (b-a)^k` — the direct single-character analogue of R0's
  partition update, folded onto a 1-of-27 instead of a 1-of-2 split.
- Combined weight = prior weight (scaled to shared integer denominator) ×
  likelihood. Exact integers throughout; only the displayed percentage is
  rounded, never fed back into the update (R0 §3's rule, reused verbatim).

## 4. Neutral invariance (explicit, tested)

At `mode=neutral`, `q=1-q=1/2`, so the likelihood ratio between any two
candidates is exactly 1 for every draw — combined weights are a constant
multiple of prior weights for every prefix and every draw. `spell.run`
with `mode="neutral"` must produce `combined == prior` (same ranks, same
proportional weights) at every position. This is checked directly in
`tests/test_spell_core.py` using a fake probe (no network) and is the one
invariant required before any live-model test is trusted.

## 5. Display: prior vs combined at the same prefix

Before committing a character, the simulator prints, for the current
prefix:

```text
prefix: "HI "
prior   (model, no evidence):  T 9%  H 7%  A 6% ...
combined (model + evidence):   H 41% T 8%  A 6% ...
→ commits: H
```

Both lines are computed at the identical prefix — the prior line is never
re-queried after evidence is added, and the combined line never changes
the prefix the prior was taken at. The simulator label
(`"Simulation · synthetic evidence, real model probe, no measurement"`)
is printed once at the start of every run and repeated in `--text` batch
mode above each character's lines.

## 6. CLI shape

`antenna spell [--text 'HI THERE'] [--mode planted|reversed|neutral]`

- `--text` omitted: interactive line-oriented loop reading one command per
  `input()` line: a single `A-Z` letter or digit-free token commits that
  character as the synthetic evidence target for the next round, the
  literal word `space` commits a space, `undo` removes the last committed
  character and re-probes the model at the shorter prefix, `quit` ends the
  run early (exit `EXIT_OK`). This is a deliberate approximation of
  character-at-a-time interaction — there is no raw-terminal keypress
  capture here, only whole-line commands, each advancing exactly one
  character.
- `--text` given: no interaction; spells the given text automatically,
  character by character, printing prior/combined/commit for each
  position, used for CI and scripted checks.
- `--mode` default `planted`.
- Exit codes: `EXIT_OK=0` success; `EXIT_USAGE=2` bad `--mode`/empty
  `--text`; `EXIT_LLM=3` probe/pin failure (model missing, digest
  mismatch, daemon unreachable, or probe produced zero mapped samples at
  some prefix) — no fallback decode is attempted after `EXIT_LLM`.
- Parent CLI wires the subcommand's argparse; `spell.py` exposes
  `run(text: str | None, mode: str) -> int` as the sole entry point the
  parent calls, plus `main(argv)` for standalone/testing use.

## 7. Isolation

- No imports from `antenna.store`, `antenna.config`, `antenna.canonical`,
  `antenna.channel`, `antenna.learning`, or any other storage/session/vault
  module. `spell.py` and `spell_llm.py` only import stdlib plus each
  other.
- No writes anywhere: no data directory, no config file, no log file. All
  state is in-process for the duration of one `run()` call.
- No fine-tuning, no persisted model state, no caching of probe results
  across runs.
- The real-model probe in §2 is isolated in `spell_llm.py` so the pure
  decision/update logic in `spell.py` can be tested with a fake probe
  function with no network dependency, mirroring how R0 keeps the
  decoder core separate from the page.
