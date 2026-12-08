# Progress

## Status

Phase 0 (measurement) is implemented against spec draft v9, section 21.
The spec passed six codex design reviews; the last verdict was "GREEN with
minor fixes", and those fixes are in v9. The implementation then went
through codex code reviews (`docs/reviews/codex-code-review-*.md`); every
reported defect has a fix and a regression test in
`tests/test_review_regressions.py`.

Phase 0 acceptance (spec section 18):

- [x] Section 21 tests green (Linux, Python 3.12.13, Tk 9.0, under Xvfb): 139
- [ ] 100 completed holds logged across real sessions
- [ ] Chains and checkpoints verify on that real data
- [ ] Aborts recorded and excluded in real use
- [ ] Channel file written from real sessions
- [ ] Tests run on Windows and macOS (no CI yet)

## What exists

| Module | Role |
| --- | --- |
| `canonical.py` | canonical JSON, hashing, strict line parsing, commitments |
| `store.py` | append-only chained logs, data dir, lock, the only file writer |
| `protocol.py` | plans, shuffled slot assignment, nonce commitment, checkpoints |
| `engine.py` | Tk-free hold engine: `SpaceFilter`, `HoldMachine`, `SessionController` |
| `verify.py` | chain, checkpoint, lifecycle and score verification |
| `recovery.py` | additive recovery, torn-tail repair, checkpoint-log repair |
| `stats.py` | Beta quantiles (Lentz + bisection), Jeffreys, stratified permutation test |
| `analysis.py` | per-session and pooled reports, peek handling, labels |
| `channel.py` | `calibrate`: frozen, float-free channel file |
| `ui_hold.py` | the tkinter hold window |
| `cli.py` | commands of section 21.1 |

`clock.py`, `verify.py` and `recovery.py` were added to the section 4
layout (the spec now lists them); they keep `engine.py` and `store.py` small.

## Verified so far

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

Known limitation (documented, not fixed): if a torn-tail repair is itself
interrupted while writing its audit record *and* the half-written audit
fragment is byte-identical to the original torn tail (e.g. both are `{`),
the retry cannot tell the two apart and records one audit for two tears.
This needs two independent faults; the session still verifies and is
labelled exploratory because a `recovered` record is present.

## Manual real-Tk checklist (per platform)

Record date, OS, Python and Tk versions, and pass/fail. If Space fails on a
platform, set `hold.input_modes = ["mouse"]` there.

| Check | Linux X11 | Linux Wayland/XWayland | Windows | macOS |
| --- | --- | --- | --- | --- |
| Space held for a full hold (auto-repeat) completes | Xvfb: pass (XTest) | | | |
| Genuine quick Space repress aborts | | | | |
| Mouse drag off the button, release outside: aborts | | | | |
| Switching windows mid-hold aborts (focus lost) | | | | |
| Closing the window mid-hold aborts, sitting ends | | | | |
| Release within one period of the last deadline | | | | |
| A key held from the previous slot cannot start the next | | | | |

## Next

1. Run real sittings toward 100 completed holds; note tedium (hold length,
   open decision 1) before Phase 1.
2. Fill in the checklist on the machines actually used.
3. Phase 1: mental modes, sham feedback, held-out fits, pre-registered
   batches, CSV export.
