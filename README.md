# antenna

Antenna tests whether random bits sampled during a hold match the direction
you were asked to intend. A blind session keeps the results hidden until you
finish. A match rate near 50% is expected by chance.

**0.6.0:** live practice, blind measurement, a simulated 32-word receiver,
offline personal pattern fitting, real neutral word rounds and a local spelling
simulation. Neither simulation needs user logs or uses a personal model.

Try the browser demo: https://4-r-c-4-n-4.github.io/antenna/ (20 holds,
then a test against chance; not part of the experiment's data).

- [GOALS.md](GOALS.md): why, hypotheses, what success looks like
- [docs/psychic-antenna-code-spec.md](docs/psychic-antenna-code-spec.md):
  what we are building and in what order (section 21 is the Phase 0 contract)
- [PROGRESS.md](PROGRESS.md): status and the manual checklist
- [docs/reviews/](docs/reviews/): design reviews of the spec
- [docs/psychic-antenna-survey.pdf](docs/psychic-antenna-survey.pdf):
  research background (Schmidt, SRI/Stargate, PEAR, GCP)

## Receiver

- `antenna home` → **Try receiver · simulated**. Find the assigned word in HI or LO and hold Space or the hold control until “release now”, then release. After ten questions you can replay the changing word weights. Planted and Reversed put the answer into synthetic bits; Neutral leaves every word tied. This demo never trains a model or measures your ability.
- Close Home, then run `antenna receiver` to fit personal candidates and check earlier versions. This runs locally on demand, not as a daemon. It uses finished blind sessions from **closed UTC days** only. Live Train, demo, delayed feedback and sessions crossing UTC midnight are excluded. A fresh installation needs a finished blind session containing both HI and LO.
- Repeat a blind plan with the same hold length, bit rate and prior during the **seven UTC days after** a candidate freezes. Run `antenna receiver` again after the day closes. It scores the earlier fit and automatically fits new candidates to new history. No new inputs means no new version. The freeze day itself is not an evaluation day.
- Fitted rates describe the past. “Not tested yet” means no matching later day has been scored. On later days compare loss (lower is better) for chance, simple tally and the early/late model. Overlapping development windows are not independent evidence. The [pattern report](docs/receiver-patterns.md) compares those same baselines against thirds, adjacent bits and runs on matching future holds. Nothing is activated and no LLM is trained.
- Keep `models/personal/`, `models/patterns/`, `receiver-catalog/` and `pattern-catalog/` with your data when backing up. If verification fails, run `antenna verify-log` and restore any lost files from the same backup rather than resetting a freeze date.

See [receiver goals](RECEIVER-GOALS.md), [demo](docs/receiver-spec.md) and [learning contract](docs/receiver-learning.md).

### Try spelling with a local language model (simulation)

With Ollama running locally and the [pinned model](docs/receiver-spell.md) installed:

```sh
antenna spell --text "HI"
antenna spell --mode neutral --text "HI"
antenna spell                         # interactive
```

Use A–Z and spaces. The model sees only the letters already committed, not
the intended next letter. Compare its suggestions with the combined result.
Planted and reversed modes simulate a signal using your intended text; neutral
leaves the model alone. Errors can change the next suggestion. This is not
communication through measured bits. No remote fallback or personal data lookup.
Use disposable text: command arguments may remain in shell history.

### Record a [blind word round](docs/receiver-real.md) (real samples)

Close Home and use a POSIX terminal supporting kitty key press and release events.
Run `antenna round new`, then copy the printed `antenna round run ID` command.
Find your assigned word in HI or LO. After Ready, hold Space for five seconds
until RELEASE. Repeat for ten questions. Esc pauses and consumes an attempt;
three aborts on a question end the round. `antenna round list` shows how to
resume. `antenna round verify ID` checks integrity, `antenna round recover ID`
repairs supported interruptions, and `antenna round stop ID` ends permanently.

`antenna round report ID` opens the result only after the round ends. The
neutral decoder keeps all words at 1/32 regardless of samples. Rank breaks a
tie at random. This tests recording and scoring, not prediction. Back up the
separate `rounds/` directory; these rounds never enter `antenna receiver`.
[Personal integration](docs/receiver-06.md) requires separate qualification.

## Phase 0: measurement

Requires Python 3.12+. The default sitting UI opens in a browser;
there is no Tk or separate frontend install. Install the CLI from this
checkout with `uv tool install --python 3.12 .`. To update it after pulling,
run `uv tool install --force --reinstall --python 3.12 .` (without
`--reinstall` uv may keep the old build) and check `antenna --version`.
Changes are listed in `CHANGELOG.md`.

```sh
antenna train                          # practise with live feedback: pick HI/LO, hold as long as you like
antenna plan new --quick               # a blind test session: 60 holds of 5 s
antenna session run <id>               # sit; stop any time and resume with the same command
antenna list                           # your sessions and the next command for each
antenna progress                       # how finished sessions went, plus running totals
antenna home                           # browser dashboard and simulated receiver
antenna receiver                       # with Home closed: evaluate and fit local candidates
antenna doctor                         # Python, packaged page, loopback, data dir, lock
antenna plan new                       # 50 HI + 50 LO + 20 baseline slots, feedback none
antenna session run <session-id>       # one sitting in your browser; resume with the same command
antenna analyze                        # outcomes appear once a session is complete
antenna analyze <session-id> --peek    # look early (recorded in the log, labels it exploratory)
antenna verify-log                     # hash chains, checkpoints, record rules
antenna calibrate --until YYYY-MM-DD   # freeze a channel model from complete sessions
antenna recover <session-id>           # after a crash or a torn write
```

Click Next (or press Enter) to see the assigned cue: HI, LO or BASELINE.
Hold Space or press and hold the page. Bits are sampled only while you
hold, at 20 per second by default. The line shows progress, not outcomes.
Release early and the slot is used. Between slots, choose Stop for now
(or press Esc) to save your place.

On a headless POSIX machine, use `antenna session run <session-id> --ui term`
in a terminal that supports kitty keyboard event reporting. Other
terminals can use the browser over SSH: run `antenna session run <session-id>
--no-browser --port 8765` on the host, forward the port with
`ssh -L 8765:127.0.0.1:8765 <host>`, then open the printed URL locally.
Keep the per-sitting URL private. Tk-era logs still verify and analyze;
create a new plan instead of resuming an unfinished Tk-era sitting.

Session IDs can be shortened to their last four characters
(`antenna session run 14b3`) when that is unique.

Data lives in `~/.antenna` (`--data-dir PATH` or `ANTENNA_DATA_DIR=PATH`
for somewhere else; an optional `config.toml` can sit there too). If
`antenna list` finds nothing, it points at nearby directories that do hold
sessions. Inside: public logs in
`sessions/`, the sealed assignments and scores in `vault/`, and
`checkpoints.jsonl`. Session logs and checkpoints are append-only and hash-chained.

## Tests

```sh
uv venv --python 3.12 && uv pip install -e '.[dev]'
.venv/bin/python -m pytest
```

The receiver decoder tests use Node.js. To include browser tests, install
Playwright in the test environment (`uv pip install playwright`) and set
`RX_CHROMIUM` to the path of a Chromium executable before running pytest.
