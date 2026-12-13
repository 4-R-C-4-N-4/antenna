**SHIP after fixes.** Synthetic checks passed for malformed Ollama pins, partial releases across the final sample deadline, and strict sync during `round new`. Legacy verification failures returned nonzero.

Two fail-closed gaps remain. Orphan recovery can recreate and checkpoint a public plan before validating its pin or strictly syncing the new session entry. `round verify` can return success based on text in an error diagnostic. [Recovery](/home/ivy/Work/antenna/src/antenna/verify_r2.py:647) · [CLI](/home/ivy/Work/antenna/src/antenna/cli.py:222)

Disk-backed tests were blocked by the read-only sandbox. No edits or private data accessed.