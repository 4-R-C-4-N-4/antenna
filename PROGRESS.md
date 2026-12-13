# Progress

## Status

0.6 integration (`receiver-06`, base `6d2f268`): [contract](docs/receiver-06.md). Neutral blind rounds, offline patterns and simulated local spelling are integrated. [Review 20](docs/reviews/codex-code-review-20.md) cleared the last two findings: validate and sync orphan recovery before checkpointing, and reject misleading success text in verification errors. Verification failures retain exit 3. No model promotion.

Local acceptance: 632 tests passed with Chromium. An installed wheel completed ten automated terminal holds with OS entropy in disposable storage, identical repeat reports and unchanged receiver output. This was an instrument test, not a human trial. Local Ollama spelling returned HELLO for planted and reversed simulated signals; the neutral control followed language alone. Neither created a data root. Repeat offline refresh verified both candidate catalogs and unchanged acquisition hashes.

R1.5: matched halves comparison on the same frozen inputs and future days; 39 focused tests passed. In `tests/test_patterns_bench.py` the disjoint balanced synthetic rows (100 train, 100 held out, seeds 1/2) gave tally 0.693147, thirds 0.200170, lag/runs 0.877797 and combined 0.238454 nats. The null (seeds 10/11) gave 0.697921, 0.708586, 0.726971 and 0.747457 respectively. The combined score can be worse than chance; correlated features are not independent evidence. No personal inference from these numbers.

## 0.5 baseline

[Receiver spec](docs/receiver-spec.md) · [review 18](docs/reviews/codex-review-18.md): GREEN with minor fixes. Draft v2 incorporates the hold lifecycle, Home isolation and replay fixture requirements. Integration branch `receiver-r01` (base `b7e3594`, 378 baseline tests passed locally). R0 integrated. [Code review 14](docs/reviews/codex-code-review-14.md): SHIP after replay, timer and focus corrections. Local Python 3.12 suite with Node, Playwright and RX_CHROMIUM: 451 passed. Fresh wheel outside checkout: Home launched three full rounds with mixed Space and pointer input, early release and replay (wall-clock Planted, controlled clock Reversed and Neutral). Neutral stayed tied at 3.125% each. No demo API requests, page errors, storage entries or disposable data changes. Hosted Tests checks are attached to the branch SHA; browser acceptance is local.

[R2 design only](docs/receiver-real.md): [review 25](docs/reviews/codex-review-25.md) GREEN with atomic LF clarification applied. Isolated store, neutral-only first version; no transfer of personal fits to adaptive questions.

### Personal receiver · 0.5.0

- [Learning contract](docs/receiver-learning.md): spec review 19 blocked on missing logs and freeze resets; 20 GREEN with marker clarification applied. Code review 9 SHIP after fixes: lock missing-home path and retry directory sync after partial publication (`ccadf78`). 21 focused tests passed after extra cohort checks.
- `python -m pytest -qs tests/test_personal.py::test_reversal` uses separate synthetic seeds 41 and 42, 200 holds each. Whole counts are deliberately balanced. Mean loss on the second draw: neutral 0.693147, tally 0.693147, two windows 0.293214 nats. The late half is constructed from the early half, so this checks sensitivity to ordering, not calibration on independent bits or real ability.
- A staged wheel fitted the eligible local history. The repeat report was identical, original files unchanged and a matching catalog marker present. No later day available: no personal predictive result. Models remain local, inactive and excluded from the simulation.

Phase 0 (measurement) uses the loopback browser sitting by default and an
optional POSIX terminal sitting. Section 21 of spec draft v10 covers the
migration from Tk. The earlier review trail below applies to v9.

Phase 0 acceptance (spec section 18):

- [x] Linux, Python 3.12.13: 166 tests pass without Xvfb.
- [x] Built wheel installs outside the checkout; `antenna doctor` finds the page.
- [x] Installed page: real Chromium pointer and Space holds, early release,
  synthetic window blur and verified log. An earlier Chromium pass also
  exercised Stop for now.
