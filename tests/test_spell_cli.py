"""CLI/UX and failure-path tests for antenna.spell.run (docs/receiver-spell.md §6).

Run: PYTHONPATH=src "$TMPDIR/rx-env/bin/python" -m pytest -q tests/test_spell*.py
"""
from __future__ import annotations

import io

from antenna import spell


def uniform_probe(prefix: str) -> dict:
    return {c: 1 for c in spell.ALPHABET}


class AlwaysMatchRNG:
    """Deterministic fake rng forcing k=n_bits/0 split at the fixed 0.5
    threshold (see tests/test_spell_core.py for the full rationale) --
    used wherever a test needs a guaranteed-correct decode (R0 §4's strong
    acceptance fixture), instead of relying on a real random seed's luck.
    """

    def random(self) -> float:
        return 0.5


def test_run_rejects_unknown_mode():
    err = io.StringIO()
    rc = spell.run("HI", "sideways", out=io.StringIO(), err=err, probe=uniform_probe)
    assert rc == spell.EXIT_USAGE
    assert "sideways" in err.getvalue()


def test_run_rejects_empty_text():
    err = io.StringIO()
    rc = spell.run("", "planted", out=io.StringIO(), err=err, probe=uniform_probe)
    assert rc == spell.EXIT_USAGE


def test_run_text_mode_prints_simulator_label_and_result():
    out = io.StringIO()
    rc = spell.run("HI THERE", "planted", out=out, err=io.StringIO(), probe=uniform_probe, rng=AlwaysMatchRNG())
    text = out.getvalue()
    assert rc == spell.EXIT_OK
    assert spell.SIM_LABEL in text
    assert "result: HI THERE" in text
    assert "prior" in text and "combined" in text


def test_run_text_mode_rejects_out_of_alphabet_as_llm_failure():
    out, err = io.StringIO(), io.StringIO()
    rc = spell.run("HI!", "planted", out=out, err=err, probe=uniform_probe)
    assert rc == spell.EXIT_LLM
    assert "spell failed" in err.getvalue()


def test_run_text_mode_no_fallback_on_probe_failure():
    def broken_probe(prefix: str) -> dict:
        raise RuntimeError("daemon unreachable")

    out, err = io.StringIO(), io.StringIO()
    rc = spell.run("HI", "planted", out=out, err=err, probe=broken_probe)
    assert rc == spell.EXIT_LLM
    # The simulator label still prints before the probe is attempted...
    assert spell.SIM_LABEL in out.getvalue()
    # ...but no "result:" line is ever printed once the probe fails.
    assert "result:" not in out.getvalue()


def test_interactive_mode_space_undo_quit(monkeypatch):
    lines = iter(["H", "space", "undo", "I", "quit"])
    monkeypatch.setattr("builtins.input", lambda: next(lines))
    out = io.StringIO()
    rc = spell.run(None, "planted", out=out, err=io.StringIO(), probe=uniform_probe, rng=AlwaysMatchRNG())
    assert rc == spell.EXIT_OK
    text = out.getvalue()
    assert "result: HI" in text  # "space" committed then "undo" removed it


def test_interactive_mode_rejects_bad_token_and_continues(monkeypatch):
    lines = iter(["??", "A", "quit"])
    monkeypatch.setattr("builtins.input", lambda: next(lines))
    out, err = io.StringIO(), io.StringIO()
    rc = spell.run(None, "planted", out=out, err=err, probe=uniform_probe, rng=AlwaysMatchRNG())
    assert rc == spell.EXIT_OK
    assert "enter exactly one" in err.getvalue()
    assert "result: A" in out.getvalue()


def test_interactive_mode_eof_ends_cleanly(monkeypatch):
    def raise_eof():
        raise EOFError

    monkeypatch.setattr("builtins.input", lambda: raise_eof())
    out = io.StringIO()
    rc = spell.run(None, "planted", out=out, err=io.StringIO(), probe=uniform_probe)
    assert rc == spell.EXIT_OK
    assert "result: " in out.getvalue()


def test_interactive_mode_probe_failure_is_llm_exit(monkeypatch):
    lines = iter(["A"])
    monkeypatch.setattr("builtins.input", lambda: next(lines))

    def broken_probe(prefix: str) -> dict:
        raise RuntimeError("down")

    out, err = io.StringIO(), io.StringIO()
    rc = spell.run(None, "planted", out=out, err=err, probe=broken_probe)
    assert rc == spell.EXIT_LLM
    assert "probe failed" in err.getvalue()


def test_main_wires_argparse_defaults(monkeypatch):
    captured = {}

    def fake_run(text, mode, **kwargs):
        captured["text"] = text
        captured["mode"] = mode
        return spell.EXIT_OK

    monkeypatch.setattr(spell, "run", fake_run)
    rc = spell.main(["--text", "HI"])
    assert rc == spell.EXIT_OK
    assert captured == {"text": "HI", "mode": "planted"}
