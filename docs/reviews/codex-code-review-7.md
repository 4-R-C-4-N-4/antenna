## Verdict

SHIP after fixes

## Previous items

**Review 6 carryovers**

1. **Resolved.** Signal handlers cover server construction through teardown. A daemon thread runs `webbrowser.open`, leaving the main thread free to handle shutdown (`src/antenna/cli.py:510–558`, `:575–593`, `tests/test_home_cli.py:53–74`).
2. **Resolved.** Failed handoffs close the sitting listener and release the reservation. CLI teardown joins the worker under the data lock (`src/antenna/home.py:157–185`, `:187–231`, `src/antenna/cli.py:82–83`, `:530–538`).
3. **Resolved.** Session IDs are resolved on the reserved worker for Start, Verify and other session operations. Enumeration uses public basenames and validated checkpoint targets (`src/antenna/home.py:134–140`, `:249–276`, `:477–515`, `src/antenna/home_core.py:174–194`).
4. **Resolved.** Runner write and entropy errors send a fixed final view with a return link. The supervisor closes the sitting and releases the reservation (`src/antenna/runner.py:123–147`, `:247–250`, `src/antenna/web/index.html:121–126`, `src/antenna/home.py:215–231`).
5. **Partially.** Checkpoint reads during list and vault reads during Recover now return 500 on I/O failure, while list isolates a per-session fault in a `failed` row (`src/antenna/home.py:235–276`, `src/antenna/home_core.py:230–234`, `:281–286`, `:329–339`, `tests/test_home_http.py:1228–1258`). An unreadable `sessions/` still gives an empty 200 when no checkpoint targets exist because `Path.glob` suppresses scan errors. Verify of one unreadable vault also returns 200 with a per-ID `io_error` (§22.5). In-memory handler probes reproduced both. Propagate directory scan errors except absence and route Verify read errors to the request-level 500 handler (`src/antenna/store.py:281–284`, `src/antenna/home_core.py:294–311`, `src/antenna/home.py:510–515`).
6. **Resolved.** GET and POST authenticate before framing checks. Ambiguous or unread framing closes the connection. Plan and report schema checks precede reservation, and non-peek reports accept optional string confirmation (`src/antenna/home.py:334–348`, `:379–416`, `:493–528`, `tests/test_home_http.py:1192–1225`).
7. **Resolved.** Torn rows offer Repair with a clear banner. Showing checkpoint damage hides the open plan form and guards submission (`src/antenna/home_core.py:237–246`, `src/antenna/web/home.html:203–215`, `:237–242`, `:319–321`).
8. **Resolved.** Home uses the ineligibility code from the failing analysis pass. `failed_after_peek` follows a successful append and checkpoint (`src/antenna/analysis.py:221–229`, `:249–267`, `src/antenna/home_core.py:368–375`).
9. **Resolved.** A persisted `pageshow` reloads the list through the sitting teardown poll (`src/antenna/web/home.html:186–200`, `:342–347`).
10. **Resolved.** Preflight carries completed recovery actions through all later result branches, and the CLI prints them before handling the result (`src/antenna/cli.py:245–273`).
11. **Resolved.** Integration tests cover all slots over HTTP/SSE, quit during sampling, the final entropy error view, admitted work on quit, worker-only store work and exactly-once recovery after SIGKILL following `shown` (`tests/test_home_integration.py:48`, `:78`, `:99`, `:158`, `:179`, `:228`).
12. **Resolved.** The HTTP parser and worker tests use actual partial holds and scores, check quarantine diagnostics and exact progress output, and enforce a verifier-only vault read boundary. Protected-tail refusal, exact peek checkpoint coverage, withheld outcomes on checkpoint failure, and duplicate Origin are covered (`tests/test_home_http.py:1314–1431`, `:908`, `tests/test_home_core.py:331`, `:520`, `:542`).

**Review 6 defects**

1. **Resolved.** Launch-file errors are nonfatal. The CLI drains and closes in `finally` under the lock (`src/antenna/cli.py:82–83`, `:519–558`, `tests/test_home_cli.py:77–107`).
2. **Resolved.** Handlers count pending responses through their writes, and close waits up to the request timeout after worker drain (`src/antenna/home.py:120–130`, `:283–295`, `src/antenna/cli.py:530–535`, `tests/test_home_http.py:1261–1311`).
3. **Resolved.** Entropy failure during `session run` and checkpoint I/O failure during `analyze --peek` return exit 3 (`src/antenna/cli.py:299–309`, `:418–420`, `tests/test_home_cli.py:143–180`).
4. **Resolved.** The CLI flushes stdout after publishing the URL. A real-pipe regression checks visibility before shutdown, and the listener-based subprocesses no longer force unbuffered output (`src/antenna/cli.py:523–525`, `tests/test_home_cli.py:110–121`, `tests/test_home_http.py:668–673`, `tests/test_home_integration.py:237–241`).
5. **Resolved.** Plan creation retries generated collisions before writing and returns a fixed 500 on exhaustion. The regression checks both an existing session and an orphan vault (`src/antenna/protocol.py:45–52`, `:94–101`, `src/antenna/home_core.py:436–440`, `src/antenna/home.py:40–50`, `tests/test_home_cli.py:183–214`).

## Defects

1. **Medium** — `src/antenna/web/home.html:113–126`, `:342–347`. Restart home on the same fixed port with its old tab open, then paste the newly printed URL into that tab. The browser changes only the fragment, so home retains the old token and requests still receive 403. Handle `hashchange` by storing the fresh token, stripping the fragment and loading the list with the new token. A page-script probe confirmed it continued sending the old token.

## Minor

- Exercise a real quarantine diagnostic on peek's second verification pass. The current test corrupts the public record to check `failed_after_peek`, and the new HTTP quarantine test covers the initial verification pass (`tests/test_home_core.py:572–610`, `tests/test_home_http.py:1343–1387`).

## Not run

Host gate reported 304 passed. This review ran 13 read-only tests and nine in-memory checks, including both response-drain paths and the `a9a8cf2` bind override, which bypasses reverse DNS and preserves the numeric address and bound port (`src/antenna/web.py:47–57`, `tests/test_loopback_bind.py:12–34`). Real loopback HTTP/SSE and bind tests, listener-based subprocess lock/signal and SIGKILL/restart cases, and real-browser smoke were unavailable in the sandbox. Disk-backed tests were left to the host gate under the read-only constraint.
