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
`antenna pin create --channel-file PATH --key KEY`, under the data lock. It
never changes after creation; a new round that wants different inputs creates a new pin. A pin
is:

```text
{
  "v": 1,
  "created_at": <UTC ISO>,
  "codebook_hash": sha256 of the canonical codebook list (docs/receiver-spec.md §3, same 32 words),
  "source": {"channel_file_path": str, "channel_file_hash": sha256_hex, "key": str, "generation": str},
  "q": {"alpha": int, "beta": int} | null,
  "profile": "none",
  "pin_hash": sha256_hex(canonical(pin without pin_hash))
}
```

- `source.key` must name one key present in the cited channel file's `keys` map
  (`channel.py:calibrate` output, code spec §21.8), **and that key must be qualified**: its
  `(channel, mode, feedback, source)` tuple must match `explicit|-|question|os_entropy` exactly
  (code spec §9), with its `generation` label carried verbatim into `source.generation`. A key
  that is not qualified in this exact shape — including any candidate-only `whole`/`early`/
  `late` Beta count staged by an unfinished R1 fit, which is never qualified regardless of its
  numbers — is refused at `pin create` time (exit 2), and nothing is written. `q.alpha`/`q.beta`
  are copied verbatim from that qualified key's posterior at pin-creation time: `alpha`, `beta`
  as stored in the channel file, never recomputed, and code spec §9's strength rule is applied
  to those actual channel-file counts (not to any candidate-only staged count) to decide whether
  `q` is non-neutral at all.
- `profile` is always `"none"` in this v1. There is no `--profile PATH` flag, no two-window
  decoding, and no `r1_two_window` profile value: an R1 candidate file is never cited by a pin,
  never read by `pin create`, and never influences `q`. **The default, and the only available
  pin, is the explicit neutral pin** — `source.key` qualification (above) is the sole path by
  which `q` can be non-neutral; absent a qualified key, `pin create` still succeeds but freezes
  `q = 1/2` and labels the round `"prior only"` throughout (§2.4). R1 activation (two-window
  profiles, `profile_params`, D2) is out of scope for this document and stays blocked until its
  own dedicated review returns GREEN; this document does not define that activation path.
- `pin_hash` is recorded in every R2 public record that uses the pin (§3), so a corrupted or
  substituted pin file is detectable without re-opening it.

`pin create` is read-only with respect to the vault and every session file; it only reads the
cited channel file, and writes the new pin file to
`data/pins/pin-<pin_hash[:12]>.json`. `pin create` takes the data lock like every command that
touches `data/`.

### 2.2 Channel compatibility (independent-channel rule)

A pin is **compatible** with an R2 round's plan only if all of the following match exactly
between the pin's source and the round's plan `settings`:

- `channel`: must be `"explicit"` (holistic is out of scope here, code spec §11).
- `source` (bit source name) and `generation` label, matching the cited channel key's own
  `<source>` component (code spec §9's key is `(channel, mode, feedback, source)`; R2 plans
  always use `mode: null`, `feedback: "question"`).

`antenna round new` (§4) checks compatibility before writing anything and refuses (exit 2,
nothing written) on a mismatch, naming the mismatched field. This is the "independent channel
compatibility" requirement of D3: a pin fit under one source/generation/feedback key must never
silently steer a round run under another. The pin's `source.key` and `source.generation` (§2.1)
are persisted unchanged into the round's own `r2_plan` record (§3.5) so this provenance survives
independently of the pin file.

### 2.3 No-promotion, no-transfer contract

This is the central rule the receiver-spec's D3 and the task constraint ("R1 never promotes, no
direct transfer to question feedback") require, stated exactly. **D2 (R1 activation) is not
resolved by this document and stays blocked**: R2 v1 has no `--profile PATH` flag, no
two-window decoding, and no code path that reads an R1 candidate file at all.

1. **R1 candidates are read-only inputs to a pin, never writable targets.** No R2 code path
   opens an R1 candidate file at all, for reading or writing — `pin.py` (§6) only ever reads a
   channel file's qualified keys (§2.1). `channel.py`, `analysis.py` and `pin.py` do not import
   anything that fits a two-window model from `feedback: "question"` data — there is no such
   fitting code, by construction, because:
2. **Question-feedback holds never enter any fit.** `channel.calibrate` and the R1 fitting
   reader (`docs/receiver-spec.md` §5) only ever read sessions whose plan
   `settings["feedback"] == "none"`. R2 plans are written with `settings["feedback"] ==
   "question"` (§3). An R1 fit or a channel calibration that encountered an R2 session would
   already be excluded by that equality check without any R2-specific code; R2 adds no new
   exception and no new code path that would let it through. A test (§8) asserts that an R2
   session id fed to `channel.calibrate` and to the R1 fitting reader is skipped with the
   existing "different feedback" / key-mismatch reasoning, unmodified.
3. **A pin is consumed, never updated.** The decoder in an R2 round (§4) loads a pin file,
   verifies `pin_hash`, and uses `q` exactly as stored for every question in
   that round and every other round that cites the same pin file. No R2 code opens a pin file
   for writing after `pin create`. Running ten rounds against the same pin produces ten
   independent reports and zero change to the pin or the cited channel file (byte-for-byte,
   asserted by test).
4. **Promotion of an R1 candidate into R2 is out of scope for this document and does not
   exist as a code path.** There is no command, flag, or pin field that cites an R1 candidate
   file. Defining that activation (D2) — including any replicated-gains bar, any two-window
   likelihood, and any new pin fields it would need — requires its own dedicated review and a
   revision of this document; until then R2 reads only qualified channel-file keys (§2.1).
5. **The explicit neutral pin is the default and, in this v1, the only kind of non-trivial pin
   content.** Every R2 round runs against a pin whose `q` is either the qualified key's frozen
   `alpha`/`beta` or `null` (frozen `q = 1/2`, §2.4) — there is no third option. This is what
   "default neutral, no R1 activation" means operationally.

### 2.4 Likelihood contract per profile

For a question splitting the codebook into HI-side set `A` and LO-side set `B`, after a hold
with ordered bits `b_0 … b_{n-1}`:

