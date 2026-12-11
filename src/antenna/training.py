"""Training mode (spec section 24): free target, free length, live feedback.

Training is never blind. It reuses ``HoldMachine`` and ``InputState`` from
the engine, the bit sources and the chained log format, but keeps its own
files under ``DATA_DIR/training``, its own reader and its own totals, so it
never mixes with measured sessions.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from antenna import __version__
from antenna.canonical import ZERO_HASH, CanonicalError, parse_line, record_hash
from antenna.clock import Clock
from antenna.engine import ARMED, DONE, INPUTS, SAMPLING, EngineError, HoldMachine, HoldOutcome, InputState
from antenna.encoding import bits_to_str
from antenna.protocol import new_session_id
from antenna.runner import Runner
from antenna.sources import BitSource
from antenna.store import ChainLog, DataDir, _fsync_dir_strict, _jsonl_stems, mkdirs_durable, read_log

MAX_HOLD_BITS = 12_000
NOTE_MAX = 200
HOLD_ENDS = ("release", "focus_lost", "timing", "limit", "user_stop", "window_closed", "source_error")
END_REASONS = ("user_stop", "window_closed", "failed")
ID_ATTEMPTS = 8
TRAINING_SCHEMA_VERSION = 2


def training_dir(dd: DataDir) -> Path:
    return dd.root / "training"


def training_path(dd: DataDir, tid: str) -> Path:
    return training_dir(dd) / f"{tid}.jsonl"


def training_ids(dd: DataDir) -> list[str]:
    return _jsonl_stems(training_dir(dd))


def note_ok(note) -> bool:
    if not isinstance(note, str) or len(note) > NOTE_MAX:
        return False
    try:
        note.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _create_exclusive(dd: DataDir, clock: Clock) -> str:
    """Allocate a fresh training id and create its empty file exclusively.
    Caller holds the data lock. The new directory entries are synced."""
    d = training_dir(dd)
    mkdirs_durable(d)
    for _ in range(ID_ATTEMPTS):
        tid = new_session_id(clock)
        try:
            fd = os.open(training_path(dd, tid), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            continue
        os.close(fd)
        _fsync_dir_strict(d)
        return tid
    raise EngineError("could not allocate a unique training id")


# --------------------------------------------------------------------------
# Controller
# --------------------------------------------------------------------------


@dataclass
class TrainingResult:
    """One ended hold (or a sitting end). ``seq`` is None when nothing was written."""

    seq: int | None
    target: int | None
    n: int
    walk: int
    matches: int
    end: str
    sitting_over: bool = False


@dataclass
class Tally:
    bits: int = 0
    matches: int = 0
    hi_bits: int = 0
    hi_matches: int = 0
    lo_bits: int = 0
    lo_matches: int = 0

    def add(self, target: int, n: int, matches: int) -> None:
        self.bits += n
        self.matches += matches
        if target == 1:
            self.hi_bits += n
            self.hi_matches += matches
        else:
            self.lo_bits += n
            self.lo_matches += matches


class TrainingController:
    """One training sitting. The caller holds the data lock."""

    def __init__(
        self,
        dd: DataDir,
        source: BitSource,
        clock: Clock,
        *,
        bits_per_second: int,
        max_lateness_ms: int,
        input_modes: list[str],
        max_hold_bits: int = MAX_HOLD_BITS,
        test_mode: bool = False,
    ):
        if not source.experimental and not test_mode:
            raise EngineError(f"source {source.name!r} is not experimental; refused outside test mode")
        self.dd = dd
        self.source = source
        self.clock = clock
        self.settings = {
            "bits_per_second": bits_per_second,
            "max_lateness_ms": max_lateness_ms,
            "max_hold_bits": max_hold_bits,
            "input_modes": list(input_modes),
            "source": source.name,
            "generation": source.generation,
        }
        self.tid: str | None = None
        self.log: ChainLog | None = None
        self.inputs = InputState()
        self.machine: HoldMachine | None = None
        self.target: int | None = None  # the armed choice
        self.hold_target: int | None = None  # pinned at the accepted press
        self.tally = Tally()
        self.holds = 0
        self.last: dict | None = None  # the latest written hold: seq, target, n, matches, end, note
        self.marked: set[int] = set()
        self.failed: Exception | None = None
        self.ended = False

    # --- lifecycle ---------------------------------------------------------

    def start_sitting(self) -> None:
        """Allocate the id, create the file and write ``training_start``."""
        self.tid = _create_exclusive(self.dd, self.clock)
        self.log = ChainLog(training_path(self.dd, self.tid), self.tid, self.clock, version=TRAINING_SCHEMA_VERSION)
        self._persist("training_start", app_version=__version__, ui="web", settings=self.settings)

    def _persist(self, rtype: str, **fields) -> dict:
        if self.failed is not None or self.log is None:
            raise EngineError("the training log is closed")
        try:
            return self.log.append(rtype, **fields)
        except Exception as exc:
            self.failed = exc
            self.machine = None
            raise EngineError(f"could not write the training log ({exc!r})") from exc

    def _check(self) -> None:
        if self.failed is not None:
            raise EngineError("training sitting failed earlier")

    # --- runner interface ----------------------------------------------------

    @property
    def state(self) -> str | None:
        return None if self.machine is None else self.machine.state

    def next_wakeup_ns(self) -> int | None:
        if self.failed is not None or self.machine is None:
            return None
        return self.machine.next_wakeup_ns()

    @property
    def walk(self) -> int:
        if self.machine is None:
            return 0
        ones = sum(self.machine.bits)
        return ones - (len(self.machine.bits) - ones)

    @property
    def n(self) -> int:
        return 0 if self.machine is None else len(self.machine.bits)

    def set_target(self, target: int) -> bool:
        """Between holds only. Returns whether the target changed."""
        self._check()
        if self.ended or target not in (0, 1) or self.state == SAMPLING:
            return False
        changed = target != self.target
        self.target = target
        return changed

    def press(self, inp: str, *, can_start: bool = True) -> TrainingResult | None:
        self._check()
        if inp not in INPUTS:
            raise EngineError(f"unknown input {inp!r}")
        fresh = self.inputs.press(inp)
        if fresh and can_start and not self.ended and self.target is not None and self.machine is None:
            self.machine = HoldMachine(
                self.source,
                self.clock,
                hold_bits=self.settings["max_hold_bits"],
                bits_per_second=self.settings["bits_per_second"],
                max_lateness_ms=self.settings["max_lateness_ms"],
                input_modes=self.settings["input_modes"],
            )
            self.machine.press(inp)
            if self.machine.state != SAMPLING:  # input mode not allowed
                self.machine = None
            else:
                self.hold_target = self.target
        return self._after()

    def release(self, inp: str) -> TrainingResult | None:
        self._check()
        if inp not in INPUTS:
            raise EngineError(f"unknown input {inp!r}")
        self.inputs.release(inp)
        if self.machine:
            self.machine.release(inp)
        return self._after()

    def focus_out(self) -> TrainingResult | None:
        self._check()
        self.inputs.focus_lost()
        if self.machine:
            self.machine.focus_out()
        return self._after()

    def tick(self) -> TrainingResult | None:
        self._check()
        m = self.machine
        if m is None:
            return None
        try:
            m.tick()
        except Exception:  # noqa: BLE001 - an entropy failure keeps the bits read so far
            if m.state == SAMPLING:
                m._finish(False, "source_error")
        result = self._after()
        if result is not None and result.end == "source_error":
            self._end_sitting("failed")
            result.sitting_over = True
        return result

    def mark(self, hold_seq, note) -> bool:
        """Mark the latest written hold once. Returns whether a record was written."""
        self._check()
        if (
            self.ended
            or self.state == SAMPLING
            or self.last is None
            or hold_seq != self.last["seq"]
            or hold_seq in self.marked
            or not note_ok(note)
        ):
            return False
        self._persist("mark", hold=hold_seq, note=note)
        self.marked.add(hold_seq)
        self.last["note"] = note
        return True

    def stop(self, reason: str) -> TrainingResult | None:
        """End the sitting: ``user_stop`` or ``window_closed``. Seals a hold in
        progress first (nonempty holds are written before ``training_end``)."""
        if self.failed is not None or self.ended:
            return None
        result = None
        m = self.machine
        if m is not None and m.state == SAMPLING:
            m._finish(False, reason)
            result = self._after()
        elif m is not None:
            self.machine = None
        self._end_sitting(reason)
        if result is not None:
            result.sitting_over = True
        return result

    # --- internals ---------------------------------------------------------

    def _after(self) -> TrainingResult | None:
        m = self.machine
        if m is None or m.state != DONE or m.outcome is None:
            return None
        self.machine = None  # detach before any write
        return self._seal(m.outcome)

    def _seal(self, out: HoldOutcome) -> TrainingResult:
        target = self.hold_target
        n = len(out.bits)
        ones = sum(out.bits)
        walk = ones - (n - ones)
        end = "limit" if out.completed else out.reason or "release"
        if n == 0 or target is None:
            return TrainingResult(None, target, 0, 0, 0, end)
        matches = ones if target == 1 else n - ones
        rec = self._persist(
            "training_hold",
            target=target,
            input=out.input,
            started_at=out.started_at,
            ended_at=out.ended_at,
            end=end,
            n_bits=n,
            bits=bits_to_str(out.bits),
            offsets_us=out.offsets_us,
            max_lateness_us=out.max_lateness_us,
            ones=ones,
            matches=matches,
        )
        self.holds += 1
        self.tally.add(target, n, matches)
        self.last = {"seq": rec["seq"], "target": target, "n": n, "matches": matches, "end": end, "note": None}
        return TrainingResult(rec["seq"], target, n, walk, matches, end)

    def _end_sitting(self, reason: str) -> None:
        if self.ended:
            return
        self.ended = True
        if self.log is not None and self.failed is None:
            self._persist(
                "training_end", reason=reason, holds=self.holds, bits=self.tally.bits, matches=self.tally.matches
            )


# --------------------------------------------------------------------------
# Runner and views
# --------------------------------------------------------------------------


@dataclass
class TrainingView:
    phase: str  # armed | holding | ended
    target: str = ""  # "HI", "LO" or ""
    n: int = 0
    walk: int = 0
    last: dict | None = None
    sitting: dict = field(default_factory=dict)
    status: str = ""
    ended: bool = False
    seq: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


TARGET_WORD = {1: "HI", 0: "LO", None: ""}
FAILURE_TEXT = "stopped: a write or entropy error occurred"


class TrainingRunner(Runner):
    """The measured runner's loop with training events and views."""

    EVENTS = ("press", "release", "focus_lost", "closed", "stop", "alive", "target", "mark")

    def post(self, kind: str, arg=None, seq: int | None = None) -> None:
        if kind not in self.EVENTS:
            return
        with self._sample_gate:
            try:
                self.q.put_nowait((kind, arg, seq))
            except Exception:  # queue.Full
                self.overflow = True

    def run(self) -> str:
        c = self.c
        try:
            c.start_sitting()
        except (EngineError, OSError):
            self.end_reason = "failed"
            self._render(TrainingView("ended", status="could not start the training sitting", ended=True))
            return self.end_reason
        self._last_heard_ns = self.clock.monotonic_ns()
        self._arm()
        while not self.done:
            events = self._wait()
            try:
                for ev in events:
                    self._dispatch(*ev)
                    if self.done:
                        break
                if not self.done and (self.overflow or self.interrupted or self._silent()):
                    self._dispatch("closed", None, None)
                if not self.done:
                    with self._sample_gate:
                        if not self.q.empty() or self.overflow or self.interrupted:
                            continue
                        result = c.tick()
                    self._result(result)
            except (EngineError, OSError) as exc:
                self._fail(exc)
        return self.end_reason or "failed"

    def _sitting(self) -> dict:
        t = self.c.tally
        return {
            "holds": self.c.holds,
            "bits": t.bits,
            "matches": t.matches,
            "hi_bits": t.hi_bits,
            "hi_matches": t.hi_matches,
            "lo_bits": t.lo_bits,
            "lo_matches": t.lo_matches,
        }

    def _arm(self, status: str = "") -> None:
        c = self.c
        self._last_bits = -1
        view = TrainingView(
            "armed", target=TARGET_WORD[c.target], last=None if c.last is None else dict(c.last),
            sitting=self._sitting(), status=status,
        )
        self._render(view)
        self.armed_seq = view.seq

    def _dispatch(self, kind: str, arg, seq: int | None) -> None:
        c = self.c
        if kind == "press" and arg in ("key", "pointer"):
            fresh_cue = self.armed_seq is not None and seq == self.armed_seq
            self._result(c.press(arg, can_start=fresh_cue))
        elif kind == "release" and arg in ("key", "pointer"):
            self._result(c.release(arg))
        elif kind == "focus_lost":
            self._result(c.focus_out())
        elif kind == "target":
            if c.state != SAMPLING and c.set_target(arg):
                self._arm()
        elif kind == "mark":
            hold, note = arg if isinstance(arg, tuple) and len(arg) == 2 else (None, None)
            if c.mark(hold, note):
                self._arm()
        elif kind == "stop":
            self._finish_sitting("user_stop", "saved")
        elif kind == "closed":
            self._finish_sitting("window_closed", "closed")

    def _finish_sitting(self, reason: str, status: str) -> None:
        r = self.c.stop(reason)
        if r is not None:
            self._final_frame(r)
        self._end(reason, TrainingView("ended", last=None if self.c.last is None else dict(self.c.last),
                                       sitting=self._sitting(), status=status))

    def _final_frame(self, r: TrainingResult) -> None:
        # Only a bit read by the tick that ended the hold is still unseen.
        if r.n and r.n != self._last_bits:
            self._render(TrainingView("holding", target=TARGET_WORD[r.target], n=r.n, walk=r.walk))

    def _result(self, r: TrainingResult | None) -> None:
        c = self.c
        if r is not None:
            self.armed_seq = None
            self._final_frame(r)
            if r.sitting_over:
                self._end("failed" if r.end == "source_error" else "user_stop",
                          TrainingView("ended", last=None if c.last is None else dict(c.last),
                                       sitting=self._sitting(), status=FAILURE_TEXT))
                return
            status = "too short: nothing was recorded" if r.seq is None else ""
            self._arm(status)
            return
        if c.state == SAMPLING:
            n = c.n
            if n != self._last_bits:
                self._last_bits = n
                self._render(TrainingView("holding", target=TARGET_WORD[c.hold_target], n=n, walk=c.walk))

    def _end(self, reason: str, view) -> None:
        self.done = True
        self.end_reason = reason
        view.ended = True
        self._render(view, sync=True)

    def _fail(self, exc: Exception) -> None:
        self.done = True
        self.end_reason = "failed"
        self._render(TrainingView("ended", status=FAILURE_TEXT, ended=True), sync=True)


