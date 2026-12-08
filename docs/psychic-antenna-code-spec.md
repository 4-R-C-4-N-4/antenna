# Psychic antenna: code specification

Status: draft v3 (first approach), ready to implement Phase 0
Goals: [`GOALS.md`](../GOALS.md) (why, hypotheses, success criteria)
Background: *Psychic Antenna Survey and Architecture*
(`psychic-antenna-survey.pdf`). The survey's phase numbering predates this
spec; where they differ, this spec wins.

## 1. Purpose

Build a local, cross-platform application in which a continuously firing
random source is an "antenna", a press-and-hold is the act of willing, and
a blind decoder backed by a local LLM tries to recover what the user is
willing from the random bits alone.

Two uses share one primitive, the **hold**:

- **Measurement.** The user declares HI or LO (or baseline), holds, and the
  sampled bits are scored against the declaration. This calibrates the
  user's personal channel.
- **Speller.** The user holds a sealed message in mind. The system shows a
  question that splits its belief over messages into two halves; the user
  wills the half containing their message; the decoder, which never sees
  that declaration, updates from the bits and asks again.

Every speller hold is also a labelled measurement trial. The design goal
is that a null result stays visible: with no signal the speller's belief
does not move, the strength label reads `none`, and the logs prove it.

## 2. Design decisions

1. **Python first, not Rust.** Nothing is compute-bound; bits arrive at
   human speed and the LLM is the slow part. Python 3.12, standard library
   first, runs on Windows, macOS and Linux with no build chain. Revisit
   packaging (frozen app or single binary) only after Phase 2.
2. **One action.** The user only ever wills one bit per hold (explicit
   channel) or holds a whole target in mind (holistic channel, section 11).
   Encoding is the system's job, not the user's.
3. **Blind decoder.** Declarations, sealed targets and scores live in a
   vault that decoder, speller and LLM code cannot read (section 12). This
   is what makes the chance distribution of every speller result exact.
4. **Decoder before LLM.** A Bayesian channel model estimates the user's
   per-bit lean. The LLM supplies priors, questions and narration; it
   never sets the claimed strength.
5. **Score closeness, not exact hits.** Bit-match rate, log-likelihood and
   target rank, not exact-symbol hits.
6. **Rand always fires; the hold gates sampling.** Bits are sampled at a
   fixed rate only while the hold is down, for a fixed count per hold.
7. **Append-only logging.** Every record is written once, hash-chained,
   never edited. Analysis reads logs; it never modifies them.
8. **Local only.** No network calls except to a local LLM endpoint the
   user configures. No telemetry.

## 3. Scope

Phase 0, and nothing else until it works: binary HI/LO/baseline holds, OS
entropy, the press-and-hold window, vault plus hash-chained JSONL logs,
`analyze` match rates, and a frozen channel-model file written by
`calibrate`.

In scope for v1 overall: Phases 0-4 (section 18) — measurement,
calibration with mental modes and sham, codebook speller, LLM-prior speller
with narrator, holistic-vs-explicit comparison, and LLM-proposed features
under the freeze rule.

Out of scope for v1: ambient mode, hardware RNG driver (interface stub
only), UDP/shared-memory sources, fine-tuning, multi-user, cloud sync,
mobile. Appendix A keeps the deferred designs.

## 4. Repository layout

```text
antenna/
  GOALS.md
  README.md
  pyproject.toml
  config.example.toml
  codebooks/
    words32.txt        # Phase 2
  src/antenna/
    __init__.py
    __main__.py        # entry point: python -m antenna
    cli.py             # argument parsing, command dispatch
    config.py          # TOML loading, defaults, validation
    sources.py         # BitSource implementations (section 6)
    encoding.py        # bit packing, alphabets, codebook patterns (section 7)
    protocol.py        # plans, condition randomisation, target sealing
    engine.py          # hold state machine (section 8)
    scoring.py         # bit-match, log-likelihood, rank statistics
    channel.py         # channel model fit + frozen file (section 9)
    speller.py         # posterior-matching decoder (section 10)
    holistic.py        # holistic-channel decoder (section 11)
    llm.py             # HTTP client: logprobs + chat (section 12)
    narrator.py        # narration + template fallback (section 12)
    features.py        # feature DSL + freeze files (section 12)
    store.py           # append-only writer, hash chain, vault (section 14)
    analysis.py        # reports, held-out evaluation
    ui_term.py         # terminal prompts
    ui_hold.py         # press-and-hold window (section 8.1)
  tests/
  data/                # created at runtime, gitignored
    sessions/
    vault/
    channel/
    features/
```

