"""The runner: one thread that owns the engine (spec section 21.4).

Front ends only call ``post`` (thread-safe, bounded) and receive views
through their ``render`` callback, which the runner calls from its own
thread. Rules:

- Before every read (including bit 0), every event already queued is
  processed, so an event that arrived before a deadline always wins.
- Every view carries a sequence number. Front ends stamp each input with
  the number of the last view they had displayed; a press can start a hold
  only if it was made with the current slot's cue on screen.
- ``render(view, sync=True)`` returns whether the front end acknowledged
  displaying it; ``reveal`` is recorded before feedback is sent.
- With ``liveness_s`` set (web), the front end must send some event at least
  that often; silence or queue overflow counts as the front end lost.
"""

from __future__ import annotations

import queue
import threading
from dataclasses import asdict, dataclass
from typing import Callable

from antenna.clock import Clock
from antenna.engine import SAMPLING, EngineError, SealResult, SessionController

INSTRUCTIONS = {
    1: ("HI", "push the stream up"),
    0: ("LO", "push the stream down"),
    None: ("BASELINE", "hold, don't send"),
}

ABORT_TEXT = {
    "release": "released early",
    "focus_lost": "focus lost",
    "window_closed": "closed",
    "timing": "timing fault",
}

HINT_BETWEEN = "enter  next      esc  stop"

FAILURE_TEXT = "stopped: a write or entropy error occurred; run recovery"


def _fail_text(exc: Exception) -> str:
    # Never show raw exception text (which can include file paths, hash
    # bytes or other internals) on the page; fixed text for every failure
    # mode. The record left by the engine is still there for `recover`.
    return FAILURE_TEXT

EVENTS = ("press", "release", "focus_lost", "closed", "next", "stop", "alive")
QUEUE_MAX = 256


@dataclass
class View:
    """Everything a front end may show. Never contains bits or running scores;
    `status` carries a match count only for a sealed target hold under
    delayed feedback."""

    phase: str  # ready | armed | holding | sealed | complete | stopped
    word: str = ""
    sub: str = ""
    count: str = ""
    progress: float = 0.0
    status: str = ""
    hint: str = ""
    ended: bool = False
    seq: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


Render = Callable[..., bool]  # render(view, sync=False) -> displayed


