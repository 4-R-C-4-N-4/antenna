import os
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

from antenna.tui import TermFrontEnd, parse_events
from conftest import REALTIME_LATENESS_MS, REALTIME_RATE

SRC = str(Path(__file__).resolve().parents[1] / "src")
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the terminal front end is POSIX only")

PRESS = b"\x1b[32u"  # Space press with modifiers and event type omitted
REPEAT = b"\x1b[32;1:2u"
RELEASE = b"\x1b[32;1:3u"
ENTER = b"\x1b[13u"
ESC = b"\x1b[27u"


def test_parser_key_events_and_defaults():
    evs, rest = parse_events(PRESS + REPEAT + RELEASE + ENTER + ESC + b"\x1b[99;5u")
    assert rest == b""
    assert evs == [
        ("key", 32, 1, 1),
        ("key", 32, 1, 2),
        ("key", 32, 1, 3),
        ("key", 13, 1, 1),
        ("key", 27, 1, 1),
        ("key", 99, 5, 1),
    ]


def test_parser_focus_flags_da_and_split_reads():
    evs, rest = parse_events(b"\x1b[I\x1b[O\x1b[?11u\x1b[?62;22c\x1b[32;1")
    assert evs == [("focus", True), ("focus", False), ("flags", 11), ("da",)]
    assert rest == b"\x1b[32;1"
    evs, rest = parse_events(rest + b":3u")
    assert evs == [("key", 32, 1, 3)] and rest == b""
    evs, rest = parse_events(b"\x1b")
    assert evs == [] and rest == b"\x1b"


def test_parser_ignores_garbage_and_sees_ctrl_c_byte():
    evs, rest = parse_events(b"abc\x03\x1bX\x1b[200~")
    assert ("ctrl_c",) in evs and rest == b""


def test_batched_and_split_presses_keep_the_original_cue_sequence(monkeypatch):
    term = TermFrontEnd()
    events = []

    def post(kind, arg=None, seq=None):
        events.append((kind, arg, seq))
        if kind == "next":
            term.rendered_seq = 2

    monkeypatch.setattr(term, "_post", post)
    term.rendered_seq = 1
    term._handle_chunk(ENTER + PRESS, 1)
    assert events[-1] == ("press", "key", 1)
    term._handle_chunk(PRESS[:2], 2)
    term._handle_chunk(PRESS[2:], 3)
    assert events[-1] == ("press", "key", 2)


def test_space_release_still_arrives_with_ctrl_down(monkeypatch):
    term = TermFrontEnd()
    events = []
    monkeypatch.setattr(term, "_post", lambda *args: events.append(args))
    term._handle_chunk(PRESS + b"\x1b[32;5:3u", 2)
    assert events == [("press", "key", 2), ("release", "key")]


class Term:
    """The terminal side of a pty: answers probes like a kitty-protocol terminal."""

    def __init__(self, args, data_dir, *, flags_after_push=11, support=True):
        import fcntl
        import struct
        import termios

        self.master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        env = {"PYTHONPATH": SRC, "PATH": os.environ.get("PATH", ""), "TERM": "xterm-kitty"}
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "antenna", "--data-dir", str(data_dir), "--config", "/nonexistent.toml", *args],
            stdin=slave, stdout=slave, stderr=subprocess.PIPE, env=env, start_new_session=True,
        )
        os.close(slave)
        self.out = b""
        self.flags = 0
        self.flags_after_push = flags_after_push
        self.support = support

    def pump(self, seconds=0.2, until=None):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            r, _, _ = select.select([self.master], [], [], 0.02)
            if r:
                try:
                    chunk = os.read(self.master, 65536)
                except OSError:
                    return
                self.out += chunk
                self._answer(chunk)
            if until is not None and until(self.out):
                return True
        return until(self.out) if until else None

    def _answer(self, chunk):
        if b"\x1b[>11u" in chunk:
            self.flags = self.flags_after_push
        if b"\x1b[<1u" in chunk:
            self.flags = 0
        for _ in range(chunk.count(b"\x1b[?u\x1b[c")):
            reply = (f"\x1b[?{self.flags}u".encode() if self.support else b"") + b"\x1b[?62;22c"
            os.write(self.master, reply)

    def send(self, data, then=0.15):
        os.write(self.master, data)
        self.pump(then)

    def finish(self, timeout=10):
        end = time.monotonic() + timeout
        while self.proc.poll() is None and time.monotonic() < end:
            self.pump(0.1)
        err = self.proc.stderr.read().decode()
        os.close(self.master)
        return self.proc.returncode, err


def plan(data_dir, *extra):
    out = subprocess.run(
        [sys.executable, "-m", "antenna", "--data-dir", str(data_dir), "--config", "/nonexistent.toml",
         "plan", "new", "--rate", str(REALTIME_RATE), "--max-lateness-ms", str(REALTIME_LATENESS_MS), *extra],
        capture_output=True, text=True, env={"PYTHONPATH": SRC, "PATH": ""}, check=True,
    )
    return out.stdout.split()[0]


