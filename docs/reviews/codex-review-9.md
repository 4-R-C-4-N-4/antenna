## Verdict

BLOCKED

## Previous items

- Resolved — Concurrent operations. §§22.2, 22.7 reserve before store access, serialize work on one worker, and test contention through the sitting lifetime.
- Resolved — Quit and signals. §§22.1–22.2, 22.7 exempt Quit, install main-thread handlers, and cover attach cancellation, runner interruption, and restart recovery.
- Resolved — Sitting handoff and header failure. §§22.6–22.7 define one handoff and a bounded attach. `src/antenna/web.py:218–244` delivers `closed` on header failure.
- Resolved — Status and repair actions. §§22.3, 22.5, 22.7 distinguish torn tails, additive recovery, missing logs and checkpoint damage, and enforce `/sit` eligibility.
- Resolved — Peek re-verification. §§22.4, 22.7 require exact confirmation and clean re-verification. `src/antenna/analysis.py:238–250` checks both errors and recovery needs before loading outcomes.
- Resolved — Recovery transcripts. §§22.4, 22.7 allowlist list fields and require fixed diagnostics for verify, recovery and status responses.
- Resolved — Re-pairing after tab close. §§22.1, 22.6–22.7 provide a printed URL, per-tab home pairing, and a token-free return link.
- Resolved — Resume eligibility. §22.3 defines the no-terminal-slot case, excludes legacy or incompatible plans from acquisition, and preserves their other actions.
- Resolved — Plan overrides. §§22.5, 22.7 name the options, including `max_lateness_ms`, and require a fresh config copy even on a failed submission.
- Partially — HTTP contract. §§22.5, 22.7 specify authorization, bodies, errors and ID lookup. Duplicate Host handling remains unspecified.
- Resolved — Empty and single-session pooled reports. §§22.4, 22.7 define both results and restrict pooling to complete sessions with `peek=False`.
- Resolved — Malformed `input_modes`. `src/antenna/verify.py:146–149` checks types before deduplication. `tests/test_review_regressions.py:603–612` tests clean rejection, and §22.7 requires the other rows to remain visible.

## Blockers

- **§§21.8, 22.4–22.5 — Failed reports can disclose raw diagnostics.** `Report.text()` includes the raw failure from either verification pass (`src/antenna/analysis.py:214–220, 242–249, 302–303`). One corrupted quarantine file can put its outcome-derived name in that text (`src/antenna/verify.py:521–528`). Return fixed diagnostics for ineligible report and peek results, and test a quarantine fault during peek re-verification.
- **§§21.2, 21.6, 22.3, 22.5–22.7 — Start can complete a session during recovery.** A crash after the final `shown` leaves recovery to consume that slot and write `session_end` (`src/antenna/recovery.py:245–285`). The CLI then exits successfully before starting a listener (`src/antenna/cli.py:229–244`), while `/sit` promises a URL. Define a successful `complete` response without a URL, refresh the list, and test a crash on the last slot.

## Minor

- **§§21.3, 21.6, 22.5, 22.7 — Plan write failures can leave durable records.** A failed request can leave an orphan assignment or a published plan awaiting its checkpoint (`src/antenna/protocol.py:86–104`). Limit the no-write guarantee to validation failures. Preserve Phase 0 recovery and test failure between durable writes.
- **§§21.8, 22.4–22.5 — Peek eligibility omits complete sessions.** The stated audit and exploratory label apply only to incomplete sessions (`src/antenna/analysis.py:222–251`), and verification rejects peeks after the last slot (`src/antenna/verify.py:470–474`). Offer Peek only for clean incomplete sessions and give direct peek requests on complete sessions a 409 with zero writes.
- **§§21.7, 22.4 — The list needs two more source fields.** Record types and plan fields alone cannot supply abort reasons or the last-record time. Explicitly allow validated public `aborted.reason` and `at`, and define which record supplies the time when the chain has a damaged suffix.
- **§§21.9, 22.6–22.7 — A lost stream can strand the sitting tab.** After `location.replace`, a tab that loses SSE before the final view gets no home link (`src/antenna/web/index.html:73–81, 122–141`). Give the page the token-free home origin at launch and show the return link on disconnect as well as normal completion.
