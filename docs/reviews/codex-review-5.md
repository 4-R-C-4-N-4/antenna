## Verdict

BLOCKED

## Resolution of review 4

- **Torn-tail repair and shared checkpoint log — Resolved (§§21.6–21.7, 21.10).** Shared repair restores a missing LF and fails closed on other torn bytes. Session repair requires an intact shared chain and preflights both files before writing either.
- **Input — Resolved (§§21.4–21.5, 21.10).** Mouse fallback and fresh-press rules remain covered.
- **Checkpoint gaps — Resolved (§§21.6, 21.8).** Missing plan and sitting-end checkpoints still require recovery.
- **Reports — Resolved (§§21.8, 21.10).** Reports qualify the bit-only interpretation, and pooled separation and its p-value are `n/a` when no session has both arms.
- **Rate bounds — Resolved (§21.1).** The 500 bits/s cap and integer bounds still leave a valid lateness setting.
- **Earlier wording — Resolved (§§2, 5, 19, 21.3, 21.7–21.8).** §19 now limits source and generation metadata to plans, holds and aborts.
- **Hold and source summaries — Partially (§§5, 8, 19, 21.4, 21.7).** Next, fresh press and metadata are aligned. The hold endpoint and abort bit count still need alignment.
- **Report visibility — Partially (§§5, 8, 21.8, 21.10).** The explicit peek exception and pooling test are in place. §8 still overstates what abort counts establish.
- **Command summaries — Resolved (§§3, 18, 21.1).** Both summaries list `recover`.

## Remaining blockers

- **Repair can make a peeked session look confirmatory (§§21.6–21.8, 21.10).** After an incomplete `feedback: none` session displays `--peek` outcomes, accidental damage can tear its uncheckpointed public `peek` record. Session repair then drops the record, retains the earlier checkpoint and logs a generic `recovered` entry. Once the session finishes, it meets the stated confirmatory criteria despite the earlier exposure. Checkpoint each `peek` before displaying outcomes and test that damage to that record cannot yield a confirmatory result.

## Minor

- **Hold endpoint and abort counts (§§5, 8, 21.4, 21.7).** State that a timely final read completes the hold, and specify whether a late final read is retained in the timing abort. The summaries say aborts have fewer than `hold_bits`, while the schema permits equality.
- **Abort interpretation (§§8, 21.8).** Say that arm-level abort counts help assess completion differences. They cannot establish that acquisition and completion were independent of assignment.
