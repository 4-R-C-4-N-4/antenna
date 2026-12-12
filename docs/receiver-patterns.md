# R1.5 · ordered-bit pattern candidates, draft 1

Additive extension of [R1](receiver-learning.md) under code spec §§9,13,21. R1.5 adds a
second, independent family of frozen candidates built from simple ordered-bit structure
(position within the hold, lag-neighbor agreement, run/clustering, and a learned sign for
each derived feature). It changes nothing about the existing `halves-v1` candidates: their
files, freeze dates, schedules and scores are untouched, and R1.5 candidates live in their
own directories so the two families can never collide or be confused for one another.

No new CLI surface. No activation, promotion or default model. No change to `calibrate`,
daemon or network behaviour. Same trigger (`antenna receiver`), same lock, same eligibility
rules, same per-UTC-day freeze/evaluation and fail-closed integrity posture as R1 — this
document only specifies what is additive.

## Pure pattern math (`antenna.patterns`)

Storage-free, imports nothing from `antenna.channel`/`antenna.store`. Operates on the same
`(bits, label)` rows R1 already derives from verified sessions; label is 1 for HI, 0 for LO.

- **Windows** — `thirds(bits)` splits a hold into early/middle/late thirds (floor division,
  remainder goes to the middle third). `whole` is the complete string.
- **Lag neighbors** — `lag_matches(bits)` returns a length `n-1` pseudo-bit string, `'1'`
  where adjacent bits agree and `'0'` where they differ.
- **Runs/clustering** — `run_marks(bits, min_run=2)` returns a length `n` pseudo-bit string,
  `'1'` for positions inside a run of `min_run` or more identical bits, `'0'` elsewhere.
- **Fit** (`fit(rows, prior)`) — counts matches to the declared label exactly as R1's
  `personal.fit` does (integer Beta posterior `[alpha, beta]` per window), for `whole`,
  `early`, `middle`, `late`. For `lag` and `runs` it additionally **learns an inversion
  sign**: fit the feature against the direct label and against the inverted label, and
  deterministically keep whichever orientation has at least as many matches on the training
  rows (ties keep direct, `sign = +1`). The chosen sign is part of the frozen model, exactly
  as fixed as the posteriors themselves — it is never re-chosen at scoring time.
- **Score** (`odds(model, bits)`) — equal-prior log odds of HI per group: `tally` (whole
  window only), `thirds` (early+middle+late), `lag_runs` (lag and runs features, signed),
  and `combined` (sum of all of the above). Same regularized log-odds form as R1:
  `(2*k - n) * (log(alpha) - log(beta))`, scaled by the learned sign for lag/runs.
- **Loss** (`loss(z, label)`) — identical neutral-log(2) cross-entropy form as R1's scorer.
- **Deterministic model only.** No activation function, no gradient steps, no network.
  Everything here is closed-form counting plus one bounded, deterministic sign choice.

## Frozen pattern candidates (additive)

Each refresh that already finds `>= 2` directions worth of blind holds for a group also
emits a **separate** `patterns-v1` candidate for that group, using the same eligible
samples, the same freeze day, and the same `next-7-utc-days` schedule as its `halves-v1`
sibling — but as its own immutable file:

- Model files: `models/patterns/<sha256>.json` (never `models/personal/`).
- Catalog markers: `pattern-catalog/<sha256>.json` (never `receiver-catalog/`).
- Identity recipe: `patterns-v1` (vs. `halves-v1`), so a `patterns-v1` candidate's hash never
  collides with a `halves-v1` candidate even for an identical group and identical inputs.

Both families reconstruct from the same verified `(bits, label)` rows; publishing one is
independent of publishing the other, and a failure writing one family must not leave the
other half-written (each family uses its own atomic exclusive write plus a separately
validated catalog marker, so a failure before the first `link` leaves nothing new on disk
and a failure after it is a safe, idempotent retry).

**No retrospective backdating.** The freeze day for a `patterns-v1` candidate is today's
closed-day rule exactly as R1: only completed days strictly before the freeze day may feed
the fit, and every prior `patterns-v1` file is re-derived and re-checked byte-for-byte from
its pinned, re-verified inputs before anything new is written — an existing file is never
treated as an authority, and nothing is ever moved earlier or rewritten into a different
answer after the fact. Preserving old `halves-v1` candidates and their original freeze
windows is a precondition the pattern code depends on reading, not something it is allowed
to touch.

## Dashboard report

For each `patterns-v1` candidate, the report shows, in one readable block:

- Candidate id, frozen day, cohort (group key, hold bits, bits/second, Beta prior) — the
  same cohort settings already shown for `halves-v1`, so the two reports read side by side.
- Fitted match rates per window (`whole`, `early`, `middle`, `late`) and the learned sign for
  `lag` and `runs`.
- Per scheduled day (`D+1` .. `D+7`, same seven UTC days as the sibling `halves-v1`
  candidate): holds scored, and five mean losses — `tally`, `halves` (refit from the frozen inputs), `thirds`, `lag_runs`,
  `combined` — each next to the neutral `log(2)` chance baseline so "better than chance"
  is a direct number-to-number comparison, never an unlabelled score.
- Missingness is explicit per day: `pending` (day not yet closed), `missing` (day closed,
  zero eligible holds for this group that day), or `N holds: ...` — the same three states
  R1 already reports, never silently skipped or backfilled from another date.
- A closing **next steps** line naming the concrete action: sit another matching blind
  session for this exact cohort and rerun `antenna receiver` once its UTC day closes; if a
  feature's sign disagreed between candidates, that is reported as development variance,
  never as grounds to pick one candidate over another.

No activation command, no best-candidate selection, no performance-based promotion — the
dashboard is read-only comparison, same posture as R1.

## Held-out synthetic benchmark

`antenna.patterns.synthetic_rows(n_rows, n_bits, tally=None, seed=0)` is a deterministic,
repeatable generator with **no measured writes** — it never touches a `DataDir` and takes no
real sessions as input:

- `tally=None` draws uniform-random bits per row (the **null**: no structure at all). A fit
  on null rows is expected to average within noise of chance; the benchmark asserts the mean
  `combined` loss lands close to `log(2)`, not exactly at it.
- `tally=0.5` forces **exactly** half ones and half zeros in every row (shuffled placement),
  which is the exact-50% edge case: the window counts are, by construction, still subject to
  within-window imbalance (a half/half whole string can still have an early-third skew), so
  this fixture is used to exercise the exact-tie boundary in `tally`/`thirds` scoring and in
  a known seeded whole-tally-tie-but-candidate-still-separates-the-windows case.
- Same seed and same arguments always reproduce the same rows: the benchmark is a pure
  regression fixture, run directly against `antenna.patterns`, never against `antenna.store`
  or any on-disk candidate.

## Tests

Pure math: thirds/lag/runs on odd and even lengths, boundary `min_run`, learned sign ties
and clear inversions, exact log-odds values on hand-picked small rows, neutral score at an
exactly uninformative fit. Additive wiring: old `halves-v1` candidates, files and freeze
dates are provably unchanged by a refresh that also writes `patterns-v1` candidates (same
`models/personal` and `receiver-catalog` assertions as R1's existing suite still pass
unmodified); the two families never share an id; a corrupt `patterns-v1` file fails closed
without touching `halves-v1`, and vice versa. No personal data in git, CI or external review
— all fixtures are synthetic or built from disposable, in-test sessions only.