Phase 0 builds only `sources`, `encoding` (1-bit), `protocol`, `engine`,
`scoring`, `channel`, `store`, `analysis`, `ui_term` and `ui_hold`.

Import rules, enforced by a test that walks imports with `ast`:

- Only `store.py` writes files.
- Only `llm.py` opens network connections; only `speller.py`,
  `narrator.py` and `features.py` import it.
- Only `engine.py` (declaration capture and reveal), `channel.py` and
  `analysis.py` (offline scoring) may obtain a vault reader. `speller.py`,
  `holistic.py`, `llm.py`, `narrator.py` and `features.py` must not import
  it, directly or transitively.
- `engine.py` depends on interfaces (`BitSource`, `Store`, `Vault`,
  `Clock`, `HoldInput`, `Decoder`), so tests inject deterministic sources,
  a fake clock, simulated press/release events and fake decoders.

Runtime dependencies: standard library only through Phase 4. `pytest` is
dev-only.

## 5. Core concepts

- **Bit**: one random 0 or 1 from the antenna, MSB first when packed.
- **Hold**: press and hold the input. Sampling runs only while held, at a
  fixed rate, for exactly `hold_bits` bits. The hold is the unit of
  willing. (Spec v2 called this a "block".)
- **Declared bit**: the bit the user wills for a hold: `1` (HI), `0` (LO)
  or `null` (baseline). Captured to the vault before any bits are sampled.
- **Question**: optional context for a hold: two labelled sets, one HI and
  one LO. Null in Phase 0. In the speller the declared bit is "the side my
  sealed target is on".
