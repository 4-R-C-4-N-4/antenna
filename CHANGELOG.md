# Changelog

The version lives in `src/antenna/__init__.py` (`pyproject.toml` reads it).
Bump it with every change you install, add an entry here, and reinstall:
`uv tool install --force --reinstall --python 3.12 .`, then check
`antenna --version`. Plans record the version that created them
(`app_version`); resuming does not depend on it.

## 0.6.0 - 2026-12-12

- Record neutral word rounds from a compatible POSIX terminal, verify and recover them separately, and inspect a terminal report.
- Compare frozen personal candidates with temporal thirds, neighboring bits and runs. Development only; no automatic promotion.
- Try `antenna spell` with simulated evidence and a local Ollama language prior, independent of measurements.

## 0.5.0 - 2026-12-12

- Home: local 32-word receiver simulation with three signal presets and replay.
- `antenna receiver`: fit and evaluate frozen personal candidates on verified blind history. No activation or changes to measured logs.

## 0.4.2 - 2026-12-11

- Calmer training page (designed with codex, gpt-6.2-astra): the bar glides
  to each new raw tally over 180 ms instead of jumping on every bit, the
  colour fades when it crosses to your side, the scale only grows, and the
  numbers (one large tally, then bits and share) update about three times a
  second in fixed-width figures. The data is unchanged: no averaging, every
  bit counts, and the final tally is shown exactly when a hold ends. Reduced
  motion: no easing, figures every 0.75 s.

## 0.4.1 - 2026-12-11

Fixes from codex code review 8 (SHIP after fixes):

- Space starts a hold right after clicking HI or LO (the clicked button no
  longer keeps focus).
- One unreadable training log no longer hides the others in Progress or
  stops `verify-log`.
- The browser is opened in the background, so a launcher that waits for its
  browser cannot stall a sitting.
- Notes: an input method's Enter confirms the candidate instead of saving;
  the 200-character limit counts characters, not UTF-16 units.
- The bar keeps the last hold's final position until the next hold or a
  target change.

## 0.4.0 - 2026-12-11

- Training mode (spec section 24): `antenna train` and a Train button in
  home. Pick HI or LO, hold for as long as you like, and watch a bar rise
  and fall with the raw bits (ones minus zeros), with the range luck usually
  gives at that point. Every sampled bit is saved and counted, whatever ended
  the hold. After a hold, "Felt right" marks it with an optional note.
- Progress gains a Training section: per sitting and overall share of bits
  that went your way, HI and LO separately, and your marked holds (never
  totalled). Training never mixes with test sessions.
- `verify-log` also verifies training logs.
- `session run` and `train` flush the printed URL immediately on a piped
  stdout.

## 0.3.1 - 2026-12-11

Fixes from codex spec reviews 12-14 (final: GREEN with minor fixes, applied):

- Progress never counts a lost, torn or no-longer-checkpointed session as
  unfinished; it shows under "need attention". Completion is read from the
  public log before any verification.
- Exact luck ranges for small sessions; sessions without HI/LO holds still
  show; order follows completion time; minutes include early releases;
  one unreadable session no longer blanks the report.
- Read-only commands (`list`, `progress`, `verify-log`, `analyze`) never
  create the data directory; config and data-root lookup errors are reported
  instead of crashing or silently using defaults.
- Session shortcuts count endings and beginnings together.
- Home: Refresh also refreshes an open Progress panel.

## 0.3.0 - 2026-12-11

- Data now lives in `~/.antenna` by default (still `--data-dir` /
  `ANTENNA_DATA_DIR`); `config.toml` is read from there when `./config.toml`
  is absent.
- `antenna progress` and a Progress panel in `antenna home`: per finished
  session, the share of bits that went your way against the luck range, with
  running totals for measured and practice (delayed feedback) sessions.
- `antenna plan new --quick` and a Quick button in home: 60 holds of 5 s.

## 0.2.0 - 2026-12-11

- `antenna home`: browser page to list, plan, sit, verify, repair and report
  (spec section 22), through codex code review 7.
- `antenna list`: sessions with status, progress and the next command.
- Short session IDs (any unique ending), `ANTENNA_DATA_DIR`, workflow help
  when run without arguments.
- `antenna --version` / `-V`, also printed by `antenna doctor`.
- Loopback servers bind without reverse DNS (fixes a slow start on macOS).

## 0.1.0 - 2026-12-08

- Phase 0 measurement: plans, browser and terminal sittings, verification,
  recovery, analysis and calibration.