- [x] A plan made by the Tk-era CLI verifies with its original config;
  resuming acquisition is refused with instructions to create a new plan.
- [x] 100 completed holds logged across real sessions: session
  20261211-145334-fe94, now in `~/.antenna` (50 HI, 50 LO, 20 baseline, 200-bit holds,
  2026-12-11, 20 minutes of actual holding inside one 3h46m sitting with breaks).
  Result: 50.2% of 20,000 target bits matched (permutation p = 0.62),
  consistent with chance. Minimum detectable lean is about 1 point.
- [x] Chains and checkpoints verify on that real data (`verify-log` ok).
- [ ] Aborts recorded and excluded in real use: that session had no aborts.
- [x] Channel file written from real sessions: `calibrate --until 2026-12-12`
  wrote `~/.antenna/channel/channel-2f9c9e9368e1.json` (q = 0.5017, strength none).
- [x] Tests run on Linux, Windows and macOS in CI (`.github/workflows/tests.yml`). The
  real-clock tests use 5 bit/s with 190 ms tolerance on macOS, because hosted
  macOS runners oversleep a 50 ms timer by about 50 ms.

## What exists

| Module | Role |
| --- | --- |
| `canonical.py` | canonical JSON, hashing, strict line parsing, commitments |
| `store.py` | append-only chained logs, data dir, lock |
| `protocol.py` | plans, shuffled slot assignment, nonce commitment, checkpoints |
| `engine.py` | shared hold machine and session controller |
| `verify.py` | chain, checkpoint, lifecycle and score verification |
| `recovery.py` | additive recovery, torn-tail repair, checkpoint-log repair |
| `stats.py` | Beta quantiles (Lentz + bisection), Jeffreys, stratified permutation test |
| `analysis.py` | per-session and pooled reports, peek handling, labels |
| `channel.py` | `calibrate`: frozen, float-free channel file |
| `runner.py` | shared event ordering, sampling loop and view state |
| `web.py`, `web/index.html` | loopback server and bundled browser sitting |
| `tui.py` | POSIX terminal sitting with kitty key release reporting |
| `cli.py` | commands of section 21.1 |

`clock.py`, `verify.py` and `recovery.py` were added to the section 4
layout (the spec now lists them); they keep `engine.py` and `store.py` small.

## Earlier Tk baseline checks (historical)

- 139 tests pass under `xvfb-run`; without a display the 4 Tk/X11 tests
  skip.
- Crash injection: an interruption after every durable write of a full
  session, both clean (after fsync) and torn (half a line written), is
  either recovered to a clean, completable session or refused with the
  documented reason (orphan plan, torn checkpoint log).
- Real X11 keys via XTest on Xvfb + Tk 9.0: holding Space for 2 s produced
  34 auto-repeat release/press pairs and the hold completed; a real early
  release aborted.
- CLI end to end: `session run` opened the window under Xvfb, was killed with
  SIGKILL mid-sitting; `verify-log` reported "needs recovery", `recover`
  closed the sitting, `verify-log` then passed; a concurrent process got
  exit 2 for the lock.

## Review trail

