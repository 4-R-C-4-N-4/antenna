**SHIP** for both review 19 corrections.

- Orphan recovery validates the pin before recreating the public plan and requires a successful directory sync before checkpointing.
- `round verify` returns exit code 3 when an error diagnostic contains success text.

In-memory checks passed. The pytest regressions require writable temporary storage, which was unavailable.