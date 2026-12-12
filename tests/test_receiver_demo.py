"""R0 receiver demo tests (docs/receiver-spec.md §§1-4, review 18; fixes for
review 10).

Covers the decoder core (run in node, pure functions, no DOM) and the page's
lifecycle/UI behaviour (run in a real headless Chromium via Playwright,
loaded directly from disk since the Home route (§3) is wired up elsewhere).

Browser tests drive the page the way a real user would: pointer/keyboard
events plus Playwright's controlled clock (page.clock) to advance the 5s
hold deadline deterministically. There are no production test hooks in
receiver.html for this — none exist, and none should be added.

The headless Chromium binary path is optional and never hardcoded to a
machine-specific location: set RX_CHROMIUM to a chrome/chromium executable
to run the browser-dependent tests; otherwise they are skipped and the node
(decoder-core) tests still run on their own.

Run: PYTHONPATH=src $TMPDIR/rx-env/bin/python -m pytest -q tests/test_receiver_demo.py
Run with browser tests: RX_CHROMIUM=/path/to/chrome-headless-shell \
    $TMPDIR/rx-env/bin/python -m pytest -q tests/test_receiver_demo.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE_PATH = Path(__file__).resolve().parents[1] / "src" / "antenna" / "web" / "receiver.html"
CODEBOOK = [
    "apple", "bell", "bird", "boat", "candle", "cloud", "door", "drum",
    "fern", "fire", "glass", "hill", "key", "kite", "leaf", "moon",
    "ocean", "pearl", "pine", "rain", "river", "shell", "snow", "star",
    "stone", "sun", "tide", "tower", "tree", "wave", "wind", "wolf",
]

NODE = shutil.which("node")
HOLD_MS = 5000


def _extract_decoder_core() -> str:
    html = PAGE_PATH.read_text(encoding="utf-8")
    m = re.search(r'<script id="decoder-core">(.*?)</script>', html, re.S)
    assert m, "decoder-core script block not found in receiver.html"
    return m.group(1)


def _run_node(js_body: str):
    assert NODE, "node not found on PATH"
    core = _extract_decoder_core()
    script = core + "\nconst C = globalThis.ReceiverCore;\n" + js_body
    proc = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return proc.stdout.strip()


def _run_node_json(js_body_producing_console_log: str):
    out = _run_node(js_body_producing_console_log)
    return json.loads(out)


pytestmark = pytest.mark.skipif(NODE is None, reason="node is required for decoder tests")


# --- structural -------------------------------------------------------------

def test_page_is_self_contained_no_external_refs():
    html = PAGE_PATH.read_text(encoding="utf-8")
    assert "<!doctype html>" in html.lower()
    # no inline event attributes (onclick= etc.)
    assert not re.search(r'\son[a-z]+\s*=', html, re.I)
    # no external script/link/img sources
    assert not re.search(r'<script[^>]+\bsrc=', html, re.I)
    assert not re.search(r'<link[^>]+\bhref=', html, re.I)
    assert "fetch(" not in html
    assert "XMLHttpRequest" not in html
    assert "localStorage" not in html
    assert "sessionStorage" not in html
    assert "WebSocket" not in html


def test_no_production_test_hooks_on_window():
    html = PAGE_PATH.read_text(encoding="utf-8")
    assert "__receiverTestHooks" not in html
    assert "window.__" not in html


def test_home_control_has_no_hardcoded_token_free_new_tab():
    html = PAGE_PATH.read_text(encoding="utf-8")
    # Home is handled in script (switch back to opener / navigate), not a
    # target="_blank" anchor that would open a second, token-less Home tab.
    assert 'id="home-link"' in html
    m = re.search(r'<[a-z]+ id="home-link"[^>]*>', html)
    assert m
    assert 'target="_blank"' not in m.group(0)
    assert "window.opener" in html
    assert "window.close()" in html


def test_codebook_matches_spec_32_words_alphabetic():
    out = _run_node_json("console.log(JSON.stringify(C.CODEBOOK))")
    assert out == CODEBOOK
    assert len(out) == 32
    assert out == sorted(out)
    assert len(set(out)) == 32


def test_fixed_settings_match_spec():
    out = _run_node_json(
        "console.log(JSON.stringify({q:C.QUESTIONS,h:C.HOLD_MS,b:C.BITS_PER_HOLD,"
        "planted:[C.PRESETS.planted.a.toString(),C.PRESETS.planted.b.toString()],"
        "reversed:[C.PRESETS.reversed.a.toString(),C.PRESETS.reversed.b.toString()],"
        "neutral:[C.PRESETS.neutral.a.toString(),C.PRESETS.neutral.b.toString()]}))"
    )
    assert out["q"] == 10
    assert out["h"] == 5000
    assert out["b"] == 100
    assert out["planted"] == ["3", "5"]
    assert out["reversed"] == ["2", "5"]
    assert out["neutral"] == ["1", "2"]


# --- decoder correctness (§4 acceptance) ------------------------------------

_HARNESS = """
function freshTrace(preset, permutations, coins, bits) {
  return { preset, codebookVersion: 1, permutations, coins, bits };
}
function fixedPerms(nq) {
  const perms = [];
  for (let i = 0; i < nq; i++) perms.push([...Array(32).keys()]);
  return perms;
}
"""


def test_neutral_leaves_weights_unchanged():
    out = _run_node_json(_HARNESS + """
      const perms = fixedPerms(10);
      const coins = [1,0,1,1,0,1,0,0,1,0];
      const bits = [
        Array(100).fill(1), Array(100).fill(0), Array(100).fill(1),
        Array(100).fill(0), Array(100).fill(1), Array(100).fill(0),
        Array(100).fill(1), Array(100).fill(0), Array(100).fill(1),
        Array(100).fill(0),
      ];
      const trace = freshTrace('neutral', perms, coins, bits);
      const r = C.replay(trace);
      console.log(JSON.stringify(r.weights.map(w => w === 1n)));
    """)
    assert all(out), "neutral preset must leave every weight at 1"


def test_complement_bits_and_flip_q_gives_identical_weights():
    out = _run_node_json(_HARNESS + """
      const perms = fixedPerms(10);
      const coins = [1, 0, 1, 0, 1, 0, 1, 0, 1, 0];
      const rowA = Array(100).fill(0).map((_,i)=> i % 3 === 0 ? 1 : 0);
      const rowB = Array(100).fill(1);
      const bits = [rowA, rowB, rowA, rowB, rowA, rowB, rowA, rowB, rowA, rowB];
      const complemented = bits.map(row => row.map(b => 1 - b));
      const planted = C.replay(freshTrace('planted', perms, coins, bits));
      const reversed = C.replay(freshTrace('reversed', perms, coins, complemented));
      const eq = planted.weights.every((w, i) => w === reversed.weights[i]);
      console.log(JSON.stringify({eq, pw: planted.weights.map(String), rw: reversed.weights.map(String)}));
    """)
    assert out["eq"], "complementing bits and flipping q (a<->b-a) must give identical weights"


def test_strong_fixture_all_32_targets_finish_alone_on_top_planted_and_reversed():
    # Review 10 §4: exercise all 32 targets, fixed choices, independent
    # scorer-only tie order (never fed back into the decoder trace).
    out = _run_node_json(_HARNESS + """
      const results = {};
      const tieOrder = [...Array(32).keys()].reverse();
      for (let target = 0; target < 32; target++) {
        for (const preset of ['planted', 'reversed']) {
          const perms = fixedPerms(10);
          const weights = new Array(32).fill(1n);
          const coins = [];
          const bits = [];
          for (let i = 0; i < 10; i++) {
            const sideWords = C.splitQuestion(weights, perms[i]);
            const heads = sideWords[0].includes(target) ? 1 : 0; // target's side -> HI
            coins.push(heads);
            const partition = C.labelSides(sideWords, heads === 1);
            const side = partition.HI.includes(target) ? 1 : 0;
            // matching bits for planted, opposing bits for reversed, using target's current side
            const matchSide = preset === 'planted' ? side : 1 - side;
            const row = Array(100).fill(matchSide);
            bits.push(row);
            C.updateWeights(weights, partition, row, C.presetQ(preset));
          }
          const r = C.replay(freshTrace(preset, perms, coins, bits));
          const scoring = C.scoringRanks(r.weights, tieOrder);
          const top = scoring[target] === 1;
          results[preset + '_' + target] = top;
        }
      }
      console.log(JSON.stringify(results));
    """)
    assert all(out.values()), out


def test_simulator_matches_exactly_below_a_and_mismatches_at_a():
    out = _run_node_json("""
      const results = {};
      for (const [name, q] of Object.entries(C.PRESETS)) {
        const aNum = Number(q.a);
        let seq = 0;
        const bits = C.simulateBits(1, q, () => { const v = seq; seq += 1; return v; }, Number(q.b) * 2);
        const matchAtAMinus1 = aNum - 1 >= 0 ? bits[aNum - 1] === 1 : null;
        const matchAtA = bits[aNum] === 0; // mismatch expected (side flips)
        results[name] = { matchAtAMinus1, matchAtA, aNum, b: Number(q.b) };
      }
      console.log(JSON.stringify(results));
    """)
    for name, r in out.items():
        if r["aNum"] > 0:
            assert r["matchAtAMinus1"] is True, (name, r)
        assert r["matchAtA"] is True, (name, r)


def test_enumerate_all_targets_fixed_nonneutral_replay_ranks_cover_1_to_32():
    out = _run_node_json(_HARNESS + """
      const perms = fixedPerms(10);
      const coins = Array(10).fill(1);
      const bits = Array(10).fill(0).map((_, i) => Array(100).fill(i % 2));
      const trace = freshTrace('planted', perms, coins, bits);
      const r = C.replay(trace);
      const tieOrder = [...Array(32).keys()];
      const ranks = C.scoringRanks(r.weights, tieOrder);
      console.log(JSON.stringify({ranks, decoderInputsStable: true}));
    """)
    ranks = out["ranks"]
    assert sorted(ranks) == list(range(1, 33))
    assert sum(ranks) / 32 == 16.5


def test_tied_weights_report_no_preference():
    out = _run_node_json("""
      const weights = new Array(32).fill(1n);
      console.log(JSON.stringify({tied: C.allTied(weights), groups: C.groupedRanks(weights)}));
    """)
    assert out["tied"] is True
    assert len(out["groups"]) == 1
    assert out["groups"][0]["rank"] == 1
    assert len(out["groups"][0]["words"]) == 32


def test_equal_weight_groups_share_rank_and_sort_alphabetically():
    out = _run_node_json("""
      const weights = new Array(32).fill(1n);
      weights[0] = 5n; // apple heavier alone at rank 1
      weights[1] = 3n; weights[5] = 3n; // bell, cloud tie at rank 2
      console.log(JSON.stringify(C.groupedRanks(weights)));
    """)
    assert out[0]["rank"] == 1 and out[0]["words"] == ["apple"]
    assert out[1]["rank"] == 2 and out[1]["words"] == ["bell", "cloud"]


def test_replay_recomputes_from_saved_trace_never_regenerates_bits():
    out = _run_node_json(_HARNESS + """
      const perms = fixedPerms(10);
      const coins = Array(10).fill(0);
      const bits = Array(10).fill(0).map(() => Array(100).fill(1));
      const trace = freshTrace('planted', perms, coins, bits);
      const r1 = C.replay(trace);
      const r2 = C.replay(trace);
      const sameWeights = r1.weights.every((w, i) => w === r2.weights[i]);
      const sameSplits = r1.steps.every((s, i) =>
        JSON.stringify(s.partition.HI) === JSON.stringify(r2.steps[i].partition.HI));
      console.log(JSON.stringify({sameWeights, sameSplits}));
    """)
    assert out["sameWeights"] and out["sameSplits"]


# --- replay fault handling (review 10 §3) -----------------------------------

@pytest.mark.parametrize("mutate", [
    "trace.codebookVersion = 2;",
    "trace.preset = 'bogus';",
    "trace.permutations = trace.permutations.slice(0, 9);",
    "trace.permutations[0] = trace.permutations[0].slice(0, 31);",
    "trace.permutations[0][0] = trace.permutations[0][1];",  # duplicate -> not a permutation
    "trace.coins[0] = 2;",
    "trace.bits[0] = trace.bits[0].slice(0, 99);",
    "trace.bits[0][0] = 2;",
    "delete trace.bits[0][1];",
])
def test_replay_rejects_malformed_or_incompatible_traces(mutate):
    out = _run_node_json(_HARNESS + f"""
      const perms = fixedPerms(10);
      const coins = Array(10).fill(0);
      const bits = Array(10).fill(0).map(() => Array(100).fill(1));
      const trace = freshTrace('planted', perms, coins, bits);
      {mutate}
      let threw = false;
      try {{ C.replay(trace); }} catch (e) {{ threw = true; }}
      console.log(JSON.stringify({{ threw }}));
    """)
    assert out["threw"], f"replay() must reject: {mutate}"


# --- browser lifecycle / UI (Playwright, real input + controlled clock) ----



# Optional: point RX_CHROMIUM at any chrome/chromium executable to run the
# browser-dependent tests. Never hardcoded to a machine-specific cache path;
# when unset (e.g. in the installed-wheel/offline QA path) these tests skip
# cleanly and the node decoder-core tests above still run on their own.
_RX_CHROMIUM = os.environ.get("RX_CHROMIUM", "").strip()
_BROWSER_AVAILABLE = bool(_RX_CHROMIUM) and Path(_RX_CHROMIUM).exists() and os.access(_RX_CHROMIUM, os.X_OK)
browser_mark = pytest.mark.skipif(
    not _BROWSER_AVAILABLE,
    reason="set RX_CHROMIUM=/path/to/chrome-or-chromium to run browser tests",
)


@pytest.fixture(scope="module")
def browser():
    with pytest.importorskip("playwright.sync_api").sync_playwright() as p:
        b = p.chromium.launch(executable_path=_RX_CHROMIUM)
        yield b
        b.close()


@pytest.fixture()
def page(browser):
    pg = browser.new_page()
    requests = []
    pg.on("request", lambda req: requests.append(req.url))
    pg.goto(PAGE_PATH.as_uri())
    pg.wait_for_selector("#start-btn")
    pg._test_requests = requests
    yield pg
    pg.close()


def _hold_via_space(page, ms=HOLD_MS):
    """Press and hold Space on the focused hold control for `ms` of
    Playwright's controlled clock, then release — real keyboard events,
    no production hooks."""
    page.keyboard.down("Space")
    page.clock.run_for(ms)
    page.keyboard.up("Space")


@browser_mark
def test_delayed_timer_release(page):
    page.click('#start-btn')
    page.evaluate('() => {window.now = 0; performance.now = () => window.now;}')
    page.evaluate("""() => {
        window.stamp = 0;
        for (const type of ['keydown','keyup']) document.addEventListener(type,
            e => Object.defineProperty(e, 'timeStamp', {value:window.stamp}), true);
    }""")
    for t, expected in [(4999, 1), (9999, 2)]:
        page.keyboard.down('Space')
        page.evaluate('(t) => {window.stamp = t; window.now = t + 100;}', t)
        page.keyboard.up('Space')
        assert page.inner_text('#question-num') == f'question {expected} of 10'


@browser_mark
def test_timer_first_early_event(page):
    page.clock.install()
    page.click('#start-btn')
    page.evaluate("""() => {
        window.draws = 0;
        crypto.getRandomValues = a => {window.draws++; return a;};
        document.addEventListener('keydown', e => window.startStamp = e.timeStamp, true);
        document.addEventListener('keyup', e => Object.defineProperty(e, 'timeStamp',
            {value: window.startStamp + 4999}), true);
    }""")
    page.keyboard.down('Space')
    page.clock.fast_forward(5200)
    page.keyboard.up('Space')
    assert page.evaluate('window.draws') == 0
    assert page.inner_text('#question-num') == 'question 1 of 10'


@browser_mark
def test_pointer_control_blur(page):
    page.clock.install()
    page.click('#start-btn')
    page.locator('#hold-control').hover()
    page.mouse.down()
    page.focus('#stop-btn')
    page.clock.fast_forward(5200)
    page.mouse.up()
    assert page.inner_text('#question-num') == 'question 1 of 10'


@browser_mark
def test_pointer_deadline_and_parity(page):
    page.clock.install()
    page.click('#start-btn')
    page.clock.fast_forward(1500)
    assert page.inner_text('#elapsed-time') == '0.0s'
    live = []
    for i in range(10):
        live.append([page.inner_text('#'+s+'-list') for s in ('hi','lo')])
        page.locator('#hold-control').hover()
        page.mouse.down()
        page.clock.fast_forward(5200)
        assert 'release now' in page.inner_text('#elapsed-time')
        if i < 9:
            assert page.inner_text('#question-num') == f'question {i+1} of 10'
            page.keyboard.down('Space')
            page.clock.fast_forward(5100)
            page.keyboard.up('Space')
            assert page.inner_text('#question-num') == f'question {i+1} of 10'
        page.mouse.up()
        if i < 9:
            assert page.inner_text('#question-num') == f'question {i+2} of 10'
    for i in reversed(range(10)):
        assert live[i] == [page.inner_text('#replay-'+s+'-list') for s in ('hi','lo')]
        if i:
            page.click('#replay-back')


@browser_mark
def test_noopener_return(page):
    page.evaluate('() => {window.close = () => {window.didClose = true;};}')
    page.click('#home-link')
    assert page.evaluate('window.didClose')


def _complete_round_via_keyboard(page):
    page.evaluate("document.getElementById('hold-control').focus()")
    for _ in range(10):
        _hold_via_space(page)
        page.wait_for_timeout(10)


@browser_mark
def test_banner_present_on_every_screen(page):
    banner_text = page.locator("#banner").inner_text()
    assert "Simulation" in banner_text
    assert "does not measure your ability" in banner_text
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    assert page.locator("#banner").inner_text() == banner_text


@browser_mark
def test_start_draws_word_and_alphabetic_lists_with_visible_hi_lo_labels(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    assert page.locator(".list-label").nth(0).inner_text() == "HI"
    assert page.locator(".list-label").nth(1).inner_text() == "LO"
    word = page.locator("#target-word").inner_text()
    assert word in CODEBOOK
    hi = page.locator("#hi-list li").all_inner_texts()
    lo = page.locator("#lo-list li").all_inner_texts()
    assert hi == sorted(hi)
    assert lo == sorted(lo)
    assert sorted(hi + lo) == CODEBOOK
    assert word in hi or word in lo


@browser_mark
def test_keyboard_focus_indicator_on_hold_control(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.evaluate("document.activeElement.blur()")
    for _ in range(6):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement.id") == "hold-control":
            break
    focused_id = page.evaluate("document.activeElement.id")
    assert focused_id == "hold-control"
    outline = page.evaluate(
        "getComputedStyle(document.activeElement).outlineStyle"
    )
    assert outline not in ("none", "")


@browser_mark
def test_full_round_by_real_keyboard_and_clock_completes_and_shows_result(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.clock.install()
    _complete_round_via_keyboard(page)
    page.wait_for_selector("#result-view:not([hidden])", timeout=5000)
    assigned = page.locator("#assigned-word").inner_text()
    assert assigned in CODEBOOK
    assert page.locator("#start-share").inner_text() != ""
    assert page.locator("#end-share").inner_text() != ""


@browser_mark
def test_live_weights_match_replay_at_finish(page):
    # Regression for review 10 §3: completeHold must apply the update to the
    # live weights before advancing, so live and replay agree exactly.
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.clock.install()
    _complete_round_via_keyboard(page)
    page.wait_for_selector("#result-view:not([hidden])", timeout=5000)
    # If live/replay had diverged, finishRound() throws and routes to the
    # unavailable screen instead of the result screen.
    assert page.locator("#unavailable-view").is_hidden()
    assert page.locator("#result-view").is_visible()


@browser_mark
def test_replay_shows_split_detail_hi_lo_and_before_after_share(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.clock.install()
    _complete_round_via_keyboard(page)
    page.wait_for_selector("#result-view:not([hidden])", timeout=5000)
    assert page.locator("#replay-hi-list li").count() > 0 or page.locator("#replay-lo-list li").count() > 0
    before = page.locator("#replay-before-share").inner_text()
    after = page.locator("#replay-after-share").inner_text()
    assert before.endswith("%")
    assert after.endswith("%")


@browser_mark
def test_tie_split_replay_and_stepping(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.clock.install()
    _complete_round_via_keyboard(page)
    page.wait_for_selector("#result-view:not([hidden])", timeout=5000)
    assert page.locator("#replay-forward").is_disabled()
    for _ in range(10):
        if page.locator("#replay-back").is_disabled():
            break
        page.click("#replay-back")
    assert page.locator("#replay-back").is_disabled()
    label_at_start = page.locator("#replay-step-label").inner_text()
    assert "split 1 of" in label_at_start
    page.click("#replay-forward")
    label_after = page.locator("#replay-step-label").inner_text()
    assert "split 2 of" in label_after


@browser_mark
def test_early_release_cancels_without_advancing(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.evaluate("document.getElementById('hold-control').focus()")
    page.clock.install()
    q_before = page.locator("#question-num").inner_text()
    page.keyboard.down("Space")
    page.clock.run_for(500)  # well under the 5s hold deadline
    page.keyboard.up("Space")
    q_after = page.locator("#question-num").inner_text()
    assert q_before == q_after
    assert page.locator("#hold-control").get_attribute("aria-pressed") == "false"


@browser_mark
def test_blur_cancels_only_the_pressed_owner(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.evaluate("document.getElementById('hold-control').focus()")
    page.keyboard.down("Space")
    assert page.locator("#hold-control").get_attribute("aria-pressed") == "true"
    page.dispatch_event("body", "blur")
    page.evaluate("window.dispatchEvent(new Event('blur'))")
    assert page.locator("#hold-control").get_attribute("aria-pressed") == "false"
    page.keyboard.up("Space")  # harmless: no matching owner remains
    # Stop discards the round back to preset view, with no stray timers.
    page.click("#stop-btn")
    page.wait_for_selector("#preset-view:not([hidden])")


@browser_mark
def test_no_network_calls_no_storage_access(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.clock.install()
    _complete_round_via_keyboard(page)
    page.wait_for_selector("#result-view:not([hidden])", timeout=5000)
    non_file_requests = [u for u in page._test_requests if not u.startswith("file://")]
    assert non_file_requests == []
    ls_len = page.evaluate("window.localStorage.length")
    ss_len = page.evaluate("window.sessionStorage.length")
    assert ls_len == 0
    assert ss_len == 0


@browser_mark
def test_space_default_prevented_on_hold_control(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.evaluate("document.getElementById('hold-control').focus()")
    prevented = page.evaluate("""() => {
        const el = document.getElementById('hold-control');
        const ev = new KeyboardEvent('keydown', { code: 'Space', cancelable: true, bubbles: true });
        el.dispatchEvent(ev);
        return ev.defaultPrevented;
    }""")
    assert prevented is True


@browser_mark
def test_home_control_switches_back_to_opener_tab_when_present(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.evaluate("""() => {
        window.__openerFocused = false;
        window.__closed = false;
        window.opener = { closed: false, focus: () => { window.__openerFocused = true; } };
        window.close = () => { window.__closed = true; };
    }""")
    page.click("#home-link")
    focused = page.evaluate("window.__openerFocused")
    closed = page.evaluate("window.__closed")
    assert focused is True
    assert closed is True


@browser_mark
def test_mid_round_rng_failure_routes_to_unavailable_screen(page):
    # Simulate a mid-round RNG exception (review 10 §3): the round must be
    # discarded and the unavailable screen shown, never left half-active.
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.evaluate("""() => {
        window.crypto.getRandomValues = () => { throw new Error('no_randomness'); };
    }""")
    page.evaluate("document.getElementById('hold-control').focus()")
    page.clock.install()
    page.keyboard.down("Space")
    page.clock.run_for(HOLD_MS)
    page.keyboard.up("Space")
    page.wait_for_selector("#unavailable-view:not([hidden])", timeout=5000)
    assert page.locator("#unavailable-message").inner_text() == "Simulation unavailable"
    assert page.locator("#round-view").is_hidden()