Use the single whole-hold tally exactly as code spec §10.1 (R2 v1 has only one profile, `"none"`;
§2.1, §2.3):
  `k` ones in `n` bits and frozen `q` = `pin.q.alpha / (pin.q.alpha + pin.q.beta)` rounded only
  for display (exact rational arithmetic as in `docs/receiver-spec.md` §3's weight update, using
  integers, never floats, consistent with code spec §14's no-float rule) —
  `L(HI) = q^k (1-q)^{n-k}`, `L(LO) = q^{n-k} (1-q)^k`. If `pin.q` is `null` (the cited channel
  key's label was `none`, code spec §9), freeze `q = 1/2` and every output of the round is
  additionally labelled `"prior only"` end to end (report, and the per-question trace), matching
  code spec §9's rule for the speller.

Two-window ("R1 two-window") decoding is not part of R2 v1 (§2.3 item 4) and has no entry
here; there is nothing to multiply or split, and no `profile_params` field exists to be missing.

### 2.5 Pin integrity at load

Before a round starts, `round new` (§4) recomputes `pin_hash` from the pin file's own bytes and
refuses (exit 2, nothing written) on mismatch, truncation, or a `v` it does not recognise. "A
corrupt pin stops the round rather than silently switching models" (`docs/receiver-spec.md` §6)
is enforced here: there is no fallback model, no default profile substituted for a bad one, and
no partial read of a pin file. Fatal pin errors are reported with a fixed code (`pin_corrupt`,
`pin_incompatible`, `pin_missing`), never with the pin's own byte contents.

`round run` and `round report` (§4) re-verify the pin: both recompute `pin_hash` from the pin
file on disk and additionally confirm it equals the `pin_hash` recorded in the round's own
`r2_plan` record, refusing (`pin_corrupt`/`pin_incompatible`, exit 2) rather than running or
reporting against a pin that has changed, or been swapped, since `round new`. Recovery (§5)
performs the same two checks before resuming any question.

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

Before acquisition starts (`round new`, §4), the round freezes and logs an independent
**scoring-only tie order**: a `secrets`-drawn permutation of the 32 codebook indices, stored in
`r2_plan.scoring_tie_order`, used *only* by `round report` (§3.4, §7) to break rank ties among
equal-mass words and never used by, or passed to, any question's partition logic. This is
distinct from each question's own per-question permutation below, which breaks ties inside that
question's HI/LO split, not in the final ranking.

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
coins, permutations) — including the neutral pin (`pin.q is null`) and a trace engineered to
produce exact posterior ties at the final question — and asserts the public `r2_question`
records — and hence every decoder input and output — are byte-identical across all 32 target
values. The **only** things that change when the target changes are the vault's `r2_target`,
the public `target_commitment` (§3.2, a hash *of* the target, expected to differ by design), and
everything the chain writes at and after the final rank: the `r2_rank` vault record and the
hash-chain entries written after it (never anything written before it). No `r2_question`,
`r2_hold`, `r2_aborted`, or `r2_posterior_after` record — i.e. nothing a decoder reads or writes
during the round — differs.

### 3.4 Exact scoring

`round report` computes the target's final rank by sorting the 32-word posterior by mass
descending, breaking any exact-mass tie using the frozen `scoring_tie_order` (§3.3) — never the
last question's per-question permutation, and never recomputed per report-run. The report
stores and displays the exact share ratio `32 × P(target)` as an exact rational (`{num, den}`,
never a float), and `log2(32 × P(target))` is computed from that exact rational **only for
display** (rounded to the nearest representable value at print time); the stored
`log2_share_ratio` field (§3.5) names the same `32 × P(target)` rational, not a pre-rounded
float.

### 3.5 Record schemas

Public log (`data/sessions/<round-id>.jsonl`), in addition to the generic chain fields (`v: 2`,
`type`, `session`, `seq`, `prev_hash`, `hash`, `at`):

| type | fields |
| --- | --- |
| `r2_plan` | `app_version`, `pin_hash`, `codebook_hash`, `source_key`, `source_generation` (§2.2), `questions_per_round`, `hold_bits`, `bits_per_second`, `max_lateness_ms`, `input_modes`, `retry_limit` (§5), `target_commitment`, `scoring_tie_order` (§3.3), `channel: "explicit"`, `feedback: "question"` |
| `r2_question` | `q_index` (0-based), `attempt_id` (§5; a fresh id per attempt, distinct from every retry of the same `q_index`), `permutation` (list of 32 ints, the question's word-order tiebreak), `side_coin` (`"HI"` or `"LO"`, which side the heavier-first-assigned group received), `partition` {`hi`: list of codebook indices, `lo`: list of codebook indices}, `posterior_before` (32 exact-rational masses as `{num: str, den: str}` pairs, decimal-string encoded big integers — never floats, code spec §14), `shown_at` |
| `r2_hold` | same shape as code spec §21.7's `hold` (`slot` renamed `q_index`, plus `attempt_id`, `ui`, `input`, `started_at`, `ended_at`, `n_bits`, `bits`, `offsets_us`, `max_lateness_us`, `source`, `generation`) |
| `r2_aborted` | same shape as code spec §21.7's `aborted`, `q_index` instead of `slot`, plus `attempt_id` and `retry_of` (null, or the `q_index` this is a retry of; see §5) |
| `r2_posterior_after` | `q_index`, `attempt_id`, `posterior_after` (same encoding as `posterior_before`), computed by the trusted controller immediately after sealing the hold, from the partition and bits alone — never from the vault |
| `r2_round_end` | `outcome` (`"complete"` or `"incomplete"`), `questions_asked`, `retries_used`, `completed_count`, `aborted_count` (§5), `reason` (null, or an abort/limit reason from §5) |

Vault (`data/vault/<round-id>.jsonl`):

| type | fields |
| --- | --- |
| `r2_target` | `nonce`, `target_index` |
| `r2_rank` | written only at round end, after the terminal `r2_round_end` checkpoint (§5): `target_index` (copied for `verify-log`'s recomputation, same pattern as code spec §21.7's `score`), `final_rank` (1–32, always present — §5's incomplete-scoring rule computes a rank from whatever posterior the round reached, never null), `share_ratio` (`32 × P(target)` as `{num, den}` exact rational, §3.4), `log2_share_ratio` (display-only `log2` of `share_ratio`, §3.4) |

No public record ever carries `posterior_before`/`posterior_after` restricted to the target's
own mass alone in a way that would let a reader single it out faster than recomputing the whole
32-word vector; this matches the existing rule that public logs carry full distributions, never
derived "the target did X" statements (code spec §13).

### 3.6 Blindness enforcement, extended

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

- `antenna pin create --channel-file PATH --key KEY [--pin-id ID]`: §2.1.
  Prints the pin id (`pin-<hash12>`). Exit 2 on a missing or unqualified key (§2.1) or a
  pin-id collision; writes nothing on failure.
- `antenna round new --pin PIN_ID [--questions N] [--hold-bits N] [--rate N] [--retry-limit N]`:
  §3.2. Prints the round id (same `YYYYMMDD-HHMMSS-xxxx` shape as a session id, same collision
  handling as code spec §21.3's `_allocate_session_id`, shared id namespace with measurement
  sessions so `antenna list` cannot collide the two). Checks pin compatibility (§2.2) and pin
  integrity (§2.5) before writing anything.
- `antenna round run <round-id> [--ui web|term] [--port N]`: runs the questions of an
  in-progress round, reusing `runner.py`'s single-threaded event loop and the hold machine
  unchanged; only the per-question partition/update logic and the two new record types are new.
  Re-verifies the pin against the round's own `r2_plan.pin_hash` before running or resuming any
  question (§2.5). Supports the same additive-recovery-first behaviour as `session run` (code
  spec §21.6), extended to `r2_question`/`r2_hold`/`r2_aborted`/`r2_posterior_after`/
  `r2_round_end`, per the recovery and replay rules of §5.
- `antenna round report <round-id>`: re-verifies the pin (§2.5) first; prints the sealed target's
  rank history (one line per question: rank before, rank after), final rank, the exact share
  ratio `32 × P(target)` and its display `log2` (§3.4), and whether the round is `complete` or
  `incomplete` with its reason and its `completed_count`/`aborted_count`. Refuses (as `analyze`
  does) on a round needing recovery or failing verification, and on a round whose terminal
  `r2_round_end`/checkpoint is missing (§5).
- `antenna verify-log` gains the R2 record and lifecycle checks (§3.1, §3.5) for round ids,
  listed alongside measurement sessions; `antenna list` marks round ids with a `kind: "r2_round"`
  tag so they are never silently mixed into measurement-session pooled reports (code spec §21.8
  already restricts pooling to measurement sessions by record shape; this tag makes the
  separation visible in `list` output too).

Home (`/api/*`) is **not** extended for R2 in this draft: R2 ships CLI-only, same as
`calibrate` and `doctor` (code spec §22.3's "stay CLI-only" precedent). A later revision may add
a home surface under its own review.

## 5. Interruptions, aborts, retries, and replay

A question-hold aborts exactly as code spec §8 and §21.4–21.5 describe (early release, focus
loss, window close, timing fault); R2 reuses that machine unmodified, with `r2_aborted` instead
of `aborted`.

- **Per-question retry limit and attempt IDs.** `retry_limit` (plan field, default 2,
  config-bounded 0–10) is the number of times a given question index may be re-shown after an
  abort of that question. An aborted question is re-asked with **the same partition,
  permutation and side coin** — the question is not re-drawn — so an abort cannot be used to
  dodge an unfavourable split; only the hold is retried. Every attempt at a question — the
  first attempt and each retry — gets its own `attempt_id` (a monotonically increasing integer
  per `q_index`, logged on `r2_question`/`r2_hold`/`r2_aborted`/`r2_posterior_after`, §3.5);
  `r2_aborted.retry_of` records which `q_index` is being retried (null for a genuinely new
  question's own first attempt). The posterior is not updated by an aborted hold's partial bits
  (never scored, never fed to the decoder — code spec §8's rule, applying unchanged).
- **Exhausting the retry limit** on a question ends the round as `incomplete`, reason
  `retry_limit_exceeded`, at the question that exhausted it; no further questions are asked.
- **Durable write order and idempotent recovery.** Each unit of work durably writes in this
  fixed order, with a checkpoint (code spec §21.6) after every step, so recovery can always
  tell exactly where it stopped: (1) round creation — vault `r2_target` before public `r2_plan`
  before the creation checkpoint; (2) each attempt — `r2_question` (shown) before the hold opens,
  then exactly one of `r2_hold` or `r2_aborted` (sealed) before `r2_posterior_after` (only after
  `r2_hold`), each followed by a checkpoint; (3) finalization — `r2_round_end` before the vault
  `r2_rank`, each followed by a checkpoint (§3.5). Recovery replays forward from the last
  checkpoint and is idempotent: re-running recovery against an already-recovered round is a
  no-op, matching code spec §21.6/§21.10's existing recovery contract, extended verbatim to the
  R2 record types.
- **Replay is from uniform weights, never from a stored posterior.** Recovery, `verify-log`, and
  `round report` never trust a logged `posterior_before`/`posterior_after` as ground truth on
  its own: each recomputes the full posterior sequence by replaying from the uniform prior
  using only the recorded coins, permutations, and accepted bits (never an aborted attempt's
  partial bits) for every attempt that reached `r2_posterior_after`, in `attempt_id` order per
  `q_index`. A recomputed partition, posterior, or final rank that disagrees with the logged
  record is a verification failure (`verify-log` fails closed); nothing silently trusts the
  stored value over the replay.
- **Single-fault recovery rules.** A sealed hold (`r2_hold` present) that is missing its
  `r2_posterior_after` is replayed exactly once by the next `round run`/recovery pass — the
  posterior is recomputed from that hold's own bits and partition and the missing record is
  written, never re-sealing or re-asking the hold. A shown question (`r2_question` present)
  that is missing any terminal record for its attempt (`r2_hold` or `r2_aborted`) is closed by
  exactly one crash-reason abort (`r2_aborted` with `retry_of` left as originally recorded,
  reason `process_crash`) on the next recovery pass — never left open, never silently resumed
  as if nothing happened. Both rules consume the fault once; a round that faults identically a
  second time after recovery already applied its one-time fix is a hard verification failure,
  not a second silent repair.
- **A round interrupted between questions** (process killed, window closed, `window_closed` /
  `source_error` style failure) that has at least one `r2_posterior_after` record but has not
  reached `questions_per_round` is `incomplete`, reason `interrupted`; it stays **resumable**
  under the single-fault recovery rules above until an operator issues an explicit `round stop`
  or the retry limit is exhausted — there is no other path to a terminal state. `round run`
  resumes such a round exactly as `session run` resumes a measurement session — additive
  recovery first, then continuing from the next unanswered question index up to
  `questions_per_round`, never re-asking an already-answered question. **A terminal round
  (`complete`, or `incomplete` with its `r2_round_end` written) is immutable**: `round run`
  on a terminal round is a no-op exit 0, and no command appends, rewrites, or removes any record
  of a terminal round. A round is terminal only once code commits a checkpoint sitting after
  both `r2_round_end` and, when the round is being scored, `r2_rank` (§3.5) — `round report`
  checks for that sealed checkpoint and refuses (needs-recovery) if it is absent, so a report is
  never printed from a state recovery could still revise.
- **Scoring incomplete rounds is fixed before acquisition, per `docs/receiver-spec.md` §6**
  (\"Score incomplete rounds under a rule fixed before acquisition\"): an `incomplete` round's
  `r2_rank` is written with `final_rank` computed from whatever posterior the round reached at
  its last `r2_posterior_after` (i.e., rank under partial evidence, never treated as rank 1 or
  as missing) — a question with **zero accepted holds** (every attempt aborted, retry limit
  exhausted on the first question) is scored from the uniform prior alone, same as any other
  partial-evidence state, never excluded from having *a* rank. `share_ratio`/`log2_share_ratio`
  are computed the same way (§3.4); the report prints this number labelled `"incomplete round,
  N/questions_per_round questions answered"` together with `completed_count`/`aborted_count`
  (§3.5), and the rank is **excluded** from any pooled mean-rank statistic (§7) unless a future
  pooling command explicitly opts in with a separately reviewed missingness rule — matching code
  spec §21.8's existing confirmatory/exploratory split, applied to R2. Complete-case ranks
  (pooling only `complete` rounds) are descriptive only, never a causal or unbiased estimate,
  unless both (a) stopping/inclusion (which rounds become `complete` vs. `incomplete`) and (b)
  decoding (the partition/likelihood math, §2.4) are target-independent — which §3.3's
  metamorphic property establishes for decoding, but which stopping is only target-independent
  if interruption causes (process kill, window close, timing fault) are themselves unrelated to
  the sealed target; this document asserts the latter only in that trivial interruptions carry
  no information about `target_index` (they are decided before any read of the vault, §3.2), and
  that caveat is restated in `round report`'s pooled-rank output, matching §7 item 2.
- No partial bits from an aborted hold are ever scored or shown (code spec §8, unchanged); the
  front end never shows a running match count, posterior mass, or any score during a hold
  (code spec §21.5's "no bit values or running score are shown during a hold").

## 6. Repository and import additions

New modules, following the existing layout (code spec §4):

- `pin.py`: pin creation and loading/verification (§2). Reads a cited channel file's qualified
  keys only (§2.1); never reads an R1 candidate file; never writes to the vault; never opens a
  session's vault.
- `round_protocol.py`: round plan/target/commitment, parallel to `protocol.py` but for the R2
  shape (§3.2–3.5). Writes the vault `r2_target` and the public `r2_plan`; like `protocol.py`,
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
  `verify.py` and adding the `r2_*` schema and lifecycle checks of §3.1 and §3.5, and the replay
  checks of §5.

Import-rule extensions (code spec §4, test walks imports with `ast`):

- Only `round_controller.py`, `channel.py`, `analysis.py` and `verify_r2.py` may read vault
  contents among the new modules; `round_decode.py` and `pin.py` must not, directly or
  transitively.
- `pin.py` and `round_decode.py` must not import `llm.py`, `narrator.py`, `features.py`, or
  anything that opens a network connection: R2 has no language-model involvement (that is R3,
  `docs/receiver-spec.md` §7).

### 6.1 Reader integration with existing measurement/R1 code

R2 sessions and measurement/R1 sessions share one id namespace and one `data/sessions/`
directory (§4), so every reader that walks that directory must dispatch correctly:

- **R2 dispatch is explicit and comes first.** Any code path that lists or opens session files
  for measurement purposes (`channel.calibrate`, the R1 fitting reader
  (`docs/receiver-spec.md` §5), and any future pooling/report command) checks a session's
  `kind` (§4's `antenna list` tag, derived from the first record's `type` being `r2_plan` vs.
  `plan`) **before** attempting legacy measurement-session parsing, and skips R2 sessions
  immediately on that check — never by falling through into a measurement-shaped parse that
  happens to fail or happens to partially succeed on `r2_*` records.
- **`channel.calibrate` requires an explicit `feedback == "none"` guard**, not just a key
  mismatch that happens to exclude other values: a session whose plan `settings["feedback"]` is
  `"question"` (every R2 round, §3.5) or anything other than `"none"` is excluded by an explicit
  equality check, named and tested on its own (§8), independent of whatever key-matching logic
  also happens to exclude it. The same explicit guard applies to the R1 fitting reader.
- **An R1 refresh must not withhold its entire output on one unknown record shape.** Encountering
  an R2 session (`r2_plan`/`r2_question`/... record types) or any other record shape it does not
  recognise, the R1 fitting reader skips that one session — logging why — and continues
  refreshing from every other session it can read; it never aborts the whole refresh, and never
  silently returns a stale or empty result because of one unrecognised session.
- **Tests required (§8):** a clean R2 round present alongside ordinary measurement sessions
  leaves `channel.calibrate` and an R1 refresh producing byte-identical output to the same
  refresh run without the R2 round; `verify-log`/`verify_r2.py` verifies an R2 round strictly
  under its own `r2_*` schema (§3.5) and never attempts the generic `plan`/`shown`/`hold` schema
  against it.
- **Question-feedback measurement reporting.** Code spec §10.3 requires a separate reporting
  path for `feedback: "question"` holds (distinct from the no-feedback speller reporting it
  already defines). `round report` (§4) *is* that separate reporting path for R2: it reports
  rank and information gain only (§7), never a no-feedback-style "ones fraction vs. neutral"
  comparison, and it is never merged into, or read by, the no-feedback measurement report. This
  document treats that as satisfying code spec §10.3's requirement rather than amending it; a
  future revision that wants a different shape for question-feedback reporting must amend code
  spec §10.3 explicitly rather than let R2's report drift from it silently.

## 7. Acceptance and claims

Matching `RECEIVER-GOALS.md` item 3 and `docs/receiver-spec.md` §6:

1. **Rank and information gain are reported, never asserted as success.** Every `round report`
   prints the sealed target's final rank, the exact share ratio `32 × P(target)` and its display
   `log2` (§3.4), and the chance baseline mean rank `16.5`, with the exact per-round-size null
   distribution footnoted as in code spec §10.3 ("the rank is exactly uniform on 1..N").
2. **Comparing mean rank to 16.5 is valid only under the target-independent null** established
   by §3.3's metamorphic property for decoding and, for stopping/inclusion, by §5's
   complete-case caveat; the report states both caveats verbatim on every pooled-rank summary,
   matching code spec §21.8's interpretation-caveat pattern.
3. **No single round, and no pooling of rounds from one pin, is treated as a demonstration of
   communication.** `RECEIVER-GOALS.md`: "Require independent word rounds and sham and
   baseline comparisons before claiming communication" — sham and baseline round types are out
   of this draft's scope (they need their own `condition` plumbing analogous to code spec §5's
   `sham`); R2 as specified here produces descriptive rank/information-gain numbers only.
4. **Rank eligibility for any pooled statistic** (a later addition, not built here) is: `round`
   status `complete` (§5), verified cleanly, same pin, same `questions_per_round`. Rounds using
   different pins are never pooled together without a separately stated model (parallel to
   code spec §21.8's "only across sessions with the same prior" rule for lean pooling).
   Complete-case pooling is descriptive only under §5's stopping/decoding caveat.
5. **Do not infer word performance from hold accuracy.** Per-question ones-fraction and the
   final rank are reported as separate numbers; the report never claims a given question's bits
   were "right" or "wrong" (`docs/receiver-spec.md` §6: "adaptive questions change the task").

## 8. Tests

- **Pin:** creating a pin from a channel file copies `alpha`/`beta` verbatim (byte-for-byte
  against the channel file, no refit) only for a qualified `explicit|-|question|os_entropy` key
  (§2.1); an absent or unqualified key (including a candidate-only staged `whole`/`early`/`late`
  count) refuses and writes nothing; `pin_hash` recomputed from the written file round-trips; a
  one-byte-flipped pin file is rejected at `round new` with `pin_corrupt` and no round is
  created; `pin create` never opens an R1 candidate file (assert via a vault/file-open monitor
  that no such path is touched).
- **No-promotion / no-transfer:** feeding an R2 round's session id to `channel.calibrate` and to
  the R1 fitting reader is skipped by the explicit `feedback == "none"` guard (§6.1), tested on
  its own independent of key-matching; a property test runs ten R2 rounds against one pin and
  asserts the pin file and the cited channel file are byte-identical before and after; no test
  exercises `--profile` or `r1_two_window` because neither exists in this draft.
- **Channel compatibility:** mismatched `source`/`generation`/`channel` each refused with the
  specific field named before any write; an unqualified key refuses at `pin create`, never at
  `round new`; a neutral (`q: null`) pin accepts any `hold_bits`.
- **Exact null / metamorphic:** enumerate `target_index` 0–31 against one fixed recorded trace
  (bits, coins, permutations), including one trace run under a neutral pin and one trace
  engineered to force an exact posterior tie at the final question (resolved by
  `scoring_tie_order`, §3.3); every `r2_question`, `r2_hold` record is byte-identical across all
  32 values; only `r2_target` (vault), `target_commitment`, and everything at/after the final
  `r2_rank` differ; ranks across the enumeration cover 1–32 exactly once for the no-tie trace,
  mean 16.5; 10,000 simulated rounds under `os_entropy`-equivalent `DeterministicSource` fair
  coins give a target rank statistically consistent with uniform.
- **Profile math:** the single `"none"`-profile tally reduces to code spec §10.1's whole-hold
  update, numerically identical to the existing speller math on the same bits; neutral `q = 1/2`
  labels every output `"prior only"` end to end.
- **Replay and interruptions:** replaying a complete round from uniform weights using only its
  recorded coins/permutations/accepted bits reproduces every logged posterior and the final
  rank exactly, for both the no-tie and tied fixtures; `round run`/`round report` refuse
  (`pin_corrupt`/`pin_incompatible`) if the pin on disk no longer matches the round's own
  `r2_plan.pin_hash`; an abort below the retry limit re-asks the identical
  partition/coin/permutation under a new `attempt_id` and does not move the posterior;
  exhausting the retry limit ends the round `incomplete` with `retry_limit_exceeded` and no
  further question is shown; a sealed hold missing `r2_posterior_after` is replayed exactly once
  by the next `round run`; a shown question missing its terminal record gets exactly one
  crash-reason abort on the next recovery pass, and a second identical fault after that fails
  verification rather than repairing silently; resuming a `complete` round is a no-op exit 0;
  `round run` on a terminal round makes no new write (byte-identical log before/after); a round
  with zero accepted holds (every attempt on the first question aborted to the retry limit) is
  scored from the uniform prior and reports `completed_count: 0`; an `incomplete` round's
  `r2_rank` is excluded from a pooled mean-rank helper unless explicitly included.
- **Blindness:** the extended import-rule test passes; the metamorphic test above doubles as
  the vault-isolation proof for R2; a vault reader that raises outside `round_controller.py`'s
  target-display call and `verify_r2.py`'s recomputation proves no other R2 code path opens the
  vault.
- **Reader integration (§6.1):** a clean R2 round present alongside ordinary measurement
  sessions leaves `channel.calibrate` output and an R1 refresh's output byte-identical to the
  same operations run without the R2 round present; the R1 fitting reader given a directory
  containing one R2 session and several valid measurement sessions still refreshes from all the
  valid sessions (does not withhold its entire output); `antenna list` dispatches on `kind`
  before any measurement-shaped parse is attempted.
- **Storage/verification:** `verify_r2.py` fails closed on: an `r2_question` with a partition
  that does not cover all 32 codebook indices exactly once; an `r2_hold`/`r2_aborted` with the
  code-spec §21.6 chain/shape violations already tested for measurement sessions; an `r2_rank`
  in the vault whose `target_index` does not match the sealed `r2_target`; a round missing
  `r2_round_end`; a recomputed-by-replay posterior or rank that disagrees with the logged one.
  Additive recovery for R2 rounds is exercised the same way as code spec §21.10's recovery
  tests, simulated after every durable write in the order of §5.
- **CLI:** `antenna list` tags round ids distinctly from session ids and pooled measurement
  reports never include an R2 round id, even if given explicitly on the command line (exit 2,
  named mismatch).

## 9. Open items carried forward

- Sham and baseline round types for R2 (acceptance item 3, §7) are designed but not specified
  here; they need their own `condition` handling and their own review.
- A home-page surface for R2 (parallel to code spec §22) is deferred; R2 ships CLI-only.
- R1 activation (two-window profiles, `--profile PATH`, D2) is out of scope for this document
  (§2.3 item 4) and remains blocked pending its own dedicated review; any future pin format
  change to support it, including whether it could cite more than one frozen parameter set, is
  undecided and not assumed by this document's pin schema (§2.1).

**D3 is resolved by this document for the fields above; it is not closed as a code-spec open
decision until this draft itself clears review. D2 (R1 activation) is not addressed or resolved
by this document and stays blocked.**
