"""CLI regressions that run without listening sockets."""

import os
import signal
import threading
import webbrowser
from types import SimpleNamespace

import pytest

from antenna import analysis, cli, home, home_core, protocol
from antenna.config import Config
from antenna.runner import Runner
from antenna.sources import OsEntropySource
from antenna.store import LockBusy, read_log


@pytest.fixture
def home_server(dd, monkeypatch):
    class Server:
        url = "http://127.0.0.1:8000/#private"
        closed = False

        def __init__(self, *args, **kwargs):
            self.shutdown_requested = threading.Event()
            self.worker = home_core.OpWorker()

        def start(self):
            pass

        def launch_file(self):
            return dd.root / "open.html"

        def request_shutdown(self):
            self.worker.request_shutdown()
            self.shutdown_requested.set()

        def close(self):
            with pytest.raises(LockBusy), dd.lock():
                pass
            assert not self.worker._thread.is_alive()
            self.closed = True

    server = Server()
    monkeypatch.setattr(home, "HomeServer", lambda *a, **kw: server)
    try:
        yield server
    finally:
        if not server.closed:
            server.worker.shutdown(timeout=1)


def test_blocking_browser_does_not_delay_signal_shutdown(dd, home_server, monkeypatch):
    opening = threading.Event()
    release_browser = threading.Event()
    browser_finished = threading.Event()

    def open_browser(_uri):
        opening.set()
        release_browser.wait(3)
        browser_finished.set()

    def wait(_timeout):
        assert opening.wait(1)
        signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(webbrowser, "open", open_browser)
    monkeypatch.setattr(home_server.shutdown_requested, "wait", wait)
    try:
        assert cli.main(["--data-dir", str(dd.root), "home"]) == 0
        assert not browser_finished.is_set()
        assert home_server.closed
    finally:
        release_browser.set()


def test_launch_file_failure_drains_admitted_work_under_lock(dd, home_server, monkeypatch, capsys):
    shutdown_requested = home_server.shutdown_requested.wait

    def launch_file():
        reservation = home_server.worker.reserve("operation")
        assert reservation is not None

        def finish():
            shutdown_requested(2)
            try:
                def write():
                    with pytest.raises(LockBusy), dd.lock():
                        pass
                    (dd.root / "finished").touch()

                home_server.worker.run(reservation, write)
            finally:
                home_server.worker.release(reservation)

        threading.Thread(target=finish, daemon=True).start()
        raise OSError("launch disk full")

    def wait(_timeout):
        home_server.request_shutdown()

    monkeypatch.setattr(home_server, "launch_file", launch_file)
    monkeypatch.setattr(home_server.shutdown_requested, "wait", wait)
    assert cli.main(["--data-dir", str(dd.root), "home"]) == 0
    assert home_server.closed
    assert (dd.root / "finished").exists()
    assert home_server.url in capsys.readouterr().out


def test_publishing_home_url_flushes_before_waiting(dd, home_server, monkeypatch):
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb", buffering=0) as reader, os.fdopen(write_fd, "w") as stdout:
        os.set_blocking(reader.fileno(), False)
        monkeypatch.setattr(cli.sys, "stdout", stdout)

        def wait(_timeout):
            assert home_server.url.encode() in (reader.read(4096) or b"")
            home_server.request_shutdown()

        monkeypatch.setattr(home_server.shutdown_requested, "wait", wait)
        assert cli.main(["--data-dir", str(dd.root), "home", "--no-browser"]) == 0


def test_publication_error_closes_home_before_releasing_lock(dd, home_server, monkeypatch):
    def fail(_msg):
        raise OSError("stdout failed")

    monkeypatch.setattr(cli.ui_term, "info", fail)
    assert cli.main(["--data-dir", str(dd.root), "home", "--no-browser"]) == 3
    assert home_server.closed


def test_start_failure_closes_unstarted_listener(dd, home_server, monkeypatch):
    def fail():
        raise OSError("could not start listener thread")

    monkeypatch.setattr(home_server, "start", fail)
    monkeypatch.setattr(home_server, "server", SimpleNamespace(server_close=home_server.close), raising=False)
    assert cli.main(["--data-dir", str(dd.root), "home", "--no-browser"]) == 3
    assert home_server.closed


def test_run_returns_io_failure_for_entropy_error(dd, clock, monkeypatch):
    sid = protocol.new_session(dd, Config(), clock)
    views = []

    def fail_entropy(self, count):
        raise OSError("private entropy diagnostic")

    def run_term(controller, clock):
        def render(view, **kwargs):
            views.append(view)
            if view.phase == "ready":
                runner.post("next")
            elif view.phase == "armed":
                runner.post("press", "key", view.seq)
            return True

        runner = Runner(controller, clock, render)
        return runner.run()

    monkeypatch.setattr(cli, "_run_term", run_term)
    monkeypatch.setattr(OsEntropySource, "read_bits", fail_entropy)
    assert cli.main(["--data-dir", str(dd.root), "session", "run", sid, "--ui", "term"]) == 3
    assert views[-1].ended
    assert "private entropy diagnostic" not in views[-1].status


def test_analyze_returns_io_failure_for_failed_peek_checkpoint(dd, clock, monkeypatch, capsys):
    sid = protocol.new_session(dd, Config(), clock)

    def fail_checkpoint(*args):
        raise OSError("checkpoint disk full")

    monkeypatch.setattr(analysis, "append_checkpoint", fail_checkpoint)
    assert cli.main(["--data-dir", str(dd.root), "analyze", sid, "--peek"]) == 3
    assert read_log(dd.public_path(sid)).good_records[-1]["type"] == "peek"
    output = capsys.readouterr().out
    assert "io error recording peek" in output
    assert "exploratory" not in output


def test_home_plan_retries_collisions_and_fails_cleanly_when_exhausted(dd, clock, monkeypatch):
    stamps = iter(("aaaa", "aaaa", "bbbb", "cccc"))
    token_hex = protocol.secrets.token_hex
    monkeypatch.setattr(protocol.secrets, "token_hex", lambda size: next(stamps) if size == 2 else token_hex(size))

    def plan():
        with dd.lock():
            return home_core.plan_new(dd, Config(), {}, clock)

    first = plan()["id"]
    original = (dd.public_path(first).read_bytes(), dd.vault_path(first).read_bytes())
    orphan = dd.vault_path(first.removesuffix("aaaa") + "bbbb")
    orphan.write_bytes(b"unpublished vault data")
    second = plan()["id"]
    assert first.endswith("-aaaa") and second.endswith("-cccc")
    checkpoints = dd.checkpoints_path.read_bytes()
    draws = []

    def repeated_suffix(size):
        assert size == 2 and len(draws) < 32
        draws.append(size)
        return "aaaa"

    monkeypatch.setattr(protocol.secrets, "token_hex", repeated_suffix)
    status = home._status_for(result := plan())
    assert status == 500
    assert result == {"ok": False, "code": "io_error", "text": home_core.CODE_TEXT["io_error"]}
    assert len(draws) > 1
    assert original == (dd.public_path(first).read_bytes(), dd.vault_path(first).read_bytes())
    assert orphan.read_bytes() == b"unpublished vault data"
    assert checkpoints == dd.checkpoints_path.read_bytes()
    assert set(dd.session_ids()) == {first, second}
