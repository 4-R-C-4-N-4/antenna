"""Session home HTTP server (spec section 22). Builds on home_core and web.

One HomeServer per data directory: its own 256-bit token, a bounded loopback
HTTP server, and the single OpWorker that does all store/engine work. HTTP
handlers only authenticate, validate the bounded body and reserve/wait;
session-id existence is checked (read-only directory listing) before any
reservation or path is built.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from importlib import resources
from pathlib import Path
from urllib.parse import urlsplit

from antenna import home_core
from antenna.home_core import CODE_TEXT, OpWorker, _all_ids
from antenna.runner import Runner
from antenna.store import DataDir
from antenna.verify import checkpoint_log_errors
from antenna.web import CSP, LIVENESS_S, MAX_HANDLERS, WebFrontEnd, _BoundedServer

MAX_BODY = 16 * 1024
ATTACH_TIMEOUT_S = 60.0
VERSION = "1"


def _home_page_bytes() -> bytes:
    return resources.files("antenna").joinpath("web/home.html").read_bytes()


class HomeServer:
    def __init__(self, dd: DataDir, cfg, clock, port: int = 0):
        self.dd = dd
        self.cfg = cfg
        self.clock = clock
        self.token = secrets.token_urlsafe(32)
        self.page = _home_page_bytes()
        self.worker = OpWorker()
        self.shutdown_requested = threading.Event()
        self._sit_lock = threading.Lock()
        self._active = None  # (reservation, fe, runner, cancel_event) while a sitting exists
        self.server = _BoundedServer(("127.0.0.1", port), self._handler_class())
        self.port = self.server.server_address[1]
        self.host = f"127.0.0.1:{self.port}"
        self.origin = f"http://{self.host}"
        self._thread = threading.Thread(target=self.server.serve_forever, name="antenna-home", daemon=True)
        self._launch_dir: str | None = None

    @property
    def url(self) -> str:
        return f"{self.origin}/#{self.token}"

    def start(self) -> None:
        self._thread.start()

    def launch_file(self) -> Path:
        self._launch_dir = tempfile.mkdtemp(prefix="antenna-home-")
        path = Path(self._launch_dir) / "open.html"
        html = (
            '<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
            f"<script>location.replace({json.dumps(self.url)})</script>"
        )
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(html)
        return path

    def _remove_launch_file(self) -> None:
        if self._launch_dir:
            try:
                (Path(self._launch_dir) / "open.html").unlink(missing_ok=True)
                os.rmdir(self._launch_dir)
            except OSError:
                pass
            self._launch_dir = None

    # -- shutdown (22.1/22.2) --------------------------------------------

    def request_shutdown(self) -> None:
        if self.shutdown_requested.is_set():
            return
        self.shutdown_requested.set()
        self.worker.request_shutdown()
        with self._sit_lock:
            active = self._active
        if active is not None:
            _res, _fe, runner, _cancel = active
            if runner is not None:
                runner.interrupted = True

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._remove_launch_file()

    # -- /sit (22.6) -------------------------------------------------------

    def _sit_preflight(self, sid: str):
        """Runs entirely on the worker thread."""
        from antenna import cli

        status, chk = home_core._classify_safe(self.dd, sid)
        banner_active = bool(checkpoint_log_errors(self.dd))
        plan, settings = {}, {}
        if chk is not None and status not in ("missing", "torn", "failed"):
            recs = chk.public.good_records
            plan = recs[0]
            settings = plan["settings"]
        elig = home_core._eligibility(status, plan, settings, banner_active)
        if not elig["can_start"]:
            return "not_eligible", None
        code, payload = cli.session_preflight(self.dd, sid, self.clock, ui="web")
        if code == "complete":
            return "complete", None
        if code != "ok":
            return "not_eligible", None
        controller, _recovered = payload
        try:
            fe = WebFrontEnd(port=0)
        except OSError:
            return "bind_failed", None
        runner = Runner(controller, self.clock, fe.render, liveness_s=LIVENESS_S)
        fe.attach(runner)
        fe.start()
        return "ok", (fe, runner)

    def _start_sit(self, sid: str, reservation) -> tuple[int, dict]:
        try:
            code, payload = self.worker.run(reservation, self._sit_preflight, sid)
        except RuntimeError:
            self.worker.release(reservation)
            return 409, {"code": "shutting_down", "text": CODE_TEXT.get("refused", "")}
        except OSError:
            self.worker.release(reservation)
            return 500, {"code": "io_error"}
        if code == "complete":
            self.worker.release(reservation)
            return 200, {"ok": True, "code": "complete"}
        if code == "not_eligible":
            self.worker.release(reservation)
            return 409, {"code": "not_eligible", "text": CODE_TEXT["not_eligible"]}
        if code == "bind_failed":
            self.worker.release(reservation)
            return 500, {"code": "bind_failed"}
        fe, runner = payload
        cancel = threading.Event()
        with self._sit_lock:
            self._active = (reservation, fe, runner, cancel)
        if self.shutdown_requested.is_set():
            runner.interrupted = True
            fe.close()
            with self._sit_lock:
                self._active = None
            self.worker.release(reservation)
            return 409, {"code": "shutting_down", "text": CODE_TEXT.get("refused", "")}
        threading.Thread(target=self._supervise_sit, args=(reservation, fe, runner, cancel), daemon=True).start()
        url = f"{fe.origin}/#{fe.token}&home={self.port}"
        return 200, {"ok": True, "url": url}

    def _supervise_sit(self, reservation, fe: WebFrontEnd, runner: Runner, cancel) -> None:
        deadline = time.monotonic() + ATTACH_TIMEOUT_S
        attached = False
        while time.monotonic() < deadline:
            if fe.connected.wait(0.2):
                attached = True
                break
            if cancel.is_set() or self.shutdown_requested.is_set():
                break
        if self.shutdown_requested.is_set():
            runner.interrupted = True
            attached = False
        if attached:
            try:
                self.worker.run(reservation, runner.run)
            except Exception:
                pass
        fe.close()
        with self._sit_lock:
            self._active = None
        self.worker.release(reservation)

    # -- generic reserve/run helper --------------------------------------

    def _reserved(self, fn, *args, **kwargs):
        reservation = self.worker.reserve("operation")
        if reservation is None:
            busy = self.worker.busy
            code = "shutting_down" if busy == "shutting_down" else "busy"
            return 409, {"code": code}
        try:
            result = self.worker.run(reservation, fn, *args, **kwargs)
            return 200, result
        except OSError:
            return 500, {"code": "io_error"}
        finally:
            self.worker.release(reservation)

    # -- HTTP handler ------------------------------------------------------

    def _handler_class(self):
        hs = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "antenna"
            sys_version = ""
            timeout = 5.0

            def log_message(self, format, *args) -> None:  # noqa: A002 - never log
                pass

            def _send(self, code: int, obj=None, extra: dict | None = None):
                body = b"" if obj is None else json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                if obj is not None:
                    self.send_header("Content-Type", "application/json")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _host_ok(self) -> bool:
                values = self.headers.get_all("Host") or []
                return len(values) == 1 and values[0] == hs.host

            def _token_ok(self) -> bool:
                values = self.headers.get_all("X-Antenna-Token") or []
                return len(values) == 1 and hmac.compare_digest(values[0].encode(), hs.token.encode())

            def _origin_ok(self) -> bool:
                values = self.headers.get_all("Origin") or []
                return len(values) == 1 and values[0] not in (None, "null") and values[0] == hs.origin

            def do_GET(self) -> None:
                if not self._host_ok():
                    return self._send(403)
                path = urlsplit(self.path).path
                if path == "/":
                    return self._send_page()
                if not path.startswith("/api/"):
                    return self._send(404)
                if not self._token_ok():
                    return self._send(403)
                if path == "/api/state":
                    return self._send(200, hs._state())
                if path == "/api/sessions":
                    return self._dispatch(self._op_sessions)
                return self._send(404)

            def _send_page(self):
                self.send_response(200)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Security-Policy", CSP)
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", str(len(hs.page)))
                self.end_headers()
                self.wfile.write(hs.page)

            def do_OPTIONS(self) -> None:
                self._send(405)

            do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS

            def do_POST(self) -> None:
                if not self._host_ok():
                    return self._send(403)
                path = urlsplit(self.path).path
                if not path.startswith("/api/"):
                    return self._send(404)
                if not self._token_ok():
                    return self._send(403)
                if not self._origin_ok():
                    return self._send(403)
                if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                    return self._send(415)
                lengths = self.headers.get_all("Content-Length") or []
                if len(lengths) != 1:
                    return self._send(400)
                try:
                    length = int(lengths[0])
                except ValueError:
                    return self._send(400)
                if length < 0 or length > MAX_BODY:
                    return self._send(413)
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    return self._send(400)
                if not isinstance(body, dict):
                    return self._send(400)
                self._route_post(path, body)

            def _sid_from(self, parts: list[str]) -> str | None:
                sid = parts[3]
                if "/" in sid or sid in ("..", "."):
                    return None
                if sid not in _all_ids(hs.dd):
                    return None
                return sid

            def _route_post(self, path: str, body: dict) -> None:
                parts = path.split("/")
                if path == "/api/plans":
                    return self._op_plans(body)
                if path == "/api/report":
                    if body:
                        return self._send(400)
                    return self._dispatch(self._op_report_pooled)
                if path == "/api/verify":
                    return self._op_verify(body)
                if path == "/api/repair-checkpoints":
                    if body:
                        return self._send(400)
                    return self._dispatch(lambda: home_core.repair_checkpoints(hs.dd))
                if path == "/api/quit":
                    if body:
                        return self._send(400)
                    hs.request_shutdown()
                    return self._send(200, {"ok": True})
                if len(parts) == 5 and parts[1] == "api" and parts[2] == "sessions" and parts[4] in (
                    "sit", "report", "repair", "recover",
                ):
                    sid = self._sid_from(parts)
                    if sid is None:
                        return self._send(404)
                    action = parts[4]
                    if action == "sit":
                        if body:
                            return self._send(400)
                        return self._op_sit(sid)
                    if action == "report":
                        return self._op_report_one(sid, body)
                    if action == "repair":
                        if body:
                            return self._send(400)
                        return self._dispatch(home_core.repair, hs.dd, sid, hs.clock)
                    if action == "recover":
                        if body:
                            return self._send(400)
                        return self._dispatch(home_core.recover, hs.dd, sid, hs.clock)
                return self._send(404)

            # -- dispatch helper: reserve on this request, run on worker --

            def _dispatch(self, fn, *args, **kwargs):
                status, result = hs._reserved(fn, *args, **kwargs)
                self._send(status, result)

            def _op_sessions(self):
                return home_core.session_list(hs.dd)

            def _op_report_pooled(self):
                return home_core.report_pooled(hs.dd, hs.clock)

            def _op_plans(self, body: dict) -> None:
                allowed = {"hi", "lo", "baseline", "hold_bits", "rate", "max_lateness_ms", "feedback"}
                if not set(body) <= allowed:
                    return self._send(400, {"code": "bad_request", "text": "unknown key"})
                return self._dispatch(home_core.plan_new, hs.dd, hs.cfg, body, hs.clock)

            def _op_verify(self, body: dict) -> None:
                if set(body) - {"sessions"}:
                    return self._send(400, {"code": "bad_request"})
                ids = body.get("sessions", [])
                if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                    return self._send(400, {"code": "bad_request"})
                all_ids = set(_all_ids(hs.dd))
                for i in ids:
                    if i not in all_ids:
                        return self._send(404)
                return self._dispatch(home_core.verify, hs.dd, ids)

            def _op_report_one(self, sid: str, body: dict) -> None:
                if set(body) - {"peek", "confirm"}:
                    return self._send(400, {"code": "bad_request"})
                if "peek" not in body:
                    return self._send(400, {"code": "bad_request"})
                peek = body.get("peek")
                confirm = body.get("confirm")
                return self._dispatch(home_core.report_one, hs.dd, sid, peek, confirm, hs.clock)

            def _op_sit(self, sid: str) -> None:
                reservation = hs.worker.reserve("sitting")
                if reservation is None:
                    busy = hs.worker.busy
                    code = "shutting_down" if busy == "shutting_down" else "busy"
                    return self._send(409, {"code": code})
                status, result = hs._start_sit(sid, reservation)
                self._send(status, result)

        return Handler

    def _state(self) -> dict:
        return {
            "data_dir": str(self.dd.root.resolve()),
            "version": VERSION,
            "busy": self.worker.busy,
        }
