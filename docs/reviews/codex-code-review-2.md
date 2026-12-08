# Verdict

NOT READY

# Resolution of review 1

In the order of the original defects.

1. **Fixed** — `verify-log` scans checkpoint targets and fails on a missing published log (`src/antenna/cli.py:276–300`).
2. **Partially** — Both streams and checkpoint heads are planned before mutation, but repair still accepts invalid prospective chains and schemas (`src/antenna/recovery.py:24–30,51–81,84–115`).
3. **Partially** — Quarantine is stream-specific and atomically published. Reuse by digest can mistake a separate crash for a retry (`src/antenna/recovery.py:123–135,155–163`, `src/antenna/store.py:295–315`).
4. **Partially** — Required fields, strict integers, empty session files and surrogate errors are checked. Invalid calendar dates and some decoder exceptions still pass or escape (`src/antenna/verify.py:30–47,146–161,253–258`, `src/antenna/canonical.py:71–82`).
5. **Partially** — The verifier bounds `shown`, rejects extra sittings and checks peek counts, but still accepts invalid endings and peeks after the last slot (`src/antenna/verify.py:338–359,385–405`).
6. **Fixed** — The UI displays delayed feedback before `reveal`, and the controller then writes the final records and checkpoint (`src/antenna/ui_hold.py:168–183`, `src/antenna/engine.py:397–404,499–506`).
7. **Fixed** — The toplevel FocusOut handler aborts synchronously and filters child events (`src/antenna/ui_hold.py:128–135`).
8. **Fixed** — The first and subsequent acquisitions use the post-read timestamp for offsets and lateness (`src/antenna/engine.py:158–165,179–200`).
9. **Fixed** — Public and vault `recovered` records are checkpoint anchors, and truncation repair writes a checkpoint (`src/antenna/verify.py:16–17,445–448`, `src/antenna/recovery.py:133–140`).
10. **Fixed** — Progress-only reports include the peek count (`src/antenna/analysis.py:223–237`).
11. **Fixed** — Exact weighted contrasts determine hits, and reports print the hit count and denominator (`src/antenna/stats.py:140–149,177–199`, `src/antenna/analysis.py:96–100,150–155`).
12. **Fixed** — Failed fits carry skip reasons through the exit-2 path (`src/antenna/channel.py:75–78`, `src/antenna/cli.py:248–253`).
13. **Fixed** — The probe runs under the lock and `OSError` produces a failed check (`src/antenna/cli.py:120–130`).
14. **Fixed** — Current §21.5 permits the instruction during sampling. The UI hides the slot status and disables Next and Stop (`src/antenna/ui_hold.py:96–104,142–146`).
15. **Fixed** — Runtime name and generation must match, and aborts copy plan metadata (`src/antenna/engine.py:252–258,479–491`).
16. **Fixed** — Config accepts positive integer priors and rejects non-list modes. Large priors expose a separate numerical failure (`src/antenna/config.py:50–59`).
17. **Fixed** — Current §4 permits verification and recovery to read vault contents. Protocol checkpointing receives heads only (`docs/psychic-antenna-code-spec.md:140–144`, `src/antenna/protocol.py:54–62`, `src/antenna/store.py:328–334`).
18. **Fixed** — The controller detaches the machine before persistence, blocks further input on failure and lets recovery reconstruct the missing score (`src/antenna/engine.py:298–309,432–439`, `tests/test_engine.py:342–366`).
19. **Fixed** — IDs are deduplicated and sorted before audit or analysis, and strata follow that order (`src/antenna/analysis.py:210–215,251–255`).
20. **Fixed** — Calibration compares artifact bytes and atomically replaces damaged files (`src/antenna/channel.py:91–95`, `src/antenna/store.py:295–304`).
21. **Fixed** — Pooled reports give each contributing stratum's arm counts and each lean group's hold count, keyed by condition and prior (`src/antenna/analysis.py:255–266,268–290`).

# New defects

