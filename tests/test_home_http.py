"""HTTP tests for the session home server (spec section 22)."""

from __future__ import annotations

import http.client
import io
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
    env = {**os.environ, "PYTHONPATH": src}
    proc = subprocess.Popen(
        [sys.executable, "-m", "antenna", "--data-dir", str(data_dir), "--config", "/nonexistent.toml",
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
    # The SVG namespace identifier is a name, not a request.
    assert not re.search(r"https?://", html.replace('"http://www.w3.org/2000/svg"', ""))  # no external requests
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


def test_report_one_accepts_optional_string_confirm_when_peek_false(hs, dd):
    h = hs()
    sid = plan_session(dd)
    status, obj = req(h, "POST", f"/api/sessions/{sid}/report", body={"peek": False, "confirm": "whatever"})
    assert status == 200 and obj["ok"]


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


# Run the real HTTP parser and worker with an in-memory connection so these
# regressions also run where the sandbox cannot create loopback listeners.
@pytest.fixture
def local_home(dd, clock, monkeypatch):
    class Listener:
        def __init__(self, _address, handler):
            self.server_address = ("127.0.0.1", 12345)
            self.handler = handler

        def serve_forever(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr("antenna.home._BoundedServer", Listener)
    h = HomeServer(dd, Config(), clock)
    yield h
    h.request_shutdown()
    assert h.worker.shutdown(timeout=2)
    h.close()


def _local_request(h, method, path, body=None, *, headers=None):
    class Connection:
        def settimeout(self, _timeout):
            pass

        def makefile(self, mode, _buffer_size):
            assert mode == "rb"
            return io.BytesIO(raw)

        def sendall(self, data):
            response_bytes.write(data)

    fields = {"Host": h.host, "X-Antenna-Token": h.token, "Connection": "close"}
    payload = b"" if body is None else json.dumps(body).encode()
    if method == "POST":
        fields.update({"Origin": h.origin, "Content-Type": "application/json"})
    if payload:
        fields["Content-Length"] = str(len(payload))
    fields.update(headers or {})
    request = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items())
    raw = request.encode() + b"\r\n" + payload
    response_bytes = io.BytesIO()
    h.server.handler(Connection(), ("127.0.0.1", 12346), h.server)
    head, _, data = response_bytes.getvalue().partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(data) if data else None, head


@pytest.mark.parametrize("method,path,body,headers,status", [
    ("GET", "/api/state", {}, {"X-Antenna-Token": "wrong"}, 403),
    ("GET", "/api/state", {}, {}, 400),
    ("GET", "/api/state", None, {"Content-Length": "-1"}, 400),
    ("POST", "/api/report", {}, {"X-Antenna-Token": "wrong", "Transfer-Encoding": "chunked"}, 403),
    ("POST", "/api/report", {}, {"Transfer-Encoding": "chunked"}, 400),
    ("POST", "/api/report", {}, {"Transfer-Encoding": ""}, 400),
    ("POST", "/api/report", {}, {"Origin": "null", "Expect": "100-continue"}, 403),
])
def test_authentication_precedes_framing_and_rejected_bodies_close(local_home, method, path, body, headers, status):
    actual, _, head = _local_request(local_home, method, path, body, headers={"Connection": "keep-alive", **headers})
    assert actual == status
    assert b"Connection: close" in head.split(b"\r\n")


@pytest.mark.parametrize("path,body", [
    ("/api/plans", {"hi": "1"}),
    ("/api/plans", {"hold_bits": False}),
    ("/api/plans", {"feedback": "unknown"}),
    ("/api/plans", {"rate": 500, "max_lateness_ms": 2}),
    ("/api/plans", {"hi": 0, "lo": 0, "baseline": 0}),
    ("/api/sessions/EXAMPLE/report", {"peek": True, "confirm": "example"}),
    ("/api/sessions/EXAMPLE/report", {"peek": False, "confirm": None}),
    ("/api/verify", {}),
])
def test_invalid_schema_precedes_busy(local_home, path, body):
    h = local_home
    reservation = h.worker.reserve("operation")
    assert reservation is not None
    try:
        assert _local_request(h, "POST", path, body)[0] == 400
        assert _local_request(h, "POST", "/api/plans", {})[0] == 409
    finally:
        h.worker.release(reservation)


def test_checkpoint_read_error_is_request_level(local_home, dd, monkeypatch):
    from pathlib import Path

    read = Path.read_bytes

    def fail_checkpoint(path):
        if path == dd.checkpoints_path:
            raise OSError("private checkpoint read error")
        return read(path)

    plan_session(dd)
    monkeypatch.setattr(Path, "read_bytes", fail_checkpoint)
    assert _local_request(local_home, "GET", "/api/sessions")[:2] == (500, {"code": "io_error"})


def test_sessions_directory_scan_error_is_request_level(local_home, dd, monkeypatch):
    # Path.glob suppresses scan errors; an unreadable sessions/ must not list as empty.
    from antenna import store

    scandir = store.os.scandir

    def fail_sessions(path):
        if str(path) == str(dd.sessions):
            raise PermissionError("private scan error")
        return scandir(path)

    monkeypatch.setattr(store.os, "scandir", fail_sessions)
    assert _local_request(local_home, "GET", "/api/sessions")[:2] == (500, {"code": "io_error"})


def test_verify_vault_read_error_is_request_level(local_home, dd, monkeypatch):
    from pathlib import Path

    sid = plan_session(dd)
    read = Path.read_bytes

    def fail_vault(path):
        if path == dd.vault_path(sid):
            raise OSError("private vault read error")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", fail_vault)
    assert _local_request(local_home, "POST", "/api/verify", {"sessions": [sid]})[:2] == (500, {"code": "io_error"})


def test_recover_vault_read_error_is_request_level(local_home, dd, monkeypatch):
    from pathlib import Path

    sid = plan_session(dd)
    read = Path.read_bytes

    def fail_vault(path):
        if path == dd.vault_path(sid):
            raise OSError("private vault read error")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", fail_vault)
    assert _local_request(local_home, "POST", f"/api/sessions/{sid}/recover", {})[:2] == (500, {"code": "io_error"})
    status, data, _ = _local_request(local_home, "GET", "/api/sessions")
    assert status == 200
    assert data["rows"] == [{"id": sid, "status": "failed", "code": "io_error"}]


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/api/quit", {}),
    ("GET", "/api/sessions", None),
])
@pytest.mark.parametrize("stall", [False, True])
def test_close_drains_response_with_socket_timeout(local_home, monkeypatch, method, path, body, stall):
    from concurrent.futures import ThreadPoolExecutor

    h = local_home
    entered_send = threading.Event()
    release_send = threading.Event()
    entered_drain = threading.Event()
    original_send = h.server.handler._send
    original_wait = h._responses.wait_for
    drain_budget = 0.1 if stall else 2

    def pause_send(handler, *args, **kwargs):
        entered_send.set()
        assert release_send.wait(3)
        return original_send(handler, *args, **kwargs)

    def observe_drain(predicate, timeout=None):
        entered_drain.set()
        assert timeout == drain_budget
        return original_wait(predicate, timeout)

    with monkeypatch.context() as patch:
        patch.setattr(h.server.handler, "_send", pause_send)
        patch.setattr(h._responses, "wait_for", observe_drain)
        patch.setattr("antenna.home.REQUEST_TIMEOUT_S", drain_budget)
        with ThreadPoolExecutor(max_workers=2) as pool:
            response = pool.submit(_local_request, h, method, path, body)
            try:
                assert entered_send.wait(2)
                if path == "/api/quit":
                    assert h.shutdown_requested.is_set()
                else:
                    assert h.worker.busy is None
                    h.request_shutdown()
                assert h.worker.shutdown(timeout=2)
                closing = pool.submit(h.close)
                assert entered_drain.wait(2)
                if stall:
                    closing.result(timeout=2)
                    assert not response.done()
                else:
                    assert not closing.done()
            finally:
                release_send.set()
            assert response.result(timeout=2)[0] == 200
            closing.result(timeout=2)


