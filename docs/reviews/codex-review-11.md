## Verdict

GREEN with minor fixes

## Previous items

- Resolved — Duplicate Host. §§22.5, 22.7 require exactly one canonical Host and test duplicate rejection.
- Resolved — Individual report and peek diagnostics. §§22.4, 22.7 require fixed codes on both verification passes and test a post-peek quarantine fault.
- Resolved — Start completes during recovery. §§22.6–22.7 specify and test a successful `complete` reply without a URL and require a list refresh.
- Resolved — Durable state after a failed plan write. §§22.5, 22.7 preserve Phase 0 recovery and test the orphan-vault case.
- Resolved — Peek on a complete session. §§22.4, 22.7 require and test 409 with zero writes.
- Resolved — List source fields. §22.4 permits `aborted.reason` and the last `at` and limits damaged rows to ID and status.
- Resolved — Home link after stream loss. §22.6 requires the link on stream loss and normal completion. §22.7 tests stream loss.
- Resolved — Pooled report diagnostics. §§22.4, 22.7 require fixed codes, apply the zero/one rules after analysis, and test a fault between selection and analysis.
- Resolved — Plan checkpoint preflight. §§22.5, 22.7 require and test a fixed 409 before any writes.
- Resolved — Attempted count after a crash. §§22.4, 22.7 define the count as `hold` plus `aborted` and test it before and after recovery.
- Partially — Reload return route. §22.6 preserves the port when the sitting page can reload. After §21.9 stops the listener, reload cannot serve a page to read it, and `location.replace` removed the home history entry.

## Blockers

None.

## Minor

- **§§22.3–22.5, 22.7 — One unreadable session file can blank the list.** An I/O error escapes `verify_session` (`src/antenna/verify.py:268–280`), so the generic 500 can hide every row. Specify and test a `failed` row for a session-local read error while healthy rows still list.
- **§§22.2, 22.5–22.7 — I/O failure after handoff has no HTTP reply path.** An entropy read error can escape the runner after `/sit` has returned 200 (`src/antenna/engine.py:154–156`, `src/antenna/runner.py:123–138`). Specify and test that the sitting ends, the listener and reservation are released, and the same worker can serve the list with the interrupted session marked for recovery.
- **§§21.8, 22.4 — Outcome reports can omit the interpretation caveat.** The shared analyzer adds it after the per-session and pooled lines (`src/antenna/analysis.py:302–306`). Include the caveat in every home outcome report and assert it for single and pooled responses.
