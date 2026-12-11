# antenna

A psychic antenna, built as an honest experiment: a continuously firing
random source, a press-and-hold to will a bit, and (later) a blind decoder
with a local LLM prior that tries to recover what you are willing from the
bits alone. If there is no signal, it says so.

Try the browser demo: https://4-r-c-4-n-4.github.io/antenna/ (20 holds,
then a test against chance; not part of the experiment's data).

- [GOALS.md](GOALS.md): why, hypotheses, what success looks like
- [docs/psychic-antenna-code-spec.md](docs/psychic-antenna-code-spec.md):
  what we are building and in what order (section 21 is the Phase 0 contract)
- [PROGRESS.md](PROGRESS.md): status and the manual checklist
- [docs/reviews/](docs/reviews/): design reviews of the spec
- [docs/psychic-antenna-survey.pdf](docs/psychic-antenna-survey.pdf):
  research background (Schmidt, SRI/Stargate, PEAR, GCP)

## Phase 0: measurement

Requires Python 3.12+. The default sitting UI opens in a browser;
there is no Tk or separate frontend install. Install the CLI from this
checkout with `uv tool install --python 3.12 .`. To update it after pulling,
run `uv tool install --force --reinstall --python 3.12 .` (without
`--reinstall` uv may keep the old build) and check `antenna --version`.
Changes are listed in `CHANGELOG.md`.

```sh
antenna list                           # sessions here, their progress and the next command
antenna home                           # the same in a browser page: plan, sit, verify, report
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

Data lives in `./data` relative to where you run the command. Pick one
directory and keep using it: pass `--data-dir PATH`, or set
`ANTENNA_DATA_DIR=PATH` in your shell profile. If `antenna list` finds
nothing, it points at nearby directories that do hold sessions. Inside: public logs in
`sessions/`, the sealed assignments and scores in `vault/`, and
`checkpoints.jsonl`. Everything is append-only and hash-chained.

## Tests

```sh
uv venv --python 3.12 && uv pip install -e '.[dev]'
.venv/bin/python -m pytest
```
