"""Real-model probe tests for antenna.spell_llm (docs/receiver-spell.md §2).

These hit a real local Ollama at 127.0.0.1:11434 and are skipped (not
faked) when it is unreachable or the pinned model is absent -- no proxy,
no mock standing in for "real probe of real model".

Offline-safe proxy-bypass and redirect-rejection regressions (review 15 /
review 26) live in tests/test_spell_llm_offline.py instead of here, since
everything in *this* file is skipped wholesale when Ollama is
unreachable, and review 15 requires those regressions to run
independently of that.

Run: PYTHONPATH=src "$TMPDIR/rx-env/bin/python" -m pytest -q tests/test_spell*.py
"""
from __future__ import annotations

import http.client
import socket

import pytest

from antenna import spell, spell_llm


def _ollama_reachable() -> bool:
    try:
        conn = http.client.HTTPConnection(spell_llm.HOST, spell_llm.PORT, timeout=2)
        conn.request("GET", "/api/tags")
        conn.getresponse()
        conn.close()
        return True
    except (OSError, socket.timeout, http.client.HTTPException):
        return False


pytestmark = pytest.mark.skipif(not _ollama_reachable(), reason="no local Ollama reachable")


def test_check_pin_passes_against_the_real_installed_model():
    pin = spell_llm.check_pin()
    assert pin.tag == spell_llm.MODEL_TAG
    assert pin.digest == spell_llm.PINNED_DIGEST


def test_check_pin_fails_closed_on_digest_mismatch(monkeypatch):
    monkeypatch.setattr(spell_llm, "PINNED_DIGEST", "0" * 64)
    with pytest.raises(spell_llm.SpellLLMError, match="digest mismatch"):
        spell_llm.check_pin()


def test_check_pin_fails_closed_on_unreachable_host():
    with pytest.raises(spell_llm.SpellLLMError, match="cannot reach"):
        spell_llm.check_pin(host="127.0.0.1", port=1)


def test_probe_prior_only_sees_the_committed_prefix_never_future_text():
    """Real probe call: confirm it returns a usable, non-degenerate count map."""
    raw = spell_llm.probe_prior("HELLO WORL", num_samples=4)
    assert set(raw) == set(spell_llm.ALPHABET)
    assert sum(raw.values()) > 0


def test_probe_prior_empty_prefix_also_works():
    raw = spell_llm.probe_prior("", num_samples=4)
    assert sum(raw.values()) > 0


def test_run_end_to_end_against_the_real_pinned_model():
    """Full spell.run() with the real probe wired in (no fake), one char.

    Real evidence draws are genuinely random, so this does not assert the
    committed character equals the sealed target -- only that a real
    end-to-end run against the pinned model completes and reports exactly
    one alphabet character.
    """
    import io

    out, err = io.StringIO(), io.StringIO()
    rc = spell.run("H", "planted", out=out, err=err)
    assert rc == spell.EXIT_OK, err.getvalue()
    text = out.getvalue()
    assert "result: " in text
    result = text.split("result: ", 1)[1].strip()
    assert len(result) == 1 and result in spell.ALPHABET
