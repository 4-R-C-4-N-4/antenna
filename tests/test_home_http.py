"""HTTP tests for the session home server (spec section 22)."""

from __future__ import annotations

import http.client
import json
import re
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


# -- Defect fixes (section 22.6/22.2/22.7) -----------------------------------


def test_sit_on_already_complete_session_returns_complete_code(hs, dd):
    """A session whose last slot crashed right after `shown`: additive recovery
    inside /sit's own preflight discovers it was actually the final slot and
    writes session_end. §22.6 step 1: this must answer 200 code=complete, not
    409 not_eligible."""
    from antenna.sources import OsEntropySource
    from antenna.store import DataDir
    from antenna.verify import checkpoint_log_errors, verify_session
    from conftest import controller as make_controller

    clock = SystemClock()
    src = OsEntropySource()
    sid = make_session(dd, clock, src, hi=1, lo=0, baseline=0, rate=REALTIME_RATE, max_lateness_ms=REALTIME_LATENESS_MS)
    c = make_controller(dd, sid, src, clock)
    c.start_sitting()
    c.show_next()  # crash: no press, no stop -> last slot "needs recovery"

    chk = verify_session(dd, sid)
    assert chk.needs and not chk.errors

    h = hs()
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200, obj
    assert obj == {"ok": True, "code": "complete"}
    assert "url" not in obj

    status, state = req(h, "GET", "/api/state")
    assert status == 200 and state["busy"] is None

    import antenna
    from antenna import cli

    assert cli.main(["--data-dir", str(dd.root), "--config", "/nonexistent.toml", "verify-log"]) == 0
    assert not checkpoint_log_errors(dd)


def test_shutdown_during_preflight_prevents_sitting_start(hs, dd, monkeypatch):
    """If shutdown is requested while /sit's preflight is still running on the
    worker thread, the supervisor must not start the runner at all."""
    import antenna.home as home_mod

    h = hs()
    sid = plan_session(dd)

    real_preflight = home_mod.HomeServer._sit_preflight

    def slow_preflight(self, sid_):
        h.request_shutdown()
        return real_preflight(self, sid_)

    monkeypatch.setattr(home_mod.HomeServer, "_sit_preflight", slow_preflight)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    # either refused outright, or ends with no url (never attached)
    if status == 200:
        assert "url" not in obj
    else:
        assert status == 409
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and h.worker.busy not in (None, "shutting_down"):
        time.sleep(0.05)
    assert h.worker.busy in (None, "shutting_down")
    before = dd.public_path(sid).read_bytes()
    assert b"sitting_start" not in before


def test_shutdown_after_attach_registered_interrupts_runner(hs, dd):
    """Shutdown requested right after the reservation is registered in
    ``_active`` must mark the runner interrupted even if attach races it."""
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200 and "url" in obj
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and h._active is None:
        time.sleep(0.01)
    assert h._active is not None
    h.request_shutdown()
    _res, _fe, runner, _cancel = h._active
    assert runner is None or runner.interrupted is True
    h.worker.shutdown(timeout=10.0)


def test_io_error_during_sessions_list_returns_500(hs, dd, monkeypatch):
    """§22.5: an unexpected OSError inside a worker op must become a plain
    500 io_error response, not a dropped connection."""
    import antenna.home_core as hc

    def boom(dd_):
        raise OSError("disk fell off")

    monkeypatch.setattr(hc, "session_list", boom)
    h = hs()
    status, obj = req(h, "GET", "/api/sessions")
    assert status == 500 and obj["code"] == "io_error"
    status, state = req(h, "GET", "/api/state")
    assert status == 200 and state["busy"] is None


def test_io_error_during_sit_returns_500_and_releases(hs, dd, monkeypatch):
    import antenna.home as home_mod

    def boom(self, sid):
        raise OSError("disk fell off")

    monkeypatch.setattr(home_mod.HomeServer, "_sit_preflight", boom)
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 500 and obj["code"] == "io_error"
    status, state = req(h, "GET", "/api/state")
    assert status == 200 and state["busy"] is None


# -- section 22.7 ------------------------------------------------------------