# --------------------------------------------------------------------------
# Reader (one reader for verify-log and progress)
# --------------------------------------------------------------------------


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _nonneg(v) -> bool:
    return _int(v) and v >= 0


def _str(v) -> bool:
    return isinstance(v, str)


SETTINGS_KEYS = {
    "bits_per_second": lambda v: _int(v) and 1 <= v <= 500,
    "max_lateness_ms": lambda v: _int(v) and v >= 1,
    "max_hold_bits": lambda v: _int(v) and 1 <= v <= MAX_HOLD_BITS,
    "input_modes": lambda v: isinstance(v, list) and len(v) > 0 and all(m in INPUTS for m in v),
    "source": _str,
    "generation": _str,
}

COMMON = {"v", "type", "session", "seq", "prev_hash", "at", "hash"}

SCHEMAS = {
    "training_start": {
        "app_version": _str,
        "ui": lambda v: v == "web",
        "settings": lambda v: isinstance(v, dict) and set(v) == set(SETTINGS_KEYS)
        and all(check(v[k]) for k, check in SETTINGS_KEYS.items()),
    },
    "training_hold": {
        "target": lambda v: v in (0, 1) and _int(v),
        "input": lambda v: v in INPUTS,
        "started_at": _str,
        "ended_at": _str,
        "end": lambda v: v in HOLD_ENDS,
        "n_bits": lambda v: _int(v) and v >= 1,
        "bits": lambda v: _str(v) and set(v) <= {"0", "1"},
        "offsets_us": lambda v: isinstance(v, list) and all(_int(x) for x in v),
        "max_lateness_us": _int,
        "ones": _nonneg,
        "matches": _nonneg,
    },
    "mark": {"hold": _nonneg, "note": note_ok},
    "training_end": {
        "reason": lambda v: v in END_REASONS,
        "holds": _nonneg,
        "bits": _nonneg,
        "matches": _nonneg,
    },
}


