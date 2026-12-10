import http.client
import json
import re
import threading
import time

import pytest

from antenna.clock import SystemClock
from antenna.runner import Runner
from antenna.store import read_log
from antenna.web import WebFrontEnd, page_bytes
from conftest import REALTIME_LATENESS_MS, REALTIME_RATE, DeterministicSource, controller, make_session


class Browser:
    """A minimal stand-in for the page: one event stream plus numbered controls."""

    def __init__(self, fe: WebFrontEnd, token: str | None = None):
        self.fe = fe
        self.token = fe.token if token is None else token
        self.views: list[dict] = []
        self.client = None
        self.n = 0
        self.cv = threading.Condition()
        self.stream_conn = None
        self.status = None
        self.lock = threading.Lock()  # like the page: one control at a time, in order

    def open_stream(self, wait=True):
        import socket

        sock = socket.create_connection(("127.0.0.1", self.fe.port), timeout=10)
        req = (
            f"GET /events HTTP/1.1\r\nHost: {self.fe.host}\r\nX-Antenna-Token: {self.token}\r\n\r\n"
        ).encode()
        sock.sendall(req)
        f = sock.makefile("rb")
        status = int(f.readline().split()[1])
        while f.readline() not in (b"\r\n", b""):
            pass
        self.status = status
        if status != 200:
            sock.close()
            return status
        self.stream_sock = sock
        threading.Thread(target=self._read, args=(f,), daemon=True).start()
        if wait:
            self.wait(lambda: self.client is not None)
        return 200

    def _read(self, resp):
        event, data = "message", ""
        try:
            for raw in resp:
                line = raw.decode().rstrip("\n")
                if line == "":
                    if data:
                        msg = json.loads(data)
                        with self.cv:
                            if event == "hello":
                                self.client = msg["client"]
                            else:
                                self.views.append(msg)
                            self.cv.notify_all()
                    event, data = "message", ""
                elif line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    data += line[6:]
        except Exception:
            pass

    def drop_stream(self):
        import socket

        try:
            self.stream_sock.shutdown(socket.SHUT_RDWR)
        except OSError as exc:
            import errno

            if exc.errno != errno.ENOTCONN:  # macOS reports this after the server closes its stream
                raise
        finally:
            self.stream_sock.close()

    def wait(self, pred, timeout=5.0):
        end = time.monotonic() + timeout
        with self.cv:
            while not pred():
                left = end - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"timeout; views {[v['phase'] for v in self.views]}")
                self.cv.wait(left)

    def view(self, phase, after=0):
        self.wait(lambda: any(v["phase"] == phase and v["seq"] > after for v in self.views))
        return [v for v in self.views if v["phase"] == phase and v["seq"] > after][-1]

    def post(self, kind, inp=None, seq=0, *, n=None, headers=None, body=None):
        with self.lock:
            return self._post(kind, inp, seq, n=n, headers=headers, body=body)

    def _post(self, kind, inp, seq, *, n, headers, body):
        if n is None:
            self.n += 1
            n = self.n
        h = {
            "Host": self.fe.host,
            "Origin": self.fe.origin,
            "Content-Type": "application/json",
            "X-Antenna-Token": self.token,
            "X-Antenna-Client": self.client or "",
        }
        h.update(headers or {})
        h = {k: v for k, v in h.items() if v is not None}
        conn = http.client.HTTPConnection("127.0.0.1", self.fe.port, timeout=5)
        payload = body if body is not None else json.dumps({"n": n, "kind": kind, "input": inp, "seq": seq})
        conn.request("POST", "/input", body=payload, headers=h)
        r = conn.getresponse()
        r.read()
        conn.close()
        return r.status

    def ack(self, view):
        return self.post("rendered", None, view["seq"])


# Tests that hold without heartbeats need the hold to finish inside the
# liveness window; scale it with the (platform-dependent) test bit rate.
DEFAULT_LIVENESS = 0.6 * 20 / REALTIME_RATE


