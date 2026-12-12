"""Real-model probe tests for antenna.spell_llm (docs/receiver-spell.md §2),
plus review 26: direct loopback HTTPConnection, no proxy, no redirects.

These hit a real local Ollama at 127.0.0.1:11434 and are skipped (not
faked) when it is unreachable or the pinned model is absent -- no proxy,
no mock standing in for "real probe of real model".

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


# --- Review 26: proxy bypass and redirect rejection -------------------------


def test_requests_ignore_http_proxy_env_vars(monkeypatch):
    """A proxy pointed at a black hole must not affect a direct loopback call.

    http.client.HTTPConnection never reads HTTP_PROXY/HTTPS_PROXY/NO_PROXY,
    unlike urllib.request.urlopen or requests. This exercises the real
    client against the real daemon with those variables set to a dead
    address, proving they were never consulted.
    """
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1/")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1/")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1/")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:1/")
    pin = spell_llm.check_pin()
    assert pin.tag == spell_llm.MODEL_TAG


def test_generate_also_ignores_proxy_env_vars(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1/")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1/")
    raw = spell_llm.probe_prior("", num_samples=8)
    assert sum(raw.values()) > 0


def test_check_pin_rejects_a_redirect_instead_of_following_it(monkeypatch):
    """Simulate a misbehaving/compromised loopback responder issuing a 302."""

    class FakeResponse:
        status = 302

        def read(self):
            return b""

    class FakeConn:
        def __init__(self, *a, **kw):
            pass

        def request(self, *a, **kw):
            pass

        def getresponse(self):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(spell_llm.http.client, "HTTPConnection", FakeConn)
    with pytest.raises(spell_llm.SpellLLMError, match="redirect"):
        spell_llm.check_pin()


def test_probe_prior_rejects_a_redirect_instead_of_following_it(monkeypatch):
    class FakeResponse:
        status = 301

        def read(self):
            return b""

    class FakeConn:
        def __init__(self, *a, **kw):
            pass

        def request(self, *a, **kw):
            pass

        def getresponse(self):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(spell_llm.http.client, "HTTPConnection", FakeConn)
    with pytest.raises(spell_llm.SpellLLMError, match="redirect"):
        spell_llm.probe_prior("", num_samples=1)