| Review | Verdict | Outcome |
| --- | --- | --- |
| Spec reviews 1-6 | BLOCKED x5, then GREEN with minor fixes | spec v9 |
| Code review 1 | NOT READY (21 defects) | all fixed, regression-tested (969a9ba) |
| Code review 2 | NOT READY (11 new, mostly crafted-log edge cases) | fixed (7242319) |
| Code review 3 | NOT READY (4 new double-fault items) | fixed (dc7d869) |
| Code review 4 | NOT READY (3 medium: corrupt-checkpoint recover exit, sitting-start write failure, config read errors; data-root fsync at CLI entry) | fixed; not yet re-reviewed |
| Browser/terminal migration follow-up | SHIP after fixes | fixed terminal cue sequencing and Ctrl-modified Space release; both regression-tested |
| Spec review 8 (section 22, session home) | BLOCKED | section 22 rewritten; three Phase 0 defects it found were fixed and regression-tested (peek re-verification, unhashable `input_modes`, stream failing during attach) (4c4094e) |
| Spec review 9 | BLOCKED (2 new) | fixed diagnostics for ineligible reports, `/sit` on a session that recovery completes (c22aece) |
| Spec review 10 | BLOCKED (2 new) | pooled report built from fixed codes; checkpoint preflight before `/api/plans` (66843c3) |
| Spec review 11 | GREEN with minor fixes | minors applied: per-row I/O failures, failure after handoff, caveat in every report, `location.assign` |
| Code review 5 (session home) | NOT READY (12 defects) | fixed on home-fix-a/b (03100b9, 51afcbe, 850f30a) |
| Code review 6 | NOT READY (5 partial, 5 new) | fixed on home-fix-c/d, merged |
| Code review 7 | SHIP after fixes (1 medium, 1 partial, 1 minor) | fixed: token refresh on pasted URL (`hashchange`), sessions-dir scan and Verify read errors return 500, peek second-pass quarantine test |
| Spec review 12 (v12: practice roadmap, section 23 progress, with code) | BLOCKED (5 medium) | fixed (61b4bdd) |
| Spec review 13 | BLOCKED (1 new medium: lost/torn sessions shown as unfinished) | fixed (e415364) |
| Spec review 14 | GREEN with minor fixes | minors applied (0.3.1): Refresh updates Progress, CLI uses the schema-checking checkpoint gate |
| Spec reviews 15-17 (section 24 training mode) | BLOCKED (6), BLOCKED (1), GREEN with minor fixes | section 24 rewritten, crash boundary, minors applied |
| Code review 8 (training mode) | SHIP after fixes (4 medium, 4 minor) | fixed (0.4.1): Space after clicking a target, per-file training read errors, browser launch off the sitting path, IME-safe note entry, code-point note limit, final bar kept, strict ints, liveness/overflow/HTTP tests |

Known limitation (documented, not fixed): if a torn-tail repair is itself
interrupted while writing its audit record *and* the half-written audit
fragment is byte-identical to the original torn tail (e.g. both are `{`),
the retry cannot tell the two apart and records one audit for two tears.
This needs two independent faults; the session still verifies and is
labelled exploratory because a `recovered` record is present.

## Manual front-end checklist

Record OS and browser/terminal versions. Repeat on the machines used for
actual sittings; a PTY verifies the exchange, not an emulator's behavior.

- Full Space hold through auto-repeat; quick release and re-press.
- Pointer: full hold, then drag outside and release during another hold.
- Switch tabs or windows mid-hold, then close the tab during another hold.
- Early release near the final read; key held over from the previous slot.
- Stop between slots and resume the same plan in a new sitting.
- Terminal: real compatible emulator, including over SSH; verify release,
  focus loss and restoration of terminal settings on exit.

## Session home (section 22)

`antenna home` is a browser page for managing sessions in one data
directory: list, plan, start or continue, verify, repair and report. It is
specified in spec section 22. Codex review 11 is GREEN with minor fixes, and the minors
are applied. Being built in three steps:

1. `home_core.py`: operations layer (statuses, allowlisted list, fixed codes, reports,
   plans, single-worker reservation). Implemented and reviewed; review fixes in
   75c48be and b7fd7ab.
2. `home.py`: HTTP API, sitting handoff, shutdown and signals, `antenna home` CLI,
   sitting-page return link. Implemented (a2933eb); parent-review fixes and the
   missing section 22.7 tests in ac0afa3.
3. `web/home.html`: implemented (0881522). Chromium QA against a real `antenna home`
   process covered plan, start, holds with an early release, Back to home mid-slot,
   continue, stop, return home, progress report, peek with typed confirmation, verify,
   pooled report and quit (exit 0, lock released, `verify-log` ok). QA also found and
   fixed a sitting-page bug: a cue painted while the tab was hidden could never be held.

