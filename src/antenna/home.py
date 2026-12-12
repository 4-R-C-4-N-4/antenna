"""Session home HTTP server (spec section 22). Builds on home_core and web.

One HomeServer per data directory: its own 256-bit token, a bounded loopback
HTTP server, and the single OpWorker that does all store/engine work. HTTP
handlers only authenticate, validate the bounded body and reserve/wait;
session IDs are resolved on the worker before building any session paths.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import tempfile
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler
from importlib import resources
from pathlib import Path
from urllib.parse import urlsplit

from antenna import home_core
from antenna.config import ConfigError
from antenna.home_core import CODE_TEXT, OpWorker, _all_ids
from antenna.runner import Runner
from antenna.store import DataDir
from antenna.verify import checkpoint_log_errors
from antenna.web import CSP, LIVENESS_S, REQUEST_TIMEOUT_S, WebFrontEnd, _BoundedServer

MAX_BODY = 16 * 1024
ATTACH_TIMEOUT_S = 60.0
VERSION = "1"

# Section 22.4: bad requests -> 400, ineligibility/checkpoint-damage blocks
# -> 409, operation-wide I/O failures -> 500. Verification failures and
# recovery refusals (ok: false with a code like refused/torn/failed/
# chain_broken, coming from verify) are left at 200.
_STATUS_FOR_CODE = {
    "bad_request": 400,
    "not_eligible": 409,
    "checkpoints_damaged": 409,
    "io_error": 500,
}


def _status_for(result) -> int:
    code = result.get("code") if isinstance(result, dict) else None
    return _STATUS_FOR_CODE.get(code, 200)


def _home_page_bytes() -> bytes:
    return resources.files("antenna").joinpath("web/home.html").read_bytes()


# Section 3: the receiver demo is self-contained and gets no network access
# of its own, so its CSP tightens Home's connect-src to 'none'.
RECEIVER_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "connect-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def _receiver_page_bytes() -> bytes:
    """Read the packaged receiver demo page lazily, on every request.

    Never cached at ``HomeServer`` construction: the page is a separate
    worker's deliverable, so Home must start and serve its other routes
    even on a build where ``web/receiver.html`` does not exist yet.
    """
    return resources.files("antenna").joinpath("web/receiver.html").read_bytes()


class HomeServer:
    def __init__(self, dd: DataDir, cfg, clock, port: int = 0):
        self.dd = dd
        self.cfg = cfg
        self.clock = clock
        # Resolved once: /api/state never touches the filesystem (section 24.1).
        self.data_dir_text = str(dd.root.resolve())
        self.token = secrets.token_urlsafe(32)
        self.page = _home_page_bytes()
        self.worker = OpWorker()
        self.shutdown_requested = threading.Event()
        self._responses = threading.Condition()
        self._pending_responses = 0
        self._closing = False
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
        # The caller drains the worker first. A handler may still owe its
        # response after the worker reservation or quit operation completes.
        with self._responses:
            self._closing = True
        if self._thread.ident is not None:
            self.server.shutdown()
        self.server.server_close()
        with self._responses:
            self._responses.wait_for(lambda: self._pending_responses == 0, timeout=REQUEST_TIMEOUT_S)
        self._remove_launch_file()

    # -- /sit (22.6) -------------------------------------------------------

    def _sit_preflight(self, sid: str):
        """Runs entirely on the worker thread."""
        from antenna import cli

        if sid not in home_core._all_ids(self.dd):
            return "missing", None
        status, chk = home_core._classify(self.dd, sid)
        banner_active = bool(checkpoint_log_errors(self.dd))
        plan, settings = {}, {}
        if status not in ("missing", "torn", "failed"):
            recs = chk.public.good_records
            plan = recs[0]
            settings = plan["settings"]
        elig = home_core._eligibility(status, plan, settings, banner_active)
        if not elig["can_start"]:
            return "not_eligible", None
        code, payload, _recovered_actions = cli.session_preflight(self.dd, sid, self.clock, ui="web")
        if code == "complete":
            return "complete", None
        if code != "ok":
            return "not_eligible", None
        controller, _recovered = payload
        try:
            fe = WebFrontEnd(port=0)
        except OSError:
            return "bind_failed", None
        try:
            runner = Runner(controller, self.clock, fe.render, liveness_s=LIVENESS_S)
            fe.attach(runner)
            fe.start()
            return "ok", (fe, runner)
        except Exception:
            # serve_forever may not have started: shutdown() would deadlock.
            fe.server.server_close()
            raise

    def _train_preflight(self, _sid=None):
        """Train (section 24.1): no session id, recovery or checkpoint step.
        Runs on the worker thread; the training log is created by the runner
        only after the page attaches."""
        from antenna.sources import OsEntropySource
        from antenna.training import TrainingController, TrainingRunner

        if checkpoint_log_errors(self.dd):
            return "not_eligible", None
        controller = TrainingController(
            self.dd,
            OsEntropySource(),
            self.clock,
            bits_per_second=self.cfg.bits_per_second,
            max_lateness_ms=self.cfg.max_lateness_ms,
            input_modes=self.cfg.input_modes,
        )
        try:
            fe = WebFrontEnd(port=0, training=True)
        except OSError:
            return "bind_failed", None
        try:
            runner = TrainingRunner(controller, self.clock, fe.render, liveness_s=LIVENESS_S)
            fe.attach(runner)
            fe.start()
            return "ok", (fe, runner)
        except Exception:
            fe.server.server_close()
            raise

    def _dispose_sit(self, reservation, fe=None) -> None:
        """Release ownership even when the listener's close operation fails."""
        try:
            if fe is not None:
                try:
                    fe.close()
                except Exception:
                    # Retry the individual cleanup steps without losing the reservation.
                    try:
                        fe.server.shutdown()
                    finally:
                        fe.server.server_close()
        finally:
            with self._sit_lock:
                self._active = None
            self.worker.release(reservation)

    def _start_sit(self, sid: str | None, reservation, *, train: bool = False) -> tuple[int, dict]:
        fe = None
        handed_off = False
        try:
            preflight = self._train_preflight if train else self._sit_preflight
            code, payload = self.worker.run(reservation, preflight, sid)
            if code == "missing":
                return 404, None
            if code == "complete":
                return 200, {"ok": True, "code": "complete"}
            if code == "not_eligible":
                return 409, {"code": "not_eligible", "text": CODE_TEXT["not_eligible"]}
            if code == "bind_failed":
                return 500, {"code": "bind_failed"}
            fe, runner = payload
            cancel = threading.Event()
            with self._sit_lock:
                self._active = (reservation, fe, runner, cancel)
            if self.shutdown_requested.is_set():
                return 409, {"code": "shutting_down"}
            threading.Thread(target=self._supervise_sit, args=(reservation, fe, runner, cancel), daemon=True).start()
            handed_off = True
            return 200, {"ok": True, "url": f"{fe.origin}/#{fe.token}&home={self.port}"}
        except Exception:
            return 500, {"code": "io_error"}
        finally:
            if not handed_off:
                self._dispose_sit(reservation, fe)

    def _supervise_sit(self, reservation, fe: WebFrontEnd, runner: Runner, cancel) -> None:
        try:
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
                self.worker.run(reservation, runner.run)
        finally:
            self._dispose_sit(reservation, fe)

    # -- generic reserve/run helper --------------------------------------

    def _reserved(self, fn, *args, **kwargs):
        reservation = self.worker.reserve("operation")
        if reservation is None:
            busy = self.worker.busy
            code = "shutting_down" if busy == "shutting_down" else "busy"
            return 409, {"code": code}
        try:
            result = self.worker.run(reservation, fn, *args, **kwargs)
            return _status_for(result), result
        except OSError:
            return 500, {"code": "io_error"}
        finally:
            self.worker.release(reservation)

    def _run_checked(self, kind: str, check_fn, action_fn):
        """Reserve ``kind``; on the worker, run ``check_fn()`` first (e.g. to
        resolve a session id against the real directory listing) and only
        then ``action_fn()``. Nothing session-specific is read or checked on
        the HTTP thread (section 22.2/22.4): a busy or malformed request
        never touches the store. Returns (status, result); 404 when
        ``check_fn()`` is falsy.
        """
        reservation = self.worker.reserve(kind)
        if reservation is None:
            busy = self.worker.busy
            code = "shutting_down" if busy == "shutting_down" else "busy"
            return 409, {"code": code}

        def task():
            if not check_fn():
                return "missing", None
            return "ok", action_fn()

        try:
            outcome, result = self.worker.run(reservation, task)
        except OSError:
            return 500, {"code": "io_error"}
        finally:
            self.worker.release(reservation)
        if outcome == "missing":
            return 404, None
        return _status_for(result), result

    # -- HTTP handler ------------------------------------------------------

    def _handler_class(self):
        hs = self

        def track_response(handle):
            def tracked(handler):
                with hs._responses:
                    if hs._closing:
                        handler.close_connection = True
                        return
                    hs._pending_responses += 1
                try:
                    handle(handler)
                finally:
                    with hs._responses:
                        hs._pending_responses -= 1
                        hs._responses.notify_all()

            return tracked

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "antenna"
            sys_version = ""
            timeout = REQUEST_TIMEOUT_S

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

            def _reject_unread(self, code: int):
                self.close_connection = True
                self._send(code, extra={"Connection": "close"})

            @track_response
            def do_GET(self) -> None:
                if not self._host_ok():
                    return self._reject_unread(403)
                path = urlsplit(self.path).path
                if path.startswith("/api/") and not self._token_ok():
                    return self._reject_unread(403)
                lengths = [v.strip(" \t") for v in self.headers.get_all("Content-Length", [])]
                empty_body = not lengths or (len(lengths) == 1 and lengths[0] and not lengths[0].strip("0"))
                if "Transfer-Encoding" in self.headers or not empty_body:
                    return self._reject_unread(400)
                if path == "/":
                    return self._send_page()
                if path == "/receiver":
                    return self._send_receiver()
                if path == "/api/state":
                    try:
                        state = hs._state()
                    except OSError:
                        return self._send(500, {"code": "io_error"})
                    return self._send(200, state)
                if path == "/api/sessions":
                    return self._dispatch(self._op_sessions)
                if path == "/api/progress":
                    return self._dispatch(lambda: home_core.progress_report(hs.dd))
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

            def _send_receiver(self):
                # Section 3: token-free static GET, outside worker dispatch
                # and session reservation -- Host and empty-body checks
                # already ran above, same as for "/". Read lazily so a
                # missing packaged page (a separate worker's deliverable)
                # never prevents Home itself from starting or serving.
                try:
                    page = _receiver_page_bytes()
                except FileNotFoundError:
                    return self._send(404)
                self.send_response(200)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Security-Policy", RECEIVER_CSP)
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            @track_response
            def do_OPTIONS(self) -> None:
                self._reject_unread(405)

            do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS

            def handle_expect_100(self) -> bool:
                # Defer the interim response until authentication and framing checks.
                return True

            @track_response
            def do_POST(self) -> None:
                if not self._host_ok():
                    return self._reject_unread(403)
                path = urlsplit(self.path).path
                if not path.startswith("/api/"):
                    return self._reject_unread(404)
                if not self._token_ok() or not self._origin_ok():
                    return self._reject_unread(403)
                if "Transfer-Encoding" in self.headers:
                    return self._reject_unread(400)
                if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                    return self._reject_unread(415)
                lengths = [v.strip(" \t") for v in self.headers.get_all("Content-Length", [])]
                if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
                    return self._reject_unread(400)
                digits = lengths[0].lstrip("0")
                if not digits:
                    return self._reject_unread(400)
                if len(digits) > len(str(MAX_BODY)) or int(digits) > MAX_BODY:
                    return self._reject_unread(413)
                length = int(digits)
                if self.request_version >= "HTTP/1.1" and self.headers.get("Expect", "").lower() == "100-continue":
                    super().handle_expect_100()
                raw = self.rfile.read(length)
                if len(raw) < length:
                    return self._reject_unread(400)
                try:
                    body = json.loads(raw)
                except (ValueError, RecursionError):
                    return self._send(400)
                if not isinstance(body, dict):
                    return self._send(400)
                self._route_post(path, body)

            def _sid_shape(self, parts: list[str]) -> str | None:
                """Path-shape only (never touches the store): a session id
                segment that could not possibly be a real id (contains '/'
                or is '.'/'..') is rejected before any reservation. Real
                existence is resolved on the worker, inside the reservation
                (section 22.2/22.4)."""
                sid = parts[3]
                if not sid or "/" in sid or sid in ("..", "."):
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
                if path == "/api/train":
                    if body:
                        return self._send(400)
                    return self._op_sit(None, train=True)
                if path == "/api/quit":
                    if body:
                        return self._send(400)
                    hs.request_shutdown()
                    return self._send(200, {"ok": True})
                if len(parts) == 5 and parts[1] == "api" and parts[2] == "sessions" and parts[4] in (
                    "sit", "report", "repair", "recover",
                ):
                    sid = self._sid_shape(parts)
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
                        return self._dispatch_sid(sid, home_core.repair, hs.dd, sid, hs.clock)
                    if action == "recover":
                        if body:
                            return self._send(400)
                        return self._dispatch_sid(sid, home_core.recover, hs.dd, sid, hs.clock)
                return self._send(404)

            # -- dispatch helpers: reserve on this request, run on worker --

            def _dispatch(self, fn, *args, **kwargs):
                status, result = hs._reserved(fn, *args, **kwargs)
                self._send(status, result)

            def _dispatch_sid(self, sid: str, fn, *args, **kwargs):
                """Like _dispatch, but resolves ``sid`` against the real
                session list on the worker thread, inside the reservation:
                an unknown id never causes a store read on the HTTP thread
                or on a busy/malformed request."""
                status, result = hs._run_checked(
                    "operation", lambda: sid in _all_ids(hs.dd), lambda: fn(*args, **kwargs)
                )
                self._send(status, result)

            def _op_sessions(self):
                return home_core.session_list(hs.dd)

            def _op_report_pooled(self):
                return home_core.report_pooled(hs.dd, hs.clock)

            def _op_plans(self, body: dict) -> None:
                if not body.keys() <= home_core._PLAN_KEYS.keys():
                    return self._send(400, {"code": "bad_request", "text": "unknown key"})
                overrides = {home_core._PLAN_KEYS[key]: value for key, value in body.items()}
                try:
                    replace(hs.cfg, **overrides).validate()
                except ConfigError as exc:
                    return self._send(400, {"code": "bad_request", "text": str(exc)})
                return self._dispatch(home_core.plan_new, hs.dd, hs.cfg, body, hs.clock)

            def _op_verify(self, body: dict) -> None:
                if "sessions" not in body or set(body) - {"sessions"}:
                    return self._send(400, {"code": "bad_request"})
                ids = body.get("sessions")
                if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                    return self._send(400, {"code": "bad_request"})

                def check():
                    all_ids = set(_all_ids(hs.dd))
                    return all(i in all_ids for i in ids)

                status, result = hs._run_checked("operation", check, lambda: home_core.verify(hs.dd, ids))
                self._send(status, result)

            def _op_report_one(self, sid: str, body: dict) -> None:
                if set(body) - {"peek", "confirm"}:
                    return self._send(400, {"code": "bad_request"})
                if "peek" not in body:
                    return self._send(400, {"code": "bad_request"})
                peek = body.get("peek")
                if not isinstance(peek, bool):
                    return self._send(400, {"code": "bad_request"})
                confirm = body.get("confirm")
                if ("confirm" in body and not isinstance(confirm, str)) or (peek and confirm != sid):
                    return self._send(400, {"code": "bad_request"})
                return self._dispatch_sid(sid, home_core.report_one, hs.dd, sid, peek, confirm, hs.clock)

            def _op_sit(self, sid: str | None, train: bool = False) -> None:
                reservation = hs.worker.reserve("sitting")
                if reservation is None:
                    busy = hs.worker.busy
                    code = "shutting_down" if busy == "shutting_down" else "busy"
                    return self._send(409, {"code": code})
                status, result = hs._start_sit(sid, reservation, train=train)
                self._send(status, result)

        return Handler

    def _state(self) -> dict:
        return {
            "data_dir": self.data_dir_text,
            "version": VERSION,
            "busy": self.worker.busy,
        }
