"""R0 Home launcher + static handler for /receiver (spec sections 1-4, review 18).

The actual self-contained ``src/antenna/web/receiver.html`` is a separate
worker's deliverable and is not committed here. Tests that need a real page
body read whatever asset is present on disk at that packaged path (placed
there untracked, out of band, for local runs) and skip if it is absent.
Tests that need the "page not shipped yet" behaviour monkeypatch
``antenna.home._receiver_page_bytes`` to raise ``FileNotFoundError`` instead
of relying on (or mutating) the real file's presence on disk.
"""

from __future__ import annotations

import http.client
import json
import subprocess
from importlib import resources
from pathlib import Path

import pytest

import antenna.home as home
from antenna.clock import SystemClock
from antenna.config import Config
from antenna.home import HomeServer
from conftest import make_session, REALTIME_LATENESS_MS, REALTIME_RATE


def _receiver_html_path() -> Path:
    return Path(str(resources.files("antenna").joinpath("web/receiver.html")))


@pytest.fixture
def missing_receiver_page(monkeypatch):
    """Makes /receiver behave as if the packaged page were not shipped yet,
    without touching whatever real file may or may not sit on disk."""

    def _raise():
        raise FileNotFoundError("receiver.html not shipped")

    monkeypatch.setattr(home, "_receiver_page_bytes", _raise)


@pytest.fixture
def receiver_asset():
    """The real receiver.html, read from the packaged path on disk.

    That file is a separate worker's deliverable and is never committed to
    this repo; it is expected to be placed untracked at the packaged path
    for local test runs. Skips cleanly if it is not present.
    """
    path = _receiver_html_path()
    if not path.exists():
        pytest.skip("real web/receiver.html not present on disk for this run")
    return path


@pytest.fixture
def hs(dd, tmp_path):
    servers = []

    def make(cfg=None):
        s = HomeServer(dd, cfg or Config(), SystemClock(), port=0)
        s.start()
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.request_shutdown()
        s.worker.shutdown(timeout=10.0)
        s.close()


def req(h: HomeServer, method, path, *, token=None, host=None, extra_headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", h.port, timeout=5)
    headers = {}
    if host is not False:
        headers["Host"] = host if host is not None else h.host
    if token is not False and token is not None:
        headers["X-Antenna-Token"] = token
    if extra_headers:
        headers.update(extra_headers)
    payload = None
    if body is not None:
        payload = body if isinstance(body, (bytes, str)) else json.dumps(body)
        headers.setdefault("Content-Length", str(len(payload if isinstance(payload, bytes) else payload.encode())))
    conn.request(method, path, body=payload, headers=headers)
    r = conn.getresponse()
    data = r.read()
    conn.close()
    return r, data


# -- Home must start/serve fine even though receiver.html does not exist yet --


def test_home_launches_without_receiver_html(hs, missing_receiver_page):
    """Constructing and starting HomeServer never reads receiver.html eagerly."""
    h = hs()
    r, _ = req(h, "GET", "/", token=False)
    assert r.status == 200


def test_receiver_404_when_page_missing(hs, missing_receiver_page):
    h = hs()
    r, _ = req(h, "GET", "/receiver", token=False)
    assert r.status == 404


# -- Serving behaviour once the page exists (real packaged asset) ----------


def test_receiver_served_token_free_with_headers(hs, receiver_asset):
    h = hs()
    r, body = req(h, "GET", "/receiver", token=False)
    assert r.status == 200
    assert body == receiver_asset.read_bytes()
    assert b"<title>antenna receiver" in body
    assert b"window.__receiverTestHooks" in body
    assert r.getheader("Cache-Control") == "no-store"
    csp = r.getheader("Content-Security-Policy") or ""
    assert "connect-src 'none'" in csp
    assert r.getheader("X-Frame-Options") == "DENY"
    assert r.getheader("Content-Type", "").startswith("text/html")


def test_receiver_host_checked(hs, receiver_asset):
    h = hs()
    r, _ = req(h, "GET", "/receiver", token=False, host="evil:1")
    assert r.status == 403


def test_receiver_rejects_nonempty_body(hs, receiver_asset):
    h = hs()
    r, _ = req(h, "GET", "/receiver", token=False, body=b"x")
    assert r.status in (400,)


def test_receiver_ignores_wrong_token_still_served(hs, receiver_asset):
    """The route is explicitly token-free: any/no token still serves it."""
    h = hs()
    r, _ = req(h, "GET", "/receiver", token="totally-wrong")
    assert r.status == 200


def test_receiver_bypasses_worker_reservation(hs, receiver_asset):
    """Serving /receiver must not go through the operation worker/reservation:
    it stays available while the worker is busy."""
    h = hs()
    reservation = h.worker.reserve("operation")
    assert reservation is not None
    try:
        r, _ = req(h, "GET", "/receiver", token=False)
        assert r.status == 200
        # A busy worker still blocks real API operations, proving busy took effect.
        state_r, state_body = req(h, "GET", "/api/state", token=h.token)
        assert json.loads(state_body)["busy"] == "operation"
    finally:
        h.worker.release(reservation)


def test_receiver_available_during_checkpoint_banner(hs, receiver_asset, dd, monkeypatch):
    """Spec section 3: the launcher stays available during busy and
    checkpoint-banner states without disturbing either."""
    import antenna.home_core as home_core

    monkeypatch.setattr(home_core, "checkpoint_log_errors", lambda _dd: ["damaged"])
    h = hs()
    r, _ = req(h, "GET", "/receiver", token=False)
    assert r.status == 200


def test_receiver_does_not_touch_data_dir(hs, receiver_asset, dd):
    """No writes to the disposable data directory from serving the demo page."""
    before = sorted(p.relative_to(dd.root) for p in dd.root.rglob("*"))
    h = hs()
    for _ in range(3):
        r, _ = req(h, "GET", "/receiver", token=False)
        assert r.status == 200
    after = sorted(p.relative_to(dd.root) for p in dd.root.rglob("*"))
    assert before == after


def test_receiver_html_not_committed_to_the_repo():
    """The real receiver.html belongs to a separate worker; this branch must
    not ship a tracked copy of it, regardless of whether a local untracked
    copy happens to sit on disk for test purposes."""
    repo_root = Path(__file__).resolve().parent.parent
    tracked = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "src/antenna/web/receiver.html"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert tracked == ""


# -- Home page launcher link (web/home.html) --------------------------------


def _home_html_text() -> str:
    return resources.files("antenna").joinpath("web/home.html").read_text("utf-8")


def test_home_page_has_receiver_launcher_link():
    html = _home_html_text()
    assert 'id="receiver-link"' in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer"' in html
    # The href is a fixed literal assigned in script (never a raw href=
    # attribute), matching this page's "no src=/href= in markup" invariant.
    assert '"/receiver"' in html


def test_receiver_launcher_is_not_a_disableable_button():
    """The launcher must stay usable during busy/banner states, so it cannot
    be one of the buttons the UI disables while an operation runs."""
    html = _home_html_text()
    idx = html.index('id="receiver-link"')
    start = html.rfind("<", 0, idx)
    tag = html[start:idx]
    assert tag.strip().startswith("<a")