- **Condition**: `target` (declared HI/LO), `baseline` (hold, don't send),
  `sham` (declared; feedback replayed from an earlier hold while real bits
  are sealed unseen; Phase 1+).
- **Channel**: `explicit` (will one bit) or `holistic` (hold the whole
  target in mind; section 11).
- **Mental mode**: `push`, `pull`, `picture`, `sound`, `meaning`. A logged
  independent variable, randomised when compared (Phase 1+).
- **Feedback**: `delayed` (result after the hold seals), `none` (result
  only in analysis), `question` (speller: the next question reflects the
  updated posterior). There is never a live meter during a hold: with
  release-to-abort, a meter would let the user abandon holds that look bad.
- **Lean (q)**: probability that a sampled bit equals the declared bit.
  Chance is 0.50. q < 0.50 is a real, signed channel ("psi-missing").
- **Channel model**: the fitted posterior over q for a condition key,
  frozen to a hashed file that later plans cite.
- **Sealed target**: a speller round's message, written to the vault
  before the round's first hold, never readable by decoder or LLM code.
- **Plan**: the pre-registration record — mode, hold size, rate, hold or
  round count, condition mix, feedback, cited channel-model hash, primary
  metric, stopping rule — written and hashed before the first hold. Plans
  cannot change mid-session; you abandon and start a new one.
- **Session**: the run of one plan: one session log plus one vault file.

## 6. Antenna sources

```python
class BitSource(Protocol):
    name: str            # recorded in every hold record
    experimental: bool   # may be used for real sessions
    def read_bits(self, n: int) -> list[int]: ...
```

- **OsEntropySource** (default): `secrets.token_bytes`, unpacked MSB
  first, `source: "os_entropy"`. A CSPRNG seeded from system entropy, not
  a quantum device; the bits of a hold are largely determined by kernel
  state before the press. Records carry `generation: "csprng_on_demand"`
  so a later hardware A/B can treat generation timing as a variable
  (GOALS.md, "pre-recorded randomness").
- **DeterministicSource(seed)** and **ReplaySource(bits)**: tests and sham
  feedback. `experimental: False`; the engine refuses them for real holds,
  so test data can never contaminate a session log unlabelled.
- **SimulatedSenderSource(q, seed)**: test-only positive control. Through
  a test hook it learns the current declared bit and emits bits matching
  it with probability q. `experimental: False`. Proves the pipeline can
  find a signal when one exists (section 16).
- **HardwareRngSource**: stub raising `NotImplementedError`, shape
  documented (USB serial noise-diode device, `source:
  "hardware:<device-id>"`). The code must not assume it is equivalent to
  OS entropy.

## 7. Encoding

`encoding.py` provides pure functions with golden-vector tests:
`pack_bits`, `unpack_bits`, `bits_to_symbols`, `symbol_bits`, `render`,
and `pattern(codebook_item, n_bits)` for the holistic channel.

- **5-bit alphabet** (holistic letters): values 0-25 are `A`-`Z`, 26 space,
  27 `.`, 28 `?`, 29 `'`, 30 `-`, 31 a control symbol shown as `·`. Every
  outcome is displayable and no code is wasted.
- **Speller alphabet** (Phase 3): `A`-`Z`, space, `⌫` (backspace),
  `■` (end of message).
- **Codebook patterns** (Phase 2/4): each codebook item gets a fixed bit
  pattern, chosen once and hashed with the codebook. Whether patterns
  should be maximally separated codes is an open decision.

## 8. Hold engine

`engine.py` runs one hold as a state machine:

```text
PLANNED -> DECLARED -> ARMED -> SAMPLING -> SEALED -> REVEALED
                                   \-> ABORTED (released early)
```

1. **PLANNED**: condition, channel, mode, feedback and question (if any)
   come from the plan or the speller.
2. **DECLARED**: the user picks HI or LO (target/sham) in the hold window;
   baseline declares `null`. The declaration is written to the vault, and
   a `declaration` stub (hold id, timestamp, hash of the vault record) to
   the session log, *before* any bits are sampled. This ordering is the
   experiment. In speller rounds the engine also records the expected
   side computed from the sealed target; a mismatch is logged in the vault
   as `declaration_error: true`, never corrected.
3. **ARMED**: the window shows the instruction and waits. No sampling,
   however long the user takes.
4. **SAMPLING**: press starts and hold sustains sampling at
   `bits_per_second` (default 20) for exactly `hold_bits` (default 200,
   about 10 s). Bits are generated on demand. Each bit's monotonic offset
   from `hold_started_at` is recorded (`bit_times_ms`) so within-hold
   features are testable later.
5. **SEALED**: raw bits and generation timestamp are written to the
   session log; the score against the declaration is written to the
   vault. Sham holds show replayed feedback and seal real bits unseen
   (`feedback_source: "replay"`).
6. **REVEALED**: feedback per condition; `revealed_at` logged.

Per-hold timestamps: `declared_at`, `hold_started_at`, `hold_ended_at`,
`generated_at`, `revealed_at` (UTC ISO 8601 plus monotonic readings), with
`hold_duration_ms`, `bits_per_second` and `input` (`mouse` | `space`).

Early release, focus loss or closing the window aborts the hold: an
`aborted` record with the reason and partial bits is written; partial bits
are never scored or fed to a decoder, and never deleted, so a pattern of
early releases stays visible. In the speller an aborted hold re-asks the
same question. Because no bit values or running score are shown during a
hold, aborting cannot select for good outcomes.

Holding past completion does nothing; the window prompts for release
before arming the next hold, so one long hold cannot run holds together.
Baseline uses the identical hold with a "hold, don't send" instruction, so
the motor action is constant and only the sending differs.

Condition order in measurement sessions is randomised at plan creation
with `secrets`-seeded shuffling and stored in the plan; the UI shows only
the current hold's instruction, so order cannot be gamed or dreaded.

### 8.1 Hold window

`ui_hold.py` is a small `tkinter` window (standard library, same on all
three platforms; a terminal cannot report key release): the instruction or
question at the top, one large "Press and hold to send" button, a progress
bar below showing bits remaining, never bit values. Mouse press/release
and spacebar press/release both produce `HoldInput` events (`pressed`,
`released`); spacebar auto-repeat while held is ignored. The engine sees
only `HoldInput`, never `tkinter`. In speller mode the question shows the
two sets side by side, labelled HI and LO, with declaration buttons under
them. The input used is logged per hold.

## 9. Channel model and calibration

`scoring.py` computes per hold: matches `m` of `n` bits against the
declared bit, match rate, and the log-likelihood ratio at a given q:

```text
LLR(q) = m * log(q / 0.5) + (n - m) * log((1 - q) / 0.5)
```

Baseline holds are scored against both HI and LO to measure drift.

`channel.py` fits a Beta posterior over q per condition key
`(channel, mode, feedback, source)`: prior `Beta(a0, b0)`, default
`Beta(100, 100)` centred on chance, then `alpha += m`, `beta += n - m`
over completed target and sham holds (sham scored on its real bits).
Sparse keys shrink toward the pooled posterior; every number reports the
hold count behind it.

Strength label, computed only from the posterior, never by user or LLM:

- `none`: the 95% credible interval for q includes 0.50;
- `weak`: the interval excludes 0.50 and |q̂ − 0.5| < 0.02;
- `moderate`: the interval excludes 0.50 and |q̂ − 0.5| ≥ 0.02.

The sign is reported separately (`lean: "toward" | "away"`); a reliable
lean away from the target is a usable channel.

`antenna calibrate --until YYYY-MM-DD` fits on sessions before the cut and
writes `data/channel/<id>.json` (posterior parameters per key, hold counts,
source sessions and their hashes, prior, fit time) plus its SHA-256.
Speller plans cite a channel file by hash. The decoder uses that frozen
model; **it never updates q online from speller holds**, because doing so
would need the sealed declarations. A decoder that has seen the data it is
judged on is reported as in-sample, in those words.

## 10. Speller (explicit channel)

### 10.1 Decoding rule

The speller keeps a posterior `P(m)` over a message space `M`, starting
from a prior `π(m)`. Each question partitions `M` into `A` (HI) and `B`
(LO). After a hold with `k` ones in `n` bits, using the frozen lean `q`:

```text
L(HI) = q^k (1-q)^(n-k)        L(LO) = q^(n-k) (1-q)^k
P(m) ∝ P(m) · L(HI)  for m in A
P(m) ∝ P(m) · L(LO)  for m in B
```

At q = 0.50 the posterior does not move. At q < 0.50 the update reads the
stream as inverted, automatically. In v1 `q` is the posterior mean of the
cited channel key; integrating over the Beta posterior is an open
decision.

### 10.2 Partition rule

Deterministic given the posterior: sort messages by posterior mass (ties
by codebook index), then assign each in turn to whichever side has less
mass so far. Which side is labelled HI is a `secrets` coin flip per
question, logged, so "the likelier side is HI" cannot become a habit. The
partition depends only on the posterior, which depends only on the bits
and the prior, never on declarations.

### 10.3 Codebook speller (Phase 2)

- Message space: a fixed codebook of `N` items (default 32 short,
  concrete, distinct words), uniform prior, codebook hash in the plan.
- Target: assigned per round by `secrets` from the codebook, sealed in the
  vault, shown only to the user in the hold window. System-assigned
  targets keep the chance distribution exact.
- Stopping rule: a fixed, pre-declared number of questions per round
  (default 10). No adaptive stopping in v1.
- Output: ranked codebook with posterior masses.

Scoring per round:

- **Rank** of the sealed target in the final posterior (mid-rank for
  ties). Under the null the decoder's output is independent of the target,
  so with a uniformly assigned target the rank is exactly uniform on
  1..N. Aggregate: mean rank against (N + 1) / 2 with an exact or
  permutation test. Primary metric.
- **Information gain**: `log2 P(target) − log2 π(target)`.
- Every speller hold also contributes to the measurement report under
  `condition: target`, `channel: explicit`.

### 10.4 LLM-prior speller (Phase 3)

- Message space: free text, spelled one character at a time over the
  speller alphabet (section 7).
- Prior: the local LLM's next-character distribution given the committed
  text (section 12.1), mixed with a uniform floor `epsilon` (default 0.02)
  so no character is impossible.
- Questions repeat per character until the top character's posterior
  passes `commit_threshold` (default 0.95) or `max_questions_per_char`
  (default 12) is reached; then the top character is committed. Both are
  plan values.
- Target: typed by the user into the hold window at round start, sealed in
  the vault, never sent to the LLM. Each next declaration is checked
  against the target's next character given what has been committed (with
  `⌫` expected after a wrong commit).
