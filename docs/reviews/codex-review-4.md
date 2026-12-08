## Verdict

BLOCKED

## Resolution of review 3

- **Torn-tail repair — Partially (§§21.6–21.7, 21.10).** A checkpointed `plan` missing only its LF is preserved. Session truncation checks the retained prefix against checkpoints, and truncations are audited in the repaired chain. Shared checkpoint repair remains open below.
- **Input — Resolved (§§21.4–21.5, 21.10).** The timestamp heuristic has a mouse fallback. Space requires a release after focus loss and a fresh press for the next hold.
- **Checkpoint gaps — Resolved (§§21.6, 21.8).** Missing plan and sitting-end checkpoints require recovery. A later `peek` may extend the public log.
- **Reports — Resolved (§§21.8, 21.10).** Reports qualify the bit-only interpretation. Pooled separation and its p-value are `n/a` when no session has both arms.
- **Rate bounds — Resolved (§21.1).** The 500 bits/s cap leaves a valid integer lateness setting throughout the range. Counts, rates and timing settings must be integers.
- **Earlier wording — Partially (§§2, 5, 19, 21.3, 21.7–21.8).** Assignment, partial holds, peeks and hold/abort metadata are aligned in §§2 and 5. §19 still overstates which records carry source metadata.

## Remaining blockers

- **The shared checkpoint log cannot establish whether its torn suffix was durable (§§14, 21.6–21.7, 21.10).** Its own chain validates the retained prefix only. If the latest durable checkpoint and the `sitting_end` it covers are both partially lost, repairing the shared log first can discard the checkpoint and let session recovery replace the previously protected `sitting_end`. The required fail-closed test for the shared log has no independent head to check. Anchor that head or require `recover --checkpoints` to fail closed on genuinely torn bytes and revise the test. Require `recover <session-id>` to validate the shared log and both proposed session repairs before writing either file.

## Minor

- **Hold and source summaries (§§5, 8, 19, 21.4–21.7).** Align the hold endpoint and Next/fresh-press behavior with §21, reconcile the abort bit-count wording, and limit the source-metadata claim to the plan and hold/abort records.
- **Report visibility (§§5, 8, 21.8, 21.10).** State the explicit peek exception to `feedback: none` and test that pooling also honors the progress-only rule. Qualify §8’s claim about abort selection to match §21.8’s acquisition and completion assumptions.
- **Command summaries (§§3, 18, 21.1).** Include `recover` in the Phase 0 command lists.
