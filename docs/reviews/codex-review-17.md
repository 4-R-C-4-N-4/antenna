## Verdict

GREEN with minor fixes

## Previous items

1. **Resolved. Stop and source failure.** §24.1 drains events before bit 0 and seals every nonempty hold before ending the sitting. §24.5 covers stop, source failure and the late final bit (`engine.py:122,154`, `runner.py:131`).
2. **Resolved. Controls and re-arm.** §§24.1–24.2 require a fresh painted armed sequence after each continuing hold, define 204 for expected races and restrict marks to the latest unmarked hold (`runner.py:179`, `web.py:274`).
3. **Resolved. Terminal bit view.** §§24.2 and 24.5 require an ordered, unacknowledged view for every bit, including the final one (`runner.py:207`, `web.py:135`).
4. **Partially. Home handoff and preflight.** §§22.5–22.6 and 24.1 specify reservation, separate preflight, replies and attach. §24.4 gates Progress. The reservation-free state path in §22.2 still has the filesystem lookup listed under Minor.
5. **Resolved. Durable-prefix reader.** §§24.1 and 24.3 stop writes on append failure and give Progress and `verify-log` one reader with warning and exit rules (`store.py:100,123`, `verify.py:277`, `cli.py:666`).
6. **Resolved. Mark-neutral pooling.** §§24.3–24.5 count every verified hold once, split HI and LO, and give the marked list no aggregate. Training has its own totals (`progress.py:85,156`, `cli.py:619,634`).
7. **Resolved. Luck references.** §§24.2 and 24.4 define fixed-bit-count references and distinguish one freely stopped hold from the pooled share.
8. **Resolved. Defaults and empty shares.** §§24.1 and 24.4 specify the cap, inherited settings, start date, sampled time and `n/a` for empty shares and ranges (`progress.py:34`).
9. **Resolved. Note input.** §§24.2 and 24.5 specify UTF-8 and size limits, typing focus, text rendering and a browser markup check.
10. **Resolved. Newline-terminated crash damage.** §24.3 discards a failing last complete line with a warning and retains the verified prefix. §24.5 checks that Progress counts an earlier durable hold after an interrupted append (`store.py:100,224–233`).
11. **Resolved. Bits lost on append failure.** §24.1 now includes an append failure before the record reaches disk.
12. **Resolved. Saved note in armed view.** §24.2 now includes the persisted note in the last-hold result.
13. **Resolved. Canonical reference and empty log display.** §24.3 points to §21.6. §24.4 shows an empty log by ID with its warning and without a dated row.

## Blockers

None

## Minor

- Cache the absolute data path before Home starts serving. `/api/state` calls `Path.resolve()` outside the reservation and can do filesystem I/O during a hold (§§22.2, 24.1, `home.py:351,543`).
- Clarify that §24.3's exclusive creation must sync a newly created `training/` entry in the data directory. `write_new_file` syncs only the file's parent, and `ChainLog.append` skips its directory sync for a pre-created file. The durable directory helpers cover this (`store.py:146,226,310,353`).

## Not run

Static review only. No tests, browser checks or crash simulations run.