class _Bad(Exception):
    pass


@dataclass
class TrainingLog:
    tid: str
    valid: bool = True
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    start: dict | None = None
    holds: list[dict] = field(default_factory=list)
    marks: dict[int, str] = field(default_factory=dict)
    end: dict | None = None


def _check_record(rec: dict, i: int, prev: str, tid: str, st: TrainingLog) -> None:
    if rec.get("v") != TRAINING_SCHEMA_VERSION:
        raise _Bad(f"seq {i}: unsupported schema version")
    if rec.get("seq") != i:
        raise _Bad(f"line {i}: seq mismatch")
    if rec.get("prev_hash") != prev:
        raise _Bad(f"seq {i}: prev_hash mismatch")
    if rec.get("hash") != record_hash(rec):
        raise _Bad(f"seq {i}: hash mismatch")
    if rec.get("session") != tid:
        raise _Bad(f"seq {i}: session mismatch")
    rtype = rec.get("type")
    schema = SCHEMAS.get(rtype)
    if schema is None:
        raise _Bad(f"seq {i}: unknown record type")
    if set(rec) != COMMON | set(schema):
        raise _Bad(f"seq {i}: {rtype} fields")
    for k, check in schema.items():
        if not check(rec[k]):
            raise _Bad(f"seq {i}: {rtype}.{k} invalid")
    if st.end is not None:
        raise _Bad(f"seq {i}: record after training_end")
    if (i == 0) != (rtype == "training_start"):
        raise _Bad(f"seq {i}: training_start must be the first record and only there")
    if rtype == "training_hold":
        n, bits = rec["n_bits"], rec["bits"]
        if n > st.start["settings"]["max_hold_bits"]:
            raise _Bad(f"seq {i}: n_bits over the limit")
        if len(bits) != n:
            raise _Bad(f"seq {i}: bits length != n_bits")
        ones = bits.count("1")
        if rec["ones"] != ones or rec["matches"] != (ones if rec["target"] == 1 else n - ones):
            raise _Bad(f"seq {i}: ones/matches do not match bits")
        offs = rec["offsets_us"]
        if len(offs) != n or offs[0] < 0 or any(b <= a for a, b in zip(offs, offs[1:])):
            raise _Bad(f"seq {i}: offsets_us invalid")
    elif rtype == "mark":
        hold = rec["hold"]
        if not any(h["seq"] == hold for h in st.holds) or hold in st.marks:
            raise _Bad(f"seq {i}: mark of an unknown or already marked hold")
    elif rtype == "training_end":
        if (rec["holds"], rec["bits"], rec["matches"]) != (
            len(st.holds),
            sum(h["n_bits"] for h in st.holds),
            sum(h["matches"] for h in st.holds),
        ):
            raise _Bad(f"seq {i}: training_end totals do not match")


