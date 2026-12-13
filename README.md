# Antenna

[Try the browser exhibit](https://4-r-c-4-n-4.github.io/antenna/) · [0.6.0 source](https://github.com/4-R-C-4-N-4/antenna/tree/receiver-06) · [Research survey (PDF)](docs/psychic-antenna-survey.pdf)

Can you nudge randomness? Hold Space and aim for more ones (**HI**) or more
zeros (**LO**). Chance alone gives about 50% matches over many holds.

**No install:** In the exhibit, choose Influence for 4 or 20 holds. Compare
with 10,000 fair runs, try simulated signals in Transmit and Signal Lab, or
browse the research archive. The notebook stays in your browser. These runs
never become measurements in the local app.

## Install Antenna 0.6.0

The latest app is on **`receiver-06`**. The default `main` branch hosts the
exhibit and still builds 0.5.0, which lacks `round` and `spell`.

Install [Git](https://git-scm.com/downloads) and [uv](https://docs.astral.sh/uv/getting-started/installation/).
The app requires Python 3.12 or newer. uv can install Python for you.

```sh
git clone --branch receiver-06 https://github.com/4-R-C-4-N-4/antenna.git
cd antenna
uv tool install --python 3.12 .
antenna --version
antenna doctor
antenna home
```

Expect `antenna 0.6.0`. If your shell can't find `antenna`, run
`uv tool update-shell` and reopen the terminal. Home opens a local browser
page. Keep the terminal running and the printed URL private. If the browser
doesn't open, use the printed URL. Stop Home with Ctrl+C before using other
commands that need the data directory.

**Already installed?** In a clean clone of this repository, update with:

```sh
git fetch origin
git switch receiver-06
git pull --ff-only
uv tool install --force --reinstall --python 3.12 .
antenna --version
```

## Choose a first run

- **Practice:** `antenna train` gives live feedback. Pick HI or LO and hold
  as long as you like. Practice doesn't count toward blind results.
- **Simulated receiver:** In `antenna home`, select **Try receiver · simulated**.
  Find the assigned word in HI or LO, hold until prompted, then release.
  Replay the ten questions to see how synthetic signals change the rankings.
- **Blind measurement:** Close Home and follow the steps below. The app hides
  outcomes until the session ends.

### Run a blind session

1. Run `antenna plan new --quick` for 60 five-second holds (25 HI, 25 LO,
   10 baseline). For 120 holds, omit `--quick`.
2. Copy the printed `antenna session run ID` command. Use the ID it prints,
   not the literal letters `ID`. Run `antenna list` to find it again.
3. Click **Next** or press Enter. Follow the cue, then hold Space or press
   and hold the page until prompted to release. For BASELINE, don't aim in
   either direction. The bar shows elapsed progress, not your score.
4. Releasing early uses the slot. To pause, choose **Stop for now** or press
   Esc between slots. Resume with the same command.
5. Run `antenna progress` for totals and `antenna analyze` for finished results.
   `antenna analyze ID --peek` records an early look and marks it exploratory.

### Check personal patterns

Run `antenna receiver` after the UTC day ends. It fits local candidates from
finished blind sessions with both directions. Practice, delayed feedback and
sessions crossing UTC midnight don't qualify. It never activates a model.

To test a fit, repeat the same hold length, bit rate and prior on one of the
seven UTC days **after** the fit was frozen. Run `antenna receiver` again after
that day closes. “Not tested yet” means there is no eligible later score.
Compare loss on the same later holds against chance and simple tally; lower
is better. A good fit to old data doesn't establish predictive ability.

### Record a blind word round

Use a POSIX terminal that supports kitty keyboard press and release events.
This mode samples operating-system randomness. The decoder deliberately keeps
all 32 words tied at 1/32. A random tie break is not a prediction.

1. Run `antenna round new` and copy its printed `antenna round run ID` command.
2. Find your word in HI or LO. Wait for **Ready**, hold Space for five seconds,
   then release at **RELEASE**. Repeat for ten questions. Esc pauses and uses
   an attempt. Three aborted attempts on one question end the round.
3. Use `antenna round list` to resume or `antenna round report ID` after it ends.
   `antenna round stop ID` ends a round permanently.

### Try simulated spelling with Ollama

Only `spell` needs [Ollama](https://ollama.com/download). Start the local app
or run `ollama serve` in another terminal. Download the model once:

```sh
ollama pull qwen3.5:0.8b
antenna spell --text HI
antenna spell --mode reversed --text HI
antenna spell --mode neutral --text HI
```

Use `antenna spell` for interactive input (A–Z and spaces). Avoid sensitive
text: shell history can retain arguments. The model sees only characters the
decoder has already committed. Planted and reversed modes simulate evidence
from your input. Neutral shows what language alone suggests. None reads your
measurements. A digest mismatch means the installed model differs from the
[pinned version](https://github.com/4-R-C-4-N-4/antenna/blob/receiver-06/src/antenna/spell_llm.py).
The command refuses to run rather than use a different or remote model.

## Data and troubleshooting

- **Backups:** Close the app and copy all of `~/.antenna`, including the vault,
  checkpoints, models, catalogs and `rounds/`. Keep it private. Word rounds
  stay separate from session analysis and personal fitting.
- **Missing sessions:** Check the path printed by `antenna list`. Use
  `antenna --data-dir PATH list` or set `ANTENNA_DATA_DIR` consistently.
- **Interrupted writes:** Back up first. Use `antenna verify-log` for sessions
  or `antenna round verify ID` for rounds. For supported interruptions, run
  `antenna recover ID` or `antenna round recover ID`, then verify again.
  Don't edit the logs or reset checkpoints to bypass an error.
- **Headless sessions:** Use `antenna session run ID --ui term` in a compatible
  POSIX terminal. Alternatively, connect with `ssh -L 8765:127.0.0.1:8765 HOST`,
  run `antenna session run ID --no-browser --port 8765` on the host, then open
  the printed URL locally.

## Further reading and tests

[Goals](GOALS.md) · [Measurement protocol](docs/psychic-antenna-code-spec.md) · [Receiver goals](RECEIVER-GOALS.md) · [Learning](docs/receiver-learning.md) · [0.6.0 notes](https://github.com/4-R-C-4-N-4/antenna/blob/receiver-06/CHANGELOG.md) · [0.6.0 status](https://github.com/4-R-C-4-N-4/antenna/blob/receiver-06/PROGRESS.md)

From the `receiver-06` checkout:

```sh
uv venv --python 3.12
uv pip install -e '.[dev]'
uv run --no-sync python -m pytest
```

Decoder tests use Node.js. For browser tests, run `uv pip install playwright`
and set `RX_CHROMIUM` to the path of a Chromium executable before running pytest.
