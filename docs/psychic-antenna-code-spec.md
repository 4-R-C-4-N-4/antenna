# Psychic antenna: code specification

Status: draft v13 (section 24 adds training mode). v12: (section 18 reorders the roadmap around practice; section 23 adds practice progress; section 21.1 moves the default data directory to `~/.antenna`). v11: section 22 adds the session home page, codex review 11 GREEN with minor fixes, applied; v10 replaced Tk with web and terminal front ends; earlier:
six spec reviews, review 6 verdict GREEN, see `docs/reviews/`), ready to implement Phase 0
Goals: [`GOALS.md`](../GOALS.md) (why, hypotheses, success criteria)
Background: *Psychic Antenna Survey and Architecture*
(`psychic-antenna-survey.pdf`). The survey's phase numbering predates this
spec; where they differ, this spec wins.

Sections 1-20 describe the whole v1 design. **Section 21 is the binding
Phase 0 implementation contract**; where it is more specific than an
earlier section, section 21 wins for Phase 0.

## 1. Purpose

Build a local, cross-platform application in which a continuously firing
random source is an "antenna", a press-and-hold is the act of willing, and
a blind decoder backed by a local LLM tries to recover what the user is
willing from the random bits alone.

Two uses share one primitive, the **hold**:

- **Measurement.** The user is given HI, LO or baseline, holds, and the
  sampled bits are scored against that instruction. This calibrates the
  user's personal channel.
- **Speller.** The user holds a sealed message in mind. The system shows a
  question that splits its belief over messages into two halves; the user
  wills the half containing their message; the decoder, which never sees
  that declaration, updates from the bits and asks again.

The primary use today is **practice**: a person sits measurement
sessions over time and follows their own results (section 23). The
speller is a later, optional track (section 18).

Every speller hold is also a labelled measurement trial. The design goal
is that a null result stays visible: with no signal the speller's belief
does not move, the strength label reads `none`, and the logs prove it.

## 2. Design decisions

1. **Python first, not Rust.** Nothing is compute-bound; bits arrive at
   human speed and the LLM is the slow part. Python 3.12, standard library
   first, runs on Windows, macOS and Linux. Installed as a tool
   (`uv tool install` or `pipx install`) with no third-party runtime
   dependencies. Holds run in a local web page or, on machines without a
   desktop, in a terminal that speaks the kitty keyboard protocol
   (section 21.5).
2. **One action.** The user only ever wills one bit per hold (explicit
   channel) or holds a whole target in mind (holistic channel, section 11).
   Encoding is the system's job, not the user's.
3. **Blind decoder.** Declarations, sealed targets and scores live in a
   vault that decoder, speller and LLM code do not read (section 13). This
   is what makes the chance distribution of every speller result exact.
4. **Decoder before LLM.** A Bayesian channel model estimates the user's
   per-bit lean. The LLM supplies priors, questions and narration; it
   never sets the claimed strength.
5. **Score closeness, not exact hits.** Bit-match rate, log-likelihood and
   target rank, not exact-symbol hits.
6. **Rand always fires; the hold gates sampling.** Bits are sampled on a
   fixed absolute schedule only while the hold is down, for a fixed count
   per hold. The hold boundary is defined by accepted input events (a
   desktop event loop cannot see the physical key), and actual sample
   times are logged.
7. **Random assignment.** In measurement sessions HI/LO/baseline is
   assigned by the plan (counts fixed by the plan, order shuffled), not
   chosen by the user, so source bias cancels in the within-session HI−LO
   contrast.
8. **Append-only logging.** Every record is written once, hash-chained,
   never edited. Analysis never modifies records; it only appends an
   audit `peek` record, and a checkpoint covering it, when asked to look
   at an unfinished session.
   Recovery appends records; the one truncation it may perform (a torn,
   never-checkpointed tail) is quarantined and audited (section 21.6).
9. **Local only.** No network calls except to a local LLM endpoint the
   user configures (Phase 3+). No telemetry.

## 3. Scope

Phase 0, and nothing else until it works: the section 21 contract —
pre-registered measurement sessions of HI/LO/baseline slots, OS entropy,
web and terminal hold front ends, vault plus hash-chained JSONL logs with
checkpoints, `doctor`, `plan new`, `session run`, `analyze`, `calibrate`,
`verify-log` and `recover`.

In scope now: Phase 0 and the practice phases 1-2 of section 18 (one
data home, `list`, `progress`, quick plans, then practice depth). The
research tracks — calibration with mental modes and sham, codebook
speller, LLM-prior speller with narrator, holistic-vs-explicit comparison,
and LLM-proposed features under the freeze rule — stay designed in
sections 9-12 and are optional later work, each with its own spec review.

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
    canonical.py       # canonical JSON + hashing (section 21.6)
    protocol.py        # plans, slot assignment, commitments
    engine.py          # hold state machine, UI-free (sections 8, 21.4)
    scoring.py         # bit-match, log-likelihood, rank statistics
    stats.py           # Beta quantiles, permutation tests (section 21.8)
    channel.py         # channel model fit + frozen file (section 9)
    speller.py         # posterior-matching decoder (section 10)
    holistic.py        # holistic-channel decoder (section 11)
    llm.py             # HTTP client: logprobs + chat (section 12)
    narrator.py        # narration + template fallback (section 12)
    features.py        # feature DSL + freeze files (section 12)
    store.py           # append-only writer, hash chain, vault, lock
    analysis.py        # reports, held-out evaluation
    ui_term.py         # plain terminal output for CLI commands
    runner.py          # single-threaded event loop driving the engine (21.4)
    web.py             # local HTTP + SSE front end (section 21.9)
    web/index.html     # the hold page: one self-contained file, package data
    tui.py             # kitty-keyboard-protocol terminal front end (21.9)
  tests/
  data/                # created at runtime, gitignored
    sessions/
    vault/
    channel/
    features/
    checkpoints.jsonl
```

Phase 0 builds only `sources`, `encoding` (1-bit), `canonical`, `clock`,
`protocol`, `engine`, `scoring`, `stats`, `channel`, `store`, `verify`,
`recovery`, `analysis`, `cli`, `config`, `ui_term`, `runner`, `web` and
`tui`.

Import rules, enforced by a test that walks imports with `ast`. These are
guardrails for trusted code, not a security boundary against hostile
code:

- Only `store.py` writes files.
- Only `llm.py` opens outbound network connections; only `speller.py`,
  `narrator.py` and `features.py` import it. Only `web.py` listens, and
  only on the loopback interface (section 21.9).
- Only `engine.py`, `channel.py`, `analysis.py`, `verify.py` and
  `recovery.py` may read vault contents; `protocol.py` writes the assignment
  and reads only file heads for checkpoints. `speller.py`, `holistic.py`,
  `llm.py`, `narrator.py` and `features.py` must not import any of them,
  directly or transitively.
- `engine.py` never imports a front end. It consumes events and
  depends on interfaces (`BitSource`, `Store`, `Vault`, `Clock`), so tests
  drive it with a fake clock and simulated events.

Runtime dependencies: standard library only through Phase 4. `pytest` is
dev-only.

## 5. Core concepts

- **Bit**: one random 0 or 1 from the antenna, MSB first when packed.
- **Hold**: starts at an accepted press; completes at the on-time read of
  its last bit, or aborts at an accepted release of the owning input, focus
  loss, close or a timing fault. Sampling runs only within it, on a fixed
  schedule. A completed hold has exactly
  `hold_bits` bits, the last read on time; an aborted one has at most
  `hold_bits`, possibly none. Every hold
  and abort record carries the plan's source and generation labels.
- **Session**: a pre-registered set of **slots**, created by `plan new`
  with its plan record, run across one or more **sittings**. A session is
  complete when every slot has exactly one terminal record.
- **Slot**: one scheduled hold attempt with a pre-assigned instruction.
  Every attempt consumes its slot; aborted slots are never retried.
- **Instruction / declared bit**: `1` (HI), `0` (LO) or `null`
  (baseline) for measurement slots, assigned by the plan; in the speller,
  the user's own declaration of which side their target is on.
- **Question**: optional context for a hold: two labelled sets, one HI and
  one LO. Null in Phase 0.
- **Condition**: `target` (HI/LO), `baseline` (hold, don't send), `sham`
  (Phase 1+: feedback replayed from an earlier hold while real bits are
  sealed unseen).
- **Channel**: `explicit` (will one bit) or `holistic` (hold the whole
  target in mind; section 11).
- **Mental mode**: `push`, `pull`, `picture`, `sound`, `meaning`. A logged
  independent variable, randomised when compared (Phase 1+). Null in
  Phase 0.
- **Feedback**: `none` (default: outcomes only in analysis after the
  session completes, unless the user explicitly peeks, which is recorded), `delayed` (the hold's match count after it seals),
  `question` (speller: the next question reflects the posterior). There is
  never a live meter during a hold.
- **Lean (q)**: probability that a sampled bit equals the declared bit,
  under the model that bits are conditionally independent fair coins
  absent an effect. Chance is 0.50. q < 0.50 is a real, signed channel
  ("psi-missing").
- **Channel model**: the fitted posterior over q per condition key,
  frozen to a hashed file that later plans cite.
- **Commitment**: `sha256` of canonical JSON containing a secret random
  nonce of at least 128 bits plus the committed value. Public logs carry
  commitments; the vault carries openings. Without the nonce a
  two-valued declaration's hash would reveal it.
- **Peek**: viewing outcomes of an incomplete session. Allowed, but
  recorded in that session's log (section 21.8).

## 6. Antenna sources

```python
class BitSource(Protocol):
    name: str            # recorded in every hold record
    experimental: bool   # may be used for real sessions
    def read_bits(self, n: int) -> list[int]: ...
```

- **OsEntropySource** (default): each bit is the most significant bit of
  one fresh byte from `secrets.token_bytes`; the other seven bits are
  discarded. `source: "os_entropy"`, `generation: "csprng_on_demand"`.
  This is CSPRNG output requested at sample time, not a quantum device.
  Depending on the OS, the output may be largely determined by generator
  state that existed before the press; the generation label exists so a
  later hardware A/B can treat that as a variable.
- **DeterministicSource(seed)** and **ReplaySource(bits)**: tests and sham
  feedback. `experimental: False`; the engine refuses non-experimental
  sources unless constructed in test mode, and their records carry their
  real source name.
- **SimulatedSenderSource(q, seed)**: test-only positive control. Through
  a test hook it learns the current declared bit and emits bits matching
  it with probability q. `experimental: False`.
- **HardwareRngSource**: stub raising `NotImplementedError`, shape
  documented (USB serial noise-diode device, `source:
  "hardware:<device-id>"`). The code must not assume it is equivalent to
  OS entropy.

## 7. Encoding

`encoding.py` provides pure functions with golden-vector tests:
`pack_bits`, `unpack_bits`, `bits_to_symbols`, `symbol_bits`, `render`,
and `pattern(codebook_item, n_bits)` for the holistic channel. Bits are
stored in records as strings of `0`/`1`.

- **5-bit alphabet** (holistic letters): values 0-25 are `A`-`Z`, 26 space,
  27 `.`, 28 `?`, 29 `'`, 30 `-`, 31 a control symbol shown as `·`.
- **Speller alphabet** (Phase 3): `A`-`Z`, space, `⌫` (backspace),
  `■` (end of message).