- **High — Recovery writes before full validation** (`src/antenna/recovery.py:24–30,51–81,84–121`, §§21.6–21.7). A correctly hashed vault suffix with the wrong `session` lets recovery restore the public newline before additive recovery refuses. Checkpoint repair checks only the tail schema, and session repair dereferences checkpoint heads after chain-only validation. Run the verifier's chain, schema and semantic checks on both prospective streams and the checkpoint log before the first write.
- **High — Verification diagnostics expose scores** (`src/antenna/verify.py:157–161`, `src/antenna/analysis.py:215–218,295–296`, §§13, 21.7–21.8). An uncheckpointed vault score with `matches` encoded as a string is printed verbatim by `analyze` without `--peek`. Report vault record location and field name with the value redacted.
- **High — Quarantine can lose evidence of a second repair** (`src/antenna/recovery.py:123–134,155–163`, `src/antenna/verify.py:449–453`, `src/antenna/store.py:303–315`, §21.6). After repairing a one-byte `{` tail, truncate an identical second tail and crash before its audit append. Verification reports clean and retry does nothing. Different tails can also overwrite the same stream/timestamp path. Key artifacts and audit reconciliation by stream and retained chain head, and publish distinct artifacts without replacement.
- **Medium — Quarantine publication can lose its directory entry** (`src/antenna/store.py:145–157,295–304`, `src/antenna/recovery.py:130–134`, §21.6). Atomic publication ignores directory fsync failures and leaves newly created `quarantine/` unanchored in its parent. Power loss can discard the quarantine while retaining the truncation. Sync new directory entries and require durable publication before truncating.
- **Medium — A recovered score can remain uncheckpointed** (`src/antenna/recovery.py:137–150,169–178,215–219`, `src/antenna/verify.py:16–17,445–448`, §21.6). If a sitting had ended before its checkpoint, torn-score repair can checkpoint the closed sitting before recreating the score. A crash after the recomputed score fsync leaves verification clean and retry skips the final checkpoint. Treat recovered scores beyond the vault checkpoint as pending recovery.
- **Medium — Invalid final transitions verify** (`src/antenna/verify.py:385–405`, §§21.2, 21.6, 21.8). A post-final `sitting_end(user_stop)` followed by a correctly counted `peek` and `session_end` passes. Require `session_complete` or recovery's `crash` ending when all slots are terminal, and reject peeks from that point onward.
- **Medium — Late data can enter confirmatory results** (`src/antenna/verify.py:132–143,286–297,366–371`, §§21.1, 21.4, 21.6, 21.8). A two-bit hold at 20 Hz with offsets `[0, 100000]` and `max_lateness_us` of 50000 verifies and is scored, although the plan's 40 ms limit requires a timing abort. Validate plan timing bounds and completed offsets and lateness against the schedule at stored precision.
- **Medium — Malformed input still bypasses controlled failure** (`src/antenna/canonical.py:71–82`, `src/antenna/verify.py:19,42–43`, `src/antenna/channel.py:30–31,47–53`, §§21.4, 21.6–21.8). Oversized JSON integers and excessive nesting escape verification as exceptions. A canonical `session_end.at` of `2026-02-30T00:00:00.000Z` verifies and then crashes calibration. Normalize decoder failures to `CanonicalError` and validate calendar dates during verification.
- **Medium — Supported priors break reporting and calibration** (`src/antenna/config.py:50–53`, `src/antenna/stats.py:25–65`, `src/antenna/channel.py:91–99`, §§21.1, 21.8). A completed session with `Beta(10**12, 10**12)` crashes both commands with `ArithmeticError`. Calibration publishes the artifact first. Use stable quantiles across the supported positive-integer range and compute summaries before publishing.
- **Medium — Sitting write failures can report success** (`src/antenna/ui_hold.py:107–119,151–166`, `src/antenna/cli.py:210–216`, §§21.2, 21.6). A failed `sitting_end` write on window close is swallowed, and the CLI prints `sitting ended` and returns 0. The Stop button instead lets an `EngineError` escape the callback. Use one failure path for close and stop and return a failed command when persistence fails.
- **Medium — The optional entropy check changes command success** (`src/antenna/cli.py:131–138`, §21.1). An entropy read failure escapes as an exception. Print an informational failure and return the exit status of the required checks.

# Test gaps

- `tests/test_analysis.py:51–63` reads the checkpoint after analysis returns. Assert it when reporting begins and inject a failed checkpoint to check that outcomes stay hidden.
- `tests/test_ui_hold.py:76–105` calls the focus handler directly and never makes the new sample due before invoking a stale timer. Dispatch FocusOut through Tk ahead of a due final timer, and use a fake clock to make the new hold due when invoking the old callback.
- `tests/test_x11_real_keys.py:88–105` counts releases after injecting the genuine release. Assert an equal-time repeat pair while the key is still down.
- `tests/test_stats.py:70–78` calls its hit count pinned but compares two calls to the same implementation. Assert the seeded count of 1,978 or compare each draw against an independent calculation.
- `tests/test_recovery.py:79–114,207–220` injects initial appends or simulates one interrupted truncation. Interrupt repair itself at quarantine publication, truncation, audit and score appends, and checkpointing. Repeat with identical tails and assert both audit events survive.
- `tests/test_review_regressions.py:297–309` scans three attribute names and exempts protocol and CLI entirely. Check the forbidden import paths, including transitive imports and direct vault-reader calls, per §4.

The suite at `969a9ba` passed 117 tests and skipped four with pytest cache and bytecode writes disabled for the test runner. Xvfb could not bind a display socket, so the Tk tests remain unverified.