- Scoring: per character, rank and information gain of the true next
  character against the prior's own rank and mass — the baseline is "how
  well the LLM prior alone would have guessed". Edit distance between
  committed text and target is reported, not primary. Null: decoy
  targets drawn from the LLM prior, scored against the same bit record.

## 11. Holistic channel

The user is shown a target (codebook item or letter) and simply holds it in
mind across the holds, with no HI/LO question and no thought of bits. The
decoder scores each candidate `c` against the stream with that item's fixed
pattern (section 7) using the holistic-channel lean from calibration:

```text
score(c) = matches(bits, pattern(c)) · log(q / (1 − q))
```

and ranks candidates. Scoring is identical to the codebook speller: rank,
information gain, exact uniform null with assigned targets.

The Phase 4 comparison gives explicit and holistic rounds the **same bit
budget per target** (default 10 holds × 200 bits), randomises channel
order across rounds, and pre-declares mean target rank as the primary
metric. This is Schmidt's goal-oriented hypothesis put against the
explicit bit channel (GOALS.md).

## 12. LLM roles

`llm.py` talks to a local OpenAI-compatible server (llama.cpp server,
Ollama, LM Studio) with `urllib`. Model name and any model identifier the
server reports are logged with every call. Core modules never import model
code; swapping models is config.

