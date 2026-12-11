## Verdict

BLOCKED

Progress returns only finished-session outcomes, and Home renders them through text nodes and fixed SVG attributes. Match rates and final totals are weighted by target bits within each kind. Config precedence matches §21.1, and the tests redirect data paths away from the real home.

## Blockers

1. **Medium · §§21.1, 21.6, 23 · `src/antenna/cli.py:126–138`, `src/antenna/store.py:40–42`.** `progress` and `list` create `.lock` in an existing data directory that lacks one, such as a config-only `~/.antenna`. `verify-log` and `analyze` without `--peek` can also create the data directory itself. Define a noncreating read path that preserves writer serialization. Test an absent root and an existing root without `.lock`, including the lock file in the no-write assertion.
2. **Medium · §23 · `src/antenna/progress.py:52–59`, `src/antenna/verify.py:480–500`.** Progress checks completion after verification has already recomputed matches for unfinished sessions. Check public completion before score recomputation and fully verify each candidate before showing its outcomes.
3. **Medium · §§21.1, 23 · `src/antenna/progress.py:19–21`, `src/antenna/web/home.html:352–360`.** The specified normal approximation produces −48% to 148% for a valid one-bit session. Use fair-binomial quantiles for small samples, label the large-sample approximation, and keep chart axes within 0–100%.
4. **Medium · §23 · `src/antenna/progress.py:61–84`.** A completed baseline-only session or one with every target hold aborted disappears. With only such sessions, both views say there are no finished sessions. Show the finished row with its aborts, time and unavailable rate and range. Compute rates from available target bits.
5. **Medium · §23 · `src/antenna/progress.py:83–102`.** The running series uses completion date and then plan ID. If two plans finish on the same UTC date in the opposite order from creation, the chart puts their running rates in the wrong order. Sort by the full `session_end.at` with ID as the tie-breaker.

## Minor

- **§§3, 5, 15, 18, 20, 21.1.** The old phase labels still place export, sham feedback, and spelling in numbered research phases, and §21.1 lists Phase 1 commands under the Phase 0 contract. Align the scope and command ownership with §18 and name the optional research tracks in the cross-references.
- **§23 · `src/antenna/progress.py:53`.** One unreadable session file blanks the whole report. Count session-local I/O failures under “need attention” and preserve healthy rows.
- **§23 · `src/antenna/progress.py:37,88–95,138–164`, `src/antenna/web/home.html:390–402`.** Show per-session aborts, holding minutes and running rates in the CLI, and aborts in Home. Sum unrounded durations before formatting totals.
- **§21.1 · `src/antenna/cli.py:38–41,113–120`, `src/antenna/config.py:79–90`.** A permissions error checking the fallback config path can escape as a traceback. Handle config path lookup errors through the CLI's config error path.
- **§21.1 · `src/antenna/cli.py:198–206`, `src/antenna/web/home.html:87,410–413`.** A suffix match overrides a different prefix match. Specify precedence or reject the combined ambiguity and adjust the displayed shortcuts. Qualify Quick's five-second label with the default rate.

## Not run

Host gate reported 326 passes. The sandbox review passed 13 read-only tests and four Progress tests with in-memory logs, including the HTTP handler. Real loopback HTTP/SSE, bind and listener subprocess tests, and browser smoke were unavailable. Disk-backed tests were left to the host under the read-only constraint.