@pytest.fixture
def web(dd):
    started = []

    def make(feedback="none", hi=1, lo=1, baseline=0, hold_bits=4, liveness=DEFAULT_LIVENESS, start=True):
        clock = SystemClock()
        src = DeterministicSource(5)
        sid = make_session(dd, clock, src, hi=hi, lo=lo, baseline=baseline, hold_bits=hold_bits, feedback=feedback,
                           rate=REALTIME_RATE, max_lateness_ms=REALTIME_LATENESS_MS)
        c = controller(dd, sid, src, clock)
        fe = WebFrontEnd()
        r = Runner(c, clock, fe.render, liveness_s=liveness)
        fe.attach(r)
        fe.start()
        t = threading.Thread(target=r.run, daemon=True)
        if start:
            t.start()
        started.append((fe, t))
        return sid, fe, r, t

    yield make
    for fe, t in started:
        t.join(5)
        try:
            fe.close()
        except Exception:
            pass


def records(dd, sid, rtype):
    return [x for x in read_log(dd.public_path(sid)).good_records if x["type"] == rtype]


def keep_alive(b, stop):
    while not stop.is_set():
        try:
            b.post("alive")
        except OSError:
            return
        time.sleep(0.1)


def test_page_is_served_with_strict_headers(web):
    sid, fe, r, t = web()
    conn = http.client.HTTPConnection("127.0.0.1", fe.port, timeout=5)
    conn.request("GET", "/")
    resp = conn.getresponse()
    body = resp.read()
    assert resp.status == 200 and b"antenna" in body
    assert "frame-ancestors 'none'" in resp.getheader("Content-Security-Policy")
    assert resp.getheader("X-Frame-Options") == "DENY"
    conn = http.client.HTTPConnection("127.0.0.1", fe.port, timeout=5)
    conn.request("GET", "/", headers={"Host": "evil.example:80"})
    assert conn.getresponse().status == 403
    conn = http.client.HTTPConnection("127.0.0.1", fe.port, timeout=5)
    conn.request("GET", "/", headers={"Host": f"localhost:{fe.port}"})
    assert conn.getresponse().status == 403  # one canonical host
    b = Browser(fe)
    b.open_stream()
    b.post("stop")


def test_page_makes_no_external_requests():
    html = page_bytes().decode()
    assert not re.search(r"(src|href)\s*=", html)
    assert not re.search(r"https?://", html)
    assert "EventSource" not in html  # the stream token travels in a header, not a URL


def test_stream_needs_token_and_is_single(web, dd):
    sid, fe, r, t = web()
    assert Browser(fe, token="wrong").open_stream(wait=False) == 403
    b = Browser(fe)
    assert b.open_stream() == 200
    assert Browser(fe).open_stream(wait=False) == 409
    b.post("stop")
    t.join(5)
    assert r.end_reason == "user_stop"


def test_post_checks(web, dd):
    sid, fe, r, t = web()
    b = Browser(fe)
    pre = Browser(fe)
    pre.client = None
    assert pre.post("next", n=1) == 409  # no stream attached yet
    b.open_stream()
    b.view("ready")
    assert b.post("next", headers={"Origin": None}, n=1) == 403
    assert b.post("next", headers={"Origin": "null"}, n=1) == 403
    assert b.post("next", headers={"Origin": "http://evil.example"}, n=1) == 403
    assert b.post("next", headers={"Host": "evil.example"}, n=1) == 403
    assert b.post("next", headers={"X-Antenna-Token": "x"}, n=1) == 403
    assert b.post("next", headers={"X-Antenna-Client": "x"}, n=1) == 409
    assert b.post("next", headers={"Content-Type": "text/plain"}, n=1) == 415
    assert b.post("press", "mouse", n=1) == 400
    assert b.post("x", body="[1]", n=1) == 404
    assert not records(dd, sid, "shown")  # nothing above reached the runner
    assert b.post("stop") == 204
    t.join(5)
    assert r.end_reason == "user_stop"


def test_full_sitting_over_http(web, dd):
    sid, fe, r, t = web(hi=1, lo=1)
    b = Browser(fe)
    b.open_stream()
    stop = threading.Event()
    threading.Thread(target=keep_alive, args=(b, stop), daemon=True).start()
    after = b.view("ready")["seq"]
    for _ in range(2):
        b.post("next")
        armed = b.view("armed", after)
        b.ack(armed)
        b.post("press", "pointer", armed["seq"])
        sealed = b.view("sealed", armed["seq"])
        b.ack(sealed)
        b.post("release", "pointer", armed["seq"])
        after = sealed["seq"]
    t.join(5)
    stop.set()
    assert r.end_reason == "complete"
    holds = records(dd, sid, "hold")
    assert len(holds) == 2 and all(h["ui"] == "web" and h["input"] == "pointer" for h in holds)
    assert b.views[-1]["ended"]


