# Changelog

The version lives in `src/antenna/__init__.py` (`pyproject.toml` reads it).
Bump it with every change you install, add an entry here, and reinstall:
`uv tool install --force --reinstall --python 3.12 .`, then check
`antenna --version`. Plans record the version that created them
(`app_version`); resuming does not depend on it.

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