- **Codebook patterns** (Phase 2/4): each codebook item gets a fixed bit
  pattern, chosen once and hashed with the codebook.

## 8. Hold engine

`engine.py` runs one slot as a state machine:

```text
SHOWN -> ARMED -> SAMPLING -> SEALED -> (REVEALED)
           |          \-> ABORTED
           \-> ABORTED (window closed or focus lost before press)
```

1. **SHOWN**: the slot's instruction is displayed; a public `shown` record
   is written and fsynced. The instruction itself was committed in the
   plan before the session began (section 21.3). This ordering — committed
   instruction, then bits — is the experiment.
2. **ARMED**: waits for a press. No sampling, however long the user takes.
3. **SAMPLING**: an accepted press starts the schedule; bits are read one
   at a time at absolute deadlines (section 21.4). Bits stay in memory
   until the hold ends.
4. **SEALED**: the `hold` record (bits, actual offsets) is written to the
   public log and the `score` record to the vault, both fsynced.
5. **REVEALED**: only with `delayed` feedback: the match count is shown
   and a `reveal` record appended.

Early release, focus loss, window close or a timing fault aborts the slot:
an `aborted` record with reason and the bits read before the abort (up to
`hold_bits`, possibly none; only a timing abort on the final read can hold
all of them) is written; partial bits are never scored
or fed to a decoder, never deleted. The slot is consumed. No bit values or
running score are shown during a hold, so the user cannot abort on the
basis of the outcome; abort counts are reported by assigned arm to help
judge whether completion differed by arm. They cannot prove acquisition
and completion were independent of assignment (section 21.8).

Holding past completion does nothing; the next slot is shown only after
the user clicks "Next", and its hold needs a fresh press (section 21.5).
Baseline uses the identical hold with a "hold, don't send" instruction, so
the motor action is constant.

## 9. Channel model and calibration

`scoring.py` computes per hold: ones `k` of `n` bits; for target holds,
matches `m` (`k` if HI, `n − k` if LO); and the log-likelihood ratio at a
given q:

```text
LLR(q) = m * log(q / 0.5) + (n - m) * log((1 - q) / 0.5)
```

`channel.py` fits a Beta posterior over q per condition key
`(channel, mode, feedback, source)`: prior `Beta(a0, b0)`, default
`Beta(100, 100)`, then `alpha += m`, `beta += n − m` over completed
target holds. In Phase 0 keys are fitted independently; shrinkage toward a
pooled estimate is a Phase 1 decision. Every number reports the hold
count behind it.

Strength label, computed only from the posterior, never by user or LLM:

- `none`: the equal-tailed 95% credible interval for q includes 0.50;
- `weak`: the interval excludes 0.50 and |q̂ − 0.5| < 0.02;
- `moderate`: the interval excludes 0.50 and |q̂ − 0.5| ≥ 0.02.

The sign is reported separately: `lean` is `toward` (q̂ > 0.5), `away`
(q̂ < 0.5) or `neutral` (q̂ = 0.5).

The Beta-binomial model assumes conditionally independent bits. Because
that may fail (source bias, within-hold dependence), the **primary**
measurement test is at the hold level and uses the actual random
assignment: the HI−LO separation in mean ones-fraction, with a
permutation test over the HI/LO labels of completed target holds within
each session, never across sessions (section 21.8). The Beta lean is a secondary, model-based summary.

`antenna calibrate --until YYYY-MM-DD` writes a frozen channel file
(section 21.8). Speller plans cite a channel file by hash. The decoder uses
that frozen model; **it never updates q online from speller holds**,
because doing so would need the sealed declarations. If the cited key's
label is `none`, the speller freezes q = 0.50 for it and labels any output
"prior only". A decoder that has seen the data it is judged on is
reported as in-sample, in those words.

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
stream as inverted, automatically. These likelihoods hold for independent
Bernoulli samples at fixed q. Integrating over the Beta posterior instead
of using q̂ is an open decision.

### 10.2 Partition rule

Deterministic given the posterior and logged, target-independent
randomness: sort messages by posterior mass, breaking ties by a
per-question random permutation drawn from `secrets` and logged, then
assign each in turn to whichever side has less mass so far. Which side is
labelled HI is a logged `secrets` coin flip per question. The partition
never depends on declarations.

### 10.3 Codebook speller (Phase 2)

- Message space: a fixed codebook of `N` items (default 32), uniform
  prior, codebook hash in the plan.
- Target: assigned per round by `secrets` from the codebook, committed in
  the public log, sealed in the vault, shown only to the user.
- Stopping rule: a fixed, pre-declared number of questions per round
  (default 10). Aborted holds re-ask the same question up to a
  pre-declared retry limit; a round that hits the limit ends as
  `incomplete` and is still analysed under a frozen missingness rule.
- Output: ranked codebook with posterior masses.

Scoring per round:

- **Rank** of the sealed target in the final posterior, with ties broken
  by a pre-registered, target-independent random order logged before the
  round. Under the null, with target-independent decoding, aborts and
  inclusion, the rank is exactly uniform on 1..N. The null test is
  verified by enumerating every possible target on fixed bit traces.
  Declaration mismatches stay in the assigned-target analysis. Primary
  metric: mean rank against (N + 1) / 2.
- **Information gain**: `log2 P(target) − log2 π(target)`.
- Every speller hold also contributes to the measurement report under
  `condition: target`, `channel: explicit`, `feedback: question`.

### 10.4 LLM-prior speller (Phase 3)

- Message space: free text, spelled one character at a time over the
  speller alphabet (section 7).
- Prior: the local LLM's next-character distribution given the committed
  text (section 12.1), mixed with a uniform floor `epsilon` (default 0.02).
- Questions repeat per character until the top character's posterior
  passes `commit_threshold` (default 0.95) or `max_questions_per_char`
  (default 12); then the top character is committed. Plan values.
- Target: drawn by a registered assignment mechanism (for example a
  sealed random pick from a pre-registered list of sentences), committed
  and sealed, never sent to the LLM. Free user-chosen text is allowed only
  as a separately labelled, descriptive condition: prior-drawn decoys do
  not give an exact null for it.
- Scoring over the whole pre-registered round: per character, rank and
  information gain of the true next character against the prior's own
  rank and mass — "how well the LLM prior alone would have guessed".

## 11. Holistic channel

The user is shown a target (codebook item or letter) and simply holds it
in mind across the holds, with no HI/LO question and no thought of bits.
The decoder scores each candidate against the stream using its fixed
pattern (section 7), aligned to bit 0 of every hold and repeated to
`hold_bits`, with a holistic lean estimated on separate assigned-target
calibration rounds:

```text
log L(c) = matches(bits, pattern(c)) · log q + mismatches · log(1 − q)
```

normalised over candidates to give a posterior, then ranked and scored
exactly as in section 10.3.

The Phase 4 comparison matches the codebook, bit budget per target
(default 10 holds × 200 bits) and feedback across channels, counterbalances
channel order across rounds, pre-declares missing-round handling and uses
mean target rank as the primary metric. This is Schmidt's goal-oriented
hypothesis put against the explicit bit channel (GOALS.md).

## 12. LLM roles

`llm.py` talks to a local OpenAI-compatible server (llama.cpp server,
Ollama, LM Studio) with `urllib`. Model name and any model identifier the
server reports are logged with every call.

### 12.1 Prior

Completion requests with `max_tokens: 1`, `temperature: 0` and top
logprobs (`logprobs` on `/v1/completions`, or `n_probs` on llama.cpp's
native `/completion`). Token probabilities fold into a next-character
distribution: case-folded, leading whitespace mapped to space, tokens not
starting with an alphabet character dropped, omitted top-k mass spread
uniformly, then the `epsilon` floor applied; `⌫` and `■` get fixed
pre-declared masses. Probabilities are stored and consumed as integers
in fixed-point units of 1e-9 (renormalised so they sum exactly to 1e9);
the decoder uses exactly the encoded values the log records, so decoding
replays offline bit-for-bit. Posteriors are logged the same way. If the endpoint is unreachable, an LLM-prior
round refuses to start.

### 12.2 Narrator

Narrates a finished round from structured facts: strength label, lean and
interval, top candidates with masses, chance line, hold count. If the
strength is `none`, the narrator does not call the LLM; a deterministic
template says the signal is indistinguishable from chance. Otherwise a
fixed template prompt (`temperature` 0.7, `max_tokens` 120, 30 s timeout)
with a validator for the verbatim strength label, length, and no candidate
names outside the supplied list; on failure or timeout, the template. The
narrator never receives the sealed target. Prompt, completion, model and
validator result are logged.

### 12.3 Feature proposer (Phase 4)

The LLM receives summary statistics from a calibration period and proposes
features in a small fixed DSL (`features.py`), for example
`match_rate(window=[0, 50])`, `runs_excess(min_len=4)`,
`autocorr(lag=1)`, `mode_contrast(a="picture", b="push")`. Every proposal
and every feature family tried is logged. A **freeze** writes the accepted
set, the held-out session rule (sessions created after the freeze) and the
evaluation plan with a hash; it is evaluated once with Bonferroni
correction. A promoted decoder feature must compute each candidate's
likelihood from public inputs only. The LLM proposes; only held-out data
decides.

### 12.4 Fine-tuning

Out of scope until held-out decoding beats chance.

## 13. Blindness boundary

The vault holds commitment openings (assignments, sealed targets, nonces),
declarations and scores. The public log holds plans, commitments, bits,
timing, questions and posteriors. Bits plus a match count would reveal the
declaration, which is why scores live in the vault. `store.py` hands out
vault readers only to `engine`, `channel` and `analysis`.

Enforced by the import-rule test, a metamorphic test (changing every
declaration and target in the vault leaves the decoder's actual inputs and
outputs byte-identical), and the exact-null test. This is enforced
blindness for trusted code; claims against untrusted code would need
OS-level vault isolation.

## 14. Storage format

One JSON object per line, canonical encoding and hash chain per section
21.6. Records contain only strings, integers, booleans, null, lists and
objects: no floats. Rates are computed in analysis, never stored.

- Public log: `data/sessions/<session-id>.jsonl`.
- Vault: `data/vault/<session-id>.jsonl`.
- Checkpoints: `data/checkpoints.jsonl`, a chain of per-session heads of
  both files, written after `plan new`, every sitting end and every peek,
  so suffix truncation is detectable (section 21.6).

Raw bits are stored in full, forever. SQLite may come later as a derived
index; it is never the source of truth. Record types for Phase 0 are
listed in section 21.7.

## 15. Configuration and CLI

`config.toml` via `tomllib`, validated at startup with clear errors. All
values have defaults; a missing file means all defaults. `plan new` copies
every value the session depends on into the plan record, so config edits
never change an existing session.

```toml
[source]
kind = "os_entropy"

[hold]
hold_bits = 200
bits_per_second = 20       # 200 bits ≈ 10 s hold
max_lateness_ms = 40       # per-sample timing tolerance
input_modes = ["key", "pointer"]

[plan]
target_hi = 50
target_lo = 50
baseline = 20
feedback = "none"          # none | delayed

[channel]
prior_alpha = 100
prior_beta = 100

[speller]                  # Phase 2+
codebook = "codebooks/words32.txt"
questions_per_round = 10
commit_threshold = 0.95
max_questions_per_char = 12
prior_epsilon = 0.02

[llm]                      # Phase 3+
base_url = "http://127.0.0.1:8080"
model = "local"
temperature = 0.7
timeout_seconds = 30
top_logprobs = 20
```

