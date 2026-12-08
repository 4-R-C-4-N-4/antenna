# antenna

A psychic antenna, built as an honest experiment: a continuously firing
random source, a press-and-hold to will a bit, and (later) a blind decoder
with a local LLM prior that tries to recover what you are willing from the
bits alone. If there is no signal, it says so.

- [GOALS.md](GOALS.md): why, hypotheses, what success looks like
- [docs/psychic-antenna-code-spec.md](docs/psychic-antenna-code-spec.md):
  what we are building and in what order (section 21 is the Phase 0 contract)
- [PROGRESS.md](PROGRESS.md): status and the manual checklist
- [docs/reviews/](docs/reviews/): design reviews of the spec
- [docs/psychic-antenna-survey.pdf](docs/psychic-antenna-survey.pdf):
  research background (Schmidt, SRI/Stargate, PEAR, GCP)

## Phase 0: measurement

Requires Python 3.12+ with Tk and a graphical display. No runtime
dependencies.

```sh
uv venv --python 3.12 && uv pip install -e '.[dev]'
antenna doctor                         # Python, Tk, data dir, lock
antenna plan new                       # 50 HI + 50 LO + 20 baseline slots, feedback none
antenna session run <session-id>       # one sitting in the hold window; resume any time
antenna analyze                        # outcomes appear once a session is complete
antenna analyze <session-id> --peek    # look early (recorded in the log, labels it exploratory)
antenna verify-log                     # hash chains, checkpoints, record rules
antenna calibrate --until YYYY-MM-DD   # freeze a channel model from complete sessions
antenna recover <session-id>           # after a crash or a torn write
```

How a sitting works: the window shows HI, LO or BASELINE (assigned in
advance by the plan, committed with a secret nonce). Press and hold the
button or Space; bits are sampled only while you hold, 20 per second, and
you never see them during the hold. Release early and the slot is aborted
and consumed. Click Next for the following slot, or Stop for now.

Data lives in `./data` (`--data-dir` to change): public logs in
`sessions/`, the sealed assignments and scores in `vault/`, and
`checkpoints.jsonl`. Everything is append-only and hash-chained.

## Tests

```sh
.venv/bin/python -m pytest              # Tk tests skip without a display
xvfb-run -a .venv/bin/python -m pytest  # includes the window and real X11 key tests
```