def _apply(rec: dict, st: TrainingLog) -> None:
    rtype = rec["type"]
    if rtype == "training_start":
        st.start = rec
    elif rtype == "training_hold":
        st.holds.append(rec)
    elif rtype == "mark":
        st.marks[rec["hold"]] = rec["note"]
    elif rtype == "training_end":
        st.end = rec


def read_training(dd: DataDir, tid: str) -> TrainingLog:
    """Verify a training log (section 24.3). May raise OSError."""
    st = TrainingLog(tid)
    state = read_log(training_path(dd, tid))
    if state.torn is not None:
        st.warnings.append("torn tail")
    lines = state.lines
    prev = ZERO_HASH
    for i, line in enumerate(lines):
        last = i == len(lines) - 1
        try:
            try:
                rec = parse_line(line)
            except CanonicalError as exc:
                raise _Bad(f"line {i}: {exc}") from exc
            _check_record(rec, i, prev, tid, st)
        except _Bad as exc:
            if last:
                st.warnings.append("damaged last record")
                break
            st.valid = False
            st.error = str(exc)
            return st
        _apply(rec, st)
        prev = rec["hash"]
    if st.start is None:
        st.warnings.append("empty")
    elif st.end is None:
        st.warnings.append("ended without close")
    return st


# --------------------------------------------------------------------------
# Progress (section 24.4)
# --------------------------------------------------------------------------


