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

## 3. Synthetic per-character evidence (v2)

The simulator encodes the symbol index (A=0 through space=26) in five
binary questions, least significant bit first. These splits never depend on
the target, prefix or model. For each position it generates 200 independent
bits with P(1) = q for a set bit and 1−q otherwise. Planted q=3/5,
reversed q=2/5, neutral q=1/2. This deliberately strong signal is simulation
only; no timing, recording or personal model is involved.

The decoder gets only the prior, five one-counts and mode. For q=a/b and k
ones, multiply each candidate with that position set by a^k (b−a)^(200−k),
and every other candidate by the same expression with k replaced by 200−k.
Use integers and rank only after all five updates. The earlier target-vs-rest
split is prohibited: it reveals the intended letter to the decoder.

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

## 8. Trusted daemon limits (review 15 / review 26)

`spell_llm.py` talks to Ollama only over a direct loopback
`http.client.HTTPConnection` to `127.0.0.1:11434` — never
`urllib.request`/`requests`. This gives two properties that would not
hold with a proxy-aware client, and both are load-bearing, not
incidental:

- **No proxy is ever consulted.** `http.client.HTTPConnection` does not
  read `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`/`NO_PROXY` (unlike
  `urllib.request.urlopen` or `requests`). A compromised or misconfigured
  environment cannot redirect Spell's traffic to a different host.
- **No redirect is ever followed.** Any `3xx` response from the daemon is
  treated as a hard failure (`SpellLLMError`), not a hop to chase. A
  loopback Ollama has no legitimate reason to redirect; a `3xx` is itself
  evidence something is wrong, not a navigation instruction.
- Both properties are exercised fully offline, without a reachable
  Ollama, in `tests/test_spell_llm_offline.py` (review 15's release gate:
  these regressions must run independently of Ollama availability — the
  real-model tests in `tests/test_spell_llm_real.py` are skipped
  wholesale when no daemon is reachable, so they alone cannot satisfy
  that gate).

This module trusts the daemon it talks to in exactly these ways, and no
further:

- **Pin is bound, not re-read.** `check_pin()` resolves the pinned model
  tag to a digest once per `run()`. `spell.run()` passes that exact
  verified tag into `spell_llm.probe_prior(..., model=pin.tag)` rather
  than letting `probe_prior` fall back to re-reading the module-level
  `MODEL_TAG` at generation time (review 16) — so generation stays bound
  to what was actually verified, even if `MODEL_TAG` were to change
  between the pin check and the first generate call.
- **No fallback on any failure.** An unreachable daemon, a missing model,
  a digest mismatch, a non-200 response, a redirect, or zero mapped
  samples all raise `SpellLLMError` and exit `EXIT_LLM` (3) — never a
  retry against a different tag, never a uniform/synthetic prior standing
  in for a real one.
- **Read-only with respect to Ollama's own state.** Nothing in this
  module calls `ollama pull`/`rm`/`create`, writes to the Ollama models
  directory, or otherwise mutates what is installed or configured on the
  host. `check_pin()` only issues `GET /api/tags`; `probe_prior()` only
  issues `POST /api/generate` with `stream: false` — both read/inference
  calls, never administrative ones. A live test run against a real local
  Ollama (`tests/test_spell_llm_real.py`) must leave `ollama list`
  unchanged before and after.
- **Scope of trust.** Everything above only holds for a daemon actually
  listening on `127.0.0.1:11434` under the invoking user's session. This
  module makes no attempt to authenticate the daemon beyond "answers on
  loopback with the pinned digest" — it is not a defense against another
  local process also bound to loopback impersonating Ollama. That is
  judged acceptable here because this is a throwaway simulator prototype
  (§1), not R3's qualifying bar.
