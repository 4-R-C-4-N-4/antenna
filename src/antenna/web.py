"""Local web front end (spec section 21.9): loopback HTTP + a server-sent event stream.

The browser page only reports press/release/focus events and shows views.
All sampling, timing and logging happen in the runner, in this process.

Trust boundary: other processes of the same OS account are trusted (they can
read the data dir anyway). The server defends against other users' processes,
other web pages in the browser (CSRF, DNS rebinding) and stray connections.
"""

from __future__ import annotations

import hmac
import json
import os
import queue
import secrets
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import urlsplit

from antenna.runner import Runner, View

KEEPALIVE_S = 1.0
ACK_TIMEOUT_S = 2.0
LIVENESS_S = 0.6  # the page sends an `alive` event every 200 ms
MAX_BODY = 1024
MAX_HANDLERS = 8
REQUEST_TIMEOUT_S = 5.0
CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def page_bytes(name: str = "index.html") -> bytes:
    return resources.files("antenna").joinpath(f"web/{name}").read_bytes()


TRAINING_MAX_BODY = 4096


_END = object()


def _training_payload(kind, body: dict) -> tuple[bool, object]:
    """Training-only controls (section 24.2): validated before anything is queued."""
    from antenna.training import note_ok

    def is_int(v):
        return isinstance(v, int) and not isinstance(v, bool)

    if kind == "target":
        t = body.get("target")
        if set(body) <= {"n", "kind", "input", "seq", "target"} and is_int(t) and t in (0, 1):
            return True, t
    elif kind == "mark":
        hold, note = body.get("hold"), body.get("note")
        if set(body) <= {"n", "kind", "input", "seq", "hold", "note"} and is_int(hold) and hold >= 0 and note_ok(note):
            return True, (hold, note)
    return False, None


