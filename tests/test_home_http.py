"""HTTP tests for the session home server (spec section 22)."""

from __future__ import annotations

import http.client
import json
import threading
import time

import pytest

from antenna.clock import SystemClock
from antenna.config import Config
from antenna.home import HomeServer
from antenna.store import DataDir
from conftest import REALTIME_LATENESS_MS, REALTIME_RATE, make_session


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


def req(h: HomeServer, method, path, *, token=None, origin=None, ctype="application/json",
        body=None, host=None, extra_headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", h.port, timeout=5)
    headers = {}
    if host is not False:
        headers["Host"] = host if host is not None else h.host
    if token is not False:
        headers["X-Antenna-Token"] = h.token if token is None else token
    if method == "POST":
        if origin is not False:
            headers["Origin"] = h.origin if origin is None else origin
        if ctype is not False:
            headers["Content-Type"] = ctype
    payload = None
    if body is not None:
        payload = body if isinstance(body, (bytes, str)) else json.dumps(body)
    if extra_headers:
        headers.update(extra_headers)
    conn.request(method, path, body=payload, headers=headers)
    r = conn.getresponse()
    data = r.read()
    conn.close()
    try:
        obj = json.loads(data) if data else None
    except ValueError:
        obj = None
    return r.status, obj


def plan_session(dd: DataDir, clock=None):
    from antenna.sources import OsEntropySource

    clock = clock or SystemClock()
    src = OsEntropySource()
    return make_session(dd, clock, src, rate=REALTIME_RATE, max_lateness_ms=REALTIME_LATENESS_MS)


# -- HTTP matrix -----------------------------------------------------------


def test_state_requires_token_and_host(hs):
    h = hs()
    status, obj = req(h, "GET", "/api/state")
    assert status == 200 and obj["busy"] is None
    status, _ = req(h, "GET", "/api/state", token="wrong")
    assert status == 403
    status, _ = req(h, "GET", "/api/state", token=False)
    assert status == 403
    status, _ = req(h, "GET", "/api/state", host="evil:1")
    assert status == 403


def test_get_page_is_token_free_but_host_checked(hs):
    h = hs()
    status, _ = req(h, "GET", "/", token=False)
    assert status == 200
    status, _ = req(h, "GET", "/", token=False, host="evil:1")
    assert status == 403


def test_post_origin_matrix(hs, dd):
    h = hs()
    for origin in (False, "null", "http://evil", h.origin):
        status, obj = req(h, "POST", "/api/report", origin=origin, body={})
        if origin == h.origin:
            assert status in (200, 409)
        else:
            assert status == 403, (origin, status, obj)


def test_post_duplicate_host_or_origin_rejected(hs):
    h = hs()
    status, _ = req(h, "POST", "/api/report", body={}, extra_headers={})
    # http.client can't easily send duplicate headers via dict; emulate via raw socket
    import socket

    sock = socket.create_connection(("127.0.0.1", h.port), timeout=5)
    raw = (
        f"POST /api/report HTTP/1.1\r\nHost: {h.host}\r\nHost: {h.host}\r\n"
        f"Origin: {h.origin}\r\nX-Antenna-Token: {h.token}\r\nContent-Type: application/json\r\n"
        f"Content-Length: 2\r\nConnection: close\r\n\r\n{{}}"
    ).encode()
    sock.sendall(raw)
    resp = sock.recv(200)
    sock.close()
    assert b"403" in resp.split(b"\r\n", 1)[0]


def test_wrong_content_type_415(hs):
    h = hs()
    status, _ = req(h, "POST", "/api/report", ctype="text/plain", body={})
    assert status == 415


def test_oversized_body_413(hs):
    h = hs()
    big = json.dumps({"x": "a" * 20000})
    status, _ = req(h, "POST", "/api/report", body=big)
    assert status == 413


def test_unknown_and_path_like_session_id_404(hs):
    h = hs()
    status, _ = req(h, "POST", "/api/sessions/doesnotexist/sit", body={})
    assert status == 404
    status, _ = req(h, "POST", "/api/sessions/../x/sit", body={})
    assert status == 404


def test_options_405_no_cors(hs):
    h = hs()
    conn = http.client.HTTPConnection("127.0.0.1", h.port, timeout=5)
    conn.request("OPTIONS", "/api/state", headers={"Host": h.host})
    r = conn.getresponse()
    r.read()
    assert r.status == 405
    assert not any(k.lower().startswith("access-control") for k, v in r.getheaders())
    conn.close()


# -- Operation model ---------------------------------------------------------


def test_concurrent_sit_one_wins_one_busy(hs, dd):
    h = hs()
    sid = plan_session(dd)
    results = []

    def go():
        results.append(req(h, "POST", f"/api/sessions/{sid}/sit", body={}))

    t1 = threading.Thread(target=go)
    t2 = threading.Thread(target=go)
    t1.start()
    t2.start()
    t1.join(10)
    t2.join(10)
    statuses = sorted(s for s, _ in results)
    assert statuses == [200, 409]
    busy_obj = next(o for s, o in results if s == 409)
    assert busy_obj["code"] == "busy"


def test_report_during_sitting_is_409_no_writes(hs, dd):
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200 and "url" in obj
    before = (dd.public_path(sid)).read_bytes()
    status, obj = req(h, "POST", "/api/report", body={})
    assert status == 409
    status, obj = req(h, "POST", f"/api/sessions/{sid}/recover", body={})
    assert status == 409
    after = (dd.public_path(sid)).read_bytes()
    assert before == after


def test_state_answers_during_sitting(hs, dd):
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200
    status, obj = req(h, "GET", "/api/state")
    assert status == 200 and obj["busy"] == "sitting"


def test_store_calls_only_on_worker_thread(hs, dd, monkeypatch):
    h = hs()
    seen = []
    import antenna.home_core as hc

    real = hc.session_list

    def spy(dd_):
        seen.append(threading.current_thread())
        return real(dd_)

    monkeypatch.setattr(hc, "session_list", spy)
    status, obj = req(h, "GET", "/api/sessions")
    assert status == 200
    assert len(seen) == 1
    assert seen[0] is h.worker._thread
    assert threading.current_thread() is not h.worker._thread


# -- Sitting handoff / no-attach / list -------------------------------------


def test_sit_no_attach_times_out_releases(hs, dd, monkeypatch):
    import antenna.home as home_mod

    monkeypatch.setattr(home_mod, "ATTACH_TIMEOUT_S", 0.3)
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200 and "url" in obj
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and h.worker.busy is not None:
        time.sleep(0.05)
    assert h.worker.busy is None
    status, obj = req(h, "GET", "/api/sessions")
    row = next(r for r in obj["rows"] if r["id"] == sid)
    assert row["status"] == "planned"


def test_sit_not_eligible_409_on_torn_session(hs, dd, monkeypatch):
    h = hs()
    sid = plan_session(dd)
    # corrupt the public log to make it torn
    p = dd.public_path(sid)
    data = p.read_bytes()
    p.write_bytes(data + b"not json\n")
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 409 and obj["code"] == "not_eligible"


def test_sit_unknown_id_404_not_409(hs, dd):
    h = hs()
    status, _ = req(h, "POST", "/api/sessions/zzz/sit", body={})
    assert status == 404


# -- Full handoff over HTTP + SSE -------------------------------------------


def test_sit_full_flow_completes_over_http_sse(hs, dd):
    import socket as _socket

    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200 and "url" in obj
    url = obj["url"]
    frag = url.split("#", 1)[1]
    token = frag.split("&home=")[0]
    home_port = int(frag.split("&home=")[1])
    assert home_port == h.port
    sit_host = url.split("://", 1)[1].split("/", 1)[0]
    sit_port = int(sit_host.split(":")[1])

    sock = _socket.create_connection(("127.0.0.1", sit_port), timeout=10)
    sock.sendall(f"GET /events HTTP/1.1\r\nHost: {sit_host}\r\nX-Antenna-Token: {token}\r\n\r\n".encode())
    f = sock.makefile("rb")
    status_line = f.readline()
    assert b"200" in status_line
    while f.readline() not in (b"\r\n", b""):
        pass

    def post(kind, inp, seq, n, client):
        conn = http.client.HTTPConnection("127.0.0.1", sit_port, timeout=5)
        hdrs = {
            "Host": sit_host, "Origin": f"http://{sit_host}", "Content-Type": "application/json",
            "X-Antenna-Token": token, "X-Antenna-Client": client,
        }
        conn.request("POST", "/input", body=json.dumps({"n": n, "kind": kind, "input": inp, "seq": seq}), headers=hdrs)
        r = conn.getresponse()
        r.read()
        conn.close()

    def read_views(deadline):
        event, data, client, views = "message", "", None, []
        while time.monotonic() < deadline:
            line = f.readline()
            if not line:
                break
            line = line.decode().rstrip("\n")
            if line == "":
                if data:
                    msg = json.loads(data)
                    if event == "hello":
                        client = msg["client"]
                    else:
                        views.append(msg)
                        if msg["phase"] in ("ready", "armed", "holding"):
                            return client, views
                event, data = "message", ""
            elif line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data += line[6:]
        return client, views

    client, views = read_views(time.monotonic() + 10)
    assert views and views[-1]["phase"] == "ready"
    n = 1
    post("stop", None, views[-1]["seq"], n, client)
    sock.close()

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and h.worker._held:
        time.sleep(0.1)
    assert not h.worker._held
    status, obj = req(h, "GET", "/api/sessions")
    assert status == 200
    row = next(r for r in obj["rows"] if r["id"] == sid)
    assert row["status"] in ("planned", "in progress")


# -- Shutdown ----------------------------------------------------------------


def test_quit_while_waiting_for_attach_writes_nothing_and_releases(hs, dd):
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200
    before = dd.public_path(sid).read_bytes()
    status, obj = req(h, "POST", "/api/quit", body={})
    assert status == 200
    h.worker.shutdown(timeout=10.0)
    assert not h.worker._held
    after = dd.public_path(sid).read_bytes()
    assert before == after


def test_quit_is_idempotent_and_refuses_new_work(hs, dd):
    h = hs()
    status, _ = req(h, "POST", "/api/quit", body={})
    assert status == 200
    status, obj = req(h, "POST", "/api/report", body={})
    assert status == 409 and obj["code"] == "shutting_down"
    h.worker.shutdown(timeout=5.0)
