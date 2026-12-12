**SHIP after fixes**

- **R0:** Control blur now cancels only Space holds. A pointer hold survives focus loss, draws 100 bits, and advances the question. Restore cancellation for pointer holds. [receiver.html](/home/ivy/Work/antenna/src/antenna/web/receiver.html:457)
- **R0:** A release at 4.9 s counts if its handler runs at 5.1 s before the timer callback. Check the release event’s timestamp against the deadline. [receiver.html](/home/ivy/Work/antenna/src/antenna/web/receiver.html:434)

Both reproduced in memory. The R0 Home route and R1 CLI remain separate. 25 decoder and launcher checks passed, and R1’s absent-directory path passed. Browser and on-disk R1 checks remain unverified in the read-only sandbox.