def test_gap_in_control_numbers_ends_the_sitting(web, dd):
    sid, fe, r, t = web()
    b = Browser(fe)
    b.open_stream()
    b.view("ready")
    b.post("next")
    armed = b.view("armed")
    b.n += 1  # a control went missing
    assert b.post("press", "pointer", armed["seq"]) == 409
    t.join(5)
    assert r.end_reason == "window_closed"
    assert records(dd, sid, "aborted")[0]["reason"] == "window_closed"


def test_press_requires_the_current_painted_cue(web, dd):
    sid, fe, r, t = web(hi=1, lo=0)
    b = Browser(fe)
    b.open_stream()
    b.view("ready")
    b.post("next")
    armed = b.view("armed")
    b.post("press", "pointer", armed["seq"])
    b.post("release", "pointer", armed["seq"])
    b.ack(armed)
    b.post("press", "pointer", armed["seq"] + 1)
    b.post("release", "pointer", armed["seq"])
    b.post("press", "pointer", armed["seq"])
    sealed = b.view("sealed")
    assert sealed["status"] == "sealed"
    b.ack(sealed)
    t.join(5)
    assert r.end_reason == "complete"
    assert len(records(dd, sid, "hold")) == 1
    assert not records(dd, sid, "aborted")


def test_stream_failing_while_sending_headers_ends_the_sitting(web, dd, monkeypatch):
    import http.server

    real = http.server.BaseHTTPRequestHandler.end_headers

    def failing(self):
        if self.path.startswith("/events"):
            raise ConnectionResetError("tab closed during attach")
        return real(self)

    monkeypatch.setattr(http.server.BaseHTTPRequestHandler, "end_headers", failing)
    sid, fe, r, t = web()
    b = Browser(fe)
    try:
        b.open_stream(wait=False)
    except (OSError, IndexError, ValueError):
        pass  # the server dropped the connection mid-response
    t.join(5)
    assert not t.is_alive() and r.end_reason == "window_closed"
    assert records(dd, sid, "sitting_end")[-1]["reason"] == "window_closed"


def test_dropped_stream_during_a_hold_aborts(web, dd):
    sid, fe, r, t = web(hold_bits=200)
    b = Browser(fe)
    b.open_stream()
    stop = threading.Event()
    threading.Thread(target=keep_alive, args=(b, stop), daemon=True).start()
    b.view("ready")
    b.post("next")
    armed = b.view("armed")
    b.ack(armed)
    b.post("press", "pointer", armed["seq"])
    b.view("holding")
    stop.set()
    b.drop_stream()
    t.join(5)
    assert r.end_reason == "window_closed"
    ab = records(dd, sid, "aborted")[0]
    assert ab["reason"] == "window_closed" and 0 < ab["n_bits"] < 200


def test_lost_release_is_caught_by_liveness(web, dd):
    sid, fe, r, t = web(hold_bits=200, liveness=0.3)
    b = Browser(fe)
    b.open_stream()
    b.view("ready")
    b.post("next")
    armed = b.view("armed")
    b.ack(armed)
    b.post("press", "pointer", armed["seq"])  # then silence: the release never arrives
    t.join(5)
    assert r.end_reason == "window_closed"
    assert records(dd, sid, "aborted")[0]["reason"] == "window_closed"


@pytest.mark.parametrize("ack", [True, False])
def test_delayed_feedback_is_audited_before_delivery(web, dd, ack):
    sid, fe, r, t = web(hi=1, lo=0, feedback="delayed", liveness=None)
    b = Browser(fe)
    b.open_stream()
    b.view("ready")
    b.post("next")
    armed = b.view("armed")
    b.ack(armed)
    b.post("press", "pointer", armed["seq"])
    sealed = b.view("sealed")
    assert "matches" in sealed["status"]
    assert len(records(dd, sid, "reveal")) == 1
    if ack:
        b.ack(sealed)
    t.join(6)
    assert r.end_reason == "complete"
    assert len(records(dd, sid, "reveal")) == 1