class Runner:
    def __init__(
        self,
        controller: SessionController,
        clock: Clock,
        render: Render,
        *,
        arm_hint: str = "hold space, or press anywhere",
        idle_wait_s: float = 0.5,
        liveness_s: float | None = None,
    ):
        self.c = controller
        self.clock = clock
        self.render = render
        self.arm_hint = arm_hint
        self.idle_wait_s = idle_wait_s
        self.liveness_ns = None if liveness_s is None else int(liveness_s * 1e9)
        self.q: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
        self._sample_gate = threading.Lock()
        self.overflow = False
        self.interrupted = False  # set from a signal handler (no locks there)
        self.done = False
        self.end_reason: str | None = None
        self._word = ""
        self._last_bits = -1
        self._seq = 0
        self.armed_seq: int | None = None
        self._last_heard_ns = clock.monotonic_ns()

    # --- called from any thread ---------------------------------------------

    def post(self, kind: str, arg: str | None = None, seq: int | None = None) -> None:
        if kind not in EVENTS:
            return
        with self._sample_gate:
            try:
                self.q.put_nowait((kind, arg, seq))
            except queue.Full:
                self.overflow = True

    # --- the loop -----------------------------------------------------------

    def run(self) -> str:
        """Run one sitting. Returns 'complete', 'user_stop', 'window_closed' or 'failed'."""
        try:
            self.c.start_sitting()
        except (EngineError, OSError):
            self.end_reason = "failed"
            self._render(View("stopped", word="stopped", status="could not start the sitting", ended=True))
            return self.end_reason
        self._last_heard_ns = self.clock.monotonic_ns()
        self._render(View("ready", word="ready", count=self._count(), hint=HINT_BETWEEN))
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
                        result = self.c.tick()
                    self._result(result)
            except (EngineError, OSError) as exc:
                self._fail(exc)
        return self.end_reason or "failed"

    def _silent(self) -> bool:
        # Liveness guards a hold against a lost release; between slots a
        # hidden or idle page is fine (a closed page closes its stream).
        if self.liveness_ns is None or self.c.state != SAMPLING:
            return False
        return self.clock.monotonic_ns() - self._last_heard_ns > self.liveness_ns

    def _wait(self) -> list[tuple]:
        now = self.clock.monotonic_ns()
        w = self.c.next_wakeup_ns()
        timeout = self.idle_wait_s if w is None else max(0.0, (w - now) / 1e9)
        if self.liveness_ns is not None and self.c.state == SAMPLING:
            timeout = min(timeout, max(0.0, (self._last_heard_ns + self.liveness_ns - now) / 1e9) + 0.001)
        events = []
        try:
            events.append(self.q.get(timeout=timeout))
        except queue.Empty:
            pass
        while True:  # drain everything already queued before any read
            try:
                events.append(self.q.get_nowait())
            except queue.Empty:
                break
        if events:
            self._last_heard_ns = self.clock.monotonic_ns()
        return events

    # --- events -------------------------------------------------------------

    def _dispatch(self, kind: str, arg: str | None, seq: int | None) -> None:
        c = self.c
        if kind == "press" and arg in ("key", "pointer"):
            fresh_cue = self.armed_seq is not None and seq == self.armed_seq
            self._result(c.press(arg, can_start=fresh_cue))
        elif kind == "release" and arg in ("key", "pointer"):
            self._result(c.release(arg))
        elif kind == "focus_lost":
            self._result(c.focus_out())
        elif kind == "next":
            if c.machine is None and not c.finished and not c._pending_final:
                view = c.show_next()
                key = view.declared_bit if view.condition == "target" else None
                self._word, sub = INSTRUCTIONS[key]
                self._last_bits = -1
                armed = View("armed", word=self._word, sub=sub, count=f"{view.slot + 1} / {view.total}",
                             hint=self.arm_hint)
                self._render(armed)
                self.armed_seq = armed.seq
        elif kind == "stop":
            if c.machine is None:  # ignored during a slot
                c.stop("user_stop")
                self._end("user_stop", View("stopped", word="stopped", status="sitting saved", hint="you can close this"))
        elif kind == "closed":
            c.stop("window_closed")
            self._end("window_closed", View("stopped", word="closed"))
        # "alive" only refreshes the liveness timer (done in _wait)

    def _result(self, r: SealResult | None) -> None:
        c = self.c
        if r is not None:
            self._sealed(r)
            return
        if c.state == SAMPLING:
            done, total = c.progress
            if done != self._last_bits:
                self._last_bits = done
                self._render(View("holding", word=self._word, count=self._count(), progress=done / total))

    def _sealed(self, r: SealResult) -> None:
        self.armed_seq = None
        if r.completed:
            msg = "sealed"
            if r.feedback_matches is not None:
                self.c.record_disclosure(r)
                msg = f"sealed · matches {r.feedback_matches} / {r.feedback_n}"
        else:
            msg = f"{ABORT_TEXT.get(r.reason or '', r.reason or 'aborted')} · slot used"
        hint = "" if r.last else "release, then  enter"
        view = View("sealed", word=self._word, count=self._count(True), progress=1.0 if r.completed else 0.0,
                    status=msg, hint=hint)
        self._render(view, sync=True)
        self.c.after_display(r, displayed=False)
        if r.last:
            self._end("complete", View("complete", word="complete", status=msg, hint="you can close this"))

    # --- helpers ------------------------------------------------------------

    def _count(self, current: bool = False) -> str:
        n = self.c.next_slot if current else self.c.next_slot + 1
        return f"{min(max(n, 1), self.c.total)} / {self.c.total}"

    def _end(self, reason: str, view: View) -> None:
        self.done = True
        self.end_reason = reason
        view.ended = True
        self._render(view, sync=True)

    def _fail(self, exc: Exception) -> None:
        self.done = True
        self.end_reason = "failed"
        self._render(View("stopped", word="stopped", status=_fail_text(exc), ended=True), sync=True)

    def _render(self, view: View, sync: bool = False) -> bool:
        self._seq += 1
        view.seq = self._seq
        try:
            return bool(self.render(view, sync=sync))
        except Exception:  # noqa: BLE001 - a broken front end must not break the log
            self.post("closed")
            return False


__all__ = ["EVENTS", "Runner", "View"]
