"""Terminal front end using the kitty keyboard protocol (spec section 21.9).

For machines without a desktop, including over SSH. POSIX only. The kitty
protocol reports key press, repeat and release as distinct events, so a hold
can be measured in a terminal; terminals without it are refused.
"""

from __future__ import annotations

import os
import re
import select
import signal
import threading
import time

from antenna.runner import Runner, View

CSI = "\x1b["
FLAGS = 1 | 2 | 8  # disambiguate, report event types, report all keys as escape codes
PROBE_TIMEOUT_S = 1.0

BG = (14, 14, 16)
COLORS = {
    "word": (200, 200, 204),
    "hold": (255, 255, 255),
    "dim": (85, 85, 92),
    "faint": (52, 52, 58),
    "line": (138, 138, 146),
}

_CSI_RE = re.compile(rb"\x1b\[([0-9:;?<>=]*)([ -/]*)([@-~])")


class Unsupported(RuntimeError):
    pass


# --- parsing -------------------------------------------------------------------


def parse_events(buf: bytes) -> tuple[list[tuple], bytes]:
    """Parse as many complete sequences as possible.

    Returns (events, remainder). Events: ("key", code, mods, type),
    ("focus", bool), ("flags", int), ("da",), ("ctrl_c",).
    """
    events: list[tuple] = []
    i = 0
    while i < len(buf):
        b = buf[i]
        if b == 0x1B:
            if i + 1 >= len(buf):
                break  # incomplete
            if buf[i + 1] != ord("["):
                i += 1  # lone ESC or unsupported sequence start: skip the ESC
                continue
            m = _CSI_RE.match(buf, i)
            if m is None:
                # incomplete if only parameter/intermediate bytes so far
                rest = buf[i + 2 :]
                if all(0x20 <= c <= 0x3F for c in rest) and len(rest) < 64:
                    break
                i += 2
                continue
            params, _inter, final = m.group(1).decode(), m.group(2), m.group(3)
            events.extend(_csi_event(params, final))
            i = m.end()
            continue
        if b == 0x03:
            events.append(("ctrl_c",))
        i += 1
    return events, buf[i:]


def _csi_event(params: str, final: bytes) -> list[tuple]:
    if final == b"I" and params == "":
        return [("focus", True)]
    if final == b"O" and params == "":
        return [("focus", False)]
    if final == b"c" and params.startswith("?"):
        return [("da",)]
    if final == b"u" and params.startswith("?"):
        try:
            return [("flags", int(params[1:] or "0"))]
        except ValueError:
            return []
    if final == b"u" and params and params[0].isdigit():
        fields = params.split(";")
        try:
            code = int(fields[0].split(":")[0])
            mods, etype = 1, 1
            if len(fields) > 1 and fields[1]:
                sub = fields[1].split(":")
                mods = int(sub[0] or "1")
                if len(sub) > 1 and sub[1]:
                    etype = int(sub[1])
        except ValueError:
            return []
        return [("key", code, mods, etype)]
    return []


# --- the front end ----------------------------------------------------------------