### 12.1 Prior

Completion requests with `max_tokens: 1`, `temperature: 0` and top
logprobs (`logprobs` on `/v1/completions`, or `n_probs` on llama.cpp's
native `/completion`). Token probabilities fold into a next-character
distribution over the speller alphabet; mass on tokens not starting with an
alphabet character is renormalised away; unseen mass goes to the uniform
floor. Every prior is logged in full with its request, so decoding replays
offline without the model. If the endpoint is unreachable, an LLM-prior
round refuses to start rather than silently falling back to uniform, which
would change the plan.

### 12.2 Narrator

Narrates a finished round or session from structured facts: strength
label, lean and interval, top candidates with masses, chance line, hold
count. Fixed template prompt on `/v1/chat/completions`, `temperature` 0.7,
`max_tokens` 120, 30 s timeout, for example:

```text
You are the interpreter for a random-signal receiver. Transmit briefly.
Channel strength: none. Per-bit lean: 0.503 (95% CI 0.471-0.535), 40 holds.
Top candidates: RIVER 0.041, STONE 0.039, LIGHT 0.038 (chance 0.031).
Rules: state the strength label exactly as given; if strength is none,
say the signal is indistinguishable from chance; do not invent a message
the candidates do not support; maximum three sentences.
```

A validator requires the strength label verbatim and length limits; on
failure or timeout a deterministic template produces the text, so the
system works with no model running. The narrator never receives the sealed
target; target-vs-result comparison is printed by `analysis.py`, not
narrated. Prompt, completion, model and validator result are logged.

### 12.3 Feature proposer (Phase 4)

The LLM receives summary statistics from a calibration period (match
curves over time-in-hold, run lengths and lag autocorrelation by
condition, mode contrasts) and proposes candidate features in a small DSL
defined by `features.py`, for example:

```text
match_rate(window=[0, 50])        # first 50 bits of the hold
match_rate(window=[150, 200])
runs_excess(min_len=4)
autocorr(lag=1, signed_by=declared)
mode_contrast(a="picture", b="push")
```

