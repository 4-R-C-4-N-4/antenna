## Verdict

BLOCKED

## Resolution of review 1

### Blockers

- **Plan entry point — Resolved (§§15, 18, 21.1–21.3, 21.7–21.10).** Phase 0 has `plan new`, session-ID lookup, a frozen slot assignment and settings, signed lean, commands, reports, and tests.
- **Hold and session termination — Partially (§§8, 18, 21.2, 21.4, 21.7).** Aborts consume slots, sittings can resume, and the 100-hold acceptance target spans sessions. Specify final-read precedence and recovery when the last slot is durable and `session_end` is missing.
- **Sampling guarantees — Partially (§§2, 6, 21.4–21.5).** The accepted-event boundary, absolute deadlines, offsets, and timing aborts are defined. Resolve sampling during a pending release and cancellation precedence at the final read.
- **X11 repeat and input — Partially (§§21.5, 21.10).** Mouse drag-off, focus loss, and real-Tk checks are covered. Replace the time-only repeat rule, which also swallows genuine quick represses.
- **Record schemas — Partially (§§8, 14, 21.6–21.7).** Record tables, nullable abort fields, and a separate reveal are in place. Specify cross-file crash recovery and validate slot and score semantics before analysis.
- **Hashing, deletion detection, and locking — Partially (§§14, 21.6–21.7, 21.10).** Canonical bytes, checkpoints, lock scope, and contention tests are defined. Give the checkpoint chain a record schema and specify how an interrupted checkpoint write is handled.
- **Analysis and calibration — Partially (§§9, 17, 21.8, 21.10).** The fit, quantiles, sign, cutoff, and artifact payload are specified. Fix the pooled null and define pooled prior selection and zero-data output.

### Important

- **Outcome masking — Partially (§§5, 19–20, 21.8–21.9).** `none` is the default and incomplete CLI peeks are logged. Label delayed, peeked, and post-selected results exploratory for Phase 0, and reserve confirmatory pooling for a prospectively fixed batch.
- **Null and source model — Partially (§§5, 9, 19, 21.3, 21.8).** The hold-level contrast, HI/LO/baseline summaries, and secondary Beta fit address bit dependence. Preserve the actual per-session assignment and state the acquisition and completion assumptions of the completed-hold test.
- **Declaration leakage — Resolved (§§4–5, 13, 21.3, 21.10).** A secret 256-bit nonce protects the assignment commitment, and the later decoder has a metamorphic blindness test under the stated trust model.
- **Likelihood and detection formulas — Resolved (§§9–10.1, 17, 21.8).** The likelihood assumption and approximate power convention are explicit, with the latter based on completed target bits.
- **Repeated-answer capacity — Resolved (§17).** The table distinguishes count-based information from majority-only information.

## Remaining blockers

- **The release rule can sample outside the accepted hold (§§2, 5, 8, 21.4–21.5, 21.10).** Space keeps sampling while release is pending, then can accept that release at its original time. A genuine quick repress also looks like repeat under the 40 ms rule. Use mouse everywhere and enable Space only where repeat can be reliably distinguished. If release classification is deferred, pause RNG reads and timing-abort if a deadline cannot be met. Define how queued cancellations take precedence at the last read and require an owning-input release and fresh press before rearming. Test genuine rapid repress, a pending release across the last deadline, and coincident cancellation.
- **Ordinary crash points can strand a valid attempt (§§8, 21.2, 21.6–21.7, 21.10).** A crash after the public `hold` fsync can leave a missing vault `score`. The verifier rejects it and the recovery rule skips it because the slot already has a terminal record. Specify public-hold-first ordering and idempotent recovery under the lock. Check chain and checkpoint integrity first, then recompute a missing score from intact bits and assignment, close an interrupted sitting with a crash reason, and finish missing `session_end` and checkpoint writes exactly once. Define orphan-plan handling, one chained checkpoint entry containing both heads, and fail-closed handling of torn or contradictory records. Verify slot lifecycle, planned bit counts, and score contents against the opening. Test interruption between durable writes.
- **Pooled relabelling can produce a false signal (§§9, 19, 21.3, 21.8, 21.10).** Global shuffling exchanges labels across independently assigned sessions. Two sessions with different source levels and opposite HI/LO ratios can show a large pooled difference even with constant outcomes within each session. Relabel target holds within each session, preserving its HI/LO counts, and predefine the pooled within-session contrast and weights. State the sharp null for the completed-hold test, including assignment-invariant acquisition and completion. Report aborts by assigned arm and qualify any bit-only interpretation when that assumption is unsupported. Add a known-answer test with between-session drift and unequal allocation.

## Minor

- **Report and fit edge cases (§§9, 15, 17, 21.8, 21.10).** Use each plan’s frozen prior for its report and specify how pooled lean handles different keys or priors. Print raw matches and denominators, use `n/a` for empty observed groups and zero-bit detectable lean, and define calibration with zero completed target holds. Label detectable lean as an IID model approximation for the secondary summary. Sort artifact inputs and fix the clock in the hash-stability test because `created_at` is hashed.
- **Configuration and timing bounds (§§15, 21.1, 21.4, 21.7).** Set valid integer bounds for counts, rate, and tolerances. Specify deadline and offset rounding and what happens when multiple deadlines have already elapsed. Check for a session-ID collision under the lock before creating files.
- **Align earlier wording (§§2, 5, 8, 14, 19–20, 21.6–21.8).** State that CLI counts can be unequal, partial holds can contain fewer than `hold_bits`, an explicit peek appends an audit record, and abort records inherit source metadata from the plan. Limit the open feedback-policy decision to later confirmatory work.
- **Doctor and test acceptance (§§21.1, 21.10).** Make the OS balance check explicitly optional and informational, or remove it from the test list. Include last-deadline cancellation in the real-Tk checklist.

## Later-phase notes

- **Probability logs conflict with the float-free record format (§§12.1, 13–14, 21.6).** The replay contract now requires logging the final prior distribution, and the public log also carries posteriors. Specify a versioned probability encoding and replay semantics before Phase 3, with the decoder using the same encoded prior that the log records.
