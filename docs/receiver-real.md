# R2 · blind word rounds

Draft 4 · specification only. Resolves D3 of [receiver §6](receiver-spec.md) subject to review. [Code spec](psychic-antenna-code-spec.md) §§9–10.3, 13–14 and 21 govern unless explicitly narrowed here. Replaces the draft shared-store and optional channel-file design after reviews 21–22. No changes to existing logs or readers. R0 is simulation; this track acquires real bits. It does **not** assert they carry a signal.

## 1. Pin and transfer contract

`antenna pin create` takes no options other than global data/config options. Write the canonical JSON object below to `rounds/pins/<sha256>.json` using DataDir.write_atomic(exclusive=True), print its full SHA256. Reuse byte-identical files after syncing the directory chain. Reject any supplied channel, key, profile or other options, even if apparently valid. No automatic lookup. A missing, malformed or altered requested pin is an error, not a fallback.

```json
{"channel":"explicit|-|question|os_entropy","generation":"csprng_on_demand","profile":"none","q":[1,2],"v":1}
```

This is the **only** v1 pin. A real round therefore tests acquisition, blinding and scoring, not communication. With or without [R1](receiver-learning.md) history, no preference is possible. R1 fits no-feedback data, not adaptive question trials. No import of R1 artifacts or calibration files, activation, fitting, simulator, network or LLM. Non-neutral pins require a later reviewed producer with verified input heads, same generation, question feedback, timing and compatible prior, held-out qualification and §9 strength checks. D2 remains blocked. A later two-window pin would multiply separately qualified early/late likelihoods; it cannot use v1. Sham, baseline, Home integration and free text are also deferred.

## 2. Commands and isolation

Take the parent data lock for every command. Use a **separate** DataDir rooted at `rounds/` under the resolved parent; never take its own lock or register its IDs in parent checkpoints. Use `rounds/sessions/`, `rounds/vault/`, `rounds/checkpoints.jsonl` with §21.6 canonical chained records and checkpoint head pairs. Dispatch by command namespace before reading: `round` commands use only `verify_r2.py`, measurement commands, `list`, Home, `calibrate` and `receiver` use only their existing directories. No generic session parsing of rounds. Unknown, damaged or missing records in either namespace fail that namespace's verification; never silently skip bad measurement inputs. No change to delayed-feedback calibration or R1's explicit no-feedback eligibility. A parent measurement ID is never accepted in place of a round ID.

- `antenna round new [--pin SHA256]`: if omitted create/reuse the explicit neutral pin. Otherwise require a valid existing full lowercase hex SHA256. Allocate `r2-` plus 32 lowercase hex digits from `secrets.token_hex(16)`; reject collisions in either stream or checkpoint history. Print ID after creation checkpoint. All other round commands require this exact ID format except `round list`.
- `round list`: IDs, progress, recovery status and next commands only; include orphans and checkpoint-only IDs. `round verify ID`: verify without repair. `round recover ID`: deterministic additive repair only. Never truncate a torn record automatically.
- `round run ID`: local terminal sitting on supported POSIX terminals only, using the existing terminal capture and hold timing rules. Refuse unsupported platforms before opening a sitting. Display assigned word privately, both labelled alphabetized lists, question number and one shared hold control. No side-specific input, running tally, score or abort advantage. Reuse hold machine, not measurement session controller. Release before next press. Interrupt/quit pauses, not voluntary finalization. Print resume command.
- `round stop ID`: permanently end incomplete, including before first sitting. `round report ID`: terminal and fully verified only. No peeking. Reject run on terminal; stop/recover on clean terminal are idempotent no-ops. Print data root. Exit 0 success including pause; 2 usage, missing ID, busy or invalid state; 1 round-engine refusal; 3 verification failure, recovery required by `verify`, interruption or I/O error (0.6 CLI compatibility amendment: retain Antenna’s existing `EXIT_VERIFY` rather than draft code 1). Never report success after a failed durable write.

## 3. Frozen plan and blindness

Use exact R0 §3 ordered codebook, uniform weights, ten questions, 100 bits per hold at 20 bit/s, 40 ms maximum lateness, keyboard only, two retries after initial attempt. Verify actual OsEntropySource name and generation against both pin and plan before acquisition. Read pin bytes and compare full hash, exact canonical schema and allowed values on creation, verify, run, stop, recovery and report. No inference from filename alone.