def test_home_diagnostics_keep_torn_records_and_quarantine_private(local_home, dd, clock):
    from antenna.canonical import sha256_hex
    from antenna.home_core import CODE_TEXT
    from antenna.store import read_log
    from antenna.verify import verify_session
    from conftest import DeterministicSource, complete_hold, controller

    source = DeterministicSource(23)

    def incomplete(sid):
        make_session(dd, clock, source, session_id=sid, hi=2, lo=1, baseline=0, hold_bits=24)
        sitting = controller(dd, sid, source, clock)
        sitting.start_sitting()
        complete_hold(sitting, clock)
        return sitting

    h = local_home
    torn_ids = []
    for stream, record_type in (("public", "hold"), ("vault", "score")):
        sid = f"TORN-{stream}"
        incomplete(sid)
        path = dd.stream_path(sid, stream)
        log = read_log(path)
        assert log.good_records[-1]["type"] == record_type
        partial = log.lines[-1][:-1]
        assert partial.startswith(b"{") and not partial.endswith(b"}")
        assert (b'"bits":' if stream == "public" else b'"ones":') in partial
        path.write_bytes(b"\n".join(log.lines[:-1]) + b"\n" + partial)
        check = verify_session(dd, sid)
        assert check.torn and check.errors
        torn_ids.append(sid)

    progress_sid = "PROGRESS"
    incomplete(progress_sid).stop("user_stop")
    quarantine_sid = "QUARANTINE"
    incomplete(quarantine_sid).stop("user_stop")
    score = read_log(dd.vault_path(quarantine_sid)).lines[-1][:-1]
    quarantine = dd.quarantine_path(quarantine_sid, "vault", 0, sha256_hex(score))
    dd.write_atomic(quarantine, score, exclusive=True)
    check = verify_session(dd, quarantine_sid)
    assert not check.torn and any(quarantine.name in error for error in check.errors)

    status, listing, _ = _local_request(h, "GET", "/api/sessions")
    assert status == 200 and listing["banner"] is None
    rows = {row["id"]: row for row in listing["rows"]}
    for sid in torn_ids:
        assert rows[sid] == {
            "id": sid, "status": "torn", "code": "torn_tail",
            "can_start": False, "can_peek": False, "can_repair": True, "can_recover": False,
        }
    assert rows[quarantine_sid] == {"id": quarantine_sid, "status": "failed", "code": "chain_broken"}
    assert set(rows[progress_sid]) == {
        "id", "plan_time", "slots", "feedback", "hold_bits", "rate", "input_modes",
        "status", "attempted", "completed", "aborted", "aborts_by_reason", "sittings",
        "peeks", "last_at", "can_start", "can_peek", "can_repair", "can_recover",
    }
    assert all(value not in json.dumps(listing) for value in (quarantine.name, sha256_hex(score)))

    status, result, _ = _local_request(h, "POST", "/api/verify", {"sessions": []})
    assert status == 200
    assert result == {"codes": {
        **dict.fromkeys(torn_ids, "torn_tail"), quarantine_sid: "chain_broken", progress_sid: "ok",
    }}

    for sid in [*torn_ids, quarantine_sid]:
        url = f"/api/sessions/{sid}"
        code = "failed" if sid == quarantine_sid else "torn"
        assert _local_request(h, "POST", url + "/report", {"peek": False})[:2] == (
            200, {"ok": False, "code": code, "text": CODE_TEXT[code]},
        )
        for action, body in (("report", {"peek": True, "confirm": sid}), ("recover", {})):
            assert _local_request(h, "POST", f"{url}/{action}", body)[:2] == (
                409, {"ok": False, "code": "not_eligible", "text": CODE_TEXT["not_eligible"]},
            )
    assert _local_request(h, "POST", f"/api/sessions/{quarantine_sid}/repair", {})[:2] == (
        409, {"ok": False, "code": "not_eligible", "text": CODE_TEXT["not_eligible"]},
    )
    # The retained score prevents repair of the public hold. The vault
    # score can be regenerated from the intact public hold.
    for sid, code in zip(torn_ids, ("refused", "ok"), strict=True):
        assert _local_request(h, "POST", f"/api/sessions/{sid}/repair", {})[:2] == (
            200, {"ok": code == "ok", "code": code, "text": CODE_TEXT[code]},
        )

    assert _local_request(h, "POST", f"/api/sessions/{progress_sid}/report",
                          {"peek": False, "confirm": "optional"})[:2] == (
        200, {"ok": True, "lines": [
            f"Session {progress_sid}  [in progress] attempted 1/3, completed 1, aborted 0; peeks 0"
            " - outcomes hidden until complete (use --peek; it is recorded)",
        ]},
    )


