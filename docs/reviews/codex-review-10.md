## Verdict

BLOCKED

## Previous items

- Resolved — Duplicate Host handling. §§22.5, 22.7 require exactly one canonical Host and test duplicate rejection.
- Resolved — Raw diagnostics in individual reports and peeks. §§22.4, 22.7 require fixed codes on both verification passes and test a quarantine fault after a peek.
- Resolved — Start can complete during recovery. §§22.6–22.7 specify and test `200` with `code: "complete"`, no URL, and a list refresh.
- Resolved — Durable state after a failed plan write. §§22.5, 22.7 limit the no-write guarantee to validation failures and test an orphan vault after HTTP 500.
- Resolved — Peek on complete sessions. §§22.4, 22.7 require clean incomplete status and test 409 with no writes otherwise.
- Partially — List source fields. §22.4 allows `aborted.reason` and the last `at`. Define and test where the verified public prefix ends when a vault or checkpoint error stops verification before the public schema checks (`src/antenna/verify.py:277–325`).
- Resolved — Home link after stream loss. §§22.6–22.7 pass the home port at launch and require the link on disconnect and normal completion.

## Blockers

- **§§21.8, 22.4–22.5 — Pooled reports can expose quarantine names.** One quarantine fault between complete-session selection and the pooled `analyze` reread can put an outcome-derived filename in `Report.text()` (`src/antenna/analysis.py:214–220,302–303`, `src/antenna/verify.py:521–528`). Build the pooled response from eligible results and fixed codes, and apply the zero/one rules after that eligibility check. Test the fault between selection and analysis.
- **§§21.6, 22.3, 22.5 — Plan creation lacks a checkpoint preflight.** The global banner disables existing-session actions only. With a torn checkpoint log, the shared plan writer can publish the assignment and plan before checkpointing refuses (`src/antenna/protocol.py:86–104`, `src/antenna/store.py:188–195`). Require `/api/plans` to check `checkpoint_log_errors` before writing, and test a fixed failure response with no new files. The CLI already checks for a torn chain before writing (`src/antenna/cli.py:189–205`).

## Minor

- **§§21.2, 22.3–22.4 — Attempted count after a crash.** A `shown` without a terminal record makes the row `needs recovery` and leaves the attempted count ambiguous. Count `hold` plus `aborted`, matching progress reports (`src/antenna/analysis.py:83–91`), and test the count before and after recovery.
- **§§21.9, 22.6 — Reload loses the route back to home.** Same-tab navigation replaces the home entry, and fragment removal plus memory-only storage loses the home port on reload (`src/antenna/web/index.html:51–52`). Keep the token-free home locator across reloads and show the return link if the reloaded sitting cannot attach.