Trusted controller draws independent uniform target index `secrets.randbelow(32)` and 32-byte secret nonce as lowercase hex. Also draw ten independent permutations of indices 0..31 and ten independent fair HI coins using system randomness, plus a separate random permutation exclusively for final and per-question scoring ties. Freeze before acquisition. Commitment = SHA256 of canonical `{nonce,target}`. Public records contain neither opening nor side, match count, scores or target-dependent display metadata. Only trusted creation, private display, scoring and verification code may open vault. Re-display target on resume. The person knows it; stopping may depend on it.

`speller.py` is pure. Start with 32 unit integer weights. Input only ordered weights, current permutation and coin, pin fraction and, for update, accepted bits. Apply receiver §3 greedy split (descending exact mass, permutation tie break, lighter side, first on equality; heads=first HI). Use the §3 integer update on the **shown** split, never on a newly generated split. Preserve all words. At q=1/2 weights stay one exactly. No target, session data, commitment, hash, timer, scoring order, attempt count, input events or storage imports. Tests may inject other fractions into the pure function only. No repetition of failed draws. Assigned side is derived by scorer from membership of sealed word; never passed to decoder.

## 4. Exact records

Common chain fields and strict type/clock rules as §21.6; reject extra fields and boolean-as-integer. All indices zero-based. Record names below carry `r2_` prefix. Fields in parentheses are exhaustive beyond the common envelope. Public unless marked vault. Use positive decimal strings without leading zeros for weights and ratio components, integers for indices and counts. Hash = lowercase SHA256 hex. `book_hash` hashes canonical ordered word array. `settings` is the fixed object `{questions:10,hold_bits:100,bits_per_second:20,max_lateness_ms:40,retry_limit:2,feedback:"question",source:"os_entropy",generation:"csprng_on_demand",channel:"explicit",condition:"target",input_modes:["keyboard"]}`.

- Vault `seal(nonce,target,plan)` contains full planned public payload (not envelope), permitting creation recovery. Public `plan(pin_hash,book_hash,settings,commitment,permutations,coins,tie_order)` matches that payload exactly. Coins are ten integers in {0,1}, 1=heads. Tie order never feeds partitioning.
- `sitting_start(sitting)` and `sitting_end(sitting,reason)` use sequential integer sitting numbers, reason pause/crash/stop/complete/exhausted.
- `question(q_index,attempt_id,hi,lo)`; each side is an ascending array of indices. `attempt_id` starts at zero within question and increments on abort. Retries repeat the same partition. `hold(q_index,attempt_id,bits,n_bits,offsets_us)` for complete acquisition, `aborted(q_index,attempt_id,bits,n_bits,offsets_us,reason)` for early/late/pause/crash/stop/focus_lost. Use measurement bit-string and monotonic offset validation; preserve available partial samples, empty for crash with no durable samples. Aborted samples never update weights. A question is consumed at durable intent to display, even if interrupted before rendering.
- `posterior_after(q_index,attempt_id,weights)` ordered by codebook. `closing(reason)` fixes complete/exhausted/stop. Vault `rank(rank,share_ratio,completed_count,aborted_count)` with rank 1..32, ratio reduced `{num,den}` for `32 * weight[target] / sum(weights)`. Public `round_end(reason,completed_count,aborted_count)`; no vault hash in public session. Use same tie order (descending weight then permutation position) for scoring all ranks.

## 5. State machine, durability and recovery

Publish each shared R2 checkpoint as an atomic replacement, never an in-place append. Under the parent lock copy the complete validated chain plus one canonical newline-terminated record to a unique private sibling temporary file, check full write and read-back, fsync it, replace atomically, then fsync the directory before acknowledgment. Apply the same protocol to LF repair. Ignore unpublished temporary files. Inject short writes and crashes before and after replacement: previous rounds must remain readable, and retry must recognize either old or new valid head without duplication.

Before replay, `round recover ID` under lock may publish by atomic replacement a chain restoring exactly one missing final LF to a complete canonical R2 checkpoint record only after validating its schema, hash chain, sequence and referenced round heads. Fsync, re-read and verify before continuing; no other byte changes or automatic truncation. The repair applies to the shared R2 checkpoint tail even if the last checkpoint names a different round. Test LF-only recovery twice, invalid partial refusal and focus loss on first and last attempts.