The DSL is a fixed set of parameterised functions, not code. Every
proposal, including rejected ones, is logged. A **freeze** writes the
accepted feature set and its evaluation plan to `data/features/` with a
hash; it is evaluated exactly once on held-out sessions dated after the
freeze, with Bonferroni correction across the frozen set. A feature that
passes may join the channel model for later speller plans. The LLM
proposes; only held-out data decides.

### 12.4 Fine-tuning

Out of scope until held-out decoding beats chance. Training on unvalidated
sessions teaches a model the user's pareidolia, not their method.

## 13. Blindness boundary

The vault (`data/vault/<session-id>.jsonl`, hash-chained like every log)
holds declarations, sealed targets, expected sides, declaration errors and
all scores (`matches`, `match_rate`). The session log holds plans, bits,
timing, questions, posteriors and declaration stubs carrying only hashes.
Bits plus a match count would reveal the declaration, which is why scores
live in the vault. `store.py` hands out vault readers only to `engine`,
`channel` and `analysis`.

Enforced by:

- the import-rule test (section 4);
- a metamorphic test: for a fixed bit record and prior, changing every
  declaration and target in the vault leaves every speller and holistic
  posterior byte-identical;
- the exact-null test (section 16).

## 14. Storage format

One JSON object per line, UTF-8, append-only. Every record carries `seq`,
`prev_hash` and `hash` (SHA-256 of the canonical JSON without `hash`,
chained to the previous record); `antenna verify-log` detects edits,
deletions and reordering. Files are locked against concurrent append.

Session log `data/sessions/<session-id>.jsonl`: one `plan` record, then per
hold a `declaration` stub and a `hold` or `aborted` record; speller
sessions add `question`, `posterior` and `round_end` records. Vault
`data/vault/<session-id>.jsonl`: `declaration`, `target`, `score` records.

Example Phase 0 records:

```json
{"type":"hold","session":"2026-12-09-a","hold":7,"condition":"target",
 "channel":"explicit","mental_mode":null,"feedback":"delayed",
 "question":null,"declaration_hash":"…",
 "source":"os_entropy","generation":"csprng_on_demand",
 "bits":"0110001011…","n_bits":200,"bit_times_ms":[0,50,100,…],
 "declared_at":"2026-12-09T15:04:01Z","hold_started_at":"2026-12-09T15:04:02Z",
 "hold_ended_at":"2026-12-09T15:04:12Z","hold_duration_ms":10048,
 "bits_per_second":20,"input":"mouse","generated_at":"2026-12-09T15:04:12Z",
 "revealed_at":"2026-12-09T15:04:13Z","seq":15,"prev_hash":"…","hash":"…"}

{"type":"score","session":"2026-12-09-a","hold":7,"declared_bit":1,
 "matches":104,"match_rate":0.52,"seq":8,"prev_hash":"…","hash":"…"}
```

Raw bits are stored in full, forever: retroactive scoring, signatures and
LLM decoding are only testable if the raw record survives. SQLite may come
later as a derived index; it is never the source of truth.

## 15. Configuration and CLI

`config.toml` via `tomllib`, validated at startup with clear errors. All
values have defaults; a missing file means all defaults. Plans copy every
value they depend on, so config edits never change a running or past
session.

```toml
[source]
kind = "os_entropy"

[hold]
hold_bits = 200
bits_per_second = 20       # 200 bits ≈ 10 s hold
feedback = "delayed"       # delayed | none (measurement)

[channel]
prior_alpha = 100
prior_beta = 100

[speller]
codebook = "codebooks/words32.txt"
questions_per_round = 10
commit_threshold = 0.95
max_questions_per_char = 12
prior_epsilon = 0.02

[llm]
base_url = "http://127.0.0.1:8080"
model = "local"
temperature = 0.7          # narrator only; prior requests use 0
timeout_seconds = 30
top_logprobs = 20
```

A non-loopback `base_url` prints a warning that prompts will leave the
machine. It does not block; it makes the choice explicit.

```text
antenna doctor                    # Python, config, data dir, LLM endpoint
antenna plan new                  # interactive pre-registration
antenna session run <plan>        # measurement holds in the hold window
antenna calibrate --until DATE    # fit + freeze a channel model
antenna spell <plan>              # codebook / LLM-prior / holistic rounds
antenna analyze [session...]      # measurement + speller reports
antenna analyze --held-out-from DATE
antenna features propose|freeze|evaluate
antenna verify-log <file>         # hash chain and record order
antenna export <session> --csv    # flat table for external statistics
```

