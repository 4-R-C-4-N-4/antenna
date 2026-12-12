# Antenna receiver R2 · real word rounds

**Draft v1 · implementation-ready, SPEC ONLY · not implemented · pending its own GREEN review**

Why: [Receiver goals](../RECEIVER-GOALS.md). Scope boundary: [receiver-spec.md §6](receiver-spec.md) ("R2 · real word rounds") and its open decision **D3**. Depends on the
[code spec](psychic-antenna-code-spec.md) §§9–10.3, 13, 14, 21.3, 21.6–21.8. That spec governs
existing data, release order, blindness and the vault boundary; this document does not relax
any rule there. R0's simulator (`docs/receiver-spec.md` §§2–4) is a separate, standalone demo
and stays unreachable from R2. R1 (`docs/receiver-spec.md` §5) is **frozen input only**: this
document defines the pin that lets an R1 candidate be *cited*, never retrained or re-fit, by an
R2 round. No code is written against this document before a dedicated review returns GREEN.

This document resolves D3: a receiver log schema (§3), an interruption/retry policy (§5), an
independent-channel compatibility rule (§2.2), and the transfer rule from no-feedback holds to
question feedback (§2) — which is: **there is none.** R2 never promotes an R1 candidate and
never trains anything from question-feedback holds.

## 1. What R2 is and is not

R2 lets a person sit one **word round**: the controller privately picks a sealed target word
from the fixed 32-word codebook (`docs/receiver-spec.md` §3), the decoder asks a fixed number of
HI/LO questions built from a frozen channel pin, the person holds real bits from
`os_entropy` for each question, and afterward the round reports the sealed target's final rank
and information gain. It is the first time §10.1–10.3 of the code spec runs against someone's
real bits with real consequences.

R2 is **not**:

- A promotion mechanism. No R2 result changes, retrains, refits or in any way feeds back into
  an R1 candidate file, a channel file, or the next round's prior. Every round starts from the
  same frozen pin until a human runs `antenna calibrate` or a new R1 freeze and a reviewed
  decision rule promotes a new one (`docs/receiver-spec.md` §5, final paragraph).
- A claim of communication. §10.3's null and the acceptance criteria in §7 below are the only
  claims this build makes. "Sealed words rise in rank" (`RECEIVER-GOALS.md` item 3) is scored,
  never asserted from a single round.
- Reachable from R0. The R0 demo's in-browser decoder, `SimulatedSenderSource`, and the
  `/receiver` route stay fully isolated (`docs/receiver-spec.md` §3); R2 adds its own route,
  its own front end state, and never imports or serves R0's page.

## 2. The pin: what is frozen, and the no-promotion transfer contract

### 2.1 Pin contents

A **pin** is a single immutable JSON object, written once by a new CLI command,
`antenna pin create --channel-file PATH --key KEY [--profile none]`, under the data lock. It
never changes after creation; a new round that wants different inputs creates a new pin. A pin
is:

```text
{
  "v": 1,
  "created_at": <UTC ISO>,
  "codebook_hash": sha256 of the canonical codebook list (docs/receiver-spec.md §3, same 32 words),
  "source": {"channel_file_path": str, "channel_file_hash": sha256_hex, "key": str},
  "q": {"alpha": int, "beta": int} | null,
  "profile": "none" | "r1_two_window",
  "profile_params": null | {object below},
  "pin_hash": sha256_hex(canonical(pin without pin_hash))
}
```

- `source.key` must name one key present in the cited channel file's `keys` map
  (`channel.py:calibrate` output, code spec §21.8). `q.alpha`/`q.beta` are copied verbatim from
  that key's posterior at pin-creation time: `alpha`, `beta` as stored in the channel file, never
  recomputed. If the key is absent from the file, `pin create` refuses (exit 2) and writes
  nothing.
- `profile` is `"none"` unless an R1 candidate file (§2.3) is cited with `--profile PATH`, in
  which case `profile_params` is that file's frozen `(a, b)` two-window parameters, `q_half`
  for each half is **not** recomputed — the pin stores the R1 file's own frozen `q_half` values
  and its `bits_per_half` (= `floor(plan.settings.hold_bits / 2)` from the R1 fit session), so
  a differently configured R2 round can be rejected deterministically (§2.2) instead of
  silently re-deriving halves from different-length holds.