Fsync every append and checkpoint each before its next external effect. Use R2 checkpoint chain only. Verify heads and replay valid suffixes after last checkpoint before any repair. Reject mismatched heads, impossible transitions, bad commitments, invalid pins, torn lines or missing previously checkpointed bytes; no inference from partial JSON. After any failed append stop immediately. On retry sync visible file and directory chains before reliance. A complete uncheckpointed transition is checkpointed once before continuation; do not duplicate already covered heads. The first pair is special: durably write vault seal, then public plan, then checkpoint both before exposing ID. A valid vault-only creation with no checkpoint recreates that plan from seal after pin validation; public-only creation fails. An empty uncheckpointed creation file with no seal is an unpublished orphan, never runnable. Report it in list.

```text
run: recover valid interrupted prefix; if still open append sitting_start
for current q = number of accepted holds:
    persist question before showing; capture once; append hold or aborted
    hold -> append posterior_after computed from preceding weights; advance q
    abort -> retain q and increment attempt; never replace partition
    if q == 10: finalize complete
    else if third abort at q: finalize exhausted
    else if pausing: append sitting_end(pause); return
```

Losing terminal focus during an attempt appends one `focus_lost` abort with all partial samples, consumes one attempt, and pauses after checkpoint (or finalizes exhaustion). Never resume that same attempt. Normal pause while a question is outstanding first records a pause abort. Stop under the exclusive lock first repairs any interrupted prefix, then if still open appends `closing(stop)` even with zero questions. A still-open shown attempt found by recover (including recovery invoked by stop) gets exactly one crash abort keyed by `(q_index,attempt_id)`, never an extra stop abort. An active runner owns the lock; quit before explicit stop. A tenth hold or exhaustion takes precedence over stop, pause or crash. A crash after sitting start but before question does not consume an attempt.

Recovery replays from the uniform prior, checks every partition, attempt ID and posterior in order. Append a missing posterior once per accepted pair, never sample again. If no required finalization and an interrupted sitting remains open, append `sitting_end(crash)` and checkpoint, then allow resume. Otherwise finalize in this order, checking existing prefix and writing only missing suffix:

1. `closing(reason)` (infer complete or exhausted from acquisition; an explicit stop takes effect only when closing is durable).
2. If a sitting is open, `sitting_end(reason)`; no duplicate end for a paused sitting.
3. Vault `rank` recomputed from accepted holds, including zero holds from uniform prior.
4. Public `round_end`, then final checkpoint. Validate terminal checkpoint before report. A terminal record lacking only its checkpoint can only receive that checkpoint. Terminal streams thereafter immutable.

Verify independently recomputes all transitions, counts, rank and exact ratio; no reporting from cached or unverified state. A valid but non-quiescent prefix needs recovery; read-only commands never repair. Interruptions between any two completed appends must converge on the same prefix after repeated recovery.

## 6. Report and release gates

Report status and reason, completed and aborted counts, assigned word, all 32 words and their exact normalized masses in scoring order (label ties, no winner at equality), target rank before and after every accepted question, final rank, exact share ratio and display-only log2 of ratio. For zero holds rank by frozen order, ratio 1, gain 0. With neutral pin always lead with “No preference · neutral decoder”; rank is a random tie break. In a separate `condition=target, channel=explicit, feedback=question` block show accepted holds by assigned side, matched bits and denominators by side from the actual shown sets and sealed word; zero denominator means unavailable. Never pool with measurement sessions. Show incomplete outcomes too. Rank reference 16.5 requires uniform independent assignment, target-independent decoding, acquisition, stopping and inclusion. Complete cases alone are descriptive; no claim of communication or significance.

Required tests before release:

- Enumerate all 32 targets on fixed traces, including neutral and nontrivial ties (pure test fixture), holding coins, permutations, tie order, accepted bits and schedule fixed. Through actual decoder call sites compare serialized inputs and outputs byte-for-byte. Only private display/openings, commitment, affected chain/checkpoint hashes and scoring may vary. Ranks exactly 1..32. Check imports, no vault reader in decoder, malformed partitions, unknown versions, wrong pin/source/generation, and refusal of profile and key arguments.
- Simulate interruptions after every durable append, before/after checkpoint, retry of retry, stale heads, damaged terminal, stop before run, exhaustion, exact ratio and repeated recovery. Verify stored bits and reports from an installed disposable run. Exercise host-appropriate CI including unsupported-platform refusal.
- Round namespace containing complete and incomplete rounds leaves measurement verification, list, calibration and R1 results identical at fixed clocks; test reverse isolation, damaged inputs and no-feedback selection independently. No round in training or public score leakage. Separate review required before non-neutral decoding, sham/baseline comparisons or UI work.
