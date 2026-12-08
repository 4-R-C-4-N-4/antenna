# Verdict

NOT READY

# Resolution of review 2

1. **Partially** — Recovery checks prospective chains, record schemas, session IDs and checkpoint heads before writing. Cross-stream semantics still run after mutation. A torn public `hold` with its durable vault `score` is truncated and checkpointed before recovery refuses the unmatched score (`src/antenna/recovery.py:60–98,105–137,145–171`).
2. **Fixed** — Vault schema diagnostics redact field values before `analyze` displays them (`src/antenna/verify.py:165–170,296–300`, `src/antenna/analysis.py:215–218,295–296`).
3. **Fixed** — Identical tails at successive repair points get distinct stream-and-sequence paths. Exclusive publication prevents overwrites, and a missing audit at the second point is detected (`src/antenna/store.py:322–345`, `src/antenna/verify.py:487–497`).
4. **Partially** — First publication syncs the quarantine directory and its parent on POSIX. After a failed parent sync, a retry sees an existing directory and skips that sync. After a failed file-entry sync, a retry reuses the artifact and truncates without syncing either directory. The Windows sync helper is a no-op (`src/antenna/store.py:146–153,313–329`, `src/antenna/recovery.py:149–157`).
5. **Fixed** — Recovered scores advance the required vault checkpoint, so a crash after the score append leaves recovery pending (`src/antenna/verify.py:480–486`, `src/antenna/recovery.py:169–173,236–240`).
6. **Fixed** — The final sitting must end with `session_complete` or `crash`, and a peek once all slots are terminal is rejected (`src/antenna/verify.py:416–425,436–440`).
7. **Partially** — Plan timing bounds and per-bit windows reject the reported late sample. The verifier still accepts offsets one microsecond outside the representable window and a maximum lateness greater than the offsets can support (`src/antenna/verify.py:216–228,310–317,396–399`).
8. **Partially** — Calendar dates, oversized integers and decoder recursion now fail cleanly. A roughly 1,000-level object can decode successfully and then raise `RecursionError` during canonical re-encoding, escaping `verify-log` (`src/antenna/verify.py:44–51`, `src/antenna/canonical.py:17–37,71–82`).
9. **Partially** — Calibration computes summaries before publication. The quantile algorithm is unchanged, and the new one-million cap rejects spec-valid configs and previously valid sessions (`src/antenna/channel.py:91–98`, `src/antenna/stats.py:15–83`, `src/antenna/config.py:10,53–54`, `src/antenna/verify.py:322–325`).
10. **Fixed** — Both Stop and window close handle write failures, and the CLI exits 3 when the controller records one (`src/antenna/ui_hold.py:107–122`, `src/antenna/engine.py:302–309,406–420`, `src/antenna/cli.py:215–223`).
11. **Fixed** — An optional entropy read failure is informational and preserves the required checks' exit status (`src/antenna/cli.py:131–141`).

# New defects

- **High — A torn repair audit makes the session unrecoverable** (`src/antenna/recovery.py:145–162,178–184`, `src/antenna/verify.py:487–497`, §21.6). A crash after truncation that partially writes `recovered` leaves the original quarantine plus a new torn tail at the same sequence. Retry quarantines the audit fragment at that sequence, appends its audit and checkpoints. Verification then rejects the original quarantine's mismatched audit. Resume the pending audit using the retained head, preserve the audit fragment, and reconcile both before checkpointing.
- **Medium — Upgrade silently skips pending quarantine audits** (`src/antenna/store.py:334–346`, `src/antenna/verify.py:487–497`, `src/antenna/recovery.py:169–184`, §§21.6, 21.8). After a pre-fix repair crashes between truncation and audit, the timestamp-named quarantine disappears from discovery. Verification can report clean and recovery does nothing, allowing later confirmatory analysis. Discover legacy artifacts and reconcile them with their stream's audit records, failing closed if the mapping is ambiguous.
- **High — A newly created data root lacks a durable directory entry** (`src/antenna/cli.py:71–74`, `src/antenna/store.py:211–219,259–261`, §§21.3, 21.6). The first successful `plan new` can print its ID after syncing the logs and their containing directories while leaving the new data root's entry unsynced in its parent. Power loss can discard all three logs together. Sync newly created directories' entries up to the existing ancestor before reporting success.
- **Medium — Log I/O errors escape the CLI** (`src/antenna/store.py:100–104`, `src/antenna/cli.py:71–80,276–307,310–325`, §§21.1, 21.6). An unreadable log or a directory accidentally occupying a `.jsonl` path raises `OSError` through `verify-log` as a traceback and exit 1. Recovery I/O failures also escape. Report the affected path and operation, return exit 3 for verification and repair failures, and preserve the on-disk state for retry.

# Test gaps

- Interrupt repair itself during directory sync and during the `recovered` append, then retry. Cover one legacy pending quarantine and first-run data-root publication (`tests/test_recovery.py:79–114,207–222`, `tests/test_review_regressions.py:378–399`).
- Exercise object nesting that decodes but exceeds the canonical encoder's recursion limit. Assert CLI exit 3 for that case and for unreadable logs. Exercise Stop and window-close write failures through `session run` (`tests/test_review_regressions.py:358–367`, `tests/test_ui_hold.py:39–73`).
- Assert the peek checkpoint before outcome computation and inject a failed checkpoint. Dispatch FocusOut through Tk ahead of a due final timer (`tests/test_analysis.py:51–63`, `tests/test_ui_hold.py:76–105`).

Pytest passed 124 tests and skipped four with cache and bytecode writes disabled. Xvfb could not bind a display socket, so the display-dependent tests remain unverified.