272 tests pass locally after merging home-fix-a/home-fix-b and adding cross-layer
acceptance tests. Codex code review 5 (NOT READY, 12 defects) was followed by review
6 (NOT READY: remaining partial fixes and five new fault paths). All review 6
items are fixed and merged: home-fix-c (browser launch off the shutdown path,
drain and close under the data lock, URL flushed for piped stdout, exit 3 for
runner/peek I/O failures, session ID collision retry) and home-fix-d (in-flight
responses drained on close, authentication before framing checks, schema
validated before reserving, request-level read errors as 500, banner closes the
plan form, blindness tests over real partial records). The subprocess tests no
longer force unbuffered output. Code review 7 reported SHIP after fixes; its
fixes are applied with regression tests, and 308 tests pass locally.

A real macOS diagnostic (Actions run 48670749442) proved the startup stall is a
35-second reverse-DNS lookup in `HTTPServer.server_bind`/`socket.getfqdn`, not
stdout buffering. Loopback servers now bind without DNS (a9a8cf2). The new
full-handoff test now sends heartbeats, and the browser-test helper tolerates
macOS ENOTCONN when closing a stream already closed by the server.

The wheel was built and installed non-editably in a fresh venv outside the
checkout; `doctor`, packaged home page lookup, and Chromium plan/start/two completed
holds/return/report/quit all passed. The resulting scratch logs verify. None of
these smoke-test holds count toward real Phase 0 acceptance. Session home is
cleared for use once three-platform CI passes on the review 7 fixes.

CLI usability: `antenna list` (status, progress and next command per session,
same allowlist as home), short session IDs (unique ending), `ANTENNA_DATA_DIR`,
and help with the typical workflow when run without arguments. The Phase 0
acceptance plans live in `data/phase0-acceptance`, not the default `./data`.

The public demo is live at https://4-r-c-4-n-4.github.io/antenna/ and is linked
from the main site's games section.

## Public demo

`site/index.html` is a self-contained browser demo for sharing (20 holds of 5 s,
HI vs LO permutation test, `crypto.getRandomValues`). It is not part of the
experiment and none of its holds count as data.

## Practice space (0.3.0)

The project is used as a practice space for tracing one's own capacity;
spec v12 reorders the roadmap around that (section 18) and adds practice
progress (section 23).

- Data lives in `~/.antenna`. The finished session fe94 moved there
  (checksums verified, `verify-log` ok). The two unfinished Phase 0
  acceptance plans (14b3, ccc5) were dropped at the user's request; a copy is
  in `~/.antenna/archive/phase0-acceptance-dropped-2026-12-11.tar.gz`.
- `antenna progress` and home's Progress panel: share of bits that went the
  way asked per finished session, luck range, running totals for measured and
  practice sessions. Verified in Chromium against real and synthetic data.
- `antenna plan new --quick` and home's Quick button: 60 holds of 5 s.

## Training mode (0.4.0)

Spec section 24 (codex spec reviews 15-17: BLOCKED, BLOCKED, GREEN with minor
fixes, applied). `antenna train` and home's Train button run a non-blind
training sitting: free HI/LO choice, free hold length (safety stop at 12,000
bits), a live bar of the raw tally with a luck band, per-hold result, "Felt
right" marks with notes. Logs live in `~/.antenna/training/`, one per sitting,
with their own reader (`verify-log`) and a Training section in Progress.
Chromium QA: target by key, Space hold and pointer hold with live bar, mark
with a markup note rendered as text, stop, CLI summary, `verify-log`, CLI and
home Progress. QA found a page script referencing a missing element; a test
now checks every element id used by the three pages.

## Next

1. Practice with quick plans for a week; then decide session size and hold
   length from how it felt (spec section 20, item 1).
2. Phase 2 items (named mental approaches with per-approach progress, CSV
   export) each get a spec section and a green review before code.
3. Open Phase 0 item: an abort recorded and excluded in real use happens
   naturally the first time a hold is released early.