- `pin_hash` is recorded in every R2 public record that uses the pin (§3), so a corrupted or
  substituted pin file is detectable without re-opening it.

`pin create` is read-only with respect to the vault and every session file; it only reads the
cited channel file and, optionally, the cited R1 candidate file, and writes the new pin file to
`data/pins/pin-<pin_hash[:12]>.json`. `pin create` takes the data lock like every command that
touches `data/`.

### 2.2 Channel compatibility (independent-channel rule)

A pin is **compatible** with an R2 round's plan only if all of the following match exactly
between the pin's source and the round's plan `settings`:

- `channel`: must be `"explicit"` (holistic is out of scope here, code spec §11).
- `source` (bit source name) and `generation` label, matching the cited channel key's own
  `<source>` component (code spec §9's key is `(channel, mode, feedback, source)`; R2 plans
  always use `mode: null`, `feedback: "question"`).
- If `profile != "none"`: `hold_bits` for the R2 plan must equal the R1 file's
  `plan["settings"]["hold_bits"]` that produced `profile_params.bits_per_half`
  (`profile_params.bits_per_half * 2 <= hold_bits <= profile_params.bits_per_half * 2 + 1`,
  matching R1's `floor(n/2)` split so the same split point applies unchanged).

`antenna round new` (§4) checks compatibility before writing anything and refuses (exit 2,
nothing written) on a mismatch, naming the mismatched field. This is the "independent channel
compatibility" requirement of D3: a pin fit under one source/generation/feedback key must never
silently steer a round run under another.

### 2.3 No-promotion, no-transfer contract

This is the central rule the receiver-spec's D3 and the task constraint ("R1 never promotes, no
direct transfer to question feedback") require, stated exactly:

1. **R1 candidates are read-only inputs to a pin, never writable targets.** No R2 code path
   opens an R1 candidate file for writing. `channel.py`, `analysis.py` and the new
   `pin.py` (§6) do not import anything that fits a two-window model from `feedback: "question"`
   data — there is no such fitting code, by construction, because:
2. **Question-feedback holds never enter any fit.** `channel.calibrate` and the R1 fitting
   reader (`docs/receiver-spec.md` §5) only ever read sessions whose plan
   `settings["feedback"] == "none"`. R2 plans are written with `settings["feedback"] ==
   "question"` (§3). An R1 fit or a channel calibration that encountered an R2 session would
   already be excluded by that equality check without any R2-specific code; R2 adds no new
   exception and no new code path that would let it through. A test (§8) asserts that an R2
   session id fed to `channel.calibrate` and to the R1 fitting reader is skipped with the
   existing "different feedback" / key-mismatch reasoning, unmodified.
3. **A pin is consumed, never updated.** The decoder in an R2 round (§4) loads a pin file,
   verifies `pin_hash`, and uses `q` / `profile_params` exactly as stored for every question in
   that round and every other round that cites the same pin file. No R2 code opens a pin file
   for writing after `pin create`. Running ten rounds against the same pin produces ten
   independent reports and zero change to the pin, the cited channel file, or the cited R1
   candidate file (byte-for-byte, asserted by test).
4. **Promotion is a separate, human, reviewed act that this document does not perform.**
   Moving from "R1 showed a candidate beats the tally and neutral on held-out days" to "R2
   rounds use that candidate's numbers" happens only when a person runs `pin create --profile
   PATH` against a candidate that has already cleared R1's own promotion bar
   (`docs/receiver-spec.md` §5, "Later promotion requires replicated gains..."). `pin create`
   does not check that bar itself — it cannot, since R1's evaluation lives in a separate report
   a human reads — but it refuses silently-wrong input: a candidate file missing the frozen
   fields of §2.1, or one whose `bits_per_half` cannot be reconciled with any plan (§2.2), is
   rejected at `pin create` time, before any round can cite it.
5. **`profile: "none"` is always available and is the default.** Every R2 round can run
   against a pin with `profile: "none"`, which (§2.4) contributes a flat prior-only likelihood.
   This is what "neutral for R1-only/no profile" means operationally: an operator who has never
   run R1, or whose R1 candidate hasn't cleared its own bar, still has a fully defined R2 round.

### 2.4 Likelihood contract per profile

For a question splitting the codebook into HI-side set `A` and LO-side set `B`, after a hold
with ordered bits `b_0 … b_{n-1}`:

- **`profile: "none"`.** Use the single whole-hold tally exactly as code spec §10.1: with
  `k` ones in `n` bits and frozen `q` = `pin.q.alpha / (pin.q.alpha + pin.q.beta)` rounded only
  for display (exact rational arithmetic as in `docs/receiver-spec.md` §3's weight update, using
  integers, never floats, consistent with code spec §14's no-float rule) —
  `L(HI) = q^k (1-q)^{n-k}`, `L(LO) = q^{n-k} (1-q)^k`. If `pin.q` is `null` (the cited channel
  key's label was `none`, code spec §9), freeze `q = 1/2` and every output of the round is
  additionally labelled `"prior only"` end to end (report, and the per-question trace), matching
  code spec §9's rule for the speller.
- **`profile: "r1_two_window"`.** Split the hold's bits at `floor(n/2)` — the same split point
  R1 used, and only valid because §2.2 already enforced matching `hold_bits` — into first half
  (`k1` ones of `n1` bits) and second half (`k2` ones of `n2` bits). Using the pin's frozen
  `q_half_1`, `q_half_2` (copied unchanged from the R1 candidate file, never refit), compute each
  half's likelihood ratio exactly as code spec §10.1 per half, then multiply the two ratios
  (`docs/receiver-spec.md` §5: "At prediction time use only the ordered bits and frozen
  parameters... Multiply the two halves' likelihood ratios"). This produces `L(HI)/L(LO)`
  directly; convert to `L(HI)`, `L(LO)` by fixing `L(LO) = 1` and `L(HI) = ratio` before feeding
  §10.1's partition update, which is scale-invariant under that choice.
- **Missing or unqualified profile is likelihood ratio 1.** If `profile_params` is absent for
  a question (cannot happen once a pin is created, since `pin create` either sets it fully or
  leaves `profile: "none"`, but the decoder re-derives nothing and treats any structurally
  incomplete profile as a fatal pin-corruption error, §2.5, never as a silent fallback) the
  round does not start. The only sanctioned "contributes nothing" path is the explicit
  `profile: "none"` branch above, which is a deliberate state, not a degraded one.

### 2.5 Pin integrity at load

Before a round starts, `round new` (§4) recomputes `pin_hash` from the pin file's own bytes and
refuses (exit 2, nothing written) on mismatch, truncation, or a `v` it does not recognise. "A
corrupt pin stops the round rather than silently switching models" (`docs/receiver-spec.md` §6)
is enforced here: there is no fallback model, no default profile substituted for a bad one, and
no partial read of a pin file. Fatal pin errors are reported with a fixed code (`pin_corrupt`,
`pin_incompatible`, `pin_missing`), never with the pin's own byte contents.

## 3. Sealed protocol and record schemas

### 3.1 Lifecycle

```text
round new  -> SEALED (target drawn, committed, never shown to decoder code)
  -> per question: PARTITIONED -> SHOWN -> ARMED -> SAMPLING -> SEALED(hold) -> POSTERIOR UPDATED
  -> after fixed `questions_per_round` or an abort/retry exhaustion: round COMPLETE or INCOMPLETE
  -> report (rank, information gain)
```

This nests the code spec §8 hold state machine once per question, and nests code spec §21.2's
slot lifecycle: an R2 "slot" is one question-hold. A round is a session in the code-spec sense
(`session`, `plan`, `shown`/`hold`/`aborted` records, hash chain, checkpoints, locking) with R2's
own plan shape and two new record types (`r2_question`, `r2_round_end`); it reuses `store.py`,
`canonical.py`, `verify.py`'s generic chain machinery unchanged, and adds a verification module
`verify_r2.py` for the R2-specific record and lifecycle checks, parallel to how `verify.py`
already checks `plan`/`shown`/`hold` shapes.

### 3.2 Sealed target: commitment and vault

Before the first question, under the data lock, `round new`:

1. Draws `target_index` from `secrets.SystemRandom().randrange(32)` against the codebook fixed
   in `docs/receiver-spec.md` §3 (same 32 words, same order; `codebook_hash` must equal the
   pin's `codebook_hash`, else `round new` refuses — "precommitted codebook hash" from
   `docs/receiver-spec.md` §6).
2. Writes the vault record `r2_target = {nonce: 32 random bytes hex, target_index: int}`.
3. Writes the public `r2_plan` record (schema below) carrying
   `target_commitment = sha256(canonical({"nonce": …, "target_index": …}))`, never the index.
4. Appends a checkpoint (code spec §21.6), exactly as `plan new` does for measurement sessions.

The sealed target is shown to the person only, outside any logged channel, by the front end
after the controller (the trusted worker thread, never the decoder) reads the vault — the same
asymmetry as code spec §10.3's "shown only to the user." Decoder code (`speller.py`-equivalent
partition/update logic) never imports `store.py`'s vault reader; only `engine`, `channel`,
`analysis`, `verify_r2` may (code spec §4 import rule, extended verbatim to the new modules in
§6).

### 3.3 Per-question randomness and partition

Before each question, independent of the target (code spec §10.2):

- A per-question random permutation from `secrets`, logged.
- A per-question HI/LO side coin from `secrets`, logged.
- The partition: sort the 32-word posterior by mass descending, ties broken by that
  permutation, greedily assigned alternating to the lighter side — identical algorithm to
  `docs/receiver-spec.md` §3's weight-update pseudocode, operating on real masses from §2.4
  instead of the simulator's synthetic ones.

**Changing the sealed target with the trace fixed cannot affect decoder inputs or outputs**
(`docs/receiver-spec.md` §6): the partition, the coin, the permutation and the bits are all
computed and logged before and independently of any read of `target_index`; the metamorphic
test of §8 enumerates every possible `target_index` against one fixed recorded trace (bits,
coins, permutations) and asserts the public `r2_question` records — and hence every decoder
input and output — are byte-identical across all 32 values, differing only in the vault's
`r2_target` and the final report's rank.

### 3.4 Record schemas

Public log (`data/sessions/<round-id>.jsonl`), in addition to the generic chain fields (`v: 2`,
`type`, `session`, `seq`, `prev_hash`, `hash`, `at`):

| type | fields |
| --- | --- |
| `r2_plan` | `app_version`, `pin_hash`, `codebook_hash`, `questions_per_round`, `hold_bits`, `bits_per_second`, `max_lateness_ms`, `input_modes`, `retry_limit` (§5), `target_commitment`, `channel: "explicit"`, `feedback: "question"` |
| `r2_question` | `q_index` (0-based), `permutation` (list of 32 ints, the question's word-order tiebreak), `side_coin` (`"HI"` or `"LO"`, which side the heavier-first-assigned group received), `partition` {`hi`: list of codebook indices, `lo`: list of codebook indices}, `posterior_before` (32 exact-rational masses as `{num: str, den: str}` pairs, decimal-string encoded big integers — never floats, code spec §14), `shown_at` |
| `r2_hold` | same shape as code spec §21.7's `hold` (`slot` renamed `q_index`, `ui`, `input`, `started_at`, `ended_at`, `n_bits`, `bits`, `offsets_us`, `max_lateness_us`, `source`, `generation`) |
| `r2_aborted` | same shape as code spec §21.7's `aborted`, `q_index` instead of `slot`, plus `retry_of` (null, or the `q_index` this is a retry of; see §5) |
| `r2_posterior_after` | `q_index`, `posterior_after` (same encoding as `posterior_before`), computed by the trusted controller immediately after sealing the hold, from the partition and bits alone — never from the vault |
| `r2_round_end` | `outcome` (`"complete"` or `"incomplete"`), `questions_asked`, `retries_used`, `reason` (null, or an abort/limit reason from §5) |

Vault (`data/vault/<round-id>.jsonl`):

| type | fields |
| --- | --- |
| `r2_target` | `nonce`, `target_index` |
| `r2_rank` | written only at round end: `target_index` (copied for `verify-log`'s recomputation, same pattern as code spec §21.7's `score`), `final_rank` (1–32), `log2_share_ratio` (as `{num, den}` exact rational, or null if the round is `incomplete` and the frozen incomplete-scoring rule of §5 assigns no numeric rank) |

No public record ever carries `posterior_before`/`posterior_after` restricted to the target's
own mass alone in a way that would let a reader single it out faster than recomputing the whole
32-word vector; this matches the existing rule that public logs carry full distributions, never
derived "the target did X" statements (code spec §13).

### 3.5 Blindness enforcement, extended

Everything in code spec §13 applies unchanged, plus:

- The import-rule test (code spec §4) is extended to require: no module implementing partition,
  side-coin draw, likelihood update or pin loading imports `store.py`'s vault reader, directly
  or transitively; only `engine`-equivalent round-controller code, `channel.py`, `analysis.py`
  and the new `verify_r2.py` may.
- A metamorphic test (§3.3, §8) replaces the single-declaration metamorphic test of code spec
  §13 for R2: changing `target_index` in the vault, with every other recorded choice held fixed,
  leaves every public record byte-identical.
- The exact-null test (§7.2) is R2's analogue of code spec §10.3's enumerate-every-target test.

## 4. Commands

- `antenna pin create --channel-file PATH --key KEY [--profile PATH] [--pin-id ID]`: §2.1.
  Prints the pin id (`pin-<hash12>`). Exit 2 on a missing key, a profile file that cannot supply
  the required frozen fields, or a pin-id collision; writes nothing on failure.
- `antenna round new --pin PIN_ID [--questions N] [--hold-bits N] [--rate N] [--retry-limit N]`:
  §3.2. Prints the round id (same `YYYYMMDD-HHMMSS-xxxx` shape as a session id, same collision
  handling as code spec §21.3's `_allocate_session_id`, shared id namespace with measurement
  sessions so `antenna list` cannot collide the two). Checks pin compatibility (§2.2) and pin
  integrity (§2.5) before writing anything.
- `antenna round run <round-id> [--ui web|term] [--port N]`: runs the questions of an
  in-progress round, reusing `runner.py`'s single-threaded event loop and the hold machine
  unchanged; only the per-question partition/update logic and the two new record types are new.
  Supports the same additive-recovery-first behaviour as `session run` (code spec §21.6),
  extended to `r2_question`/`r2_hold`/`r2_aborted`/`r2_posterior_after`/`r2_round_end`.
- `antenna round report <round-id>`: prints the sealed target's rank history (one line per
  question: rank before, rank after), final rank, `log2(final share / starting share)`, and
  whether the round is `complete` or `incomplete` with its reason. Refuses (as `analyze` does)
  on a round needing recovery or failing verification.
- `antenna verify-log` gains the R2 record and lifecycle checks (§3.1, §3.4) for round ids,
  listed alongside measurement sessions; `antenna list` marks round ids with a `kind: "r2_round"`
  tag so they are never silently mixed into measurement-session pooled reports (code spec §21.8
  already restricts pooling to measurement sessions by record shape; this tag makes the
  separation visible in `list` output too).

Home (`/api/*`) is **not** extended for R2 in this draft: R2 ships CLI-only, same as
`calibrate` and `doctor` (code spec §22.3's "stay CLI-only" precedent). A later revision may add
a home surface under its own review.

## 5. Interruptions, aborts and retries

A question-hold aborts exactly as code spec §8 and §21.4–21.5 describe (early release, focus
loss, window close, timing fault); R2 reuses that machine unmodified, with `r2_aborted` instead
of `aborted`.

- **Per-question retry limit.** `retry_limit` (plan field, default 2, config-bounded 0–10) is
  the number of times a given question index may be re-shown after an abort of that question.
  An aborted question is re-asked with **the same partition, permutation and side coin** — the
  question is not re-drawn — so an abort cannot be used to dodge an unfavourable split; only the
  hold is retried. `r2_aborted.retry_of` records which `q_index` is being retried (null for a
  genuinely new question's own first attempt). The posterior is not updated by an aborted hold's
  partial bits (never scored, never fed to the decoder — code spec §8's rule, applying
  unchanged).
- **Exhausting the retry limit** on a question ends the round as `incomplete`, reason
  `retry_limit_exceeded`, at the question that exhausted it; no further questions are asked.
- **A round interrupted between questions** (process killed, window closed, `window_closed` /
  `source_error` style failure) that has at least one `r2_posterior_after` record but has not
  reached `questions_per_round` is `incomplete`, reason `interrupted`; `round run` resumes an
  `incomplete`-but-not-yet-reported round exactly as `session run` resumes a measurement session
  — additive recovery first (closing any open question with a crash-reason abort if it was mid
  hold), then continuing from the next unanswered question index up to `questions_per_round`,
  never re-asking an already-answered question. A round is only truly finished (eligible for
  `round report`'s terminal scoring) once it reaches `questions_per_round` successfully
  answered questions (outcome `complete`) or hits a hard stop (`retry_limit_exceeded`,
  `window_closed` with no further resume attempted, or an operator-issued `round stop`, all
  `incomplete`).
- **Scoring incomplete rounds is fixed before acquisition, per `docs/receiver-spec.md` §6**
  ("Score incomplete rounds under a rule fixed before acquisition"): an `incomplete` round's
  `r2_rank` is written with `final_rank` computed from whatever posterior the round reached at
  its last `r2_posterior_after` (i.e., rank under partial evidence, never treated as rank 1 or
  as missing), and `log2_share_ratio` computed the same way; the report prints this number
  labelled `"incomplete round, N/questions_per_round questions answered"` and it is **excluded**
  from any pooled mean-rank statistic (§7) unless a future pooling command explicitly opts in
  with a separately reviewed missingness rule — matching code spec §21.8's existing
  confirmatory/exploratory split, applied to R2.
- No partial bits from an aborted hold are ever scored or shown (code spec §8, unchanged); the
  front end never shows a running match count, posterior mass, or any score during a hold
  (code spec §21.5's "no bit values or running score are shown during a hold").

## 6. Repository and import additions

New modules, following the existing layout (code spec §4):

- `pin.py`: pin creation and loading/verification (§2). Reads channel files and, optionally, R1
  candidate files; never writes to the vault; never opens a session's vault.
- `round_protocol.py`: round plan/target/commitment, parallel to `protocol.py` but for the R2
  shape (§3.2–3.4). Writes the vault `r2_target` and the public `r2_plan`; like `protocol.py`,
  reads only file heads for checkpoints.
- `round_decode.py`: partition, side-coin, posterior update (§2.4, §3.3). Pure functions over
  public inputs (pin, prior posterior, bits) only; must not import `store.py`'s vault reader,
  `pin.py`'s loader output is passed in already-validated.
- `round_controller.py`: the trusted per-round state machine wrapping `engine.py`'s hold machine
  once per question (§3.1, §5); analogous to the role `engine.py` plus the session-level glue in
  `cli.py`/`runner.py` play for measurement sessions. May read the vault (to show the target to
  the person) and call `round_decode.py` (to update the posterior), but keeps those two reads
  separate: the target is read for display only and is never passed into `round_decode.py`'s
  functions, enforced by the metamorphic test (§3.3) rather than by import rules alone, since
  both live in trusted code that is allowed to read the vault.
- `verify_r2.py`: round-specific verification, reusing `canonical.py`/chain-level checks from
  `verify.py` and adding the `r2_*` schema and lifecycle checks of §3.1 and §3.4.

Import-rule extensions (code spec §4, test walks imports with `ast`):

- Only `round_controller.py`, `channel.py`, `analysis.py` and `verify_r2.py` may read vault
  contents among the new modules; `round_decode.py` and `pin.py` must not, directly or
  transitively.
- `pin.py` and `round_decode.py` must not import `llm.py`, `narrator.py`, `features.py`, or
  anything that opens a network connection: R2 has no language-model involvement (that is R3,
  `docs/receiver-spec.md` §7).

## 7. Acceptance and claims

Matching `RECEIVER-GOALS.md` item 3 and `docs/receiver-spec.md` §6:

1. **Rank and information gain are reported, never asserted as success.** Every `round report`
   prints the sealed target's final rank, `log2(final share / starting share)`, and the chance
   baseline mean rank `16.5`, with the exact per-round-size null distribution footnoted as in
   code spec §10.3 ("the rank is exactly uniform on 1..N").
2. **Comparing mean rank to 16.5 is valid only under the target-independent null** established
   by §3.3's metamorphic property; the report states this caveat verbatim on every pooled-rank
   summary, matching code spec §21.8's interpretation-caveat pattern.
3. **No single round, and no pooling of rounds from one pin, is treated as a demonstration of
   communication.** `RECEIVER-GOALS.md`: "Require independent word rounds and sham and
   baseline comparisons before claiming communication" — sham and baseline round types are out
   of this draft's scope (they need their own `condition` plumbing analogous to code spec §5's
   `sham`); R2 as specified here produces descriptive rank/information-gain numbers only.
4. **Rank eligibility for any pooled statistic** (a later addition, not built here) is: `round`
   status `complete` (§5), verified cleanly, same pin, same `questions_per_round`. Rounds using
   different pins are never pooled together without a separately stated model (parallel to
   code spec §21.8's "only across sessions with the same prior" rule for lean pooling).
5. **Do not infer word performance from hold accuracy.** Per-question ones-fraction and the
   final rank are reported as separate numbers; the report never claims a given question's bits
   were "right" or "wrong" (`docs/receiver-spec.md` §6: "adaptive questions change the task").

## 8. Tests

- **Pin:** creating a pin from a channel file copies `alpha`/`beta` verbatim (byte-for-byte
  against the channel file, no refit); an absent key refuses and writes nothing; a profile file
  missing `bits_per_half` or frozen `q_half` values refuses; `pin_hash` recomputed from the
  written file round-trips; a one-byte-flipped pin file is rejected at `round new` with
  `pin_corrupt` and no round is created.
- **No-promotion / no-transfer:** feeding an R2 round's session id to `channel.calibrate` and to
  the R1 fitting reader is skipped by the existing feedback/key-equality checks, unmodified; a
  property test runs ten R2 rounds against one pin and asserts the pin file, the cited channel
  file and the cited R1 candidate file are byte-identical before and after.
- **Channel compatibility:** a round whose `hold_bits` cannot reconcile with the pin's
  `bits_per_half` is refused before any write; mismatched `source`/`generation`/`channel` each
  refused with the specific field named; a `profile: "none"` pin accepts any `hold_bits`.
- **Exact null / metamorphic:** enumerate `target_index` 0–31 against one fixed recorded trace
  (bits, coins, permutations); every `r2_question`, `r2_hold` record is byte-identical across all
  32 values; only `r2_target` (vault) and the final `r2_rank` differ; ranks across the
  enumeration cover 1–32 exactly once for a fixed bit trace chosen to force a strict order (no
  ties), mean 16.5; 10,000 simulated rounds under `os_entropy`-equivalent `DeterministicSource`
  fair coins give a target rank statistically consistent with uniform.
- **Profile math:** `profile: "none"` reduces to code spec §10.1's whole-hold update,
  numerically identical to the existing speller math on the same bits; `profile:
  "r1_two_window"` with the known-answer fixture from `docs/receiver-spec.md` §5 (equal HI
  `1100` / LO `0011` counts) reproduces that fixture's tie/favour behaviour when fed through a
  pin instead of directly.
- **Interruptions and retries:** an abort below the retry limit re-asks the identical
  partition/coin/permutation and does not move the posterior; exhausting the retry limit ends
  the round `incomplete` with `retry_limit_exceeded` and no further question is shown; a
  process kill mid-question is recovered by `round run` exactly once (crash-reason abort, then
  resume at the next unanswered index); resuming a `complete` round is a no-op exit 0; an
  `incomplete` round's `r2_rank` is computed from its last posterior and excluded from a pooled
  mean-rank helper unless explicitly included.
- **Blindness:** the extended import-rule test passes; the metamorphic test above doubles as
  the vault-isolation proof for R2; a vault reader that raises outside `round_controller.py`'s
  target-display call and `verify_r2.py`'s recomputation proves no other R2 code path opens the
  vault.
- **Storage/verification:** `verify_r2.py` fails closed on: an `r2_question` with a partition
  that does not cover all 32 codebook indices exactly once; an `r2_hold`/`r2_aborted` with the
  code-spec §21.6 chain/shape violations already tested for measurement sessions; an `r2_rank`
  in the vault whose `target_index` does not match the sealed `r2_target`; a round missing
  `r2_round_end`. Additive recovery for R2 rounds is exercised the same way as code spec
  §21.10's recovery tests, simulated after every durable write.
- **CLI:** `antenna list` tags round ids distinctly from session ids and pooled measurement
  reports never include an R2 round id, even if given explicitly on the command line (exit 2,
  named mismatch).

## 9. Open items carried forward

- Sham and baseline round types for R2 (acceptance item 3, §7) are designed but not specified
  here; they need their own `condition` handling and their own review.
- A home-page surface for R2 (parallel to code spec §22) is deferred; R2 ships CLI-only.
- Whether a future R1 promotion rule can cite more than one frozen `q_half` pair (an ensemble)
  is out of scope; this pin format assumes exactly one frozen profile per pin.

**D3 is resolved by this document for the fields above; it is not closed as a code-spec open
decision until this draft itself clears review.**
