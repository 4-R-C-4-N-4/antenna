"""Isolated real-model probe for the spell prototype (docs/receiver-spell.md §2).

Only stdlib. No imports from antenna.store/config/canonical/channel/learning
or any other storage/session/vault module. The pure decision logic in
spell.py takes a probe *function* so it can be tested without a network
call; this module is the one real implementation of that function.

Review 26: talk to Ollama with http.client.HTTPConnection directly rather
than urllib.request. http.client never consults HTTP_PROXY/HTTPS_PROXY/
NO_PROXY and never follows redirects on its own -- both properties we want
here (this must always hit the local loopback daemon, never a proxy, and
a 3xx from a loopback Ollama is itself a reason to stop, not something to
follow). We still check the status code explicitly and reject anything
outside 200 (including redirects) instead of relying on that silently.
"""
from __future__ import annotations

import http.client
import json
import socket
from dataclasses import dataclass

MODEL_TAG = "qwen3.5:0.8b"
PINNED_DIGEST = "f3817196d142eaf72ce79dfebe53dcb20bd21da87ce13e138a8f8e10a866b3a4"
ALPHABET = tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZ ")
HOST = "127.0.0.1"
PORT = 11434
DEFAULT_HOST = f"{HOST}:{PORT}"  # kept for messages/back-compat call sites
DEFAULT_SAMPLES = 24
PROMPT_TEMPLATE = (
    "Continue this exact text with ONE more character, nothing else. "
    "Text so far: {prefix!r}\nNext character:"
)


class SpellLLMError(Exception):
    """Raised on any probe/pin failure. There is no fallback path from here."""


@dataclass(frozen=True)
class PinCheck:
    tag: str
    digest: str


def _request_json(
    method: str,
    path: str,
    host: str = HOST,
    port: int = PORT,
    body: bytes | None = None,
    timeout: float = 5.0,
) -> dict:
    """One request over a direct loopback HTTPConnection.

    No proxy environment variable is ever consulted (http.client does not
    read HTTP_PROXY/HTTPS_PROXY/NO_PROXY, unlike urllib.request or
    requests). Any 3xx/4xx/5xx is rejected outright -- redirects are never
    followed, here or anywhere else in this module.
    """
    headers = {"Content-Type": "application/json"} if body is not None else {}
    try:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        finally:
            conn.close()
    except (OSError, socket.timeout, http.client.HTTPException) as exc:
        raise SpellLLMError(f"cannot reach Ollama at {host}:{port}{path}: {exc}") from exc

    if resp.status // 100 == 3:
        raise SpellLLMError(
            f"Ollama at {host}:{port}{path} returned a redirect ({resp.status}); "
            "refusing to follow it -- a loopback daemon should never redirect"
        )
    if resp.status != 200:
        raise SpellLLMError(f"Ollama at {host}:{port}{path} returned HTTP {resp.status}")

    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise SpellLLMError(f"malformed JSON from {host}:{port}{path}: {exc}") from exc


def check_pin(host: str = HOST, port: int = PORT, timeout: float = 5.0) -> PinCheck:
    """Confirm the pinned model is installed under the pinned digest.

    Fails closed: any network error, redirect, missing model, or digest
    mismatch raises SpellLLMError. Never swaps to another tag or a remote
    service, and never follows a redirect to find one.
    """
    data = _request_json("GET", "/api/tags", host=host, port=port, timeout=timeout)

    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list) or not all(isinstance(m, dict) for m in models):
        raise SpellLLMError(f"malformed /api/tags response from {host}:{port}: no models list")

    match = next((m for m in models if m.get("name") == MODEL_TAG), None)
    if match is None:
        raise SpellLLMError(f"pinned model {MODEL_TAG!r} not installed on {host}:{port}")

    digest = match.get("digest")
    if digest != PINNED_DIGEST:
        raise SpellLLMError(
            f"{MODEL_TAG} digest mismatch: expected {PINNED_DIGEST}, got {digest!r} "
            "(refusing to run against an unpinned model)"
        )
    return PinCheck(tag=MODEL_TAG, digest=digest)


def _map_completion(text: str) -> str | None:
    """Fixed alphabet mapping (§2): first char only, A-Z or space, else drop."""
    if not text:
        return None
    ch = text[0]
    if ch.isspace():
        return " "
    upper = ch.upper()
    if upper in ALPHABET and upper != " ":
        return upper
    return None


def probe_prior(
    prefix: str,
    host: str = HOST,
    port: int = PORT,
    num_samples: int = DEFAULT_SAMPLES,
    timeout: float = 30.0,
    model: str | None = None,
) -> dict[str, int]:
    """Real network probe: sample next-character completions at `prefix`.

    The prefix is the only text sent to the model -- never the sealed
    target character or anything after it. `think: false` is set so a
    reasoning model's hidden thinking tokens never consume the single
    requested output token. Returns raw mapped sample counts per alphabet
    symbol (not yet smoothed/normalized; that is spell.py's job so the
    smoothing constant stays visible and testable there). Raises
    SpellLLMError if nothing maps (fail closed, no uniform-fallback prior).

    Review 16: `model` defaults to the module-level MODEL_TAG, but a caller
    that already did check_pin() should pass `model=pin.tag` explicitly
    (spell.run() does this -- see bind_probe below) so generation stays
    bound to the exact tag that was verified, even if MODEL_TAG is changed
    (e.g. by a test, or a future reconfiguration) between the pin check and
    this call.
    """
    counts: dict[str, int] = {c: 0 for c in ALPHABET}
    prompt = PROMPT_TEMPLATE.format(prefix=prefix)
    payload = {
        "model": model if model is not None else MODEL_TAG,
        "prompt": prompt,
        "stream": False,
        "think": False,
        "options": {"temperature": 1.0, "num_predict": 1},
    }
    body = json.dumps(payload).encode("utf-8")
    mapped = 0
    for _ in range(num_samples):
        data = _request_json("POST", "/api/generate", host=host, port=port, body=body, timeout=timeout)
        sym = _map_completion(data.get("response", ""))
        if sym is not None:
            counts[sym] += 1
            mapped += 1
    if mapped == 0:
        raise SpellLLMError(
            f"no sample at prefix {prefix!r} mapped to the fixed alphabet; "
            "refusing a uniform fallback"
        )
    return counts
