## Verdict

BLOCKED

## Resolution of review 2

- **Release, sampling and final-read precedence — Partially (§§21.4–21.5, 21.10).** Pending release suspends reads, the lateness limit still applies, and event-loop order governs the final read. A genuine same-timestamp pair still coalesces, and the rearm rule is ambiguous.
- **Crash recovery — Partially (§§21.2–21.3, 21.6–21.7, 21.10).** Public-hold-first recovery rebuilds missing scores, closes open sittings and finalizes sessions with all slots consumed. The checkpoint schema, orphan handling and interruption tests are in place. Torn-tail repair can still overwrite a checkpointed record.
- **Pooled relabelling — Partially (§§21.3, 21.8, 21.10).** Within-session shuffling and fixed weights correct the pooled test. The drift fixture, completion assumption and abort counts by arm are present. The report still needs to qualify a bit-only interpretation when acquisition or completion depends on assignment.
- **Report and fit edge cases — Resolved (§§9, 17, 21.8, 21.10).** Frozen priors, pooling by key and prior, counts, empty-data rules, the IID caveat and the fixed-clock hash test are specified.
- **Configuration and timing bounds — Partially (§§21.1, 21.3–21.4, 21.10).** Rounding, no catch-up and locked collision checks are specified. The two timing bounds conflict at the top of the advertised rate range.
- **Earlier wording — Partially (§§2, 5, 8, 19–20, 21.1, 21.7–21.8).** The binding contract allows unequal counts and partial holds, appends explicit peeks, and copies abort source metadata. The feedback decision is deferred. Earlier summaries still say balanced assignment, exactly `hold_bits`, and read-only analysis.
- **Doctor and test acceptance — Resolved (§§21.1, 21.10).** The entropy check is optional and informational. The real-Tk checklist includes release near the last deadline.

## Remaining blockers

- **Torn-tail repair can replace durable data (§§21.6–21.7, 21.10).** If a checkpointed public `plan` loses only its final LF, the prescribed `recover` truncation removes the plan and writes `recovered` at its sequence, breaking the checkpoint. Verify that the retained prefix satisfies its checkpoints before changing any log and fail closed on a mismatch. Define how `recover <session-id>` handles a torn shared checkpoint log and where any repair is audited. Test both cases.

## Minor

- **Input (§§21.4–21.5, 21.10).** Qualify the same-timestamp heuristic and use the documented mouse fallback where it fails. Specify how the owning-input latch clears after focus loss and require a fresh press to start the next hold.
- **Checkpoint gaps (§§21.6, 21.8, 21.10).** Flag a missing checkpoint after `plan new` or a nonfinal `sitting_end` as recovery-needed. A later `peek` can legitimately extend the public log.
- **Reports (§21.8).** State that label-dependent acquisition or completion limits a bit-only interpretation. Set pooled separation and its p-value to `n/a` when no session has both completed arms.
- **Rate bounds (§21.1).** Rates 501–1,000 allow no valid integer `max_lateness_ms`. Reconcile the bounds and explicitly require integers for counts, rates and timing settings.
- **Earlier wording (§§2, 5, 19).** Align assignment, partial-hold, peek and source-metadata summaries with §21.

## Later-phase notes

None.