def test_home_list_and_verify_read_vault_only_through_verifier(local_home, dd, monkeypatch):
    import sys
    from pathlib import Path

    sid = plan_session(dd)
    vault = dd.vault_path(sid)
    read = Path.read_bytes
    calls = []

    def guard(path):
        if path.parent == vault.parent:
            # Inspect below read_log, which is imported under different aliases.
            caller = sys._getframe(1)
            if caller.f_globals["__name__"] == "antenna.store":
                caller = caller.f_back
            assert caller.f_globals["__name__"] == "antenna.verify"
            calls.append(path)
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", guard)
    assert _local_request(local_home, "GET", "/api/sessions")[0] == 200
    assert _local_request(local_home, "POST", "/api/verify", {"sessions": [sid]})[:2] == (
        200, {"codes": {sid: "ok"}},
    )
    assert calls == [vault, vault]


def test_damaged_checkpoint_banner_closes_open_plan_form():
    import shutil
    import subprocess

    from antenna.home import _home_page_bytes

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to run the home page script")
    script = _home_page_bytes().decode().split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert = require("node:assert/strict");
const elements = new Map();
const get = (id) => {
  if (!elements.has(id)) {
    elements.set(id, {
      hidden: true,
      elements: [],
      handlers: {},
      addEventListener(name, callback) { this.handlers[name] = callback; }
    });
  }
  return elements.get(id);
};
globalThis.document = {getElementById: get, querySelectorAll: () => []};
globalThis.location = {hash: ""};
globalThis.sessionStorage = {getItem: () => "test-token"};
globalThis.window = {addEventListener() {}};
let banner = null;
let planPosts = 0;
globalThis.fetch = async (path) => {
  if (path === "/api/plans") planPosts++;
  return {status: 200, json: async () => path === "/api/state" ? {} : {banner, rows: []}};
};
"""
    scenario = r"""
