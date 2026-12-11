## Verdict

GREEN with minor fixes

## Previous items

- **Blocker 1 · Read-only commands. Partially.** §21.1 permits `.lock` and documents the unlocked creation race, but still promises an empty result. Dispatch can see the new directory. If an existing root is moved just after `stat`, the reader recreates it (`src/antenna/cli.py:132–146`, `src/antenna/store.py:40–42`, `tests/test_progress.py:234–238`).
- **Blocker 2 · Completion before scoring. Resolved.** Public `session_end` gates vault verification, and scoring follows a clean check (§23, `src/antenna/progress.py:64–77,99–128`, `tests/test_progress.py:200–214`).
- **Blocker 3 · Luck range. Resolved.** Both views label the 5,000-bit cutoff. Small samples use binomial quantiles, and the chart axis stays within 0–100% (§23, `src/antenna/progress.py:34–43,240–241`, `src/antenna/web/home.html:102–104,354–363`).
- **Blocker 4 · Zero target bits. Resolved.** The row retains aborts and sampled holding time, including aborted holds. Rate and range show `n/a`, and the chart skips the dot (§23, `src/antenna/progress.py:136–152,203–217`, `src/antenna/web/home.html:349–352,402–408`, `tests/test_progress.py:175–185,311–329`).
- **Blocker 5 · Running order. Resolved.** Accumulation uses full UTC completion time, then ID (`src/antenna/progress.py:130,141,156–161`, `tests/test_progress.py:188–197`).
- **Minor 1 · Phase ownership. Resolved.** §3 puts research in optional tracks, §15 lists practice commands, and §18 assigns CSV export to practice Phase 2 (`docs/psychic-antenna-code-spec.md:85–90,545–562,614–632`).
- **Minor 2 · Session-local read errors. Resolved.** A session read failure increments “need attention” and preserves healthy rows (`src/antenna/progress.py:99–115`, `tests/test_progress.py:217–231`).
- **Minor 3 · Table fields and rounding. Resolved.** The CLI shows aborts, minutes and running rate. Home shows aborts. Totals add seconds before rounding (`src/antenna/progress.py:49–59,200–217`, `src/antenna/web/home.html:402–408`).
- **Minor 4 · Config lookup errors. Resolved.** Both lookups use `os.stat` and map permission failures to exit 2 (`src/antenna/cli.py:38–47,121–127`, `src/antenna/config.py:81–100`, `tests/test_progress.py:251–265`).
- **Minor 5 · Shortcuts and Quick label. Resolved.** The plan hint uses the resolver’s public and checkpoint ID set and counts prefix and suffix matches together. Quick specifies the rate for its five-second estimate (`src/antenna/cli.py:206–217,295–298,413–416`, `src/antenna/home_core.py:193–194`, `src/antenna/web/home.html:87`).
- **Round 13 blocker · Lost or torn sessions. Resolved.** Missing and torn public logs count as needing attention. The same gate checks chain integrity and checkpoint ancestry (`src/antenna/progress.py:64–77,99–106`, `tests/test_progress.py:284–293`).
- **Round 13 minor · Shared checkpoint I/O. Partially.** Read errors carrying the checkpoint filename propagate. Python 3.14 `Path.exists()` still swallows a checkpoint `stat` error, so CLI and Home can return success with finished rows omitted (`src/antenna/progress.py:80–82,97–112`, `src/antenna/store.py:100–103`, `src/antenna/verify.py:221–225,514–520`).
- **Round 13 minor · Root inspection errors. Partially.** The guarded root `stat` returns exit 3 with explicit config. With default config and an inaccessible data-root parent, the earlier fallback config lookup returns exit 2 (§21.1, `src/antenna/cli.py:121–143,153–156`, `src/antenna/config.py:85–92`, `tests/test_progress.py:268–281`).

## Blockers

None.

## Minor

- **Progress stays stale after Refresh.** Refresh updates the session list while an open Progress panel keeps its old rows and counts until Progress is clicked again (`src/antenna/web/home.html:216–230,330,385–414`).
- **CLI checkpoint schema error can raise `KeyError`.** A crafted checkpoint with a valid hash and missing `public` passes the CLI chain-only gate and crashes Progress. Home rejects it with `checkpoints_damaged`. Use the same schema check for both (§§22.5, 23, `src/antenna/cli.py:278–287,420–425`, `src/antenna/progress.py:72–75`, `src/antenna/home_core.py:396–405`).

## Not run

Host gate reported 338 passes. The sandbox ran 21 Progress test functions with in-memory files and a stubbed lock, including the HTTP handler, plus Node DOM checks. Disk-backed tests were left to the host under the read-only constraint. Sandbox socket restrictions precluded real loopback HTTP/SSE, socket bind and listener subprocess tests, and browser smoke.
