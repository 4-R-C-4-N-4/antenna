"""Cross-layer acceptance and fault probes for the session home."""
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from antenna import home_core
from antenna.home import HomeServer
from antenna.clock import SystemClock
from antenna.config import Config
from antenna.sources import OsEntropySource
from antenna.store import read_log
from antenna.verify import verify_session
from conftest import REALTIME_LATENESS_MS, REALTIME_RATE, make_session
from test_home_http import req
from test_web import Browser, keep_alive


@pytest.fixture
def home(dd):
    h = HomeServer(dd, Config(), SystemClock())
    h.start()
    yield h
    h.request_shutdown()
    assert h.worker.shutdown(timeout=15)
    h.close()


def start(home, dd, *, bits=4, hi=1, lo=1):
    sid = make_session(dd, SystemClock(), OsEntropySource(), hi=hi, lo=lo, baseline=0,
                       hold_bits=bits, rate=REALTIME_RATE, max_lateness_ms=REALTIME_LATENESS_MS)
    code, data = req(home, "POST", f"/api/sessions/{sid}/sit", body={})
    assert code == 200 and "url" in data
    u = urlsplit(data["url"])
    fe = SimpleNamespace(port=u.port, host=u.netloc, origin=f"http://{u.netloc}", token=u.fragment.split("&")[0])
    return sid, Browser(fe)


def idle(home):
    deadline = time.monotonic() + 15
    while home.worker.busy is not None and time.monotonic() < deadline:
        time.sleep(0.03)
    assert home.worker.busy is None


def test_complete_every_slot_over_the_real_handoff(home, dd):
    sid, b = start(home, dd)
    assert b.open_stream() == 200
    b.view("ready")
    alive_stop = threading.Event()
    threading.Thread(target=keep_alive, args=(b, alive_stop), daemon=True).start()
    for slot in range(2):
        b.post("next")
        armed = b.wait(lambda: any(v["phase"] == "armed" and v["count"] == f"{slot+1} / 2" for v in b.views))
        # Browser.wait returns the predicate's value, so use the captured view explicitly.
        armed = [v for v in b.views if v["phase"] == "armed"][-1]
        b.ack(armed)
        b.post("press", "pointer", armed["seq"])
        b.wait(lambda: sum(v["phase"] == "sealed" for v in b.views) > slot)
        sealed = [v for v in b.views if v["phase"] == "sealed"][-1]
        assert sealed["status"] == "sealed", sealed
        b.ack(sealed)
        b.post("release", "pointer", armed["seq"])
    final = b.view("complete")
    b.ack(final)
    alive_stop.set()
    idle(home)
    status, listing = req(home, "GET", "/api/sessions")
    assert status == 200
    row = next(r for r in listing["rows"] if r["id"] == sid)
    assert (row["status"], row["attempted"], row["completed"], row["aborted"]) == ("complete", 2, 2, 0)
    assert verify_session(dd, sid).clean
    b.drop_stream()


def test_quit_actually_during_holding_delivers_final_view(home, dd):
    sid, b = start(home, dd, bits=200)
    b.open_stream()
    b.view("ready")
    b.post("next")
    armed = b.view("armed")
    b.ack(armed)
    b.post("press", "pointer", armed["seq"])
    b.view("holding")  # prove acquisition actually began, not just an armed abort
    assert req(home, "POST", "/api/quit", body={})[0] == 200
    stopped = b.view("stopped")
    assert stopped["word"] == "closed" and stopped["ended"]
    b.ack(stopped)
    assert home.worker.shutdown(timeout=15)
    chk = verify_session(dd, sid)
    assert chk.clean
    abort = next(r for r in chk.public.good_records if r["type"] == "aborted")
    assert abort["reason"] == "window_closed" and abort["n_bits"] > 0
    b.drop_stream()


def test_entropy_failure_sends_fixed_final_view(home, dd, monkeypatch):
    sid, b = start(home, dd, bits=200)
    b.open_stream()
    b.view("ready")
    b.post("next")
    armed = b.view("armed")
    b.ack(armed)
    b.post("press", "pointer", armed["seq"])
    b.view("holding")

    def fail(self, n):
        raise OSError("private device path /secret/entropy")

    monkeypatch.setattr(OsEntropySource, "read_bits", fail)
    stopped = b.view("stopped")
    assert stopped["ended"] and "secret" not in stopped["status"]
    assert "error" in stopped["status"]
    b.ack(stopped)
    idle(home)
    assert req(home, "GET", "/api/sessions")[0] == 200
    assert verify_session(dd, sid).needs
    b.drop_stream()


def test_supervisor_close_error_cannot_strand_reservation(home, dd, monkeypatch):
    import antenna.home as hm

    original = hm.WebFrontEnd.close

    def fail_after_close(fe):
        original(fe)
        raise OSError("close failed")

    monkeypatch.setattr(hm.WebFrontEnd, "close", fail_after_close)
    monkeypatch.setattr(hm, "ATTACH_TIMEOUT_S", 0.05)
    sid, b = start(home, dd)
    try:
        idle(home)
    finally:
        # Contain the red test: don't hang the home fixture if cleanup is broken.
        if home.worker._held is not None:
            home.worker.release(home.worker._held)


def test_unexpected_preflight_error_releases_reservation(home, dd, monkeypatch):
    sid = make_session(dd, SystemClock(), OsEntropySource())

    def boom(sid):
        raise ValueError("preflight failure")

    monkeypatch.setattr(home, "_sit_preflight", boom)
    try:
        assert req(home, "POST", f"/api/sessions/{sid}/sit", body={}) == (500, {"code": "io_error"})
        idle(home)
    finally:
        if home.worker._held is not None:
            home.worker.release(home.worker._held)


