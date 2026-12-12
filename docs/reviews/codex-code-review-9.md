## SHIP after fixes

- [learning.py:115](/home/ivy/Work/antenna/src/antenna/learning.py:115) — `write_atomic` links the final name before syncing its directory. A retry can publish a catalog marker for a visible but unsynced candidate, or accept a visible but unsynced marker. Sync the candidate’s directory chain before completing a pending marker, and sync existing marker directories before reporting success. Extend the retry test to fail after the link and before directory sync.
- [cli.py:141](/home/ivy/Work/antenna/src/antenna/cli.py:141) — If another Antenna process creates the data home after `stat` returns `ENOENT`, `receiver` can scan or publish without the lock. Return the empty report directly on `ENOENT`. Run `refresh` only under the lock.

Reviewed the staged diff only. Fit, UTC scheduling, damage checks before publication, and isolation otherwise match the contract. The 15 tests passed locally as reported. I did not rerun them, access personal files, or edit anything.