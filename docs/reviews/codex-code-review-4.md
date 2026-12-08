# Verdict

NOT READY

# Resolution of review 3

- **Item 1, cross-stream validation — Fixed**. Scratch verification rejects cross-stream damage before either real log changes (`src/antenna/recovery.py:185–203`, `tests/test_review_regressions.py:438–451`).
- **Item 4, quarantine directory sync — Fixed**. POSIX quarantine publication syncs the directory chain. Retry syncs it again before truncation, including when it reuses an artifact (`src/antenna/store.py:327–350`, `src/antenna/recovery.py:144–155`).
- **Item 7, timing checks — Fixed**. Completed offsets must fall within the stored deadline window, and maximum lateness cannot exceed the largest offset gap (`src/antenna/verify.py:216–233`).
- **Item 8, recursion — Fixed**. Re-encoding recursion becomes a `CanonicalError`. A nested object that decoded successfully produced `verify-log` exit 3 in a CLI probe (`src/antenna/canonical.py:71–85`, `src/antenna/store.py:113–119`).
- **Item 9, prior bounds and quantiles — Partially**. Summaries precede publication, and the current §21.1 prior cap matches the config and verifier. Older plans above the cap still fail verification. Pooled and fitted posteriors can exceed the cap, and `beta_interval(10**10, 10**10)` still raises on this runtime (`docs/psychic-antenna-code-spec.md:667`, `src/antenna/verify.py:327–330`, `src/antenna/channel.py:85–97`, `src/antenna/analysis.py:110–113,268–285`, `src/antenna/stats.py:25–48`).
- **Torn repair audit — Partially**. Retry now restores the pending audit and records a distinct audit fragment. If both tears leave the same bytes, such as `{`, retry treats the fragment as the already-published tail. The session verifies with one audit for two tears (`src/antenna/recovery.py:144–161`).
- **Legacy quarantine — Fixed**. Timestamp-named artifacts now fail verification and require manual inspection, as specified by current §21.6 (`docs/psychic-antenna-code-spec.md:839–845`, `src/antenna/store.py:359–363`, `src/antenna/verify.py:507–508`).
- **New data-root durability — Not**. The CLI creates the root and missing ancestors with plain `mkdir` before the durable helper runs. A successful nested-path `plan new` probe synced the root and its children, with no sync of the root's parent or newly created ancestors. Power loss can still discard the session. Durably create the root at the CLI entry point (`src/antenna/cli.py:71–74`, `src/antenna/store.py:146–157,273–275`).
- **Log I/O errors — Fixed**. `verify-log` and `recover` route log `OSError` failures to exit 3. The CLI regression covers a directory occupying a log path (`src/antenna/cli.py:71–84,314–329`, `tests/test_review_regressions.py:471–478`).

# New defects

- **Medium — `recover --checkpoints` reports success on a corrupt checkpoint log** (`src/antenna/recovery.py:101–107`, `src/antenna/cli.py:175–179,317–332`, §21.6). A single flipped byte in a newline-terminated checkpoint makes verification fail. The suggested recovery command exits 0 and says `nothing to do`. Validate the complete log before returning a no-op, and return 3 with a manual-inspection diagnostic on corruption.
- **Medium — A sitting-start write failure escapes the CLI** (`src/antenna/cli.py:209–224`, `src/antenna/ui_hold.py:68–75`, `src/antenna/engine.py:302–317`, §§21.1, 21.6). One injected `ENOSPC` during `sitting_start` escapes as `EngineError` before the CLI reaches its persistence-failure check. Handle startup write failures through the same exit-3 recovery path and destroy the partially initialized window.
- **Medium — Config read and decoding errors crash commands** (`src/antenna/config.py:82–89`, `src/antenna/cli.py:60–84`, §21.1). A non-UTF-8 config or a directory supplied as `--config` produces a traceback and exit 1. Convert read and decoding errors to path-specific `ConfigError` diagnostics so the CLI exits 2.

# Test gaps

- Trace directory syncs through first-run CLI `plan new` with a nested `--data-dir`. The current regression calls the session factory directly (`tests/test_review_regressions.py:481–490`).
- Fault-inject quarantine directory sync and the audit append, including an audit fragment identical to the original tail. Exercise `recover --checkpoints` on a complete line with a bad hash (`tests/test_review_regressions.py:418–435`, `tests/test_recovery.py:177–185`).
- Exercise CLI exit codes for invalid config input and sitting-start, Stop and close write failures. Assert that analysis emits no outcome after a failed peek checkpoint, and deliver FocusOut through Tk ahead of a due final timer (`tests/test_analysis.py:51–63`, `tests/test_ui_hold.py:39–105`).
- Require a decoder-success, encoder-failure nesting case through `verify-log` with exit 3. The current regression also passes if parsing succeeds (`tests/test_review_regressions.py:461–468`).

Pytest passed 130 tests and skipped four with cache and bytecode writes disabled. Xvfb could not bind a display socket, so the skipped Tk/X11 tests remain unverified.