Exit codes: 0 success, 2 usage/config error, 3 log verification failure,
4 LLM endpoint unreachable (for `doctor`, and for `spell` with an
LLM-prior plan; elsewhere the template narrator takes over). Setup and
analysis are plain `input()`/`print()`; the hold window is the only
graphical piece.

`analyze` reports, per condition, channel and mode: completed and aborted
holds, bits, match rate with 95% interval, strength label and sign,
baseline drift, sham performance, the chance line, and the minimum
detectable lean for the data in hand. Speller sections show the target-rank
distribution and information gain beside their null distribution.
Underpowered comparisons are labelled as such instead of printing a bare
p-value.

## 16. Testing

- **Unit**: packing golden vectors (including 5-bit alphabet edges),
  scoring arithmetic against hand-computed cases, Beta updates, strength
  label boundaries including sign, partition balance, posterior updates
  for q > 0.5, q = 0.5 (no movement) and q < 0.5 (inversion).
- **Engine**: fake clock + `DeterministicSource` + simulated `HoldInput`
  prove the declaration is captured before sampling, no bits before press
  or after release, a full hold yields exactly `hold_bits`, early release
  and focus loss abort with partial bits logged and excluded, auto-repeat
  does not restart a hold, holding past completion does not start the
  next, and sham feedback never exposes real bits.
- **Store**: chains verify; one flipped byte fails; concurrent append is
  refused; the session log never contains a declared bit or score.
- **Blindness**: import-rule test and metamorphic vault test (section 13).
- **Exact null**: 10,000 simulated codebook rounds with
  `DeterministicSource` and random assigned targets give target ranks
  consistent with uniform (chi-square), for q̂ above, at and below 0.5.
- **Positive control**: `SimulatedSenderSource(q=0.6)` drives the codebook
  speller to the target far above chance; `q=0.52` shows the expected
  modest rank shift (section 17). The pipeline must be able to see a signal
  before we trust it to report none.
- **LLM**: mock HTTP server for logprob folding, narrator validator,
  timeout fallback, and refusal to start LLM-prior rounds offline.
- **Sanity**: 1e6 OS-entropy bits fall within expected bounds (this tests
  unpacking, not the entropy source, and says so).
- **Cross-platform**: CI on Windows, macOS and Linux; `pathlib` only; no
  POSIX-only calls outside guarded code.

## 17. Power and channel capacity

Detecting a lean δ = |q − 0.5| at two-sided α = 0.05 with 80% power needs
about 1.96 / δ² bits. One 200-bit hold read as a single binary answer
(majority, ties split) and the channel's capacity give the speller view:

| Lean δ | Bits to detect | 200-bit holds | One hold answers right | Capacity per hold |
| ---: | ---: | ---: | ---: | ---: |
| 0.02 (Schmidt-scale) | ~4,900 | ~25 | ~71% | ~0.23 bits |
| 0.01 | ~19,600 | ~98 | ~61% | ~0.058 bits |
| 0.001 | ~1.96 M | ~9,800 | ~51% | ~0.0006 bits |
| 0.0001 (PEAR-scale) | ~196 M | not solo | ~50% | ~6e-6 bits |

Capacity of a binary symmetric channel at small δ is about 2δ²/ln 2 bits
per bit. At δ = 0.02 and 20 bits/s that is about 0.023 bits/s: a 5-bit
codebook target needs at least ~22 holds to identify with confidence, so
the default 10 questions are expected to shift rank, not nail the target;
free English at ~1.5 bits per character under a strong LLM prior runs at
roughly one character per minute. At PEAR scale nothing converges, and
reports say so. `analyze` prints the detectable δ and, for speller plans,
the expected rank shift at the cited calibrated q.

## 18. Build phases and acceptance criteria