Commands across v1 (Phase 0 subset in section 21.1):

```text
antenna doctor
antenna plan new [--quick]                  # --quick: practice Phase 1
antenna session run <session-id>
antenna list                                # practice Phase 1
antenna progress                            # practice Phase 1 (section 23)
antenna train                               # practice Phase 1 (section 24)
antenna home
antenna analyze [session-id...] [--peek]
antenna analyze --held-out-from DATE        # research: calibration track
antenna calibrate --until DATE
antenna spell <plan>                        # research: speller tracks
antenna features propose|freeze|evaluate    # research: holistic track
antenna verify-log [session-id...]
antenna recover <session-id> | --checkpoints
antenna export <session-id> --csv           # practice Phase 2
```

Exit codes: 0 success, 2 usage/config/lock-busy error, 3 log verification
failure, 4 LLM endpoint unreachable (Phase 3+).

## 16. Testing

Phase 0 tests are listed in section 21.10. Later phases add:

- partition balance and posterior updates for q above, at and below 0.5;
- blindness: import rules and the metamorphic vault test;
- exact null: target rank enumerated over all targets on fixed bit traces,
  plus 10,000 simulated rounds consistent with uniform;
- positive control: `SimulatedSenderSource(q=0.6)` finds the target far
  above chance, and `q=0.52` shows the expected modest shift;
- LLM: mock HTTP server for logprob folding, narrator validator, the
  `none` template path, timeout fallback, refusal to start offline.

CI runs on Windows, macOS and Linux; paths via `pathlib` only.

## 17. Power and channel capacity

Detecting a lean δ = |q − 0.5| at two-sided α = 0.05 with 80% power needs
about `(1.96 + 0.842)² / (4δ²) ≈ 1.96 / δ²` bits (normal approximation,
IID bits). Read as a speller answer, one 200-bit hold repeats a single
input, so its information is `I(answer; ones count)`, not 200 uses of the
bit channel:

| Lean δ | Bits to detect | 200-bit holds | Majority correct | Bits/hold (majority) | Bits/hold (count) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0.02 (Schmidt-scale) | ~4,900 | ~25 | 71.4% | 0.137 | 0.200 |
| 0.01 | ~19,600 | ~98 | 61.1% | 0.036 | 0.056 |
| 0.001 | ~1.96 M | ~9,800 | 51.1% | 0.00037 | 0.00058 |
| 0.0001 (PEAR-scale) | ~196 M | ~980,000 | 50.1% | 3.7e-6 | 5.8e-6 |

At δ = 0.02 and 20 bits/s the count-based rate is about 0.020 bits/s: a
5-bit codebook target is about 25 holds of information, so the default
10 questions are expected to shift rank, not identify the target; free
English at ~1.5 bits per character under a strong LLM prior is about 75 s
per character. At PEAR scale nothing converges, and reports say so.

Phase 0's default 100 target holds (20,000 bits) give a minimum
detectable lean of about `1.401 / √20000 ≈ 0.0099`.

## 18. Build phases and acceptance criteria

Antenna is first a **practice space**: one person sits sessions over
weeks to trace their own capacity. The measurement stays scientific
(sealed assignments, fixed plans, append-only logs, outcomes only for
finished sessions, honest chance ranges), but the roadmap is ordered by
what helps practice, not by research questions.

| Phase | Build | Done when |
| ---: | --- | --- |
| 0 | Section 21 and 22: measurement sessions, OS entropy, web and terminal hold front ends, installable tool, vault + chained logs + checkpoints, `doctor`, `plan new`, `session run`, `analyze`, `calibrate`, `verify-log`, `recover`, `home` | Section 21/22 tests green; 100 completed holds logged; chains and checkpoints verify; aborts recorded and excluded; channel file written |
| 1 | Practice space: one data home (`~/.antenna`), `list`, short ids, quick plans, practice progress (section 23) in CLI and home, `delayed`-feedback plans totalled apart from measured ones; training mode with live feedback (section 24) | Section 23 and 24 tests green; a week of real sessions readable in Progress; the user reports a session size and hold length they can sustain |
| 2 | Practice depth, each item specified before it is built: named mental approaches per plan with progress per approach; session length presets chosen from real use; export of finished sessions (CSV) | Per item: spec review green, tests green, used in real sessions |
| later | Research tracks, optional and each with its own spec review: calibration studies (sham feedback, held-out fits, shrinkage), codebook speller, LLM-prior speller, holistic channel and feature proposer (sections 9-12) | As written in those sections |

Each phase ships only when its tests pass on all three platforms. If
sessions are tiring, fix hold length, session size and UI before adding
features.

Older phase labels in sections 3-17 and 20 predate this ordering. Read
them as research tracks: "Phase 1" there means the calibration study
track (sham feedback, held-out fits, shrinkage, confirmatory batches),
"Phase 2" and "Phase 3" the speller tracks, and "Phase 4" the holistic
track. CSV export moved to practice Phase 2. Section 21.1 lists the
practice Phase 1 commands (`list`, `progress`, `plan new --quick`, the
data-directory defaults) beside the Phase 0 contract because they share
its CLI.

## 19. Risks and failure modes

- **Declaration leakage**: the decoder learns what the user declared.
  Mitigated by the vault, nonce commitments, scores kept in the vault,
  import and metamorphic tests.
- **Confabulation**: the LLM narrates noise convincingly. Mitigated by
  decoder-first design, deterministic `none` narration, validator, no
  target in narrator input, audit log.
- **Optional stopping and selective inclusion**: restarting after a bad
  run, peeking, dropping sessions. Mitigated by fixed slot schedules,
  aborts consuming slots, peeks recorded as audit records, incomplete
  sessions reported, `feedback: none` by default, and exploratory labels
  on anything not pre-registered.
- **Source bias and dependence**: mitigated by random HI/LO assignment
  and a within-session, hold-level permutation test as primary metric.
- **Forking paths**: mitigated by DSL-only proposals, logged families,
  freeze files, one held-out evaluation, multiple-comparison correction.
- **Prior dominance**: mitigated by scoring gain over the prior.
- **Timing and input artefacts**: mitigated by absolute-deadline sampling,
  logged actual offsets, timing aborts, front ends that report key repeat
  explicitly, and the front end (`ui`) logged on every hold.
- **Source confusion**: the plan and every hold and abort record name the
  source and generation mode.
- **Underpowered conclusions**: reports print detectable effect sizes and
  hold counts behind every number.

## 20. Open decisions

1. Hold length: 200 bits / 10 s vs shorter holds. A 120-slot plan of
   10 s holds proved tiring in real use; `--quick` offers 60 holds of 5 s.
2. Prior strength `Beta(100, 100)`, and shrinkage across keys (Phase 1).
3. Point q̂ vs integrating over the Beta posterior in speller updates.
4. Codebook contents and size; separated codes for holistic patterns.
5. Phase 3 granularity: characters vs tokens or words.
6. Pre-registered batches for confirmatory pooling (Phase 1), and whether
   `delayed` feedback can ever be confirmatory there.
7. Windows terminal front end (console API key-up events) and LAN or
   phone access to the web page; both deferred.

## 21. Phase 0 implementation contract

### 21.1 Commands

- `antenna doctor [--entropy-check]`: checks Python ≥ 3.12, that the web
  page is present in the installed package, that a loopback socket can be
  bound, whether stdin is a terminal supporting the kitty keyboard
  protocol (informational: it only decides whether `--ui term` is
  available), that the data dir is writable and the lock is free. Prints
  each check; exit 0 if the required checks pass, else 2.
  `--entropy-check` adds an informational OS-entropy balance check (1e6
  bits) that never affects the exit code.
- `antenna plan new [--hi N] [--lo N] [--baseline N] [--feedback
  none|delayed] [--hold-bits N] [--rate N]`: creates a session (section
  21.3). Defaults from config (50/50/20, `none`); counts may be unequal.
  Prints the session id (`YYYYMMDD-HHMMSS-xxxx`, UTC, 4 random hex).
- `antenna session run <session-id> [--ui web|term] [--port N]
  [--no-browser]`: runs additive recovery (section 21.6), then one sitting
  from the next unattempted slot. `web` (default) serves the hold page on
  127.0.0.1 and opens the browser; `term` runs the hold in this terminal
  (section 21.9).
- `antenna recover <session-id>` / `antenna recover --checkpoints`:
  additive recovery plus torn-tail repair (section 21.6).
- `antenna analyze [session-id...] [--peek]`: section 21.8. With no ids,
  all sessions.
- `antenna calibrate --until YYYY-MM-DD`: section 21.8.
- `antenna verify-log [session-id...]`: section 21.6. With no ids, all.
  Exit 3 on any failure.
- `antenna home [--port N] [--no-browser]`: the session home page
  (section 22).
- `antenna list`: one line per session with the list fields of section
  22.4 that a terminal needs (id, status, slots attempted of total,
  aborts, plan date) and the next command to run. Same allowlist as the
  home list; never shows record values. It never creates a data
  directory. When the directory holds no sessions, it names nearby
  directories (the data dir, the working directory and `./data`, two
  levels down) that do.
- `antenna progress`: practice progress over finished sessions (section
  23).
- `antenna train [--port N] [--no-browser]`: a training sitting with
  live feedback (section 24).
- `antenna plan new --quick`: 25 HI + 25 LO + 10 baseline slots of 100
  bits (5 s at the default 20 bits/s). Explicit flags still override.

Read-only commands (`list`, `progress`, `verify-log`, `analyze` without
`--peek`) never create the data directory or write a record. When the
directory is absent they report an empty result without locking. Inside an
existing directory they take the data lock like every command, which may
create the empty `.lock` file; that file carries no data. An absent
directory reads as empty without a lock; a writer creating it at that
moment is not serialized against the read, which can at worst report a
session as needing attention. A data directory that exists but cannot be
inspected is an I/O error (exit 3).
- `antenna` with no arguments prints help with the typical workflow and
  exits 2. `antenna --version` (`-V`) prints the version and the install
  location; `doctor` prints the same first. The version has one source,
  `antenna.__version__`, which plans record as `app_version`.

`--data-dir PATH` is accepted by every command (default
`$ANTENNA_DATA_DIR`, else `~/.antenna`, the user's home directory on every
platform). `--config PATH` defaults to `./config.toml` when that file
exists, else `config.toml` in the data directory; a missing config file
means built-in defaults. A session id argument may be the full
id, or a shortcut that exactly one listed session ends or begins with
(endings and beginnings counted together); otherwise the command exits 2
naming the matches or pointing at `antenna list`. Next-step hints show the
four-hex ending only when it is such a shortcut.

Installation: `uv tool install --python 3.12 .` from the checkout
(or `pipx install …`) puts an `antenna` command on the PATH; uv also
provides Python 3.12 if it is missing. There are no third-party runtime
dependencies; the web page ships as package data.

