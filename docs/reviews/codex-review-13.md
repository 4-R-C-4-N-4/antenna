## Verdict

BLOCKED

## Previous items

- **Blocker 1 · Read-only commands. Partially.** All four commands leave an absent root absent in the ordinary case. §21.1 explicitly allows creating `.lock` in an existing root, and the snapshot excludes it. The absent-root path still dispatches unlocked, so it can read a directory a concurrent writer has just created (`src/antenna/cli.py:130–145`, `src/antenna/store.py:40–42`, `tests/test_progress.py:67–78,234–238`).
- **Blocker 2 · Completion before scoring. Resolved.** The public `session_end` gate precedes vault verification, and only clean candidates are scored (§23, `src/antenna/progress.py:62–90`, `tests/test_progress.py:200–214`).
- **Blocker 3 · Luck range. Partially.** Exact small-sample ranges and bounded chart axes are in place. The approximation label appears only in §23 (`src/antenna/progress.py:32–41,179–189,210–212`, `src/antenna/web/home.html:348–362,395–406`).
- **Blocker 4 · Zero target bits. Partially.** Both views keep the row and omit its rate, range and dot. Holding minutes count completed holds only, so an all-aborted session shows zero even after substantial holding (`src/antenna/progress.py:95–127,179–191`, `src/antenna/web/home.html:348–351,393–407`).
- **Blocker 5 · Running order. Resolved.** Rows sort by the full UTC `session_end.at` and then ID before accumulating each kind (`src/antenna/progress.py:105–115,130–135`, `tests/test_progress.py:188–197`).
- **Minor 1 · Phase ownership. Partially.** §18 maps the old labels to research tracks, identifies the practice commands in §21.1 and moves CSV export. §3 still puts the optional research tracks in v1 under numbered phases, and the §15 command inventory omits practice Phase 1 (spec lines 85–88, 543–556, 609–627).
- **Minor 2 · Session-local read errors. Resolved.** A session read that raises `OSError` increments “need attention” and preserves healthy rows (`src/antenna/progress.py:79–90`, `tests/test_progress.py:217–231`).
- **Minor 3 · Table fields and rounding. Resolved.** The CLI shows aborts, minutes and running rate. Home shows aborts. Totals sum seconds before rounding (`src/antenna/progress.py:49–57,174–191`, `src/antenna/web/home.html:401–407`).
- **Minor 4 · Config lookup errors. Partially.** The CLI catches `ConfigError` and wraps propagated lookup errors. On Python 3.14, `Path.exists()` suppresses permission errors, so an inaccessible config can still silently fall back or use defaults. The test raises from `Path.exists()` itself (`src/antenna/cli.py:38–45,119–125`, `src/antenna/config.py:79–87`, `tests/test_progress.py:251–262`).
- **Minor 5 · Shortcuts and Quick label. Partially.** Resolution combines prefix and suffix matches, and Home qualifies the five-second label. The `plan new` hint uses public log IDs only, so it can advertise a shortcut that a checkpoint-only ID makes ambiguous (`src/antenna/cli.py:205–219,294–297,412–413`, `src/antenna/home_core.py:193–194`, `src/antenna/web/home.html:87`).

## Blockers

- **Medium · Progress presents lost or torn sessions as unfinished (§§21.6, 23).** Delete one finished session’s public log or lose its final newline. Both Progress views count it as “unfinished (scored once complete)” with zero needing attention. Home’s list labels the same session `missing` or `torn`. The completion gate sends every record set without a readable `session_end` down the unfinished path (`src/antenna/progress.py:62–64,79–90,217–221`, `src/antenna/web/home.html:410–413`). Check public-log integrity and its checkpoint before classifying a session as unfinished. This check can use public records alone.

## Minor

- **Shared checkpoint I/O errors can appear session-local.** A checkpoint read that fails during `verify_session` is counted as “need attention” and returns a partial report. §23 calls for exit 3 or HTTP 500 on shared I/O errors (`src/antenna/progress.py:79–87`, `src/antenna/verify.py:277–287`).
- **The CLI checks root existence outside its I/O handler.** On Python 3.12, an explicit `--config` and an inaccessible data root can produce a traceback before the §23 exit-3 path (`src/antenna/cli.py:119–139,152–155`).

## Not run

Host gate reported 334 passes. The sandbox passed 14 Progress tests with in-memory files, including the HTTP handler, plus a Node DOM check. Disk-backed tests were left to the host under the read-only constraint. Real loopback HTTP/SSE, socket bind and listener subprocess tests, and browser smoke were unavailable in the sandbox.
