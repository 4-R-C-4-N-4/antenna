## Verdict

SHIP after fixes

## Defects

1. **Medium — Space cannot start a hold after clicking a target.** `src/antenna/web/training.html:244`, `src/antenna/web/training.html:265`. In a browser that focuses clicked buttons, click HI, wait for “hold for HI”, then hold Space. The focused button consumes Space and no press is sent. This also affects `input_modes = ["key"]`. After choosing a target, focus the hold surface and keep the buttons keyboard accessible.
2. **Medium — One unreadable training log blocks Home Progress and cuts verification short.** `src/antenna/training.py:679`, `src/antenna/home_core.py:406`, `src/antenna/cli.py:745`. Make the first of two training logs unreadable and open Progress or run unscoped `verify-log`. Home returns 500, hiding measured results too, and CLI verification skips the later log. Handle each file’s read error by ID, keep it out of totals, and continue. Verification should still exit 3.
3. **Medium — A blocking browser launcher stalls CLI training past the attach deadline.** `src/antenna/cli.py:585`, `src/antenna/cli.py:595`. Run `antenna train` with a foreground browser launcher that waits until its browser exits. The browser can attach and sit at “Connecting…” while the runner and its 60-second wait remain blocked. Use Home’s background launch pattern so the attach deadline and runner proceed independently of the launcher.
4. **Medium — Confirming an IME candidate saves the note prematurely.** `src/antenna/web/training.html:251`, `src/antenna/web/training.html:257`. Compose a Japanese note and press Enter while choosing a candidate. The handler submits the unconfirmed text and marks the hold, so the note cannot be corrected. Let the IME handle composition key events before interpreting Enter or Esc.

## Minor

- `src/antenna/web/training.html:62`, `src/antenna/web/training.html:253` count UTF-16 units. A note of 120 emoji can be truncated despite fitting the 200-code-point contract. Count and trim by code point.
- `src/antenna/web/training.html:172` clears the bar on re-arm. When the final bit and armed views arrive together, the final position can be overwritten before paint. Reset the bar at the next hold’s start.
- `src/antenna/web.py:309` accepts Boolean `n` or `seq` for training controls. Use the same strict integer checks for all event kinds. Exercise the HTTP handler for malformed fields and the 4,096-byte limit.
- `tests/test_training.py:336` is an always-true assertion. Assert the marked list’s expected contents directly. The close test at `tests/test_training.py:495` also leaves §24.5’s liveness and overflow paths untested.

## Not run

Host gate reported 375 passed. This review ran 14 read-only checks, 16 existing checks with in-memory storage, and in-memory reader, browser-script and Home handoff probes. Disk-backed tests, real loopback HTTP/SSE and real-browser checks were skipped under the read-only and no-network constraints.
