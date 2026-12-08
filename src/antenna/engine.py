"""Hold engine (spec sections 8, 21.4, 21.5). Never imports tkinter.

Three layers, all driven by explicit calls so tests can script them:

- ``SpaceFilter`` turns raw Space key events into accepted press/release
  events, coalescing X11 auto-repeat release/press pairs.
- ``HoldMachine`` runs one slot: ARMED -> SAMPLING -> DONE.
- ``SessionController`` sequences slots and writes all records. It does file
  I/O only between holds, never between an accepted press and completion.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from antenna.clock import Clock, utc_iso
from antenna.encoding import bits_to_str
from antenna.protocol import Slot, append_checkpoint, slots_from_assignment
from antenna.sources import BitSource
from antenna.store import ChainLog, DataDir, StoreError

NS_PER_MS = 1_000_000
NS_PER_S = 1_000_000_000

ARMED = "armed"
SAMPLING = "sampling"
DONE = "done"

ABORT_REASONS = ("release", "focus_lost", "window_closed", "timing", "crash")


class EngineError(RuntimeError):
    pass


class SpaceFilter:
    """Raw Space events -> accepted events ("press" / "release").

    A raw release becomes *pending*. A raw press with the same X event time
    within the settle window is X11 auto-repeat: both are discarded. A press
    with a different time, or the settle timer expiring, accepts the release.
    A press while the key is already down (and nothing pending) is a
    Windows/macOS auto-repeat or a key held since an earlier slot: ignored.
    """

    def __init__(self, settle_ms: int, clock: Clock):
        self.settle_ns = settle_ms * NS_PER_MS
        self.clock = clock
        self.down = False
        self.pending_event_time: int | None = None
        self.pending_at: int | None = None

    @property
    def pending(self) -> bool:
        return self.pending_at is not None

    def settle_deadline_ns(self) -> int | None:
        return None if self.pending_at is None else self.pending_at + self.settle_ns

    def raw_release(self, event_time: int | None) -> list[str]:
        if self.pending or not self.down:
            return []
        self.pending_event_time = event_time
        self.pending_at = self.clock.monotonic_ns()
        return []

    def raw_press(self, event_time: int | None) -> list[str]:
        if self.pending:
            same = event_time is not None and event_time == self.pending_event_time
            within = self.clock.monotonic_ns() < self.settle_deadline_ns()
            self.pending_event_time = self.pending_at = None
            if same and within:
                return []  # X11 auto-repeat pair; key still down
            # genuine release followed by a new press
            self.down = True
            return ["release", "press"]
        if self.down:
            return []
        self.down = True
        return ["press"]

    def poll(self) -> list[str]:
        if self.pending and self.clock.monotonic_ns() >= self.settle_deadline_ns():
            self.pending_event_time = self.pending_at = None
            self.down = False
            return ["release"]
        return []

    def focus_lost(self) -> None:
        # We cannot observe the key while unfocused: treat it as down until a
        # release is seen, so a key held across focus loss cannot start a hold.
        self.down = True
        self.pending_event_time = self.pending_at = None


@dataclass
class HoldOutcome:
    completed: bool
    reason: str | None
    input: str | None
    started_at: str | None
    ended_at: str
    bits: list[int] = field(default_factory=list)
    offsets_us: list[int] = field(default_factory=list)
    max_lateness_us: int = 0


class HoldMachine:
    """One slot's hold. Feed it accepted input events and ticks."""

    def __init__(
        self,
        source: BitSource,
        clock: Clock,
        *,
        hold_bits: int,
        bits_per_second: int,
        max_lateness_ms: int,
        input_modes: list[str],
        space: SpaceFilter,
    ):
        self.source = source
        self.clock = clock
        self.hold_bits = hold_bits
        self.rate = bits_per_second
        self.max_lateness_ns = max_lateness_ms * NS_PER_MS
        self.input_modes = list(input_modes)
        self.space = space
        self.state = ARMED
        self.owner: str | None = None
        self.t0: int | None = None
        self.started_at: str | None = None
        self.bits: list[int] = []
        self.offsets_us: list[int] = []
        self.max_lateness_us = 0
        self.outcome: HoldOutcome | None = None
        self.token = object()  # identifies this hold for scheduled callbacks

    # --- schedule ------------------------------------------------------

    def deadline_ns(self, i: int) -> int:
        assert self.t0 is not None
        return self.t0 + (i * NS_PER_S) // self.rate

    @property
    def blocked(self) -> bool:
        return self.owner == "space" and self.space.pending

    def next_wakeup_ns(self) -> int | None:
        if self.state != SAMPLING:
            return None
        if self.blocked:
            return self.space.settle_deadline_ns()
        return self.deadline_ns(len(self.bits))

    # --- events --------------------------------------------------------

    def press(self, inp: str) -> None:
        if inp not in self.input_modes or self.state != ARMED:
            return
        self.owner = inp
        self.t0 = self.clock.monotonic_ns()
        self.started_at = utc_iso(self.clock.utc_now())
        self.state = SAMPLING
        self._read()  # bit 0 is read in the press handler

    def release(self, inp: str) -> None:
        if self.state == SAMPLING and inp == self.owner:
            self._finish(False, "release")

    def focus_out(self) -> None:
        if self.state in (ARMED, SAMPLING):
            self._finish(False, "focus_lost")

    def close(self) -> None:
        if self.state in (ARMED, SAMPLING):
            self._finish(False, "window_closed")

    def tick(self) -> None:
        """Read the next bit if it is due and no release is pending."""
        if self.state != SAMPLING or self.blocked:
            return
        if self.clock.monotonic_ns() < self.deadline_ns(len(self.bits)):
            return
        self._read()

    # --- internals -----------------------------------------------------

    def _read(self) -> None:
        i = len(self.bits)
        bit = self.source.read_bits(1)[0]
        now = self.clock.monotonic_ns()  # timestamp the acquisition itself
        lateness = now - self.deadline_ns(i)
        self.bits.append(1 if bit else 0)
        self.offsets_us.append((now - self.t0) // 1000)
        self.max_lateness_us = max(self.max_lateness_us, lateness // 1000)
        if lateness > self.max_lateness_ns:
            self._finish(False, "timing")
        elif len(self.bits) == self.hold_bits:
            self._finish(True, None)

    def _finish(self, completed: bool, reason: str | None) -> None:
        self.state = DONE
        self.outcome = HoldOutcome(
            completed=completed,
            reason=reason,
            input=self.owner,
            started_at=self.started_at,
            ended_at=utc_iso(self.clock.utc_now()),
            bits=list(self.bits),
            offsets_us=list(self.offsets_us),
            max_lateness_us=self.max_lateness_us,
        )


@dataclass
class SlotView:
    """What the UI may show for the current slot."""

    slot: int
    total: int
    condition: str
    declared_bit: int | None


@dataclass
class SealResult:
    slot: int
    completed: bool
    reason: str | None
    feedback_matches: int | None = None  # set only for delayed feedback
    feedback_n: int | None = None
    last: bool = False  # the session's final slot; call after_display() to finalize


class SessionController:
    """Runs one sitting of a session. Caller holds the data lock and has run
    verification and additive recovery first."""

    def __init__(self, dd: DataDir, session: str, source: BitSource, clock: Clock, *, test_mode: bool = False):
        if not source.experimental and not test_mode:
            raise EngineError(f"source {source.name!r} is not experimental; refused outside test mode")
        self.dd = dd
        self.session = session
        self.source = source
        self.clock = clock
        self.public = ChainLog(dd.public_path(session), session, clock)
        self.vault = ChainLog(dd.vault_path(session), session, clock)
        pub = self.public.records
        if not pub or pub[0]["type"] != "plan":
            raise EngineError("session has no plan")
        self.plan = pub[0]
        self.settings = self.plan["settings"]
        if (self.settings["source"], self.settings["generation"]) != (source.name, source.generation):
            raise EngineError(
                f"plan source {self.settings['source']!r}/{self.settings['generation']!r} != "
                f"runtime source {source.name!r}/{source.generation!r}"
            )
        assignment = self.vault.records[0]
        if assignment["type"] != "assignment":
            raise EngineError("vault has no assignment")
        self.slots: list[Slot] = slots_from_assignment(assignment)
        terminal = [r for r in pub if r["type"] in ("hold", "aborted")]
        self.next_slot = len(terminal)
        self.sitting = sum(1 for r in pub if r["type"] == "sitting_start")
        shown = sum(1 for r in pub if r["type"] == "shown")
        if shown != self.next_slot or self._sitting_open(pub):
            raise EngineError("session needs recovery before a new sitting")
        self.space = SpaceFilter(self.settings["release_settle_ms"], clock)
        self.machine: HoldMachine | None = None
        self.current: Slot | None = None
        self.in_sitting = False
        self.finished = self.next_slot >= len(self.slots)
        self.failed: Exception | None = None
        self._pending_final = False

    @staticmethod
    def _sitting_open(pub: list[dict]) -> bool:
        open_ = False
        for r in pub:
            if r["type"] == "sitting_start":
                open_ = True
            elif r["type"] == "sitting_end":
                open_ = False
        return open_

    # --- public API used by the UI -------------------------------------

    @property
    def total(self) -> int:
        return len(self.slots)

    @property
    def current_declared_bit(self) -> int | None:
        """Hook for SimulatedSenderSource in tests. Not used by any decoder."""
        return None if self.current is None else self.current.declared_bit

    def _check_usable(self) -> None:
        if self.failed is not None:
            raise EngineError(f"sitting failed earlier ({self.failed!r}); run `antenna recover`")

    def _persist(self, fn, *a, **k):
        """Run a write; on any failure the controller fails closed."""
        try:
            return fn(*a, **k)
        except Exception as exc:
            self.failed = exc
            self.machine = None
            raise EngineError(f"could not write the log ({exc!r}); the sitting is closed") from exc

    def start_sitting(self) -> None:
        self._check_usable()
        if self.finished:
            raise EngineError("session is already complete")
        self.sitting += 1
        self._persist(self.public.append, "sitting_start", sitting=self.sitting, next_slot=self.next_slot)
        self.in_sitting = True

    def show_next(self) -> SlotView:
        """Write `shown` and arm the next slot."""
        self._check_usable()
        if not self.in_sitting or self.machine is not None or self.finished or self._pending_final:
            raise EngineError("cannot show a slot now")
        slot = self.slots[self.next_slot]
        self._persist(self.public.append, "shown", slot=slot.slot, condition=slot.condition)
        self.current = slot
        self.machine = HoldMachine(
            self.source,
            self.clock,
            hold_bits=self.settings["hold_bits"],
            bits_per_second=self.settings["bits_per_second"],
            max_lateness_ms=self.settings["max_lateness_ms"],
            input_modes=self.settings["input_modes"],
            space=self.space,
        )
        return SlotView(slot.slot, self.total, slot.condition, slot.declared_bit)

    def mouse_press(self) -> SealResult | None:
        self._check_usable()
        if self.machine:
            self.machine.press("mouse")
        return self._after_event()

    def mouse_release(self) -> SealResult | None:
        self._check_usable()
        if self.machine:
            self.machine.release("mouse")
        return self._after_event()

    def space_press(self, event_time: int | None) -> SealResult | None:
        self._check_usable()
        self._dispatch_space(self.space.raw_press(event_time))
        return self._after_event()

    def space_release(self, event_time: int | None) -> SealResult | None:
        self._check_usable()
        self._dispatch_space(self.space.raw_release(event_time))
        return self._after_event()

    def focus_out(self) -> SealResult | None:
        self._check_usable()
        self.space.focus_lost()
        if self.machine:
            self.machine.focus_out()
        return self._after_event()

    def tick(self) -> SealResult | None:
        self._check_usable()
        self._dispatch_space(self.space.poll())
        if self.machine:
            self.machine.tick()
        return self._after_event()

    def next_wakeup_ns(self) -> int | None:
        if self.failed is not None:
            return None
        cands = []
        if self.machine is not None:
            w = self.machine.next_wakeup_ns()
            if w is not None:
                cands.append(w)
        s = self.space.settle_deadline_ns()
        if s is not None:
            cands.append(s)
        return min(cands) if cands else None

    @property
    def state(self) -> str | None:
        return None if self.machine is None else self.machine.state

    @property
    def progress(self) -> tuple[int, int]:
        if self.machine is None:
            return (0, self.settings["hold_bits"])
        return (len(self.machine.bits), self.machine.hold_bits)

    def after_display(self, result: SealResult) -> None:
        """Called once the UI has shown a sealed result: records the reveal for
        delayed feedback, then finalizes the session if this was the last slot."""
        self._check_usable()
        if result.feedback_matches is not None:
            self._persist(self.public.append, "reveal", slot=result.slot)
        if result.last and self._pending_final:
            self._complete()

    def stop(self, reason: str) -> None:
        """End the sitting ('user_stop' or 'window_closed'). Raises EngineError on a
        write failure; ``failed`` is then set and the logs are left for recovery."""
        if self.failed is not None:
            return
        if self.machine is not None and self.machine.state in (ARMED, SAMPLING):
            self.machine.close()
            self._after_event()
        if self._pending_final:
            self._complete()
            return
        if self.in_sitting:
            self._persist(self.public.append, "sitting_end", sitting=self.sitting, reason=reason)
            self.in_sitting = False
            self._persist(append_checkpoint, self.dd, self.session, self.clock)

    # --- internals -----------------------------------------------------

    def _dispatch_space(self, events: list[str]) -> None:
        for ev in events:
            if self.machine is None:
                continue
            if ev == "press":
                self.machine.press("space")
            elif ev == "release":
                self.machine.release("space")

    def _after_event(self) -> SealResult | None:
        m = self.machine
        if m is None or m.state != DONE or m.outcome is None:
            return None
        # Detach the machine before any write, so a failed write can never be
        # retried by a later input event (no second terminal record).
        self.machine = None
        return self._seal(m.outcome)

    def _seal(self, out: HoldOutcome) -> SealResult:
        slot = self.current
        assert slot is not None
        result = SealResult(slot.slot, out.completed, out.reason)
        if out.completed:
            self._persist(
                self.public.append,
                "hold",
                slot=slot.slot,
                input=out.input,
                started_at=out.started_at,
                ended_at=out.ended_at,
                n_bits=len(out.bits),
                bits=bits_to_str(out.bits),
                offsets_us=out.offsets_us,
                max_lateness_us=out.max_lateness_us,
                source=self.source.name,
                generation=self.source.generation,
            )
            ones = sum(out.bits)
            n = len(out.bits)
            matches = None
            if slot.declared_bit is not None:
                matches = ones if slot.declared_bit == 1 else n - ones
            self._persist(
                self.vault.append,
                "score",
                slot=slot.slot,
                declared_bit=slot.declared_bit,
                n_bits=n,
                ones=ones,
                matches=matches,
                recovered=False,
            )
            if self.settings["feedback"] == "delayed" and matches is not None:
                result.feedback_matches = matches
                result.feedback_n = n
        else:
            self._persist(
                self.public.append,
                "aborted",
                slot=slot.slot,
                reason=out.reason,
                input=out.input,
                started_at=out.started_at,
                n_bits=len(out.bits),
                bits=bits_to_str(out.bits),
                offsets_us=out.offsets_us,
                source=self.settings["source"],
                generation=self.settings["generation"],
            )
        self.current = None
        self.next_slot += 1
        if self.next_slot >= len(self.slots):
            result.last = True
            self._pending_final = True
        return result

    def _complete(self) -> None:
        self._pending_final = False
        self.finished = True
        if self.in_sitting:
            self._persist(self.public.append, "sitting_end", sitting=self.sitting, reason="session_complete")
            self.in_sitting = False
        self._persist(self.public.append, "session_end", **session_end_fields(self.public.records))
        self._persist(append_checkpoint, self.dd, self.session, self.clock)


def session_end_fields(public: list[dict]) -> dict:
    aborted = [r for r in public if r["type"] == "aborted"]
    by_reason: dict[str, int] = {}
    for r in aborted:
        by_reason[r["reason"]] = by_reason.get(r["reason"], 0) + 1
    return {
        "completed": sum(1 for r in public if r["type"] == "hold"),
        "aborted": len(aborted),
        "aborted_by_reason": by_reason,
    }


__all__ = [
    "ABORT_REASONS",
    "ARMED",
    "DONE",
    "SAMPLING",
    "EngineError",
    "HoldMachine",
    "HoldOutcome",
    "SealResult",
    "SessionController",
    "SlotView",
    "SpaceFilter",
    "StoreError",
    "session_end_fields",
]
