## NOT READY

HEAD `e4dfb57` has an R0 regression that drops a valid five-second hold when the browser timer runs late. Both R1 fixes from review 9 are resolved.

**Review 10 · R0**

- **Live decoding — Resolved.** Each accepted hold updates the displayed split’s exact weights before advancing.
- **Hold ownership and timing — Partial.** Blur and capture-loss handling improved. The rewrite checks whether the timer callback ran, so release at the deadline can discard a valid hold. The timer also leaves the hold pending until release, and elapsed time still starts at Start. Reproduced in memory. [receiver.html](/home/ivy/Work/antenna/src/antenna/web/receiver.html:419)
- **Fault handling — Partial.** RNG failures now reach “Simulation unavailable.” A replay row with one missing bit still passes validation and is scored as if that bit were zero. [receiver.html](/home/ivy/Work/antenna/src/antenna/web/receiver.html:258)
- **UI — Partial.** Labels, focus indication and replay detail are present. Home’s `noopener` launcher leaves `window.opener` null, so the demo’s Home button lands on an unauthenticated Home page. [Home launcher](/home/ivy/Work/antenna/src/antenna/web/home.html:66) · [Return handler](/home/ivy/Work/antenna/src/antenna/web/receiver.html:592)
- **Release checks — Partial.** Real keyboard events replaced the hooks. Pointer, deadline-race and per-step parity coverage remain incomplete. The module-level Playwright skip also skips the decoder tests under the current CI dependency setup. [test_receiver_demo.py](/home/ivy/Work/antenna/tests/test_receiver_demo.py:310)

**Review 9 · R1**

- **Publication durability — Resolved.** Retry syncs the pending candidate before publishing its marker and syncs an existing marker before success.
- **Absent-directory lock race — Resolved.** `ENOENT` returns directly. Refresh runs under the lock.

25 decoder and model checks passed. Full browser, on-disk R1, fresh-wheel and OS-matrix acceptance remain unverified.