# Antenna receiver · from a hold to a word

**Draft v3 · 2026-12-12 · R0 and offline R1 spec cleared; R2 and R3 do not ship here**

[Review 18](reviews/codex-review-18.md) governs simulation. The [R1 learning contract](receiver-learning.md) governs §5 where more specific, including automatic refresh, pin checks and the seven-day development schedule ([review 20](reviews/codex-review-20.md)).

Why: [Receiver goals](../RECEIVER-GOALS.md). Depends on the [code spec](psychic-antenna-code-spec.md) §§9–10, 12–14, 18, 21–24. That spec governs existing data, release order and blindness. Only the standalone simulation comes forward; §18 still governs measured work. No build before a GREEN spec review.

## 1. Scope and sequence

| Step | Effort | What someone can do | Boundary |
|---|---|---|---|
| R0 | Small | Try a simulated word round from Home without a history or model | Only proposed first build; §§2–4 |
| R1 | Medium | Compare a personal decoder with counting bits on later days | Offline only, no promotion; §5 |
| R2 | Medium | Sit a blind round with real bits and review the result | Separate protocol review; §6 |
| R3 | Larger | Spell using a local language model | Separate review; §7 |

A **hold** is one sustained press. A **question** divides the entire vocabulary (the codebook) into HI and LO. A **round** repeats questions about one word. The **prior** is the starting distribution over words; the **posterior** is the distribution after applying evidence. Neither is a measured success rate.

## 2. R0 · what the person sees

From Home, select **Try receiver · simulated**. Keep this banner on every screen, including replay: “Simulation · the computer knows the word and adds the signal. Your hold starts the clock. This does not measure your ability.” No real source selector. No personal results. No model server.

1. Choose Planted, Reversed or Neutral. Start fixes the preset and draws one uniform word. Show it above two labelled lists. All words are plain text, never buttons. Keep each list alphabetic for scanning. The user finds the word and holds one shared control (pointer or Space), regardless of side.
2. Show question number and elapsed time only. Capture the initiating pointer or track Space on the focused hold control (prevent default). Ignore repeats and unrelated inputs. Set a monotonic deadline at press time plus `hold_ms`. The timer marks the hold ready for release. Commit exactly once on the owning release at or after the deadline using the difference between event timestamps, even if the timer fires late. A timer cannot draw bits: an earlier release may still be queued. Early release, blur, hidden page, pointer cancellation or lost capture cancels a pending attempt without consuming randomness; require a fresh press on the identical question. Invalidate stale callbacks on cancellation, Stop, restart and navigation. Stop, reload or `pagehide` discards the round. Back/Forward cache restoration starts at preset selection.
3. After ten completed holds (50 seconds of pressing), show the assigned word, its starting and ending shares, and the ranked list. Allow stepping back through each split and the word's before/after shares. Group equal exact weights alphabetically under their shared display rank (one plus the number of strictly heavier words). Never show the scoring tie-break order or name a unique winner on a tied maximum. When all weights are equal show “No preference · all 32 words are tied” instead of a top guess. Never describe a simulated result as the user's ability.

## 3. R0 · fixed settings and data flow

Serve self-contained `src/antenna/web/receiver.html` at token-free loopback `GET /receiver` after Home’s Host and empty-body checks, outside worker dispatch and session reservation. Set `Cache-Control: no-store` and CSP including `connect-src 'none'`. Use a static Home link opening a separate tab with `rel="noopener noreferrer"`; leave it available during busy and checkpoint-banner states without disturbing either. Use a pure in-memory browser decoder. No session endpoints, storage, network inference, analytics, or writes to Progress, calibration, Train or the vault. The demo is not a measured session. Keep `src/antenna/sources.py`'s test-only `SimulatedSenderSource` out of real acquisition. Do not make a synthetic source selectable there.