Config bounds (validated, exit 2 otherwise; all of these are integers):
`hold_bits` 1-10,000; `bits_per_second` 1-500; `target_hi`, `target_lo`, `baseline` 0-10,000
with `target_hi + target_lo + baseline ≥ 1`; `max_lateness_ms` 1 to
`floor(1000 / bits_per_second) − 1`; `input_modes` a non-empty subset of
`["key", "pointer"]`; prior
parameters integers 1-1,000,000.

### 21.2 Sessions, sittings and slots

- The plan fixes the total slot count and the shuffled order. Stopping
  rule: the session is complete when every slot has a terminal record.
- A sitting starts with a `sitting_start` record and processes slots in
  order. Between slots the window offers "Next" and "Stop for now".
- Each slot gets exactly one terminal record: `hold` (completed) or
  `aborted`. An abort consumes the slot; there are no retries. Aborted
  slots may contain fewer than `hold_bits` bits, including zero.
- Closing the window or choosing stop writes `sitting_end` with reason.
  Closing while armed or holding first writes `aborted` for that slot.
- After the last slot's terminal record: `sitting_end` with reason
  `session_complete`, then `session_end` with counts.
- `session run` on a complete session prints a message and exits 0.

### 21.3 Assignment and commitment

`plan new`, under the lock: generate the session id and fail if either
file already exists; build the slot list (`target_hi` × HI, `target_lo` ×
LO, `baseline` × baseline) and shuffle it with `random.SystemRandom`;
write the vault `assignment` = `{nonce: 32 random bytes hex, slots:
[{slot, condition, declared_bit}, …]}`; then the public `plan`, carrying
`assignment_commitment = sha256(canonical({"nonce": …, "slots": …}))`;
then a checkpoint. Per-slot conditions are not listed publicly in advance.
The `shown` record reveals only `condition` (`target` or `baseline`) for
that slot, never the bit. `verify-log` recomputes the commitment.

A vault file without a public log (crash inside `plan new`) is an orphan:
`verify-log` reports it as a warning, and it is never analysed.

### 21.4 Sampling schedule and timing

- Time source: `time.monotonic_ns()`; UTC timestamps from
  `datetime.now(timezone.utc)`, ISO 8601 with milliseconds and `Z`.
- On an accepted press at monotonic `t0`, bit `i` (0-based) has deadline
  `t0 + (i · 1_000_000_000) // bits_per_second` ns. Bit 0 is read
  immediately in the press handler.
- All engine calls happen on one thread, the runner (`runner.py`). Front
  ends only enqueue timestamp-free events (`press`, `release`, `focus_lost`,
  `closed`, `next`, `stop`); the runner takes the time when it dequeues an
  event, so the hold boundary is defined by accepted events, not by
  physical keys. Between events the runner waits until the next deadline,
  rounded up to whole milliseconds; on waking, if the hold is active, it
  reads exactly one bit and records the actual offset `(t_i − t0) // 1000`
  in microseconds (`offsets_us`).
- No catch-up: if a read happens more than `max_lateness_ms` after its
  deadline, that bit is kept in the record and the slot aborts with reason
  `timing` (so a timing abort can hold up to `hold_bits` bits, including a
  late final read). Since `max_lateness_ms`
  is shorter than the period, a callback that finds more than one deadline
  elapsed always aborts.
- Wake-ups carry a hold token; a wake-up from a finished hold is ignored.
- **Completion**: the hold completes at the instant bit `hold_bits − 1` is
  read on time (within `max_lateness_ms`). Any accepted release of the
  owning input (section 21.5), focus loss or close that the runner
  dequeues before that read aborts, and any dequeued after it is ignored
  for this slot. Runner order is the precedence rule; before each read the
  runner drains every event already queued.