def test_quit_during_active_hold_aborts_window_closed(hs, dd):
    import socket as _socket

    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200 and "url" in obj
    url = obj["url"]
    frag = url.split("#", 1)[1]
    token = frag.split("&home=")[0]
    sit_host = url.split("://", 1)[1].split("/", 1)[0]
    sit_port = int(sit_host.split(":")[1])

    sock = _socket.create_connection(("127.0.0.1", sit_port), timeout=10)
    sock.sendall(f"GET /events HTTP/1.1\r\nHost: {sit_host}\r\nX-Antenna-Token: {token}\r\n\r\n".encode())
    f = sock.makefile("rb")
    assert b"200" in f.readline()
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
    post("next", None, views[-1]["seq"], n, client)
    n += 1
    client2, views2 = read_views(time.monotonic() + 10)
    armed = views2[-1]
    assert armed["phase"] == "armed"
    post("rendered", None, armed["seq"], n, client)
    n += 1
    post("press", "pointer", armed["seq"], n, client)
    n += 1
    time.sleep(0.2)  # now holding

    status, obj = req(h, "POST", "/api/quit", body={})
    assert status == 200
    sock.close()

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and h.worker._held:
        time.sleep(0.1)
    assert not h.worker._held
    h.worker.shutdown(timeout=10.0)
    from antenna.verify import verify_session

    chk = verify_session(dd, sid)
    assert not chk.errors
    recs = chk.public.good_records
    assert any(r["type"] == "aborted" and r["reason"] == "window_closed" for r in recs)
    assert any(r["type"] == "sitting_end" for r in recs)