def _share(m: int, n: int) -> float | None:
    return m / n if n else None


def training_progress(dd: DataDir) -> dict:
    """Training section of Progress. Every hold of a valid log counts once."""
    from antenna.progress import luck_range

    sittings: list[dict] = []
    empty: list[dict] = []
    invalid: list[str] = []
    marks: list[dict] = []
    total = Tally()
    seconds = 0.0
    for tid in training_ids(dd):
        try:
            log = read_training(dd, tid)
        except OSError:
            invalid.append(tid)  # this file cannot be read; the others still count
            continue
        if not log.valid:
            invalid.append(tid)
            continue
        if log.start is None:
            empty.append({"id": tid, "warnings": log.warnings})
            continue
        rate = log.start["settings"]["bits_per_second"]
        t = Tally()
        for h in log.holds:
            t.add(h["target"], h["n_bits"], h["matches"])
            if h["seq"] in log.marks:
                marks.append(
                    {
                        "id": tid,
                        "at": h["ended_at"],
                        "target": "HI" if h["target"] == 1 else "LO",
                        "n": h["n_bits"],
                        "share": h["matches"] / h["n_bits"],
                        "note": log.marks[h["seq"]],
                    }
                )
        for k in ("bits", "matches", "hi_bits", "hi_matches", "lo_bits", "lo_matches"):
            setattr(total, k, getattr(total, k) + getattr(t, k))
        secs = t.bits / rate
        seconds += secs
        sittings.append(
            {
                "id": tid,
                "started_at": log.start["at"],
                "date": log.start["at"][:10],
                "holds": len(log.holds),
                "minutes": round(secs / 60, 1),
                "bits": t.bits,
                "rate": _share(t.matches, t.bits),
                "luck": list(luck_range(t.bits)) if t.bits else None,
                "hi": _share(t.hi_matches, t.hi_bits),
                "hi_bits": t.hi_bits,
                "lo": _share(t.lo_matches, t.lo_bits),
                "lo_bits": t.lo_bits,
                "warnings": log.warnings,
            }
        )
    sittings.sort(key=lambda r: (r["started_at"], r["id"]))
    marks.sort(key=lambda m: m["at"], reverse=True)
    totals = None
    if sittings:
        totals = {
            "sittings": len(sittings),
            "holds": sum(s["holds"] for s in sittings),
            "bits": total.bits,
            "matches": total.matches,
            "rate": _share(total.matches, total.bits),
            "luck": list(luck_range(total.bits)) if total.bits else None,
            "hi": _share(total.hi_matches, total.hi_bits),
            "hi_bits": total.hi_bits,
            "lo": _share(total.lo_matches, total.lo_bits),
            "lo_bits": total.lo_bits,
            "minutes": round(seconds / 60, 1),
        }
    return {"sittings": sittings, "totals": totals, "marks": marks[:20], "empty": empty, "invalid": invalid}