- After completion or abort, the next slot is armed only after an explicit
  `next` (Enter, or the page's next control), and its hold needs a fresh
  press (section 21.5).
- No file I/O between press and completion. Front-end threads (HTTP
  handlers, the terminal reader) never touch the engine or the store.

### 21.5 Input

Both front ends deliver clean press and release events, so the engine
needs no auto-repeat heuristics:

- **Inputs**: `key` (Space) and `pointer` (mouse, touch or pen on the hold
  surface). `input_modes` in the plan settings lists the enabled inputs
  (default `["key", "pointer"]`).
- **Repeats** are identified by the front end (browser `KeyboardEvent.repeat`,
  kitty protocol event type 2) and never sent to the engine.
- **Fresh press required.** The engine tracks whether each input is down.
  A hold starts only from a press that arrives while the slot is ARMED and
  that input is not already down; a press while down is ignored. After a
  focus loss every input is treated as down until a release is seen, so a
  key held across focus loss cannot start a hold.
- The first input that starts a hold owns it; the other input is ignored
  until the hold ends. A release of the owning input aborts the hold (if
  it is still sampling). The owning input and the front end (`ui`:
  `web` or `term`) are logged on every hold and abort.
- Focus loss (page `blur` or `visibilitychange` to hidden; terminal focus
  report `CSI O`) during ARMED or SAMPLING aborts with `focus_lost`.
  Losing the front end (browser event stream closed, terminal hang-up,
  Ctrl-C) aborts with `window_closed` and ends the sitting.
- During a hold the front end shows the instruction and a progress line
  (bits sampled / `hold_bits`); never bit values, counts or any score.

### 21.6 Canonical JSON, hashing, verification, recovery, locking

- `canonical(obj) = json.dumps(obj, sort_keys=True, separators=(",",
  ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")`. Records
  must not contain floats (checked on write).
- Every record has `v`, `type`, `session`, `seq` (0-based, +1 per
  line), `prev_hash` (64 `"0"` for `seq` 0), `at`, and `hash =
  sha256(canonical(record without "hash"))` hex. The stored line is
  `canonical(record) + b"\n"`. New public chains use `v: 2`; vault
  and checkpoint chains remain `v: 1`. Legacy Tk public chains retain
  their original bytes and can be verified, analyzed and recovered, but
  cannot resume acquisition. A chain cannot mix versions.
- **Write order** for a completed hold: public `hold` (fsync), then vault
  `score` (fsync), then `reveal` if any. For `plan new`: vault
  `assignment`, public `plan`, checkpoint. Every write is `flush()` +
  `os.fsync()` before the next state.
- **Checkpoints**: `data/checkpoints.jsonl` is itself a chained log (its
  `session` field is `"*"`) of records `{type: "checkpoint", target_session,
  public: {seq, hash}, vault: {seq, hash}}`, appended after `plan new`,
  after every `sitting_end`, and after every `peek`. The latest checkpoint for a session must
  match the records at those seqs in both files; the files may extend
  beyond it.
- **verify-log** fails (exit 3) on: a line not byte-identical to the
  canonical re-encoding of its parse; duplicate keys; a torn tail (missing
  final newline); seq gaps; prev-hash or hash mismatch; a checkpoint not
  matching; a commitment that does not open; slot lifecycle violations
  (slots out of order, a terminal record without `shown`, two terminal
  records for one slot); a `hold` with `n_bits != hold_bits`, `len(bits)`
  or `len(offsets_us) != n_bits`, or non-increasing offsets; a vault
  `score` whose contents differ from recomputation from public bits and
  the opened assignment; a `session_end` that disagrees with the slot
  records. It reports, without failing, conditions that additive recovery
  repairs: a `hold` with no `score` yet, a `shown` with no terminal record,
  an open sitting, a complete session without `session_end`, a missing
  checkpoint after `plan new`, any `sitting_end` or any `peek`, and a
  quarantine file without its `recovered` record.  `analyze` and `calibrate` treat sessions needing
  recovery as ineligible and say so.
- **Additive recovery** (idempotent, under the lock, run by `session run`
  and `recover` after integrity checks pass): (1) for each public `hold`
  without a vault `score`, append the score recomputed from bits and
  assignment with `recovered: true`; (2) for each `shown` without a
  terminal record, append `aborted` with reason `crash`; (3) close an open
  sitting with `sitting_end` reason `crash`; (4) if all slots are terminal
  and `session_end` is missing, append it; (5) append a checkpoint if the
  latest one is behind. Each step checks before writing, so re-running is a
  no-op.
- **Torn tails** fail closed: `session run`, `analyze` and `calibrate`
  refuse the session.
  - `antenna recover --checkpoints` repairs `data/checkpoints.jsonl` only
    when the bytes after the last newline, with `\n` appended, form a
    canonical record that chains correctly (only the newline was lost); it
    appends the `\n`. Any other torn tail in the checkpoint log has no
    independent anchor, so it fails closed (exit 3, nothing changed) and
    needs manual inspection.
  - `antenna recover <session-id>` first requires the checkpoint log to be
    intact (no torn tail, chain valid); otherwise it exits 3 without
    writing. It then plans the repair of **both** session files before
    writing either: for each file, (1) if only the final newline was lost,
    append it; (2) otherwise the retained prefix (up to the last newline)
    must still contain every record covered by that session's latest
    checkpoint, else exit 3 with nothing changed; (3) if both files pass,
    before writing anything, the whole repair is rehearsed on a scratch
    copy and the result must pass verification; then, for each genuinely
    torn tail: publish it durably and exclusively as
    `data/quarantine/<session>.<stream>.seq<k>.<sha256[:16]>.torn`, where
    `k` is the seq its audit record will take, truncate to the retained
    prefix, then append a `recovered` record `{torn_bytes, torn_sha256}`
    at seq `k` of that same file, so the repair is audited in the chain it
    touched. Quarantine files beyond a log's end are pending audits: they
    must continue the log contiguously, make the session need recovery,
    and additive recovery appends their `recovered` records in order (this
    also covers a repair interrupted while writing its own audit record).
    Any other file named for the session in `quarantine/` fails
    verification. Additive
    recovery runs afterwards.
- The threat model is accidental damage and honest self-auditing; an
  unkeyed chain can be rewritten wholesale by someone with file access.
- **Locking**: a sidecar `data/.lock`, opened once per process and held for
  the whole command, non-blocking: `fcntl.flock(LOCK_EX | LOCK_NB)` on
  POSIX, `msvcrt.locking(LK_NBLCK, 1)` at byte 0 on Windows. Busy → exit 2
  "another antenna process is using the data dir". Every command that
  reads or writes the data dir takes it.

### 21.7 Record types

Common fields on every record: `v`, `type`, `session`, `seq`,
`prev_hash`, `hash`, `at` (UTC ISO). Public log:

| type | fields |
| --- | --- |
| `plan` | `app_version`, `settings` {`hold_bits`, `bits_per_second`, `max_lateness_ms`, `input_modes`, `feedback`, `source`, `generation`, `channel`: `"explicit"`, `mental_mode`: null}, `slots` {`total`, `target_hi`, `target_lo`, `baseline`}, `assignment_commitment`, `primary_metric`: `"hi_lo_separation_within_session_permutation"`, `stopping_rule`: `"all_slots_attempted"`, `prior` {`alpha`, `beta`} |
| `sitting_start` | `sitting` (int, from 1), `next_slot` |
| `shown` | `slot`, `condition` (`target` or `baseline`) |
| `hold` | `slot`, `ui` (`web`/`term`), `input` (`key`/`pointer`), `started_at`, `ended_at`, `n_bits`, `bits`, `offsets_us`, `max_lateness_us`, `source`, `generation` |
| `aborted` | `slot`, `reason` (`release`, `focus_lost`, `window_closed`, `timing`, `crash`), `ui` (`web`/`term`, or null for `crash`), `input` or null, `started_at` or null, `n_bits` (0 to `hold_bits`), `bits`, `offsets_us`, `source`, `generation` (copied from the plan) |
| `reveal` | `slot` (delayed feedback only, written before sending the result; not proof it was seen) |
| `peek` | `slots_attempted`, `command` |
| `sitting_end` | `sitting`, `reason` (`user_stop`, `window_closed`, `session_complete`, `crash`) |
| `session_end` | `completed`, `aborted`, `aborted_by_reason` {reason: count} |
| `recovered` | `torn_bytes`, `torn_sha256` |

Vault:

| type | fields |
| --- | --- |
| `assignment` | `nonce`, `slots` [{`slot`, `condition`, `declared_bit`}] |
| `score` | `slot`, `declared_bit` (0/1/null), `n_bits`, `ones`, `matches` (null for baseline), `recovered` (bool) |
| `recovered` | `torn_bytes`, `torn_sha256` |

Checkpoint log (`data/checkpoints.jsonl`, `session: "*"`): `checkpoint`
{`target_session`, `public` {`seq`, `hash`}, `vault` {`seq`, `hash`}} and
`recovered` {`torn_bytes`, `torn_sha256`} (reserved; Phase 0 never
truncates the checkpoint log).

### 21.8 Analysis and calibration contract

Eligibility: only sessions that pass `verify-log` and need no recovery;
only completed `hold` records are scored; aborted slots are counted.
Reports print raw counts and denominators beside every rate and `n/a` for
empty groups.

**Labels.** A per-session result is **confirmatory** only if the session
is complete, its feedback was `none`, and it has no `peek` and no
`recovered` (truncation repair) records in either file.
Everything else — incomplete sessions viewed with `--peek`, `delayed`
feedback, and pooling across sessions chosen after the fact — is labelled
**exploratory**. Confirmatory pooling across sessions needs a
pre-registered batch, which is a Phase 1 feature.

`analyze` on an **incomplete** session prints progress only (slots
attempted, completed, aborted by reason) unless `--peek` is given, in
which case a `peek` record is appended to that session's log, fsynced, and
covered by a new checkpoint **before** any outcome is displayed, so a
later truncation repair cannot remove it. Peek
counts appear in every later report of that session.

Per session:

1. **Primary — HI−LO separation.** `d = mean(ones/n over completed HI
   holds) − mean(ones/n over completed LO holds)`. Two-sided permutation
   p-value from 20,000 relabellings of that session's completed target
   holds, preserving its completed HI and LO counts; RNG
   `random.Random(int(sha256(session_id)[:16], 16))`; `p = (1 + #{|d*| ≥
   |d|}) / 20001`. Requires at least 2 completed HI and 2 completed LO
   holds, else `n/a`. The test is of the sharp null that every completed
   hold's bits would have been identical under the other label, and it
   assumes that which slots complete does not depend on the label;
   aborts by assigned arm are printed next to it so that assumption can
   be judged.
2. **Ones fraction per condition** (HI, LO, baseline): counts and
   equal-tailed 95% Jeffreys interval (Beta(0.5, 0.5) prior).
3. **Lean (secondary, model-based, assumes IID bits)**: matches over
   completed target holds, posterior `Beta(alpha + m, beta + n − m)` using
   that plan's prior; mean, equal-tailed 95% interval, strength label and
   sign (section 9).
4. **Minimum detectable lean** (IID approximation): `1.401 / √(target
   bits)`, `n/a` at zero bits.
5. **Aborts**: by reason and by assigned arm (HI, LO, baseline), timing
   aborts, peeks, feedback setting.

Pooled (exploratory, sessions given on the command line or all eligible;
incomplete sessions contribute only with `--peek`, which records a `peek`
in each):

- **Stratified separation**: `D = Σ w_s d_s / Σ w_s` over sessions with at
  least one completed HI and one completed LO hold, `w_s = h_s l_s /
  (h_s + l_s)` (completed HI and LO counts). Permutation: relabel within
  each session independently (preserving its counts), 20,000 draws, RNG
  seeded from sha256 of the sorted, comma-joined session ids. Labels are
  never exchanged across sessions. If no session has both a completed HI
  and a completed LO hold, `D` and its p-value are `n/a`.
- Every report states: a separation means the completed holds' bits
  differed by assigned arm; reading it as an effect on the bits alone
  assumes acquisition and completion did not depend on the arm, which the
  abort-by-arm table lets the reader check.
- **Lean**: summed per condition key `explicit|-|<feedback>|<source>` and
  only across sessions with the same prior; otherwise shown per prior.

`stats.py` computes Beta quantiles by bisection on the regularized
incomplete beta function (continued fraction, Lentz's method, with
`math.lgamma`), to 1e-10, tested against closed forms (Beta(1,1),
Beta(2,1), Beta(1,2)) and symmetric cases.

`calibrate --until YYYY-MM-DD`: cutoff is UTC midnight starting that date,
exclusive; eligible sessions are complete, verified, need no recovery,
have `session_end.at` before the cutoff, and share the configured prior
(others are listed as skipped). Key `explicit|-|<feedback>|<source>`;
each key is fitted independently. No eligible sessions, or zero completed
target holds, → exit 2. Output `data/channel/channel-<hash12>.json`
containing canonical JSON of `{v: 1, created_at, cutoff, prior, keys:
{key: {alpha, beta, holds, bits}}, inputs: [{session, public_head,
vault_head}] sorted by session}`, where `hash12` is the first 12 hex of
its sha256. Derived values (mean, interval, label) are printed, not
stored, so the file stays float-free.

### 21.9 Front ends

Both are deliberately minimal: a dark field, one large word (`HI`, `LO`,
`BASELINE`), a small line under it ("push the stream up", "push the stream
down", "hold, don't send"), a hairline progress line along the bottom
edge, a faint slot counter ("7 / 120") and a faint key hint between slots
("enter next · esc stop"). After a hold: "sealed", or the abort reason and
"slot used"; with `delayed` feedback after a completed target hold:
"matches 104 / 200". Keys: Space holds, Enter next, Esc stop.

**Web (`--ui web`, default).** `web.py` serves on `127.0.0.1` only, on
`--port` or a free port, using `http.server.ThreadingHTTPServer`.

- Generate a 256-bit random token per sitting. The browser launcher opens
  a private temporary file that redirects to the local URL with a token
  fragment; remove the file on attach or shutdown. `--no-browser` prints
  the private URL. The page removes the fragment and supplies the token
  only in the `X-Antenna-Token` header on `GET /events` and `POST /input`.
- Require the canonical `127.0.0.1:<port>` Host and, on POST, the exact
  local Origin and the stream's client ID. Serve the static page at `/`.
  Use no CORS, no framing, no request logs and no caching of sitting data.
  Bound request body size, handler count and socket timeout. The OS user
  account, browser and vault are trusted; this is not a multi-user service.
- `GET /events` streams only the current cue, subline, counter, progress,
  status and hint (plus phase and sequencing metadata). One client attaches
  per sitting. Delayed target feedback may display only match count and
  denominator after sealing and persisting its `reveal` record. Wait
  briefly for paint acknowledgement before advancing.
- Serialize numbered `POST /input` requests carrying `n`, `kind`, `input`
  and `seq`. End the sitting on a sequence gap or lost stream; a 200 ms
  heartbeat with a 600 ms timeout protects an active hold. A fresh press
  must carry the rendered cue's sequence; controls are queued ahead of
  sampling. Between slots, pointer users get Next and Stop for now buttons
  outside the hold surface; both are hidden during a slot.
- The page uses `pointerdown`/`pointerup`/`pointercancel` with pointer
  capture on the full-window hold surface, `keydown`/`keyup` for Space
  with `event.repeat` presses dropped, and `blur`/`visibilitychange` for
  focus loss.
- If the event stream closes (tab closed, browser quit) the runner treats
  it as `closed`: an armed or sampling slot aborts with `window_closed` and
  the sitting ends. If no stream connects within 60 s of start, the sitting
  ends without showing a slot. The server stops when the sitting ends;
  the page then says it can be closed.
- The page is `antenna/web/index.html`, one self-contained file (inline CSS
  and JS, no external requests), loaded with `importlib.resources`.

**Terminal (`--ui term`).** For machines without a desktop, including over
SSH. POSIX only in Phase 0 (`termios`); Windows uses the web front end.

- Requires stdin and stdout to be a terminal that supports the kitty
  keyboard protocol. Detection: send `CSI ? u` then `CSI c`; if a
  `CSI ? <flags> u` reply arrives before the primary device attributes
  reply, enter the alternate screen, push the required flags there,
  and query again. Proceed only when
  all three flags are reported. Otherwise exit 2 with a message naming
  supporting terminals (kitty, foot, WezTerm, Ghostty, recent iTerm2) and
  suggesting `--ui web`.
- Enables flags 1 + 2 + 8 (`CSI > 11 u`: disambiguate, report event
  types, all keys as escape codes) and focus reporting (`CSI ? 1004 h`),
  uses the alternate screen, and restores everything on exit, including on
  exceptions and SIGTERM/SIGHUP.
- Space: `CSI 32 ; <mods>:<type> u` with type 1 press, 2 repeat (dropped),
  3 release; Enter (13) next; Esc (27) stops between slots; Ctrl-C closes. `CSI I` / `CSI O`
  focus in/out. Input is `key` only (no pointer).
- A reader thread parses bytes into events for the runner; the renderer
  redraws only on state changes and progress (no more than the bit rate).

### 21.10 Phase 0 tests

- Canonical encoding golden vector: a fixed record's bytes and sha256.
- Store: append/verify round-trip; one flipped byte fails; non-canonical
  line fails; torn tail fails; `recover` restores a record that lost only
  its newline, quarantines a genuinely torn uncheckpointed tail, and fails
  closed (no change) when truncation would drop a checkpointed record;
  `recover <session-id>` exits 3 without writing when the checkpoint log
  is torn, and writes neither session file when only one passes; a peek
  that was displayed and then had its public record torn (checkpoint
  intact) makes `recover` refuse the truncation and `analyze` refuse the
  session; an interrupted truncation leaves a quarantine file and the next
  recovery appends the missing `recovered` record;
  `recover --checkpoints` restores a lost newline and fails closed on any
  other torn tail; suffix
  truncation detected via checkpoint; float rejected on write; lock
  contention between two processes (`subprocess`) yields exit 2.
- Recovery: simulated interruption after every durable write of a hold,
  a sitting end and `plan new`; additive recovery restores a valid
  session; a second run is a no-op; orphan vault reported.
- Protocol: slot counts and shuffle; commitment opens; `shown` never
  reveals the bit; the public log contains no `declared_bit`, `matches`
  or `ones` fields; session-id collision refused.
- Engine (fake clock, scripted events, `DeterministicSource` in test
  mode): no bits before press; exactly `hold_bits` bits; offsets equal the
  schedule under an on-time clock; early release aborts with partial bits;
  release processed before the last read aborts, after it is ignored;
  a quick release and re-press aborts; holding past completion starts
  nothing; a key still held from the previous slot cannot start the next
  hold; after focus loss a key needs a release first;
  focus loss and close abort; lateness over the limit aborts with
  `timing`; stale callbacks ignored; second input ignored while held;
  aborts consume slots; `session_end` after the last slot.
- Analysis edge cases: pooled `n/a` when no session has both arms;
  pooling skips incomplete sessions' outcomes unless `--peek` is given (and
  then records a `peek` in each).
- Stats: Beta quantile values; permutation reproducibility and a
  known-answer case; Jeffreys intervals; minimum detectable lean.
- Analysis: incomplete session without `--peek` shows no outcomes; with
  `--peek` writes and checkpoints a `peek` record before showing outcomes
  and labels exploratory; a session whose uncheckpointed tail was repaired
  (`recovered` present) is never labelled confirmatory; synthetic
  sessions with `SimulatedSenderSource(q=0.7)` give a small p and
  `moderate`/`toward`, `q=0.3` gives `away`; **a known-answer case with
  two sessions of different source bias and opposite HI/LO allocation and
  no effect within sessions gives no pooled signal** (and would under
  global relabelling).
- Calibrate: cutoff exclusivity, empty and zero-target exit 2, file hash
  stable under a fixed clock.
- Sources: deterministic unpacking vectors.
- Runner: event ordering (events queued before a deadline win), drain
  before read, stale wake-ups ignored, `closed` aborts and ends the sitting.
- Web: full sitting driven over HTTP and SSE against a real server;
  requests with a wrong or missing token, a foreign `Origin`, or a foreign
  `Host` get 403 and change nothing; a second event stream gets 409; a
  dropped stream during a hold aborts with `window_closed`; the page is
  served from package data and makes no external requests.
- Terminal: the kitty parser on recorded byte sequences (press, repeat,
  release, Enter, Esc, focus in/out, split reads); a full sitting through
  a pseudo-terminal (`pty`) that answers the capability query; refusal
  with exit 2 when the query goes unanswered; terminal state restored.
- Real browser: one smoke run of the page in a real browser, holding with
  the pointer and with Space. A manual checklist per platform and front
  end, recorded in `PROGRESS.md`: full Space hold, Space released early,
  quick double tap, pointer dragged off the window, switching tabs or
  windows mid-hold, closing the tab mid-hold, release within one period of
  the last deadline.

## 22. Session home (Phase 0 addendum)

A browser page for managing sessions in one data directory: list them,
create a plan, start or continue a sitting, verify, repair, and read
reports. It adds no record types and changes no analysis. Every rule of
section 21 still holds; this section adds a second way to reach the same
operations. Where the two differ, section 21 wins.

### 22.1 Command and process

- `antenna home [--port N] [--no-browser]` (with `--data-dir` and
  `--config` as usual) serves the home page on `127.0.0.1`. Unless
  `--no-browser` is given, it opens the page through the private launch
  file of section 21.9. **It always prints the private home URL**
  (token in the fragment) to stdout, and that URL works for the life of
  the process, so a closed tab can be reopened. Loading a fresh fragment
  replaces that tab's stored token.
- The process takes the data-dir lock at start and holds it until exit.
  Meanwhile other `antenna` commands on that directory exit 2 for the lock.
  The page header shows the absolute data directory.
- Handlers for SIGINT, SIGTERM and SIGHUP are installed on the main
  thread for the whole lifetime. A signal or `POST /api/quit` is a
  **shutdown request** (section 22.2).
- Closing the tab stops nothing.

### 22.2 Operation model

- **One worker thread does all store, engine, verification, recovery and
  analysis work.** HTTP handlers only authenticate, read and validate
  the bounded body, reserve, and wait for the worker's result. They never
  touch the store.
- **Reservation.** Before any store access, including the checks before a
  sitting, a handler takes the single operation reservation with a
  non-blocking atomic acquire. If it is held, the reply is 409
  `{code: "busy"}`. The body has already been read in full, so nothing
  stays half-read. A sitting keeps the reservation through recovery,
  attach, the runner, its final writes and checkpoint, and shutdown of
  the sitting server. Only then is it released.
- Every operation opens fresh store objects (`ChainLog`, `LogState`);
  nothing that caches a log head outlives an operation.
- Busy state is held in memory. `GET /api/state` and `POST /api/quit`
  never need the reservation.
- **Shutdown request.** New work is refused with 409
  `{code: "shutting_down"}`. Then:
  - a non-sitting operation runs to completion;
  - a sitting still waiting for its page to attach is cancelled, and it
    ends without showing a slot, as in the section 21.9 no-connect case;
  - a running sitting gets the runner's `interrupted` path, the same as
    Ctrl-C under `session run`. An armed or sampling slot aborts with
    `window_closed` and `sitting_end` is written.

  After that the sitting server closes, the worker stops, the lock is
  released and the process exits 0.
- **Failure after handoff.** If the sitting stops on a write or
  entropy-read error after `/sit` has replied, the runner's failure path
  ends the sitting. The sitting page shows the failure and the home link.
  The sitting server closes and the reservation is released. The worker
  keeps serving, and the list then shows the session as
  `needs recovery` or `torn`.
- **Process death** (SIGKILL, power loss) is the section 21.6 crash
  case. The next Start runs the same additive recovery as `session run`,
  and the interrupted slot gets exactly one terminal record.

### 22.3 Status, eligibility and actions

**Global.** If `checkpoint_log_errors` is non-empty, a banner says the
checkpoint log is damaged and every session action except Verify is
disabled. The banner offers **Repair checkpoint log**, which is
`recover --checkpoints` and may be refused (section 21.6).

**Per session**, first match wins:

1. `missing`: the public log is absent but the session is
   checkpointed. Only Verify is offered.
2. `torn`: verification has errors and a torn tail (`chk.torn`). It
   offers **Repair torn tail**, which is `recover <id>` (`repair_torn`
   then `additive_recover`). The repair may be refused, for example when
   truncation would drop a checkpointed record. A refusal changes nothing,
   is shown as such, and the status stays `torn`.
3. `failed`: any other verification error. Only Verify is offered.
4. `needs recovery`: `chk.needs` is non-empty. It offers **Recover**
   (`additive_recover`). Start is also allowed, because `session run`
   recovers first.
5. `complete`: `session_end` is present.
6. `in progress`: at least one slot has a terminal record.
7. `planned`: no slot has a terminal record, including after sittings
   that ended without showing a slot.

When the plan record cannot be read (statuses 1 to 3), only the id and
status are shown. An I/O error while reading one session's files makes
that row `failed` (code `io_error`); the other rows still list.

**Start or Continue** is offered only when the status is `planned`,
`in progress` or `needs recovery`, the plan is `v` 2 or later (Tk-era
plans cannot resume), and the plan's source and generation match this
install (the `SessionController` construction check). Other sessions
keep Report and Verify. The server applies the same rules to a direct
`/sit` request and replies 409 `{code: "not_eligible"}`.

`calibrate` and `doctor` stay CLI-only.

### 22.4 Blindness

- **List fields are an allowlist:** id; plan time (UTC); slot totals by
  condition, feedback, hold bits, rate and input modes from the public
  `plan`; status; slots attempted, completed and aborted, with aborts by
  reason; sitting count; peek count; time of the last record. They are
  computed from record types, those plan fields, `aborted.reason` and
  the `at` of the last record. Slots attempted counts `hold` plus
  `aborted` records, as in progress reports, so a `shown` slot awaiting
  recovery is not counted until recovery writes its terminal record.
  Rows with status `torn`, `failed` or `missing` show the id and status
  only. No other field of any record is
  copied, because public `hold` records contain bits (section 21.7). Aborts by assigned arm, ones, matches and declared bits
  are never shown in the list.
- **Diagnostics use fixed codes.** Verify, recover and status responses
  carry codes from a fixed table (`ok`, `torn_tail`, `missing_log`,
  `chain_broken`, `checkpoint_mismatch`, `schema_invalid`,
  `needs_recovery`, `refused`, `io_error`, …) and fixed text for each code.
  They never carry raw verifier or recovery messages, record values,
  hashes or quarantine filenames, because those can be derived from torn
  holds or vault scores. The CLI remains the way to see full diagnostics.
- **Report** for one session goes through the `analyze` path with
  `peek=False`, so an incomplete session shows progress only. The
  response carries the report lines of eligible sessions only. A session
  that `analyze` marks ineligible, on either verification pass, is
  returned as `{ok: false, code}` with a fixed code (`failed`, `torn`,
  `needs_recovery`, `failed_after_peek`).
- **No report response ever uses `Report.text()` or `Report.ineligible`
  text.** Single and pooled responses are built from the per-session
  lines of the sessions that were eligible in that `analyze` call, the
  pooled block when there is one, a fixed code for every ineligible
  session, and the section 21.8 interpretation caveat whenever any outcome
  is shown. Ineligibility text can name a quarantine file.
- **Peek** is offered only for a session whose status is `in progress`
  or `planned` and that verifies cleanly. A peek request for any other
  session is 409 `{code: "not_eligible"}` and writes nothing; verification
  rejects a peek after the last slot. It needs `{peek: true, confirm: "<id>"}`, where `peek` is the JSON
  value `true` and `confirm` equals the session id exactly. Anything else
  is 400 and writes nothing. The page asks the user to type the id and
  warns that the session becomes exploratory for good. The server then
  calls the `analyze --peek` path. That path writes, fsyncs and
  checkpoints the `peek` record, verifies again, and formats outcomes
  only if the second verification is clean. Otherwise the session is
  reported ineligible and no outcome bytes are sent.
- **Pooled report** runs `analyze` with `peek=False` over the ids of
  sessions whose status is `complete`. The zero and one rules apply to
  the sessions still eligible after that call. With zero the reply is
  `{code: "no_complete_sessions"}` plus fixed codes for any that failed.
  With one it is that session's report and no pooled block, matching
  the CLI. It never peeks.

### 22.5 HTTP contract

The web rules of section 21.9 apply, with a separate home token (256 bits,
random per process).

- `GET /` serves the static, token-free page
  `antenna/web/home.html` (self-contained, the same CSP and headers as
  the sitting page). Every `/api/*` request needs exactly one Host header, equal to the
  canonical one, and the token in `X-Antenna-Token`, checked before anything is read or done.
  Otherwise the reply is 403. A POST also needs exactly one `Origin`
  header equal to the home origin; a missing, `null`, foreign or
  duplicated Origin is 403. A POST also needs `Content-Type:
  application/json`, otherwise 415.
- GETs have no body. A POST body is at most 16 KiB (413 above that) and
  must be a JSON object with exactly the documented keys and types,
  otherwise 400. Session ids must equal an id the data directory already lists (public
  logs or checkpoint targets), checked before any path is built,
  otherwise 404.
- `OPTIONS` gets 405 with no CORS headers. No response carries CORS
  headers. Cross-origin form posts fail the Origin and Content-Type
  checks.
- Replies are JSON. Success is 200 `{ok: true, …}`. A verification failure
  or a refused recovery is 200 `{ok: false, code, text}`. Busy or not
  eligible is 409. An I/O failure is 500 `{code: "io_error"}`. The page
  renders every diagnostic as text, never as HTML.

| Request | Body | Effect |
| --- | --- | --- |
| `GET /api/state` | none | data dir, version, `busy`: `null`, `"operation"`, `"sitting"` or `"shutting_down"` |
| `GET /api/sessions` | none | global banner and the list (section 22.4) |
| `POST /api/train` | `{}` | start a training sitting (section 24); same handoff and replies as `/sit` |
| `GET /api/progress` | none | practice progress (section 23); 409 `checkpoints_damaged` while the banner is active |
| `POST /api/plans` | optional `hi`, `lo`, `baseline`, `hold_bits`, `rate`, `max_lateness_ms` (integers), `feedback` (`"none"` or `"delayed"`) | `plan new`; returns the id |
| `POST /api/sessions/<id>/sit` | `{}` | section 22.6; returns `{url}` |
| `POST /api/sessions/<id>/report` | `{peek: bool, confirm?: string}` | report text |
| `POST /api/report` | `{}` | pooled report text |
| `POST /api/verify` | `{sessions: [id, …]}` (empty = all) | codes per session |
| `POST /api/sessions/<id>/repair` | `{}` | Repair torn tail (`torn` only) |
| `POST /api/sessions/<id>/recover` | `{}` | Recover (`needs recovery` only) |
| `POST /api/repair-checkpoints` | `{}` | `recover --checkpoints` |
| `POST /api/quit` | `{}` | shutdown request |

Reports use POST because a peek writes, and because every report should
pass the Origin check.

**Plans.** Before writing anything, `/api/plans` checks
`checkpoint_log_errors` and replies 409 `{code: "checkpoints_damaged"}`
if there are any, as the CLI does. Each request copies the loaded config, applies its overrides to
the copy, and validates the copy with the section 21.1 bounds. A request that
fails validation writes nothing, and the next request starts from the
config again. A bounds failure is 400 with the validation message. A
write failure inside `plan new` is 500 `{code: "io_error"}`. It can leave
the durable states of section 21.6 (an orphan vault, or a plan awaiting
its checkpoint), and these are reported and recovered as there.

### 22.6 Sitting handoff

1. The worker runs the checks and additive recovery of `session run`.
   If the session is complete afterwards (for example, a crash after the
   final `shown` that recovery closes with `session_end`), the reply is
   200 `{ok: true, code: "complete"}` with no URL. The page shows that and
   reloads the list. Otherwise the worker binds and starts a section 21.9
   `WebFrontEnd` with its own port and token. It opens no browser and writes no launch file. A bind
   failure is 500 `{code: "bind_failed"}`, and the reservation is released.
2. The reply to the initiating `/sit` request alone carries
   `{url}`, the sitting's private URL. The page navigates to it with
   `location.assign`, which keeps home in the tab's history, so Back
   returns there even after the sitting server has stopped. The URL is never logged, stored or sent to
   any other tab.
3. The 60 s attach timeout of section 21.9 applies. Without an attach the
   sitting ends without showing a slot, the sitting server closes and the
   reservation is released. From the moment a stream claims the client,
   any failure, including one while response headers are written, delivers
   `closed` to the runner. So a tab that drops during attach cannot leave
   home busy.
4. The sitting URL's fragment carries the home port next to the
   sitting token (`#<token>&home=<port>`). The page keeps the token in
   memory only. The home port is not secret, so it is also kept in the
   sitting origin's `sessionStorage`, which survives a reload. The page
   shows a token-free link to the home origin when the sitting ends,
   when its stream is lost before a final view, and when a reloaded page
   cannot attach. A reload after the sitting server has stopped cannot
   load anything; Back or the printed home URL returns home. Back on home, the page takes its token from
   `sessionStorage`, which is per origin and per tab. While `busy` is still `"sitting"`
   during teardown, the page polls `GET /api/state` every 250 ms for up
   to 10 s before loading the list. A tab without a stored token shows
   "open the URL printed in the terminal".
5. The two tokens are independent. The sitting token lives only in that
   page's memory. Neither token is accepted on the other origin.

The `--ui term` sitting is not offered from home.

### 22.7 Tests

- **Operation model:** two concurrent `/sit` requests produce one sitting
  and one 409. A report, recovery or plan request during an operation or
  a sitting is 409 and writes nothing. `GET /api/state` answers
  throughout. Store calls happen only on the worker thread (asserted with
  an instrumented store).
- **Shutdown:** quit or SIGTERM while waiting for attach writes nothing
  after recovery and releases the lock. During a hold it aborts with
  `window_closed` and writes `sitting_end`. During an operation, the
  operation completes first. After each, `antenna verify-log` passes in a
  subprocess. A home process killed with SIGKILL after `shown` is
  recovered by the next Start, which writes one terminal record for the
  slot.
- **Lock:** while `home` runs, `antenna plan new` in a subprocess exits 2.
- **Statuses:** each of `planned` (including after a no-attach sitting),
  `in progress`, `complete`, `needs recovery` (attempted count before and
  after recovery), `torn` with repairable and
  protected tails (a refusal changes nothing), `missing`, `failed`, and the
  damaged-checkpoint banner. A malformed plan makes its own row fail while
  the other rows still list. A Tk-era plan is not offered Start. Every
  ineligible direct `/sit` gets 409.
- **Blindness:** responses from `/api/sessions`, `/api/verify`, the repair
  endpoints and progress-only reports, for sessions with a torn incomplete
  hold and a torn vault score, contain no `ones`, `matches`,
  `declared_bit`, bits arrays, sha256 hex strings or quarantine filenames.
  A vault reader that raises outside verification proves the list never
  opens a vault directly.
- **Peek:** a missing or mismatched `confirm`, or a non-boolean `peek`,
  is 400 and writes nothing. A peek on a complete or failing session is
  409 and writes nothing. A quarantine fault injected before the second
  verification yields `failed_after_peek` and no quarantine name in the
  response. A valid peek leaves the `peek` record and its
  checkpoint on disk before the response. A failure in checkpointing or
  in the second verification yields no outcome bytes.
- **Pooled:** zero, one and two complete sessions; incomplete sessions
  excluded with no peek written; a quarantine fault injected between
  selection and `analyze` gives a fixed code and no quarantine name.
- **Plans:** an override does not leak into the next request, including
  after a failed one. With a torn checkpoint log, `/api/plans` is 409 and
  creates no files. A write failure injected between the vault and
  public writes is 500, and `verify-log` then reports the orphan vault. Unknown keys and out-of-bounds values are 400.
- **HTTP:** missing or wrong token, foreign or duplicate Host, missing, `null`,
  duplicate or foreign Origin, wrong content type, oversized body, unknown
  id, path-like id: each gets its documented code and changes nothing.
  `OPTIONS` gets 405 without CORS headers. No request is logged.
- **Handoff:** `/sit` returns a URL whose sitting completes over HTTP and
  SSE as in the section 21.10 web test. Home is 409 meanwhile. After the
  sitting the list shows the new counts. A crash after the final `shown`
  makes the next `/sit` return `code: "complete"` with no URL, and leaves
  a session that verifies. When the stream is lost mid-sitting, the
  sitting page shows the home link. A stream that fails while
  sending headers ends the sitting. The home token is rejected by the
  sitting server and the sitting token by home.
- **Failures:** an unreadable session file gives one `failed` row while
  the other rows list. An entropy-read error injected mid-sitting ends the
  sitting and releases the reservation, after which the list shows the
  session needing recovery. Single and pooled outcome reports include the
  interpretation caveat.
- **Real browser:** one smoke run that lists sessions, creates a plan,
  sits two slots, returns to the list in the same tab, and reopens home
  in a new tab from the printed URL.

## 23. Practice progress

Antenna is used as a practice space: a person sits sessions over weeks
and wants to see how they go. Progress is a read-only view over
**finished sessions only**, under the same rule as `analyze` without
`--peek`: a session contributes outcomes only when it is complete and
verifies cleanly (no errors, no pending recovery). Completion is read from
the public log (`session_end`) before any verification; unfinished
sessions are counted and never verified for scores or scored, so viewing
progress never peeks and never writes. Before treating a session as
unfinished, its public log alone is checked: a missing, torn or broken
public log, or one that no longer extends its latest checkpoint, counts
under "need attention", not "unfinished". A session whose own files cannot
be read, or that fails verification, also counts under "need attention"
and the other rows still show. I/O errors on shared files (the checkpoint
log, the sessions directory) fail the request (CLI exit 3, home 500). While the checkpoint log is damaged, progress is refused (CLI
exit 3; home 409 `checkpoints_damaged`).

Per finished session:

- date (UTC date of `session_end`), id, completed target holds, hold
  length in seconds, aborts, minutes of holding (sampled bits of completed
  and aborted holds over the rate);
- **your way**: matches / target bits, where a match is a one on a HI
  hold and a zero on a LO hold (baseline holds are excluded);
- **luck range**: the central 95% range of the share of matches under a
  fair coin: exact Binomial(bits, ½) 2.5% and 97.5% quantiles divided by
  bits up to 5,000 bits, and the normal approximation
  `0.5 ± 1.96·sqrt(0.25 / bits)` above that, always within 0-100%; both
  views say so in a footnote;
- **kind**: `measured` for `feedback none`, `practice` for `feedback
  delayed`; notes `peeked` and `repaired` when the analysis label would be
  exploratory for those reasons;
- the running total of its kind up to and including that session, in
  order of the full `session_end` time, then id.

A finished session without completed HI or LO holds (baseline-only, or
every target hold aborted) still shows its row with aborts and time; its
share, luck range and dot are "n/a" and it adds no bits to the totals.
Rates and ranges use only completed target bits.

Totals are reported separately for `measured` and `practice`, each with
its own luck range and a plain verdict: within, above or below the luck
range. Wording follows the demo: lead with the share of bits that went
the way the cue asked; no hypothesis tests or p-values in this view.
`analyze` remains the place for the primary permutation test.

Home shows the same data under **Progress**: a summary line, a chart
(one dot per session with its luck range as a bar, a running-total line
per kind) and the table. All values are rendered as text or SVG
attributes, never HTML.

Tests: only complete sessions are scored and unfinished ones are
counted, without their vault being read for scores; the view writes
nothing (no peek, no data directory, files byte-identical); matches and
bits equal the vault scores; running totals and their order; kinds
totalled separately; exact luck ranges for small sessions; sessions
without target bits; a per-session read error; refusal on a damaged
checkpoint log over CLI and HTTP; token required.

## 24. Training mode

Measured sessions (sections 21-23) are blind tests. **Training** is a
separate mode for learning: the person picks HI or LO, holds for as long
as they like, and watches the raw bits move a bar while they hold, so they
can notice what success feels like and repeat it. Training is never
blind and never confirmatory. It shares the hold machine, bit source,
timing rules, canonical encoding and append-only chained logs, and keeps
its own files, reader and totals so it can never mix with measured
sessions.

### 24.1 Sitting and lifecycle

- `antenna train [--port N] [--no-browser]` runs one training sitting in
  the browser (web front end only). The CLI holds the data lock from
  `cli.main` for the whole command. Home offers the same as **Train**
  (`POST /api/train`, body `{}`), which home runs under its own process
  lock and the same `sitting` reservation as `/sit`, through the same
  handoff, supervision, final writes and listener close (section 22.6).
  Home's preflight for Train is separate from `/sit`'s: there is no
  session id, recovery or checkpoint step.
- `/api/train` replies like `/sit`: 200 `{ok: true, url}`; 409
  `{code: "busy"}`, `{code: "shutting_down"}` or, while the checkpoint
  banner is active, `{code: "not_eligible"}` (Train obeys the banner like
  every action except Verify); 500 `{code: "bind_failed"}` or
  `{code: "io_error"}`.
- **Order.** Bind the listener; wait for the page to attach (the launch
  file is removed at attach, as today); only then does the runner thread
  allocate the training id and write `training_start`. A bind failure,
  attach timeout or shutdown before attach leaves no training file.
- **Paths.** Home resolves the data directory's absolute path once at
  start and serves `/api/state` from that cached value, so no request
  path touches the filesystem outside a reservation while a hold samples.
- **Settings.** `bits_per_second`, `max_lateness_ms` and `input_modes`
  come from the config `[hold]` section, as for plans; the source is
  `os_entropy`. `max_hold_bits` is fixed at 12,000 (10 minutes at the
  default 20 bits/s), a safety stop, not a session length.
- **Target.** The armed view shows the current target, HI or LO, set with
  buttons or keys (Up or H for HI, Down or L for LO). The first hold of a
  sitting needs an explicit choice; the choice then stays until changed.
  A target change is accepted only between holds; it renders a new armed
  view. A press starts a hold only if the page had painted the current
  armed view (section 21.4: the press carries the last acknowledged view
  sequence and it must equal the armed sequence), and the hold's target is
  fixed at that accepted press.
- **Hold.** The training controller wraps `HoldMachine` and `InputState`
  (section 21.4 rules unchanged: events queued before a deadline are
  processed before the read, bit 0 is read at the first tick after the
  press, no file I/O while sampling). A hold samples for as long as its
  input stays down and ends with one `end` reason:
  `release`, `focus_lost`, `timing` (a late bit, including a late final
  bit at the limit), `limit` (bit 12,000 read on time), `user_stop` (Stop
  during a hold), `window_closed` (page closed, stream lost, liveness
  expiry, queue overflow or process shutdown) or `source_error` (an
  entropy read failed; the bits read before it are kept).
- **Seal path.** Every ending goes through one path: leave sampling, then
  write one `training_hold` with every bit sampled, if there was at least
  one; then, for `user_stop`, `window_closed` and `source_error`, write
  `training_end` (`user_stop`, `window_closed` or `failed`); then render.
  A hold that ends before its first bit writes nothing. After a hold that
  does not end the sitting, the runner renders a new armed view (a fresh
  sequence; a fresh press is needed, and a key held through a focus loss
  must be released first, as today). Stop between holds writes
  `training_end(user_stop)`.
- **Write failures.** If an append fails, the controller writes nothing
  more (no retry, no `training_end`) and the page shows the fixed failure
  text. The log keeps whatever reached the disk; the reader treats it
  under 24.3.
- **Lost bits.** Bits of a hold are lost only if the process dies before
  or during that hold's append, or the append fails before the record
  reaches the disk (then nothing more is written, as above).

### 24.2 Events and views

**Events** (`/input`, same token, client, origin and ordering checks as
section 21.9). Training adds two kinds, validated in the web layer before
anything is queued (invalid shape: 400):

- `target` with `target` 0 or 1 (an integer);
- `mark` with `hold` (an integer: the `seq` of the hold the page is
  showing) and `note` (a string of at most 200 Unicode code points that
  encodes as UTF-8; empty allowed). The training request body limit is
  4,096 bytes.

On the runner thread a target change during a hold, a mark during a
hold, a mark for any hold other than the latest written one, and a
second mark of a hold are ignored without a write. Expected races are
answered 204 like any accepted event, so the page never treats them as a
disconnect.

**Views** are training views, separate from the measured `View`, which is
unchanged and still never carries bits or tallies.

- `armed`: target (or none yet), the last hold's result (`seq`,
  `matches`, `n`, `end`, and the saved note if it was marked) and the sitting so far (bits,
  matches, and the same for HI and LO), so the result and the **Felt
  right** control stay visible while the next hold is armed. The page
  acknowledges it after painting (as today).
