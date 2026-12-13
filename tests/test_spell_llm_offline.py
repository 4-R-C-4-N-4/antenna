"""Offline regressions for antenna.spell_llm (review 15 / review 26).

Review 15's release gate requires the Spell proxy-bypass and
redirect-rejection regressions to run "independently of Ollama
availability". test_spell_llm_real.py is skipped wholesale when no local
Ollama is reachable (it is marked at module scope), which means those two
properties were never actually exercised in CI or in a sandbox without a
running daemon -- exactly the scenario review 15 is pointing at.

Every test here is fully offline: no real socket is opened. http.client
is monkeypatched with a fake connection that records what it was given,
so these assert the *mechanism* (host/port used, proxy env vars ignored,
no following of 3xx) rather than depending on a live model.

Run: PYTHONPATH=src "$TMPDIR/rx-env/bin/python" -m pytest -q tests/test_spell*.py
"""
from __future__ import annotations

import pytest

from antenna import spell_llm


class _RecordingConn:
    """Fake http.client.HTTPConnection that records construction args."""

    created: list[tuple] = []
    status = 200
    body = b'{"models": [{"name": "qwen3.5:0.8b", "digest": "' + (
        spell_llm.PINNED_DIGEST.encode()
    ) + b'"}]}'

    def __init__(self, host, port, timeout=None):
        _RecordingConn.created.append((host, port))
        self.host, self.port = host, port

    def request(self, method, path, body=None, headers=None):
        self._path = path

    def getresponse(self):
        return self

    def read(self):
        if self._path == "/api/generate":
            return b'{"response": "A"}'
        return self.body

    def close(self):
        pass


@pytest.mark.parametrize('body', [b'{"models":[null]}', b'\xff'])
def test_bad_pin_response(body, monkeypatch):
    monkeypatch.setattr(spell_llm.http.client, 'HTTPConnection', _RecordingConn)
    monkeypatch.setattr(_RecordingConn, 'body', body)
    with pytest.raises(spell_llm.SpellLLMError):
        spell_llm.check_pin()


class _RedirectingConn:
    status = 302

    def __init__(self, *a, **kw):
        pass

    def request(self, *a, **kw):
        pass

    def getresponse(self):
        return self

    def read(self):
        return b""

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _reset_recording():
    _RecordingConn.created = []
    yield
    _RecordingConn.created = []


def test_check_pin_never_consults_proxy_env_vars_offline(monkeypatch):
    """Proxy env vars pointed at a black hole must not change who we dial.

    No real network call happens here at all -- HTTPConnection itself is
    replaced, so this proves the *call site* never routes through a proxy
    (http.client.HTTPConnection ignores HTTP_PROXY/HTTPS_PROXY/NO_PROXY by
    construction), without needing a reachable daemon to prove it.
    """
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1/")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1/")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1/")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:1/")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1/")
    monkeypatch.setattr(spell_llm.http.client, "HTTPConnection", _RecordingConn)

    pin = spell_llm.check_pin()

    assert pin.tag == spell_llm.MODEL_TAG
    assert _RecordingConn.created == [(spell_llm.HOST, spell_llm.PORT)]


def test_probe_prior_never_consults_proxy_env_vars_offline(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1/")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1/")
    monkeypatch.setattr(spell_llm.http.client, "HTTPConnection", _RecordingConn)

    raw = spell_llm.probe_prior("", num_samples=2)

    assert sum(raw.values()) > 0
    assert all(host == spell_llm.HOST and port == spell_llm.PORT for host, port in _RecordingConn.created)


def test_check_pin_rejects_a_redirect_offline(monkeypatch):
    monkeypatch.setattr(spell_llm.http.client, "HTTPConnection", _RedirectingConn)
    with pytest.raises(spell_llm.SpellLLMError, match="redirect"):
        spell_llm.check_pin()


def test_probe_prior_rejects_a_redirect_offline(monkeypatch):
    monkeypatch.setattr(spell_llm.http.client, "HTTPConnection", _RedirectingConn)
    with pytest.raises(spell_llm.SpellLLMError, match="redirect"):
        spell_llm.probe_prior("", num_samples=1)


def test_probe_prior_sends_the_explicitly_bound_model_not_the_mutable_global(monkeypatch):
    """Review 16: generation must use the tag bound at pin-check time.

    Simulates MODEL_TAG changing after check_pin() (e.g. a test or future
    reconfiguration mutating the global) and confirms a caller that passed
    `model=` explicitly is unaffected -- generation stays pinned to the
    verified tag.
    """
    sent_models: list[str] = []

    class _ModelRecordingConn(_RecordingConn):
        def request(self, method, path, body=None, headers=None):
            super().request(method, path, body=body, headers=headers)
            if path == "/api/generate":
                import json

                sent_models.append(json.loads(body)["model"])

    monkeypatch.setattr(spell_llm.http.client, "HTTPConnection", _ModelRecordingConn)
    verified_tag = spell_llm.MODEL_TAG
    monkeypatch.setattr(spell_llm, "MODEL_TAG", "some-other-tag:latest")

    spell_llm.probe_prior("", num_samples=1, model=verified_tag)

    assert sent_models == [verified_tag]