| Setting | Type / allowed values | Default |
|---|---|---|
| `preset` | enum: planted, reversed, neutral | planted |
| `q` (probability a generated bit matches the required side; also decoder assumption) | derived rational: planted 3/5, reversed 2/5, neutral 1/2 | fixed by preset |
| `questions`, `hold_ms`, `bits_per_hold` | fixed positive integers | 10, 5000, 100 |
| `codebook` | fixed ordered list of 32 distinct lower-case strings | below, in reading order |

```text
apple  bell   bird   boat   candle cloud  door   drum
fern   fire   glass  hill   key    kite   leaf   moon
ocean  pearl  pine   rain   river  shell  snow   star
stone  sun    tide   tower  tree   wave   wind   wolf
```

Before the first question draw an independent final tie order, and a permutation and side coin per question. Use unbiased draws from browser cryptographic randomness; fixtures inject recorded choices. Retain only per-question permutations and coins, codebook version, preset and accepted bit strings in the replay trace. Keep the final tie order in the scorer fixture alone. Keep target and scoring separate from that decoder trace. Fail closed on missing randomness, malformed inputs or an incompatible replay: discard the round, show “Simulation unavailable” and offer Home. Never substitute real bits from a sitting.

```text
weights = 1 for each word                         # uniform prior
for each question:
    sort by decreasing weight, then position in this question's permutation
    put each word on the lighter side by total weight (first side on equality)
    label first side HI on heads, LO otherwise
    on completed hold, simulator only:
        side = 1 if target in HI else 0
        for each of 100 bits: draw an independent uniform integer u in [0,b)
                              emit side if u < a else 1-side
    decoder only: update(weights, partition, bits, q)
    save trace for replay
```

For `q=a/b`, let `k` be the ones count and `n` the bit count. Multiply each HI weight by `a^k (b-a)^(n-k)` and each LO weight by `a^(n-k) (b-a)^k`. Use exact integers (BigInt); the common denominator cancels. Divide by total weight only for display, using scaled integer division before converting to a screen number. Never feed rounded shares back into partitioning. Rank descending, breaking exact ties by the final order for scoring only. The decoder cannot accept the target, side answer, input events, timing or match counts. For replay, recompute the partitions from the saved choices and bits, never regenerate bits from the target.

## 4. R0 · acceptance before release

- Enumerate all targets with a fixed, non-neutral replay. Decoder inputs, splits and weights must remain identical. Only scoring changes; ranks cover 1–32 exactly once, mean 16.5. This checks isolation, not model quality.
- Neutral leaves weights unchanged for every trace. Complementing every bit and changing `q` to `1-q` must give identical weights and questions under the same choices. With a HI majority, planted favours HI and reversed favours LO.
- In a deterministic strong fixture, supply all matching bits for planted and all opposing bits for reversed, using the target's current side each time. Every target must finish alone at the top in both fixtures. Also run the actual simulator over fixed independent draws, asserting a match at `a−1` and a mismatch at `a` for every preset, and identical splits and exact weights at every replay step; do not require every noisy round to win.
- Exercise a full round by keyboard and pointer, including abort, long press, lost focus, restart and replay. Check release just before and exactly at deadline with a delayed callback, lost capture, and Back after leaving mid-round. Verify the persistent banner, no API calls or browser storage access by the demo, and an unchanged disposable data directory. Check launcher availability in busy and checkpoint states, rejected invalid Host and GET bodies, and CSP. Test offline with loopback from a freshly built and installed wheel and check existing cross-platform CI per §18.

## 5. R1 · learn a time pattern without teaching the answer

`src/antenna/channel.py:calibrate` verifies sessions, checks completion before a UTC cutoff and prior compatibility, then groups matches by key. It does not select a single blind cohort or preserve bit order in its aggregate. R1 needs a new trusted reader using `verify_session` and `analysis.load_session`. Leave existing channel files unchanged.

Require `SessionData.label()[0] == "confirmatory"` (also excludes truncation repairs), `key == "explicit|-|none|os_entropy"`, and separate equality checks on `prior` and `plan["settings"]["hold_bits"]`. Accept only the current measured plan format. Check `slots[slot]["condition"] == "target"` and `declared(slot)` in {0, 1}. The new report must count `SessionData.aborted` by arm, with baselines separate, and give a reason for each excluded session. Never read the training directory.

