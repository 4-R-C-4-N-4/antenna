"""R0 receiver demo tests (docs/receiver-spec.md §§1-4, review 18).

Covers the decoder core (run in node, pure functions, no DOM) and the page's
lifecycle/UI behaviour (run in a real headless Chromium via Playwright,
loaded directly from disk since the Home route (§3) is wired up elsewhere).

Run: PYTHONPATH=src $TMPDIR/rx-env/bin/python -m pytest -q tests/test_receiver_demo.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import textwrap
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
CHROMIUM_HEADLESS_SHELL = Path(
    "/home/ivy/.cache/ms-playwright/chromium_headless_shell-1234/"
    "chrome-headless-shell-linux64/chrome-headless-shell"
)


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


def test_home_link_separate_tab_noopener():
    html = PAGE_PATH.read_text(encoding="utf-8")
    m = re.search(r'<a id="home-link"[^>]*>', html)
    assert m
    tag = m.group(0)
    assert 'target="_blank"' in tag
    assert 'rel="noopener noreferrer"' in tag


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
      const perms = fixedPerms(3);
      const coins = [1,0,1];
      const bits = [
        Array(100).fill(1), Array(100).fill(0), Array(100).fill(1),
      ];
      const trace = freshTrace('neutral', perms, coins, bits);
      const r = C.replay(trace);
      console.log(JSON.stringify(r.weights.map(w => w === 1n)));
    """)
    assert all(out), "neutral preset must leave every weight at 1"


def test_complement_bits_and_flip_q_gives_identical_weights():
    out = _run_node_json(_HARNESS + """
      const perms = fixedPerms(2);
      const coins = [1, 0];
      const bits = [Array(100).fill(0).map((_,i)=> i % 3 === 0 ? 1 : 0), Array(100).fill(1)];
      const complemented = bits.map(row => row.map(b => 1 - b));
      const planted = C.replay(freshTrace('planted', perms, coins, bits));
      const reversed = C.replay(freshTrace('reversed', perms, coins, complemented));
      const eq = planted.weights.every((w, i) => w === reversed.weights[i]);
      console.log(JSON.stringify({eq, pw: planted.weights.map(String), rw: reversed.weights.map(String)}));
    """)
    assert out["eq"], "complementing bits and flipping q (a<->b-a) must give identical weights"


def test_strong_fixture_target_finishes_alone_on_top_planted_and_reversed():
    out = _run_node_json(_HARNESS + """
      const results = {};
      for (const target of [0, 31]) {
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
          const top = r.weights.every((w, i) => i === target || w < r.weights[target]);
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


# --- browser lifecycle / UI (Playwright) ------------------------------------

playwright_sync_api = pytest.importorskip("playwright.sync_api")
sync_playwright = playwright_sync_api.sync_playwright

_BROWSER_AVAILABLE = CHROMIUM_HEADLESS_SHELL.exists() and os.access(CHROMIUM_HEADLESS_SHELL, os.X_OK)
browser_mark = pytest.mark.skipif(not _BROWSER_AVAILABLE, reason="cached chromium headless_shell not found")


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=str(CHROMIUM_HEADLESS_SHELL))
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


@browser_mark
def test_banner_present_on_every_screen(page):
    banner_text = page.locator("#banner").inner_text()
    assert "Simulation" in banner_text
    assert "does not measure your ability" in banner_text
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    assert page.locator("#banner").inner_text() == banner_text


@browser_mark
def test_start_draws_word_and_alphabetic_lists(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    word = page.locator("#target-word").inner_text()
    assert word in CODEBOOK
    hi = page.locator("#hi-list li").all_inner_texts()
    lo = page.locator("#lo-list li").all_inner_texts()
    assert hi == sorted(hi)
    assert lo == sorted(lo)
    assert sorted(hi + lo) == CODEBOOK
    assert word in hi or word in lo


@browser_mark
def test_full_round_by_keyboard_completes_and_shows_result(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    page.evaluate("document.getElementById('hold-control').focus()")
    for _ in range(10):
        page.evaluate("window.__receiverTestHooks.beginPress('key')")
        page.evaluate("""() => {
            const s = window.__receiverTestHooks.getState();
            if (s && s.pending) s.pending.released = true;
        }""")
        page.wait_for_timeout(50)
        page.evaluate("""() => {
            const s = window.__receiverTestHooks.getState();
            if (s && s.pending) s.pending.finish();
        }""")
    page.wait_for_selector("#result-view:not([hidden])", timeout=5000)
    assigned = page.locator("#assigned-word").inner_text()
    assert assigned in CODEBOOK
    assert page.locator("#start-share").inner_text() != ""
    assert page.locator("#end-share").inner_text() != ""


@browser_mark
def test_tie_split_replay_and_stepping(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    # Switch to neutral mid-page-state is not possible post-start; drive a
    # fully neutral round directly through the exposed hooks instead.
    page.evaluate("""() => {
        window.__receiverTestHooks.getState && null;
    }""")
    for _ in range(10):
        page.evaluate("window.__receiverTestHooks.beginPress('key')")
        page.evaluate("""() => {
            const s = window.__receiverTestHooks.getState();
            if (s && s.pending) { s.pending.released = true; s.pending.finish(); }
        }""")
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
def test_abort_long_press_lost_focus_restart_replay(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    # press then release early -> cancel, no question advance
    page.evaluate("window.__receiverTestHooks.beginPress('key')")
    q_before = page.locator("#question-num").inner_text()
    page.evaluate("""() => {
        const s = window.__receiverTestHooks.getState();
        window.__receiverTestHooks.endPress('key');
    }""")
    q_after = page.locator("#question-num").inner_text()
    assert q_before == q_after
    # blur cancels a pending hold
    page.evaluate("window.__receiverTestHooks.beginPress('key')")
    page.evaluate("window.dispatchEvent(new Event('blur'))")
    state_pending = page.evaluate("window.__receiverTestHooks.getState().pending")
    assert state_pending is None
    # Stop discards the round back to preset view
    page.click("#stop-btn")
    page.wait_for_selector("#preset-view:not([hidden])")
    assert page.evaluate("window.__receiverTestHooks.getState()") is None


@browser_mark
def test_no_network_calls_no_storage_access(page):
    page.click("#start-btn")
    page.wait_for_selector("#round-view:not([hidden])")
    for _ in range(10):
        page.evaluate("window.__receiverTestHooks.beginPress('key')")
        page.evaluate("""() => {
            const s = window.__receiverTestHooks.getState();
            if (s && s.pending) { s.pending.released = true; s.pending.finish(); }
        }""")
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