def public(data_dir, sid):
    from antenna.store import DataDir, read_log

    return read_log(DataDir(data_dir).public_path(sid)).good_records


def test_full_sitting_in_a_kitty_terminal(tmp_path):
    data = tmp_path / "data"
    sid = plan(data, "--hi", "1", "--lo", "1", "--baseline", "0", "--hold-bits", "6")
    t = Term(["session", "run", sid, "--ui", "term"], data)
    assert t.pump(3, until=lambda o: b"ready" in o or b"r e a d y" in o)
    assert b"\x1b[?1049h" in t.out and b"\x1b[?1004h" in t.out
    for _ in range(2):
        t.send(ENTER)
        t.send(PRESS)
        t.send(REPEAT + REPEAT, then=0.1)  # auto-repeat is dropped
        assert t.pump(5, until=lambda o: o.count(b"sealed") >= 1)
        t.send(RELEASE)
        t.out = t.out.replace(b"sealed", b"SEALED")
    code, err = t.finish()
    assert code == 0, err
    assert b"\x1b[<1u" in t.out and b"\x1b[?1049l" in t.out and b"\x1b[?25h" in t.out
    assert t.out.index(b"\x1b[?1049h") < t.out.index(b"\x1b[>11u")
    assert t.out.index(b"\x1b[<1u") < t.out.index(b"\x1b[?1049l")
    holds = [r for r in public(data, sid) if r["type"] == "hold"]
    assert len(holds) == 2 and all(h["ui"] == "term" and h["input"] == "key" for h in holds)


def test_early_release_and_focus_loss_abort(tmp_path):
    data = tmp_path / "data"
    sid = plan(data, "--hi", "2", "--lo", "0", "--baseline", "0", "--hold-bits", "100")
    t = Term(["session", "run", sid, "--ui", "term"], data)
    t.pump(3, until=lambda o: b"e a d y" in o)
    t.send(ENTER)
    t.send(PRESS, then=0.3)
    t.send(RELEASE)
    t.send(ENTER)
    t.send(PRESS, then=0.3)
    t.send(b"\x1b[O")
    t.pump(0.3)
    code, err = t.finish()
    assert code == 0, err
    reasons = [r["reason"] for r in public(data, sid) if r["type"] == "aborted"]
    assert reasons == ["release", "focus_lost"]


def test_esc_stops_and_ctrl_c_closes(tmp_path):
    data = tmp_path / "data"
    sid = plan(data, "--hi", "2", "--lo", "0", "--baseline", "0", "--hold-bits", "100")
    t = Term(["session", "run", sid, "--ui", "term"], data)
    t.pump(3, until=lambda o: b"e a d y" in o)
    t.send(ESC)
    code, _ = t.finish()
    assert code == 0
    assert [r["reason"] for r in public(data, sid) if r["type"] == "sitting_end"] == ["user_stop"]
    t = Term(["session", "run", sid, "--ui", "term"], data)
    t.pump(3, until=lambda o: b"e a d y" in o)
    t.send(ENTER)
    t.send(PRESS, then=0.3)
    t.send(b"\x1b[99;5u")  # Ctrl-C as a kitty key
    code, _ = t.finish()
    assert code == 0
    recs = public(data, sid)
    assert [r["reason"] for r in recs if r["type"] == "aborted"] == ["window_closed"]
    assert [r["reason"] for r in recs if r["type"] == "sitting_end"][-1] == "window_closed"


@pytest.mark.parametrize("support,flags", [(False, 0), (True, 1)])
def test_refused_without_full_protocol_support(tmp_path, support, flags):
    data = tmp_path / "data"
    sid = plan(data, "--hi", "1", "--lo", "0", "--baseline", "0")
    t = Term(["session", "run", sid, "--ui", "term"], data, support=support, flags_after_push=flags)
    code, err = t.finish()
    assert code == 2 and "kitty" in err
    assert not [r for r in public(data, sid) if r["type"] == "sitting_start"]  # nothing recorded
    if support:
        assert b"\x1b[<1u" in t.out  # the pushed mode was popped again


def test_pointer_only_plan_refused_in_terminal(tmp_path):
    data = tmp_path / "data"
    cfg = tmp_path / "c.toml"
    cfg.write_text('[hold]\ninput_modes = ["pointer"]\n')
    out = subprocess.run(
        [sys.executable, "-m", "antenna", "--data-dir", str(data), "--config", str(cfg), "plan", "new"],
        capture_output=True, text=True, env={"PYTHONPATH": SRC, "PATH": ""}, check=True,
    )
    sid = out.stdout.split()[0]
    t = Term(["session", "run", sid, "--ui", "term"], data)
    code, err = t.finish()
    assert code == 2 and "cannot be used with --ui term" in err