| Phase | Build | Done when |
| ---: | --- | --- |
| 0 | Measurement: HI/LO/baseline holds, OS entropy, hold window, vault + hash-chained logs, `analyze`, `calibrate`, `verify-log` | 100 completed holds logged cleanly; chains verify; aborts recorded and excluded; channel file written |
| 1 | Calibration: mental modes, sham feedback, `plan new`, held-out fits, signed lean, CSV export | Mode-comparison and held-out q report from real sessions |
| 2 | Codebook speller with assigned targets; blindness, exact-null and positive-control tests | Target-rank report vs exact null from real sessions |
| 3 | LLM-prior speller (free text); narrator with template fallback | Per-character gain over the LLM prior reported; audited prompt/prior/completion log |
| 4 | Holistic channel; explicit-vs-holistic comparison; feature proposer with freeze | Pre-registered channel comparison and one frozen held-out feature evaluation |

Each phase ships only when its tests pass on all three platforms. If the
first hundred holds are tedious or the logging is annoying, fix that
before climbing.

## 19. Risks and failure modes

- **Declaration leakage**: the decoder learns what the user declared and
  the speller becomes a keyboard. Mitigated by the vault boundary, scores
  kept in the vault, import test and metamorphic test.
- **Confabulation**: the LLM narrates noise convincingly. Mitigated by
  decoder-first design, verbatim strength label, validator, no target in
  narrator input, audit log.
- **Forking paths**: the feature proposer finds patterns in noise.
  Mitigated by DSL-only proposals, logged rejections, freeze files, a
  single held-out evaluation and multiple-comparison correction.
- **Self-deception**: peeking, re-running bad sessions, tuning thresholds.
  Mitigated by pre-registered plans, hash chains, aborted-hold records and
  frozen channel models.
- **Prior dominance**: in free text the LLM guesses the message without
  any signal. Mitigated by scoring gain over the prior, not committed
  text.
- **Feedback steering**: questions reveal the posterior between holds.
  Logged as `feedback: question`; holds themselves never show scores.
- **Source confusion**: OS entropy is pseudorandom; every record names its
  source and generation mode.
- **Underpowered conclusions**: reports print detectable effect sizes and
  hold counts behind every number.

## 20. Open decisions

1. Hold length: 200 bits / 10 s vs shorter holds for spelling. Decide after
   Phase 0 use; plans make it explicit either way.
2. Prior strength `Beta(100, 100)`: keep, or weaken once personal data
   exists. Logged per fit.
3. Point q̂ vs integrating over the Beta posterior in speller updates.
4. Codebook contents and size, and whether holistic patterns should be
   maximally separated codes rather than arbitrary.
5. Phase 3 granularity: characters (simple) vs tokens or words (faster,
   harder to score).
6. Whether user-chosen codebook targets are allowed as a separate,
   labelled condition.
7. Stay with terminal plus hold window, or add a small stdlib-served web
   UI later.

## 21. First implementation step (Phase 0)

Scaffold the package; implement `OsEntropySource`, 1-bit `encoding`,
`store` with hash chain, vault and file lock, the hold `engine` driven by
`ui_hold.py`, `analyze` match-rate reporting, `calibrate` writing a frozen
channel file, and `verify-log`. Use the record schema of section 14 from
day one (`question: null`, `channel: "explicit"`), so measurement data
flows straight into later calibration and the speller. Hold to send,
release to abort, 100 completed holds.

## Appendix A. Deferred designs

- **Ambient mode**: a ring buffer fills continuously and a narrator emits
  transmissions on a pre-declared evidence threshold or silence timer.
  Undefined for v1 because it has no declared target to score against; if
  revived it needs its own definition of evidence. Never counted as
  experimental evidence.
- **UDP and shared-memory sources**: ambient-only, `experimental: False`,
  because their input can be influenced by ordinary means.
- **Hardware RNG A/B**: OS entropy vs a USB noise diode as a logged
  condition; also a test of generation-at-intention vs pre-seeded bits.
  Device choice, and whether its driver justifies the first non-stdlib
  dependency, are decided then.
- **8-bit word codebook**: 256 words, one byte per word.
- **Personal voice fine-tune**: only after held-out decoding beats chance.