class TermFrontEnd:
    def __init__(self, fd_in: int | None = None, fd_out: int | None = None):
        self.fd_in = 0 if fd_in is None else fd_in
        self.fd_out = 1 if fd_out is None else fd_out
        self.runner: Runner | None = None
        self.rendered_seq = 0
        self._saved = None
        self._entered = False
        self._alternate = False
        self._pushed = False
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None
        self._hangup = False
        self._old_handlers: dict = {}
        self._pending = b""
        self._pending_seq = 0

    # --- terminal state -----------------------------------------------------

    def _write(self, s: str) -> None:
        data = s.encode()
        while data:
            n = os.write(self.fd_out, data)
            data = data[n:]

    def _read_until(self, want, timeout: float) -> list[tuple]:
        """Read and parse until `want(events)` is true or the timeout expires."""
        got: list[tuple] = []
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            r, _, _ = select.select([self.fd_in], [], [], max(0.0, end - time.monotonic()))
            if not r:
                break
            chunk = os.read(self.fd_in, 1024)
            if not chunk:
                break
            evs, self._pending = parse_events(self._pending + chunk)
            got.extend(evs)
            if want(got):
                break
        return got

    def _query_flags(self) -> int | None:
        self._write(f"{CSI}?u{CSI}c")
        evs = self._read_until(lambda e: any(x[0] == "da" for x in e), PROBE_TIMEOUT_S)
        flags = None
        for e in evs:
            if e[0] == "flags":
                flags = e[1]
            if e[0] == "da":
                return flags
        return None if not any(e[0] == "da" for e in evs) else flags

    def enter(self) -> None:
        """Raw mode, probe and enable the protocol. Raises Unsupported (state restored)."""
        import termios
        import tty

        if not (os.isatty(self.fd_in) and os.isatty(self.fd_out)):
            raise Unsupported("stdin and stdout must be a terminal")
        self._saved = termios.tcgetattr(self.fd_in)
        self._entered = True
        try:
            tty.setraw(self.fd_in, termios.TCSANOW)  # no echo, no line buffering, no signals
            if self._query_flags() is None:
                raise Unsupported("this terminal does not support the kitty keyboard protocol")
            self._write(f"{CSI}?1049h")
            self._alternate = True
            self._write(f"{CSI}>{FLAGS}u")
            self._pushed = True
            got = self._query_flags()
            if got is None or (got & FLAGS) != FLAGS:
                raise Unsupported(
                    f"the terminal accepted the kitty protocol but not the required flags ({got} lacks {FLAGS})"
                )
            self._write(f"{CSI}?25l{CSI}?1004h")
        except BaseException:
            self.exit()
            raise

    def exit(self) -> None:
        """Restore the terminal; safe to call more than once."""
        self._stop.set()
        if self._reader is not None and self._reader is not threading.current_thread():
            self._reader.join(timeout=1.0)
            self._reader = None
        if not self._entered:
            return
        try:
            seq = ""
            if self._pushed:
                seq += f"{CSI}<1u"
                self._pushed = False
            if self._alternate:
                seq += f"{CSI}?1004l{CSI}0m{CSI}?25h{CSI}?1049l"
                self._alternate = False
            if seq:
                self._write(seq)
        except OSError:
            pass
        try:
            import termios

            if self._saved is not None:
                termios.tcsetattr(self.fd_in, termios.TCSAFLUSH, self._saved)
        except Exception:  # noqa: BLE001
            pass
        self._entered = False
        for sig, h in self._old_handlers.items():
            try:
                signal.signal(sig, h)
            except (ValueError, OSError):
                pass
        self._old_handlers = {}

    # --- runtime ------------------------------------------------------------

    def attach(self, runner: Runner) -> None:
        self.runner = runner

    def start(self, install_signals: bool = True) -> None:
        """Start the reader thread (and, optionally, hang-up handling; main thread only)."""
        if install_signals:
            for sig in (signal.SIGHUP, signal.SIGTERM):
                try:
                    self._old_handlers[sig] = signal.signal(sig, self._on_signal)
                except (ValueError, OSError):
                    pass
        self._reader = threading.Thread(target=self._read_loop, name="antenna-term", daemon=True)
        self._reader.start()

    def _on_signal(self, signum, frame) -> None:
        self._hangup = True  # the reader thread turns this into an event (no locks in a handler)

    def _post(self, kind: str, arg: str | None = None, seq: int | None = None) -> None:
        if self.runner is not None:
            self.runner.post(kind, arg, seq)

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            if self._hangup:
                self._post("closed")
                return
            try:
                r, _, _ = select.select([self.fd_in], [], [], 0.1)
                if not r:
                    continue
                seq = self.rendered_seq
                chunk = os.read(self.fd_in, 1024)
            except OSError:
                self._post("closed")
                return
            if not chunk:
                self._post("closed")
                return
            self._handle_chunk(chunk, seq)

    def _handle_chunk(self, chunk: bytes, seq: int) -> None:
        # Bytes read together predate any rendering triggered by their dispatch.
        if self._pending:
            seq = self._pending_seq
        evs, self._pending = parse_events(self._pending + chunk)
        self._pending_seq = seq
        for event in evs:
            self._handle(event, seq)

    def _handle(self, e: tuple, seq: int) -> None:
        if e[0] == "focus":
            if not e[1]:
                self._post("focus_lost")
        elif e[0] == "ctrl_c":
            self._post("closed")
        elif e[0] == "key":
            _, code, mods, etype = e
            ctrl = bool((mods - 1) & 4)
            if code == 32:
                if etype == 1 and not ctrl:
                    self._post("press", "key", seq)
                elif etype == 3:
                    self._post("release", "key")
                # etype 2 (repeat) is dropped
            elif etype == 1 and code == 13:
                self._post("next")
            elif etype == 1 and code == 27:
                self._post("stop")
            elif etype == 1 and ctrl and code in (99, 100):  # Ctrl-C, Ctrl-D
                self._post("closed")

    # --- drawing ------------------------------------------------------------

    def render(self, view: View, sync: bool = False) -> bool:
        try:
            cols, rows = os.get_terminal_size(self.fd_out)
        except OSError:
            cols, rows = 0, 0
        if cols < 20 or rows < 8:  # unknown (0x0) or tiny: draw for a standard size
            cols, rows = max(cols, 80), max(rows, 24)
        bg = f"{CSI}48;2;{BG[0]};{BG[1]};{BG[2]}m"

        def fg(name: str) -> str:
            r, g, b = COLORS[name]
            return f"{CSI}38;2;{r};{g};{b}m"

        lines = [""] * rows

        def put(row: int, text: str, color: str, bold: bool = False, align: str = "center") -> None:
            if not 0 <= row < rows or not text:
                return
            text = text[:cols]
            col = (cols - len(text)) // 2 if align == "center" else max(0, cols - len(text) - 2)
            lines[row] = (row, col, text, color, bold)  # type: ignore[assignment]

        word_color = {"armed": "word", "holding": "hold", "sealed": "faint"}.get(view.phase, "dim")
        spaced = " ".join(view.word) if len(view.word) <= 10 else view.word
        put(int(rows * 0.42), spaced, word_color, bold=True)
        put(int(rows * 0.42) + 2, view.sub, "dim")
        put(int(rows * 0.78), view.status, "dim")
        put(min(rows - 2, int(rows * 0.90)), view.hint, "faint")
        put(0, view.count, "faint", align="right")
        out = [bg, f"{CSI}2J"]
        for item in lines:
            if item:
                row, col, text, color, bold = item  # type: ignore[misc]
                out.append(f"{CSI}{row + 1};{col + 1}H{fg(color)}{CSI}{'1' if bold else '22'}m{text}")
        filled = int(cols * max(0.0, min(1.0, view.progress)))
        if filled:
            out.append(f"{CSI}{rows};1H{fg('line')}{CSI}22m" + "━" * filled)
        self._write("".join(out))
        self.rendered_seq = view.seq
        return True