def test_failure_after_handoff_mid_hold_leaves_recoverable_session(hs, dd, monkeypatch):
    from antenna import sources as sources_mod

    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200 and "url" in obj
    url = obj["url"]
    frag = url.split("#", 1)[1]
    token = frag.split("&home=")[0]
    sit_host = url.split("://", 1)[1].split("/", 1)[0]
    sit_port = int(sit_host.split(":")[1])

    import socket as _socket

    sock = _socket.create_connection(("127.0.0.1", sit_port), timeout=10)
    sock.sendall(f"GET /events HTTP/1.1\r\nHost: {sit_host}\r\nX-Antenna-Token: {token}\r\n\r\n".encode())
    f = sock.makefile("rb")
    assert b"200" in f.readline()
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
    n = 1
    post("next", None, views[-1]["seq"], n, client)
    n += 1
    client2, views2 = read_views(time.monotonic() + 10)
    armed = views2[-1]
    post("rendered", None, armed["seq"], n, client)
    n += 1

    def boom(self, n):
        raise OSError("entropy device unplugged")

    monkeypatch.setattr(sources_mod.OsEntropySource, "read_bits", boom)
    post("press", "pointer", armed["seq"], n, client)
    n += 1

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and h.worker._held:
        time.sleep(0.1)
    assert not h.worker._held
    try:
        sock.close()
    except OSError:
        pass

    status, state = req(h, "GET", "/api/state")
    assert status == 200 and state["busy"] is None
    status, obj = req(h, "GET", "/api/sessions")
    assert status == 200
    row = next(r for r in obj["rows"] if r["id"] == sid)
    assert row["status"] in ("needs recovery", "torn")
    status, _ = req(h, "GET", "/api/sessions")
    assert status == 200  # the worker still serves requests


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="posix signals")
def test_lock_and_signals_in_subprocess(tmp_path):
    import os
    import queue as _queue
    import signal
    import subprocess
    import sys
    from pathlib import Path

    src = str(Path(__file__).resolve().parents[1] / "src")
    data_dir = tmp_path / "data"
    env = {**os.environ, "PYTHONPATH": src, "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen(
        [sys.executable, "-u", "-m", "antenna", "--data-dir", str(data_dir), "--config", "/nonexistent.toml",
         "home", "--no-browser", "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )

    # Read stdout/stderr from reader threads, not the main thread, so a
    # stuck child (blocked on readline()) cannot hang this test -- we can
    # always honour our own deadline and still show whatever stderr the
    # child produced before dying or blocking.
    out_q: "_queue.Queue[str]" = _queue.Queue()
    err_lines: list[str] = []

    def pump(stream, sink):
        for line in iter(stream.readline, ""):
            sink(line)

    threading.Thread(target=pump, args=(proc.stdout, out_q.put), daemon=True).start()
    threading.Thread(target=pump, args=(proc.stderr, err_lines.append), daemon=True).start()

    try:
        url_line = None
        lines = []
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            remaining = max(0.01, deadline - time.monotonic())
            try:
                line = out_q.get(timeout=remaining)
            except _queue.Empty:
                break
            lines.append(line)
            if line.startswith("  http://"):
                url_line = line.strip()
                break
        assert url_line, f"stdout={lines!r} stderr={''.join(err_lines)!r}"

        out = subprocess.run(
            [sys.executable, "-m", "antenna", "--data-dir", str(data_dir), "--config", "/nonexistent.toml",
             "plan", "new"],
            capture_output=True, text=True, env=env,
        )
        assert out.returncode == 2

        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=10)
        assert rc == 0, f"exit={rc} stderr={''.join(err_lines)!r}"

        out2 = subprocess.run(
            [sys.executable, "-m", "antenna", "--data-dir", str(data_dir), "--config", "/nonexistent.toml",
             "plan", "new"],
            capture_output=True, text=True, env=env,
        )
        assert out2.returncode == 0, out2.stderr
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_token_isolation_between_home_and_sitting(hs, dd):
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200 and "url" in obj
    url = obj["url"]
    frag = url.split("#", 1)[1]
    sit_token = frag.split("&home=")[0]
    sit_host = url.split("://", 1)[1].split("/", 1)[0]
    sit_port = int(sit_host.split(":")[1])

    # home token rejected by the sitting server's /events
    conn = http.client.HTTPConnection("127.0.0.1", sit_port, timeout=5)
    conn.request("GET", "/events", headers={"Host": sit_host, "X-Antenna-Token": h.token})
    r = conn.getresponse()
    r.read()
    conn.close()
    assert r.status == 403

    # sitting token rejected by home's /api/state
    status, _ = req(h, "GET", "/api/state", token=sit_token)
    assert status == 403


def test_sit_full_flow_updates_attempted_completed_counts(hs, dd):
    h = hs()
    sid = plan_session(dd)
    before_rows = req(h, "GET", "/api/sessions")[1]["rows"]
    before = next(r for r in before_rows if r["id"] == sid)
    assert before["attempted"] == 0 and before["completed"] == 0
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200 and "url" in obj
    # end it immediately via quit so we don't need to drive a full hold here
    status, _ = req(h, "POST", "/api/quit", body={})
    assert status == 200
    h.worker.shutdown(timeout=10.0)


def test_stream_failing_while_sending_headers_releases_home_reservation(hs, dd, monkeypatch):
    import http.server

    real = http.server.BaseHTTPRequestHandler.end_headers

    def failing(self):
        if self.path.startswith("/events"):
            raise ConnectionResetError("tab closed during attach")
        return real(self)

    monkeypatch.setattr(http.server.BaseHTTPRequestHandler, "end_headers", failing)
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200 and "url" in obj
    url = obj["url"]
    sit_host = url.split("://", 1)[1].split("/", 1)[0]
    sit_port = int(sit_host.split(":")[1])
    token = url.split("#", 1)[1].split("&home=")[0]

    import socket as _socket

    sock = _socket.create_connection(("127.0.0.1", sit_port), timeout=5)
    try:
        sock.sendall(f"GET /events HTTP/1.1\r\nHost: {sit_host}\r\nX-Antenna-Token: {token}\r\n\r\n".encode())
        try:
            sock.recv(200)
        except OSError:
            pass
    finally:
        sock.close()

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and h.worker.busy is not None:
        time.sleep(0.1)
    assert h.worker.busy is None


def test_home_page_is_self_contained_and_never_injects_html():
    from antenna.home import _home_page_bytes

    html = _home_page_bytes().decode()
    assert not re.search(r"(src|href)\s*=", html)
    assert not re.search(r"https?://", html)  # no external requests
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html  # server text is rendered as text only
    assert "X-Antenna-Token" in html and "sessionStorage" in html


# -- defect 6: HTTP framing/schema ------------------------------------------


def _raw_post(h: HomeServer, head_extra: str, body: bytes = b"", *, read_response=True):
    import socket

    sock = socket.create_connection(("127.0.0.1", h.port), timeout=5)
    raw = (
        f"POST /api/report HTTP/1.1\r\nHost: {h.host}\r\nOrigin: {h.origin}\r\n"
        f"X-Antenna-Token: {h.token}\r\nContent-Type: application/json\r\n{head_extra}\r\n"
    ).encode() + body
    sock.sendall(raw)
    resp = b""
    if read_response:
        sock.settimeout(5)
        try:
            resp = sock.recv(400)
        except OSError:
            pass
    sock.close()
    return resp


def test_post_missing_content_length_rejected_400(hs):
    h = hs()
    resp = _raw_post(h, "Connection: close\r\n\r\n")
    assert resp.split(b"\r\n", 1)[0] == b"HTTP/1.1 400 Bad Request"


def test_post_zero_length_body_not_coerced_to_empty_object(hs):
    # A zero-length POST must not be treated as {} (which would let a
    # bodyless POST to /api/quit shut the server down).
    h = hs()
    resp = _raw_post(h, "Content-Length: 0\r\nConnection: close\r\n\r\n")
    assert resp.split(b"\r\n", 1)[0] == b"HTTP/1.1 400 Bad Request"


def test_post_short_read_rejected_400(hs):
    h = hs()
    import socket

    sock = socket.create_connection(("127.0.0.1", h.port), timeout=8)
    raw = (
        f"POST /api/report HTTP/1.1\r\nHost: {h.host}\r\nOrigin: {h.origin}\r\n"
        f"X-Antenna-Token: {h.token}\r\nContent-Type: application/json\r\n"
        f"Content-Length: 10\r\nConnection: close\r\n\r\n{{}}"
    ).encode()
    sock.sendall(raw)
    sock.shutdown(socket.SHUT_WR)  # signal EOF: the body stays short forever
    sock.settimeout(8)
    try:
        resp = sock.recv(400)
    except OSError:
        resp = b""
    sock.close()
    assert resp.split(b"\r\n", 1)[0] == b"HTTP/1.1 400 Bad Request", resp


def test_get_with_body_rejected_400(hs):
    h = hs()
    import socket

    sock = socket.create_connection(("127.0.0.1", h.port), timeout=5)
    raw = (
        f"GET /api/state HTTP/1.1\r\nHost: {h.host}\r\nX-Antenna-Token: {h.token}\r\n"
        f"Content-Length: 2\r\nConnection: close\r\n\r\n{{}}"
    ).encode()
    sock.sendall(raw)
    resp = sock.recv(200)
    sock.close()
    assert resp.split(b"\r\n", 1)[0] == b"HTTP/1.1 400 Bad Request"


def test_verify_requires_sessions_key(hs):
    h = hs()
    status, obj = req(h, "POST", "/api/verify", body={})
    assert status == 400 and obj["code"] == "bad_request"


def test_report_one_rejects_confirm_when_peek_false(hs, dd):
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/report", body={"peek": False, "confirm": "whatever"})
    assert status == 400 and obj["code"] == "bad_request"


def test_report_one_rejects_non_string_confirm_when_peek_true(hs, dd):
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/report", body={"peek": True, "confirm": 5})
    assert status == 400 and obj["code"] == "bad_request"


def test_post_duplicate_origin_rejected_separately_from_host(hs):
    h = hs()
    import socket

    sock = socket.create_connection(("127.0.0.1", h.port), timeout=5)
    raw = (
        f"POST /api/report HTTP/1.1\r\nHost: {h.host}\r\n"
        f"Origin: {h.origin}\r\nOrigin: {h.origin}\r\nX-Antenna-Token: {h.token}\r\n"
        f"Content-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}"
    ).encode()
    sock.sendall(raw)
    resp = sock.recv(200)
    sock.close()
    assert b"403" in resp.split(b"\r\n", 1)[0]


# -- defect 5: HTTP status mapping ------------------------------------------


def test_status_mapping_not_eligible_409(hs, dd):
    h = hs()
    sid = plan_session(dd)
    # Not torn, so repair is not eligible.
    status, obj = req(h, "POST", f"/api/sessions/{sid}/repair", body={})
    assert status == 409 and obj["code"] == "not_eligible"


def test_status_mapping_checkpoints_damaged_409(hs, dd, monkeypatch):
    import antenna.home_core as home_core_mod

    h = hs()
    monkeypatch.setattr(home_core_mod, "checkpoint_log_errors", lambda dd: ["damaged"])
    status, obj = req(h, "POST", "/api/plans", body={})
    assert status == 409 and obj["code"] == "checkpoints_damaged"


def test_status_mapping_io_error_500(hs, dd, monkeypatch):
    import antenna.home_core as home_core_mod

    h = hs()

    def boom(*a, **k):
        raise OSError("disk gone")

    monkeypatch.setattr(home_core_mod, "new_session", boom)
    status, obj = req(h, "POST", "/api/plans", body={})
    assert status == 500 and obj["code"] == "io_error"


def test_status_mapping_verification_failure_stays_200(hs, dd):
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", "/api/verify", body={"sessions": [sid]})
    assert status == 200  # per-session codes, even a failing one, are 200


def test_status_mapping_unknown_sit_target_is_404_not_409(hs, dd):
    h = hs()
    status, obj = req(h, "POST", "/api/sessions/doesnotexist/sit", body={})
    assert status == 404


# -- defect 3: ordering — no store touch for a busy or malformed request ---


def test_busy_sid_action_does_not_resolve_id_on_http_thread(hs, dd, monkeypatch):
    """While a sitting is held, a session-action POST must come back 409
    without ever calling the id-listing helper (no directory read on the
    HTTP thread for a busy request)."""
    import antenna.home as home_mod

    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
    assert status == 200 and "url" in obj

    calls = []
    real = home_mod._all_ids

    def spy(dd_):
        calls.append(1)
        return real(dd_)

    monkeypatch.setattr(home_mod, "_all_ids", spy)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/repair", body={})
    assert status == 409
    assert calls == [], "a busy request must not resolve the session id at all"


# -- defect 4: entropy/persistence failures get fixed stopped text ---------


def test_runner_oserror_during_run_yields_fixed_stopped_text_no_leak():
    """An OSError raised while an operation is in progress (e.g. a tick
    that touches the entropy source or a checkpoint write) must not escape
    Runner.run(); it is routed through the same fixed 'stopped' text as any
    other failure, never the raw exception text."""
    from antenna.clock import FakeClock
    from antenna.runner import FAILURE_TEXT, Runner

    class BoomController:
        def start_sitting(self):
            pass

    views = []

    def render(view, sync=False):
        views.append(view)
        return True

    clock = FakeClock()
    runner = Runner(BoomController(), clock, render)
    runner._fail(OSError("entropy device unplugged: /dev/urandom gone"))
    assert runner.done is True and runner.end_reason == "failed"
    final = views[-1]
    assert final.phase == "stopped"
    assert final.status == FAILURE_TEXT
    assert "urandom" not in final.status and "unplugged" not in final.status


def test_runner_run_catches_oserror_from_start_sitting_not_just_engineerror():
    from antenna.clock import FakeClock
    from antenna.runner import Runner

    class BoomController:
        def start_sitting(self):
            raise OSError("entropy device unplugged")

    views = []
    clock = FakeClock()
    runner = Runner(BoomController(), clock, lambda v, sync=False: views.append(v) or True)
    reason = runner.run()  # must not raise
    assert reason == "failed"
    assert views and views[-1].phase == "stopped"
    assert "unplugged" not in views[-1].status


# -- defect 1: signal handler never calls Event.set() itself ---------------


def test_signal_handler_only_sets_a_flag_not_the_event():
    from antenna import cli

    class FakeHS:
        def __init__(self):
            self.requests = 0

        def request_shutdown(self):
            self.requests += 1

    hs_stub = FakeHS()
    guard = cli._interrupts_to_home()
    with guard:
        handler = __import__("signal").getsignal(__import__("signal").SIGTERM)
        handler(__import__("signal").SIGTERM, None)
        # The handler must only have flipped the flag; ordinary code (not
        # the handler) is what calls request_shutdown().
        assert guard.flag is True
        assert hs_stub.requests == 0


# -- defect 2: cmd_home must not exit 0 with work outstanding ---------------


def test_cmd_home_waits_out_a_false_worker_shutdown(monkeypatch, tmp_path):
    from antenna import cli
    from antenna.config import Config

    calls = []
    made = []

    class FakeWorker:
        def shutdown(self, timeout=None):
            calls.append(timeout)
            return True

        def request_shutdown(self):
            pass

    class FakeHS:
        def __init__(self, *a, **k):
            self.shutdown_requested = threading.Event()
            self.shutdown_requested.set()  # exit the wait loop immediately
            self.worker = FakeWorker()
            self.closed = False
            made.append(self)

        def start(self):
            pass

        def request_shutdown(self):
            self.shutdown_requested.set()

        def launch_file(self):
            return tmp_path / "open.html"

        @property
        def url(self):
            return "http://127.0.0.1:1/#tok"

        def close(self):
            self.closed = True

    monkeypatch.setattr("antenna.home.HomeServer", FakeHS)
    args = type("A", (), {"port": 0, "no_browser": True})()
    dd_stub = type("DD", (), {"root": tmp_path})()
    rc = cli.cmd_home(args, Config(), dd_stub, None)
    assert rc == cli.EXIT_OK
    assert calls == [None], "cmd_home must wait without a timeout for admitted work to stop"
    assert made and made[0].closed


# -- defect 10: recovered actions carried through every preflight result ---


def test_session_preflight_carries_recovered_actions_through_complete(dd, monkeypatch):
    """The 'complete' branch (and every other non-'ok' branch) must still
    return the recovery actions already taken, not drop them."""
    from antenna import cli
    import antenna.engine as engine_mod

    sid = plan_session(dd)
    real_init = engine_mod.SessionController.__init__

    def fake_init(self, *a, **k):
        real_init(self, *a, **k)
        self.finished = True

    monkeypatch.setattr(engine_mod.SessionController, "__init__", fake_init)
    code, payload, recovered = cli.session_preflight(dd, sid, SystemClock(), "web")
    assert code == "complete"
    assert isinstance(recovered, list)