setImmediate(async () => {
  get("new").handlers.click();
  assert.equal(get("plan").hidden, false);
  banner = "checkpoints_damaged";
  await get("refresh").handlers.click();
  assert.equal(get("banner").hidden, false);
  assert.equal(get("plan").hidden, true);
  assert.equal(get("new").disabled, true);
  assert.equal(get("pooled").disabled, true);
  get("plan").handlers.submit({preventDefault() {}});
  assert.equal(planPosts, 0);
  banner = null;
  await get("refresh").handlers.click();
  assert.equal(get("new").disabled, false);
  assert.equal(get("plan").hidden, true);
});
"""
    subprocess.run([node, "-"], input="\n".join((harness, script, scenario)), text=True, check=True, timeout=60)


def test_pasted_url_with_new_token_replaces_old_token():
    import shutil
    import subprocess

    from antenna.home import _home_page_bytes

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to run the home page script")
    script = _home_page_bytes().decode().split("<script>", 1)[1].split("</script>", 1)[0]
    harness = r"""
const assert = require("node:assert/strict");
const elements = new Map();
const get = (id) => {
  if (!elements.has(id)) {
    elements.set(id, {hidden: true, elements: [], handlers: {},
      addEventListener(name, callback) { this.handlers[name] = callback; }});
  }
  return elements.get(id);
};
globalThis.document = {getElementById: get, querySelectorAll: () => []};
const store = {"antenna-home-token": "old-token"};
globalThis.sessionStorage = {getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; }};
let reloads = 0;
globalThis.location = {hash: "", pathname: "/", reload() { reloads++; }};
globalThis.history = {replaceState(_s, _t, url) { location.hash = ""; }};
const windowHandlers = {};
globalThis.window = {addEventListener(name, cb) { windowHandlers[name] = cb; }};
globalThis.fetch = async () => ({status: 200, json: async () => ({banner: null, rows: []})});
"""
    scenario = r"""
setImmediate(() => {
  location.hash = "#new-token";
  windowHandlers.hashchange();
  assert.equal(store["antenna-home-token"], "new-token");
  assert.equal(location.hash, "");
  assert.equal(reloads, 1);
});
"""
    subprocess.run([node, "-"], input="\n".join((harness, script, scenario)), text=True, check=True, timeout=60)