MARKS_CAVEAT = "picked after seeing the result, so they say nothing about chance"


def text_lines(data: dict) -> list[str]:
    from antenna.progress import verdict

    def pct(x, d=1):
        return "n/a" if x is None else f"{100 * x:.{d}f}%"

    out: list[str] = []
    rows = data["sittings"]
    if not rows and not data["empty"] and not data["invalid"]:
        return out
    out.append("Training (live feedback, you choose HI or LO and how long to hold):")
    out.append("")
    if rows:
        head = ("DATE", "SITTING", "HOLDS", "MINUTES", "BITS", "YOUR WAY", "LUCK RANGE", "HI", "LO")
        table: list[tuple[str, ...]] = [head]
        for r in rows:
            luck = "n/a" if r["luck"] is None else f"{pct(r['luck'][0])}-{pct(r['luck'][1])}"
            note = f"  ({', '.join(r['warnings'])})" if r["warnings"] else ""
            table.append((r["date"], r["id"].rsplit("-", 1)[-1], str(r["holds"]), f"{r['minutes']:g}",
                          f"{r['bits']:,}", pct(r["rate"]), luck, pct(r["hi"]), pct(r["lo"]) + note))
        widths = [max(len(t[i]) for t in table) for i in range(len(head))]
        for t in table:
            out.append("  ".join(c.ljust(w) for c, w in zip(t, widths)).rstrip())
        tot = data["totals"]
        out.append("")
        if tot["rate"] is None:
            out.append("All training: no bits yet.")
        else:
            out.append(
                f"All training: {pct(tot['rate'], 2)} of {tot['bits']:,} bits went your way "
                f"(HI {pct(tot['hi'], 2)} of {tot['hi_bits']:,}, LO {pct(tot['lo'], 2)} of {tot['lo_bits']:,}; "
                f"{tot['minutes']:g} minutes of holding)."
            )
            out.append(
                f"  Luck alone usually lands between {pct(tot['luck'][0], 2)} and {pct(tot['luck'][1], 2)} "
                f"for this many bits: {verdict(tot['rate'], tot['luck'])}."
            )
    for e in data["empty"]:
        out.append(f"Training {e['id']}: {', '.join(e['warnings'])}.")
    for tid in data["invalid"]:
        out.append(f"Training {tid}: failed verification (see `antenna verify-log`).")
    if data["marks"]:
        out.append("")
        out.append(f"Holds you marked as felt right ({MARKS_CAVEAT}):")
        for m in data["marks"]:
            note = f"  \"{m['note']}\"" if m["note"] else ""
            out.append(f"  {m['at'][:16].replace('T', ' ')}  {m['target']}  {pct(m['share'])} of {m['n']}{note}")
    return out