- `holding`: `target`, `n` (bits so far) and `walk` (ones minus zeros so
  far, the raw running tally; no averaging, smoothing or windowing). One
  is sent for every bit, including the bit that ended the hold (it is
  queued before the armed view that follows). Holding views are not
  acknowledged.
- `ended`: the sitting is over (saved, closed or failed), with the
  return link. All views go through the one SSE stream in order; the
  existing heartbeat and lost-stream handling are unchanged.

**The bar.** Vertical and centred: it rises one step for every 1 and
falls one step for every 0, from the middle at each press. The "your way"
half (up for HI, down for LO) is shaded, and the bar takes the accent
colour while it is on that side. Half the bar's height is `max(40,
1.25·max|walk|, 1.25·1.96·sqrt(n))` steps over the hold so far; it only
grows during a hold and resets at the next press, so the bar moves only
when a bit arrives. **The luck band** is a reference at the current `n`:
`±1.96·sqrt(n)` steps, the range a fair coin's tally usually stays within
after exactly `n` bits; it widens as the hold goes on. Under the bar:
the tally relative to the target (`+14 your way`), the bits so far and
the share that went your way.

**Felt right.** In the armed view after a hold, a button (or key M)
opens a note field (optional, at most 200 characters) and sends `mark`
for that hold. While the note field has focus it receives all typing
keys; Space, Enter, Esc and the target keys act on the sitting only when
it does not. Notes are rendered as text only (`textContent`), on the
sitting page and in home.

Esc or **Stop** ends the sitting.

### 24.3 Storage and verification

Training logs live in `DATA_DIR/training/<id>.jsonl`, one per sitting.
`<id>` has the session id format and is allocated under the data lock;
the file is created exclusively (an existing file is never appended to),
and the `training/` directory entry and the new file's entry are synced
to disk (durable directory creation, as for session logs).
Logs are hash-chained with the canonical encoding and chain rules of
section 21.6, written with the same `ChainLog` append. They
have no vault, plan, assignment or checkpoint: nothing in training is
sealed. Records carry the common fields `v`, `type`, `session` (the
training id), `seq`, `prev_hash`, `at`, `hash`.

| type | fields |
| --- | --- |
| `training_start` | `app_version`, `ui` (`web`), `settings`: `bits_per_second`, `max_lateness_ms`, `max_hold_bits`, `input_modes`, `source`, `generation` |
| `training_hold` | `target` (1 HI, 0 LO), `input`, `started_at`, `ended_at`, `end` (24.1), `n_bits` (1 to `max_hold_bits`), `bits`, `offsets_us`, `max_lateness_us`, `ones`, `matches` |
| `mark` | `hold` (seq of an earlier `training_hold`), `note` (string, at most 200 code points) |
| `training_end` | `reason` (`user_stop`, `window_closed`, `failed`), `holds`, `bits`, `matches` |

**One reader** (used by `verify-log` and Progress; separate from
`verify_session`, whose vault, checkpoint and completed-hold timing rules
do not apply) checks every complete line:

- the chain (canonical lines, `seq`, `prev_hash`, `hash`, `session`);
- the first record is the only `training_start`; nothing follows
  `training_end`;
- record schemas; `bits` length equals `n_bits`; `ones` and `matches`
  equal what `bits` and `target` give; one offset per bit, non-negative
  and strictly increasing (no lateness bound: a `timing` end is valid);
- a mark points to an earlier hold that has no earlier mark;
- `training_end`'s `holds`, `bits` and `matches` equal the holds before it.

**Crash boundary.** A power loss during an append can leave the final
line newline-terminated but incomplete (the newline reached the disk
before the rest of the record). So the **last** complete line, and only
the last, is treated like a torn tail when it fails to parse, chain or
pass its schema: it is ignored with the warning **damaged last record**,
and every record before it still counts. A failing line anywhere else
makes the log invalid.

Results: **invalid** (a complete line other than the last fails:
excluded from Progress, `verify-log` exit 3), or **valid** with optional
warnings: **torn tail** (bytes after the last newline are ignored),
**damaged last record** (above), **ended without close** (no
`training_end`), **empty** (no usable record; contributes nothing).
Warnings do not change the exit code.

`verify-log` without ids also verifies every log in `training/`, printed
as `training <id>: ok` (plus any warning) or `training <id>: <error>`.
Named ids refer to measured sessions only. `list`, `analyze`, `calibrate`,
pooled reports and the home session list read measured sessions only;
the training directory is invisible to them.

### 24.4 Training in progress

`antenna progress` and home's Progress add a **Training** section, read
through 24.3 and kept apart from the measured and practice reads:

- an empty log (no `training_start`) is listed only by id with its
  warning, without a dated row;
- per sitting: date (UTC date of `training_start`), holds, minutes of
  holding (sampled bits over the rate), bits, share your way, its luck
  range (section 23 formula), and HI and LO shares separately; any
  warning shown as a note;
- totals over all valid training logs: share your way with its luck
  range, and HI and LO separately. Because the person chooses the
  target, a small bias in the source could look like skill if one target
  is chosen more often; the split makes that visible.
- Every hold in a valid log counts once in every share and total, on
  the sitting page and in Progress, whatever ended it and whether or not
  it is marked. Shares are pooled over bits (matches / bits), never
  "holds that ended ahead". With free stopping the share of one hold is
  not centred on 50%, but the pooled share over a long run of fair bits
  still tends to 50%; the luck range is a fixed-bit-count reference.
- Marked holds are listed (date, target, that hold's share, note),
  newest first, at most 20, under the line "picked after seeing the
  result, so they say nothing about chance". The list has no aggregate.
- A zero-bit share, luck range or unused HI/LO side shows `n/a`.

Training totals are never added to measured or practice totals. While
the checkpoint log is damaged, Progress (including Training) is refused
as in section 23.

### 24.5 Tests

Engine and runner: holds of several lengths; each `end` reason written
once with all its bits (including `user_stop`, `window_closed` from
close, liveness expiry and overflow, `source_error` with earlier bits,
`limit`, and a late final bit as `timing`); `training_end` after the
hold; no write while sampling; nothing for a zero-bit hold; re-arm with a
fresh sequence after every ending; a press against a stale armed view or
before a first target choice starts nothing; target changes and marks
ignored during a hold; mark of a non-latest or already marked hold
ignored; a failed append stops all writes. Views: one holding view per
bit with `n` and `walk` matching the bits, the final bit's view before
the armed view; measured views unchanged. Web: target and mark payload
validation (types, range, 200 code points, unencodable text, body
limit). Storage: each reader rule, the four warnings, exclusive
creation; an interrupted final append (a newline-terminated partial
record) after a durable hold leaves that earlier hold counted in
Progress. Progress: totals and HI/LO splits equal the logs, adding a mark
changes no total, training kept out of measured and practice totals and
out of `list`/`analyze`. Home: `/api/train` handoff, busy, banner and
shutdown paths; no file left after bind failure or attach timeout. A
real-browser check of the bar and of a note containing markup.

## Appendix A. Deferred designs

- **Ambient mode**: a ring buffer fills continuously and a narrator emits
  transmissions on a pre-declared evidence threshold or silence timer.
  Undefined for v1 because it has no declared target to score against.
  Never counted as experimental evidence.
- **UDP and shared-memory sources**: ambient-only, `experimental: False`.
- **Hardware RNG A/B**: OS entropy vs a USB noise diode as a logged
  condition; also a test of generation-at-intention vs pre-seeded bits.
- **8-bit word codebook**: 256 words, one byte per word.
- **Personal voice fine-tune**: only after held-out decoding beats chance.
