## Verdict

BLOCKED

## Previous items

1. **Resolved · Stop and source failure.** §24.1 pins the target, drains events before bit 0, and routes every ending through one seal path. A nonempty hold is appended before any sitting end. A late limit bit is kept as `timing`. §24.5 covers these paths (`engine.py:122,154`, `runner.py:131`).
2. **Resolved · Controls and re-arm.** §§24.1–24.2 define validated payloads, 204 no-ops for expected races, latest-hold and duplicate mark checks, and a fresh painted armed sequence after every continuing hold, including zero-bit endings. The armed view keeps the result and mark control (`runner.py:179`, `web.py:274`).
3. **Resolved · Terminal bit view.** §§24.2 and 24.5 require one ordered, unacknowledged holding view per bit, including the terminal bit before re-arm. The web outbox supports this without waiting for paint. Measured views stay unchanged (`runner.py:207`, `web.py:135`).
4. **Partially · Home handoff and preflight.** §§22.5–22.6 and 24.1 cover the lock, reservation, separate preflight, replies, attach and no-log cases. Launch-file cleanup precedes the browser's control handshake (`web.py:221–230`). §24.4 settles the Progress banner gate. An authenticated `/api/state` can still call `Path.resolve()` during a hold outside the reservation. Cache the resolved path before serving (`home.py:351,543`).
5. **Resolved · Durable-prefix reader.** §24.3 requires exclusive creation and one reader for both callers, with complete-line checks, recomputed totals, warnings for incomplete prefixes and explicit CLI scope and exits. §24.1 stops all writes after an append error (`store.py:100,123,188`, `verify.py:234,277`, `cli.py:165,666`).
6. **Resolved · Mark-neutral pooling.** §§24.3–24.5 put all verified holds into training totals once, including marked holds, with HI/LO splits and no aggregate on the marked list. Training stays outside the measured/practice tally and ID paths (`progress.py:99,156`, `cli.py:619,634`, `home_core.py:376`).
7. **Resolved · Luck references.** §§24.2 and 24.4 describe both ranges at a fixed bit count and distinguish the long-run fair share from an individual freely stopped hold.
8. **Resolved · Defaults and empty shares.** §§24.1 and 24.4 fix the cap, list inherited settings, date sittings from `training_start`, use sampled bits over rate for time, and display `n/a` for zero-bit shares, ranges and unused sides (`config.py:20,43`, `progress.py:34`).
9. **Resolved · Note input.** §§24.2 and 24.5 define the 200-code-point UTF-8 limit and 4,096-byte body cap, give the note field typing keys, and require `textContent` in both views and a browser markup check (`web.py:266`, `web/index.html:184`, `web/home.html:202`).

## Blockers

- **Medium · §§24.1, 24.3 — A power loss during append can exclude earlier holds.** `ChainLog.append` writes the record and newline together before `fsync` (`store.py:224–233`). If the newline reaches disk before all blocks of a long hold record, the crash leaves a malformed newline-terminated record. The reader then excludes the entire sitting, including earlier durable holds. Specify a crash-safe append boundary, for example fsync the canonical record bytes before appending and fsyncing the newline. Exercise an interrupted append after at least one durable hold and confirm Progress still counts that hold.

## Minor

- **§24.1** The lost-bits sentence should include an append that fails before the hold reaches disk. The preceding bullet already defines how to stop writing in that case.
- **§24.2** Include the saved note in the armed view's last-hold result so the sitting page can render the persisted text.
- **§§24.3–24.4** Point the canonical encoding reference to §21.6. Show an empty crash file's warning by ID without a dated sitting row, since there is no `training_start`.

## Not run

Static review only. No tests, browser checks or crash simulations run.