For this candidate, require completed blind measured sessions with random assignment, no feedback, no peeks, no verification errors or recovery needs, the same channel key, prior and fixed bit length (at least two). Use only completed target holds with an assignment; report aborted slots and all exclusions. Exclude baseline, Train, simulation, delayed feedback and receiver rounds. No eligible data or either direction absent: “Not enough blind holds”, no fit.

R1 tests only the simplest within-hold pattern. Runs, gaps and neighbouring-bit effects need separate evaluation. Split each hold after `floor(n/2)` bits. For each half independently count matches to the assigned direction across fitting holds. With the plan's Beta prior `(a,b)`, freeze `q_half=(a+matches)/(a+b+bits_in_half)`. Fit a single whole-hold tally on exactly the same rows. At prediction time use only the ordered bits and frozen parameters. Multiply the two halves' likelihood ratios from §3; with equal prior odds return `P(HI)=ratio/(1+ratio)`. Never give the predictor labels, row IDs, timestamps, notes, offsets or stopping metadata. Keep fit and scoring on the trusted side of the vault boundary.

**Test that order matters:** fit on equal numbers of HI `1100` and LO `0011` with a symmetric prior. The tally must tie; the two-window model must favour HI for `1100` and LO for `0011` on fresh fixtures. A chronological split between sessions is a separate safeguard, not the definition of early and late.

Freeze the candidate, fit-session heads, cutoff, key, recipe and evaluation schedule before collecting evaluation days. No session or UTC day may straddle fit and evaluation. Score both predictors and constant 0.5 on identical later holds using negative log probability of the true side, averaged within day then equally across days. Keep the existing §9 measurement analysis separate. No later days means “Not tested yet”. Report every scheduled day and missingness; no silent replacement. Development days cannot double as final confirmation.

A new local candidate may run beside its predecessor, never replace it in R1. Later promotion requires replicated gains over neutral, tally and incumbent on untouched days under a separately reviewed decision rule. A narrow calibration interval alone is insufficient. Retain the old version and allow disabling personalisation. No raw logs to an LLM.

## 6. R2 · real word rounds

Use §10.3 sealed random targets, precommitted codebook hash, independent logged random choices, §13 vault isolation and §14 canonical records. The simulated sender must be unreachable. The controller shows the target privately; the decoder sees only public partitions, fixed-length bits and frozen parameters. Changing the sealed target with trace fixed cannot affect decoder inputs or outputs. A missing or unqualified profile contributes likelihood ratio 1; never turn a random tie break into a prediction. A corrupt pin stops the round rather than silently switching models.

Report sealed target rank and `log2(final share / starting share)` after completion. Compare mean rank to 16.5 only under the target-independent null assumptions in §10.3. Score incomplete rounds under a rule fixed before acquisition. Do not infer word performance from hold accuracy: adaptive questions change the task. Require independent word rounds and sham and baseline comparisons before claiming communication.

## 7. R3 · language prior

Follow §§10.4 and 12. The local model receives committed text only, never the intended message. Pin model, template and alphabet mapping. Record the next-character prior before applying stream evidence. Compare prior-only and updated probability for the sealed character at the same prefix. Label this a conditional comparison, not a second independent sentence. If the model fails, stop language mode and offer a separate word round. No silent cloud fallback. Neural sequence models, LLM fine-tuning and holistic reception are outside this draft.

## 8. Open decisions

- **D1 · cleared by review 18:** standalone simulation only. Measured work stays in §18 order.
- **D2 · blocks R1 promotion:** define minimum useful improvement, uncertainty across days, repeated comparisons, missingness and replication schedule. Until then keep candidate results descriptive.
- **D3 · cleared for neutral R2:** [round protocol](receiver-real.md), [review 25](reviews/codex-review-25.md). Isolated logs and no transfer from no-feedback holds. Non-neutral pins require separate qualification.
- **D4 · deferred until R3:** pin the local runtime and compare free spelling with sealed text before considering fine-tuning.