class _BoundedServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._slots = threading.BoundedSemaphore(MAX_HANDLERS)

    def server_bind(self):
        # HTTPServer adds reverse DNS here; both UIs use the numeric loopback address.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class WebFrontEnd:
    """Serves one sitting to one browser tab."""

    def __init__(self, port: int = 0, *, training: bool = False):
        self.token = secrets.token_urlsafe(32)
        self.training = training
        self.page = page_bytes("training.html" if training else "index.html")
        self.outbox: queue.Queue = queue.Queue()
        self.connected = threading.Event()
        self.client_lock = threading.Lock()
        self.client_id: str | None = None
        self.last_n = 0
        self.last_rendered = 0
        self.n_lock = threading.Lock()
        self.runner: Runner | None = None
        self._finished = threading.Event()
        self._acks: dict[int, threading.Event] = {}
        self._acks_lock = threading.Lock()
        self.server = _BoundedServer(("127.0.0.1", port), self._handler_class())
        self.port = self.server.server_address[1]
        self.host = f"127.0.0.1:{self.port}"
        self.origin = f"http://{self.host}"
        self._thread = threading.Thread(target=self.server.serve_forever, name="antenna-web", daemon=True)
        self._launch_dir: str | None = None

    @property
    def url(self) -> str:
        return f"{self.origin}/#{self.token}"

    # --- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        self._thread.start()

    def attach(self, runner: Runner) -> None:
        self.runner = runner

    def launch_file(self) -> Path:
        """A private (0600) local file that forwards the browser to the tokened URL,
        so the token never appears in a process's command line."""
        self._launch_dir = tempfile.mkdtemp(prefix="antenna-")
        path = Path(self._launch_dir) / "open.html"
        html = (
            '<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
            f'<script>location.replace({json.dumps(self.url)})</script>'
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

    def render(self, view: View, sync: bool = False) -> bool:
        ev = None
        if sync:
            ev = threading.Event()
            with self._acks_lock:
                self._acks[view.seq] = ev
        self.outbox.put(json.dumps(view.as_dict()))
        if ev is None:
            return True
        ok = ev.wait(ACK_TIMEOUT_S)
        with self._acks_lock:
            self._acks.pop(view.seq, None)
        return ok

    def close(self) -> None:
        """Let the event stream finish, then stop the server."""
        self.outbox.put(_END)
        if self.client_id is not None:
            self._finished.wait(2.0)
        self.server.shutdown()
        self.server.server_close()
        self._remove_launch_file()

    def _post(self, kind: str, arg: str | None = None, seq: int | None = None) -> None:
        if self.runner is not None:
            self.runner.post(kind, arg, seq)

    def _ack(self, seq: int) -> None:
        with self._acks_lock:
            ev = self._acks.get(seq)
        if ev is not None:
            ev.set()

    # --- request handling -------------------------------------------------------

    def _handler_class(self):
        fe = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "antenna"
            sys_version = ""
            timeout = REQUEST_TIMEOUT_S

            def log_message(self, format, *args) -> None:  # noqa: A002 - never log (URLs, headers)
                pass

            def _send(self, code: int, body: bytes = b"", ctype: str | None = None, extra: dict | None = None):
                self.send_response(code)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                if ctype:
                    self.send_header("Content-Type", ctype)
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _token_ok(self) -> bool:
                value = self.headers.get("X-Antenna-Token")
                return value is not None and hmac.compare_digest(value.encode(), fe.token.encode())

            def do_GET(self) -> None:
                if self.headers.get("Host") != fe.host:
                    return self._send(403)
                path = urlsplit(self.path).path
                if path == "/":
                    return self._send(
                        200,
                        fe.page,
                        "text/html; charset=utf-8",
                        {"Content-Security-Policy": CSP, "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"},
                    )
                if path == "/events":
                    if not self._token_ok():
                        return self._send(403)
                    return self._events()
                return self._send(404)

            def _events(self) -> None:
                with fe.client_lock:
                    if fe.client_id is not None:
                        return self._send(409)
                    fe.client_id = secrets.token_urlsafe(16)
                fe.connected.set()
                fe._remove_launch_file()
                ended = False
                try:  # from the claim on, any failure (even in the headers) ends the sitting
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(b"event: hello\ndata: " + json.dumps({"client": fe.client_id}).encode() + b"\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            msg = fe.outbox.get(timeout=KEEPALIVE_S)
                        except queue.Empty:
                            self.wfile.write(b": keep-alive\n\n")
                            self.wfile.flush()
                            continue
                        if msg is _END:
                            ended = True
                            break
                        self.wfile.write(b"data: " + msg.encode() + b"\n\n")
                        self.wfile.flush()
                except OSError:
                    pass
                finally:
                    self.close_connection = True
                    if not ended:
                        fe._post("closed")
                    fe._finished.set()

            def do_POST(self) -> None:
                if self.headers.get("Host") != fe.host or self.headers.get("Origin") != fe.origin:
                    return self._send(403)
                if not self._token_ok():
                    return self._send(403)
                client = self.headers.get("X-Antenna-Client")
                if fe.client_id is None or client is None or not hmac.compare_digest(client, fe.client_id):
                    return self._send(409)
                if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                    return self._send(415)
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    return self._send(400)
                if length < 0 or length > (TRAINING_MAX_BODY if fe.training else MAX_BODY):
                    return self._send(413)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    return self._send(400)
                if urlsplit(self.path).path != "/input" or not isinstance(body, dict):
                    return self._send(404)
                n, kind, inp, seq = body.get("n"), body.get("kind"), body.get("input"), body.get("seq")
                arg = inp
                valid = (
                    isinstance(n, int)
                    and not isinstance(n, bool)
                    and isinstance(seq, int)
                    and not isinstance(seq, bool)
                    and (
                        (kind in ("press", "release") and inp in ("key", "pointer"))
                        or (kind in ("focus_lost", "stop", "alive", "rendered") and inp is None)
                        or (kind == "next" and inp is None and not fe.training)
                    )
                )
                ints = all(isinstance(x, int) and not isinstance(x, bool) for x in (n, seq))
                if fe.training and not valid and inp is None and ints:
                    valid, arg = _training_payload(kind, body)
                if not valid:
                    return self._send(400)
                with fe.n_lock:
                    ordered = n == fe.last_n + 1
                    fe.last_n = max(fe.last_n, n)
                    if not ordered:
                        fe._post("closed")
                    elif kind == "rendered":
                        fe.last_rendered = max(fe.last_rendered, seq)
                        fe._ack(seq)
                        fe._post("alive")
                    elif kind != "press" or seq == fe.last_rendered:
                        fe._post(kind, arg, seq)
                if not ordered:
                    return self._send(409)
                return self._send(204)

            def do_OPTIONS(self) -> None:  # no CORS: cross-origin preflights fail
                self._send(403)

            do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS

        return Handler