def test_quit_waits_for_admitted_operation(home, monkeypatch):
    entered, finish = threading.Event(), threading.Event()

    def slow(dd):
        entered.set()
        assert finish.wait(5)
        return {"banner": None, "rows": []}

    monkeypatch.setattr(home_core, "session_list", slow)
    responses = []
    t = threading.Thread(target=lambda: responses.append(req(home, "GET", "/api/sessions")))
    t.start()
    assert entered.wait(3)
    assert req(home, "POST", "/api/quit", body={})[0] == 200
    assert not home.worker.shutdown(timeout=0.02)
    finish.set()
    t.join(5)
    assert responses == [(200, {"banner": None, "rows": []})]
    assert home.worker.shutdown(timeout=3)


def test_all_api_store_reads_and_writes_run_on_worker(home, dd, monkeypatch):
    import antenna.store as store
    import antenna.verify as verifier
    import antenna.protocol as protocol
    import antenna.recovery as recovery
    import antenna.analysis as analysis

    sid = make_session(dd, SystemClock(), OsEntropySource())
    seen = []
    # Patch each module's imported alias, not just the public definition.
    for mod in (home_core, store, verifier, protocol, recovery, analysis):
        for name in ("read_log", "checkpoint_log_errors", "verify_session", "new_session"):
            original = getattr(mod, name, None)
            if original is None:
                continue
            def wrapped(*a, _fn=original, **kw):
                seen.append(threading.current_thread())
                return _fn(*a, **kw)
            monkeypatch.setattr(mod, name, wrapped)
    original_ids = dd.session_ids
    def ids():
        seen.append(threading.current_thread())
        return original_ids()
    monkeypatch.setattr(dd, "session_ids", ids)
    for method, path, body, expected in [
        ("GET", "/api/sessions", None, 200),
        ("POST", "/api/verify", {"sessions": [sid]}, 200),
        ("POST", f"/api/sessions/{sid}/report", {"peek": False}, 200),
        ("POST", "/api/report", {}, 200),
        ("POST", "/api/plans", {"hi": 1, "lo": 0, "baseline": 0}, 200),
        ("POST", "/api/sessions/unknown/report", {"peek": False}, 404),
        ("POST", f"/api/sessions/{sid}/recover", {}, 409),
    ]:
        seen.clear()
        assert req(home, method, path, body=body)[0] == expected
        assert seen and all(t is home.worker._thread for t in seen), (path, seen)
    r = home.worker.reserve("operation")
    try:
        seen.clear()
        assert req(home, "POST", f"/api/sessions/{sid}/report", body={"peek": False})[0] == 409
        assert seen == []
    finally:
        home.worker.release(r)
    seen.clear()
    assert req(home, "POST", f"/api/sessions/{sid}/report", body={"peek": "bad"})[0] == 400
    assert seen == []


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="SIGKILL is POSIX")
def test_sigkill_after_shown_then_restart_consumes_slot_once(dd, tmp_path):
    import os
    import queue
    import subprocess
    import sys
    from pathlib import Path
    from antenna import home as hm

    # Use an OS-entropy plan (the production controller rejects synthetic plans).
    sid = make_session(dd, SystemClock(), OsEntropySource(), hi=1, lo=1, baseline=0)
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"), PYTHONUNBUFFERED="1")
    command = [sys.executable, "-u", "-m", "antenna", "--data-dir", str(dd.root),
               "--config", "/nonexistent.toml", "home", "--no-browser"]
    def launch():
        proc = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        lines = queue.Queue()
        def reader():
            for line in proc.stdout:
                lines.put(line)
        threading.Thread(target=reader, daemon=True).start()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                line = lines.get(timeout=0.2).strip()
            except queue.Empty:
                if proc.poll() is not None:
                    raise AssertionError(proc.stderr.read())
                continue
            if line.startswith("http://"):
                u = urlsplit(line)
                return proc, SimpleNamespace(port=u.port, host=u.netloc, origin=f"http://{u.netloc}", token=u.fragment)
        proc.kill()
        proc.wait(5)
        raise AssertionError("home failed to print URL")
    def attach(h):
        code, data = req(h, "POST", f"/api/sessions/{sid}/sit", body={})
        assert code == 200
        u = urlsplit(data["url"])
        b = Browser(SimpleNamespace(port=u.port, host=u.netloc, origin=f"http://{u.netloc}", token=u.fragment.split("&")[0]))
        b.open_stream()
        b.view("ready")
        return b
    proc, h = launch()
    try:
        b = attach(h)
        b.post("next")
        b.view("armed")  # `shown` is now durable; no press or terminal record yet.
        proc.kill()
        assert proc.wait(10) != 0
        b.drop_stream()
        proc, h = launch()
        b = attach(h)  # production /sit additive recovery closes the interrupted slot
        chk = verify_session(dd, sid)
        terminals = [r for r in chk.public.good_records if r["type"] in ("hold", "aborted")]
        assert len(terminals) == 1 and terminals[0]["slot"] == 0
        assert terminals[0]["reason"] == "crash"
        assert not chk.errors
        b.post("stop")
        b.ack(b.view("stopped"))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if req(h, "GET", "/api/state")[1]["busy"] is None:
                break
            time.sleep(0.05)
        assert verify_session(dd, sid).clean
        assert req(h, "POST", "/api/quit", body={})[0] == 200
        assert proc.wait(10) == 0
        b.drop_stream()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
