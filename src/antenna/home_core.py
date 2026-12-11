"""Session home operations layer (spec section 22). No HTTP here.

One worker thread (``OpWorker``) runs every store/verify/recovery/analysis
operation; everything else in this module is pure logic that the worker
calls through. Only ``verify_session``, ``additive_recover``,
``repair_torn``, ``repair_checkpoints``, ``checkpoint_log_errors`` and
``analyze`` ever touch a vault file, so this module reaches vaults only
through those functions (never ``.vault_path``/``.vault_dir``/``.stream_path``).

Diagnostics are a fixed, closed vocabulary of codes with fixed text
(section 22.4): callers never see a raw verifier/recovery message, a
record value, a hash or a quarantine filename.
"""

from __future__ import annotations

import copy
import queue
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable

from antenna.analysis import INTERPRETATION, analyze
from antenna.clock import Clock
from antenna.config import Config, ConfigError
from antenna.protocol import SessionIdCollision, new_session
from antenna.recovery import RecoveryRefused, additive_recover, repair_torn
from antenna.recovery import repair_checkpoints as _recovery_repair_checkpoints
from antenna.sources import OsEntropySource
from antenna.store import DataDir, chain_errors, read_log
from antenna.verify import checkpoint_log_errors, verify_session

# --------------------------------------------------------------------------
# Fixed diagnostic codes (never raw verifier/recovery text).
# --------------------------------------------------------------------------

CODE_TEXT: dict[str, str] = {
    "ok": "Verification passed.",
    "torn_tail": "The log has a torn tail from an incomplete write.",
    "missing_log": "The public log is missing.",
    "chain_broken": "Verification found a structural or schema error.",
    "needs_recovery": "The session needs additive recovery before it can be used.",
    "refused": "Recovery was refused; nothing was changed.",
    "io_error": "An I/O error occurred reading session files.",
    "checkpoints_damaged": "The checkpoint log is damaged.",
    "bad_request": "The request was invalid.",
    "not_eligible": "This action is not available for this session's status.",
    "no_complete_sessions": "No complete sessions are available to report on.",
    "failed": "The session failed verification.",
    "torn": "The session's log has a torn tail.",
    "failed_after_peek": "Verification failed after the peek was recorded.",
}

STATUS_PRIORITY = ("missing", "torn", "failed", "needs recovery", "complete", "in progress", "planned")

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


# --------------------------------------------------------------------------
# OpWorker (section 22.2)
# --------------------------------------------------------------------------


class Reservation:
    """A held slot on the single operation reservation. Opaque to callers;
    only the object ``reserve`` returned (by identity) can run or release."""

    __slots__ = ("kind",)

    def __init__(self, kind: str):
        self.kind = kind


class OpWorker:
    """One dedicated worker thread; the only thread that touches the store."""

    def __init__(self):
        self._lock = threading.Lock()
        self._released = threading.Condition(self._lock)
        self._stopped = False
        self._held: Reservation | None = None
        self._shutting_down = False
        self._queue: "queue.SimpleQueue[Any]" = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    # -- reservation ------------------------------------------------------

    def reserve(self, kind: str) -> Reservation | None:
        """Non-blocking atomic acquire of the single operation reservation."""
        with self._lock:
            if self._shutting_down or self._held is not None:
                return None
            self._held = Reservation(kind)
            return self._held

    def _check_holder(self, reservation: Reservation) -> None:
        if reservation is None or reservation is not self._held:
            raise RuntimeError("not the current reservation")

    def release(self, reservation: Reservation) -> None:
        with self._lock:
            self._check_holder(reservation)
            self._held = None
            self._released.notify_all()

    @property
    def busy(self) -> str | None:
        with self._lock:
            if self._shutting_down:
                return "shutting_down"
            return None if self._held is None else self._held.kind

    # -- running work on the worker thread --------------------------------

    def run(self, reservation: Reservation, fn: Callable[..., Any], *args, **kwargs) -> Any:
        """Execute fn(*args, **kwargs) on the worker thread; re-raise its exception here."""
        with self._lock:
            if self._stopped:
                raise RuntimeError("the operation worker has stopped")
            self._check_holder(reservation)
        box: dict[str, Any] = {}
        done = threading.Event()

        def task() -> None:
            try:
                box["value"] = fn(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - re-raised to the caller below
                box["exc"] = exc
            finally:
                done.set()

        self._queue.put(task)
        done.wait()
        if "exc" in box:
            raise box["exc"]
        return box["value"]

    def _loop(self) -> None:
        while True:
            task = self._queue.get()
            if task is None:
                return
            task()

    # -- shutdown (section 22.2) ------------------------------------------

    def request_shutdown(self) -> None:
        """Refuse new reservations from now on. A held reservation keeps working."""
        with self._lock:
            self._shutting_down = True

    def shutdown(self, timeout: float | None = None) -> bool:
        """Refuse new reservations, wait until the held one (if any) is released,
        then stop the thread. A held reservation can still ``run`` until it is
        released, so a sitting can make its final writes. Returns False if the
        reservation was still held after ``timeout`` (the thread is left running)."""
        with self._lock:
            self._shutting_down = True
            if not self._released.wait_for(lambda: self._held is None, timeout):
                return False
            self._stopped = True
        self._queue.put(None)
        self._thread.join()
        return True


# --------------------------------------------------------------------------
# Status / listing (section 22.3, 22.4)
# --------------------------------------------------------------------------


def _validated_checkpoint_targets(dd: DataDir) -> list[str]:
    """Checkpoint target ids that are safe to enumerate: the checkpoint log's
    structural chain and hashes must verify (otherwise nothing in it is
    trusted), and each id must match a strict safe pattern -- no '/', no
    '..', no absolute paths -- so a damaged record can never be used to
    build a path outside the sessions directory."""
    st = read_log(dd.checkpoints_path)
    if not st.exists:
        return []
    if chain_errors(st, "*"):
        return []  # the checkpoint log itself is untrusted; the banner covers this
    targets = {
        r["target_session"]
        for r in st.good_records
        if r.get("type") == "checkpoint" and isinstance(r.get("target_session"), str)
    }
    return sorted(t for t in targets if _SAFE_ID.match(t))


def _all_ids(dd: DataDir) -> list[str]:
    return sorted(set(dd.session_ids()) | set(_validated_checkpoint_targets(dd)))


def _classify(dd: DataDir, sid: str) -> tuple[str, Any]:
    """Return (status, SessionCheck). May raise OSError."""
    chk = verify_session(dd, sid)
    if not chk.public.exists:
        return "missing", chk
    if chk.errors:
        return ("torn" if chk.torn else "failed"), chk
    if chk.needs:
        return "needs recovery", chk
    recs = chk.public.good_records
    if any(r["type"] == "session_end" for r in recs):
        return "complete", chk
    if any(r["type"] in ("hold", "aborted") for r in recs):
        return "in progress", chk
    return "planned", chk


def _eligibility(status: str, plan: dict, settings: dict, banner_active: bool) -> dict:
    if banner_active:
        return {"can_start": False, "can_peek": False, "can_repair": False, "can_recover": False}
    src = OsEntropySource()
    start = status in ("planned", "in progress", "needs recovery") and plan.get("v", 0) >= 2 and (
        settings.get("source"),
        settings.get("generation"),
    ) == (src.name, src.generation)
    return {
        "can_start": start,
        "can_peek": status in ("planned", "in progress"),
        "can_repair": status == "torn",
        "can_recover": status == "needs recovery",
    }


def _row(dd: DataDir, sid: str, banner_active: bool) -> dict:
    try:
        status, chk = _classify(dd, sid)
    except OSError:
        return {"id": sid, "status": "failed", "code": "io_error"}
    if status == "missing":
        return {"id": sid, "status": status, "code": "missing_log"}
    if status == "torn":
        return {
            "id": sid,
            "status": status,
            "code": "torn_tail",
            "can_start": False,
            "can_peek": False,
            "can_repair": not banner_active,
            "can_recover": False,
        }
    if status == "failed":
        # With a damaged checkpoint log every session fails verification; say why.
        return {"id": sid, "status": status, "code": "checkpoints_damaged" if banner_active else "chain_broken"}
    recs = chk.public.good_records
    plan = recs[0]
    settings = plan["settings"]
    attempted = sum(1 for r in recs if r["type"] in ("hold", "aborted"))
    completed = sum(1 for r in recs if r["type"] == "hold")
    aborted = sum(1 for r in recs if r["type"] == "aborted")
    aborts_by_reason: dict[str, int] = {}
    for r in recs:
        if r["type"] == "aborted":
            aborts_by_reason[r["reason"]] = aborts_by_reason.get(r["reason"], 0) + 1
    row = {
        "id": sid,
        "plan_time": plan["at"],
        "slots": dict(plan["slots"]),
        "feedback": settings["feedback"],
        "hold_bits": settings["hold_bits"],
        "rate": settings["bits_per_second"],
        "input_modes": list(settings["input_modes"]),
        "status": status,
        "attempted": attempted,
        "completed": completed,
        "aborted": aborted,
        "aborts_by_reason": aborts_by_reason,
        "sittings": sum(1 for r in recs if r["type"] == "sitting_start"),
        "peeks": sum(1 for r in recs if r["type"] == "peek"),
        "last_at": recs[-1]["at"],
    }
    row.update(_eligibility(status, plan, settings, banner_active))
    return row


def session_list(dd: DataDir) -> dict:
    """List sessions, isolating per-session errors in their rows."""
    banner_active = bool(checkpoint_log_errors(dd))
    ids = _all_ids(dd)
    rows = [_row(dd, sid, banner_active) for sid in ids]
    return {"banner": "checkpoints_damaged" if banner_active else None, "rows": rows}


# --------------------------------------------------------------------------
# Verify / repair / recover (section 22.4)
# --------------------------------------------------------------------------


def _verify_code(dd: DataDir, sid: str) -> str:
    # A read error is request-level: it reaches the 500 handler (section 22.5).
    chk = verify_session(dd, sid)
    if not chk.public.exists:
        return "missing_log"
    if chk.errors:
        return "torn_tail" if chk.torn else "chain_broken"
    if chk.needs:
        return "needs_recovery"
    return "ok"


def verify(dd: DataDir, ids: list[str]) -> dict:
    """Per-session fixed codes. Empty ids verifies every listed session."""
    targets = list(ids) if ids else _all_ids(dd)
    return {"codes": {sid: _verify_code(dd, sid) for sid in targets}}


def repair(dd: DataDir, sid: str, clock: Clock) -> dict:
    """Repair torn tail (torn only): repair_torn then additive_recover."""
    status, _chk = _classify(dd, sid)
    if status != "torn":
        return {"ok": False, "code": "not_eligible", "text": CODE_TEXT["not_eligible"]}
    try:
        repair_torn(dd, sid, clock)
        additive_recover(dd, sid, clock)
    except RecoveryRefused:
        return {"ok": False, "code": "refused", "text": CODE_TEXT["refused"]}
    except OSError:
        return {"ok": False, "code": "io_error", "text": CODE_TEXT["io_error"]}
    return {"ok": True, "code": "ok", "text": CODE_TEXT["ok"]}


def recover(dd: DataDir, sid: str, clock: Clock) -> dict:
    """Recover (needs recovery only): additive_recover."""
    status, _chk = _classify(dd, sid)
    if status != "needs recovery":
        return {"ok": False, "code": "not_eligible", "text": CODE_TEXT["not_eligible"]}
    try:
        additive_recover(dd, sid, clock)
    except RecoveryRefused:
        return {"ok": False, "code": "refused", "text": CODE_TEXT["refused"]}
    except OSError:
        return {"ok": False, "code": "io_error", "text": CODE_TEXT["io_error"]}
    return {"ok": True, "code": "ok", "text": CODE_TEXT["ok"]}


def repair_checkpoints(dd: DataDir) -> dict:
    try:
        _recovery_repair_checkpoints(dd)
    except RecoveryRefused:
        return {"ok": False, "code": "refused", "text": CODE_TEXT["refused"]}
    except OSError:
        return {"ok": False, "code": "io_error", "text": CODE_TEXT["io_error"]}
    return {"ok": True, "code": "ok", "text": CODE_TEXT["ok"]}


# --------------------------------------------------------------------------
# Reports (section 22.4)
# --------------------------------------------------------------------------


def report_one(dd: DataDir, sid: str, peek: Any, confirm: Any, clock: Clock) -> dict:
    """Report for one session; never Report.text()/.ineligible text."""
    if not isinstance(peek, bool):
        return {"ok": False, "code": "bad_request", "text": CODE_TEXT["bad_request"]}
    if peek:
        if confirm != sid:
            return {"ok": False, "code": "bad_request", "text": CODE_TEXT["bad_request"]}
        status, chk = _classify(dd, sid)
        if status not in ("planned", "in progress") or not chk.clean:
            return {"ok": False, "code": "not_eligible", "text": CODE_TEXT["not_eligible"]}
    rep = analyze(dd, [sid], peek=peek, clock=clock)
    if sid in rep.ineligible:
        code = rep.ineligible_codes.get(sid, "failed")
        return {"ok": False, "code": code, "text": CODE_TEXT[code]}
    lines = list(rep.session_lines.get(sid, []))
    if not rep.sessions.get(sid, {}).get("progress_only"):
        lines.append(INTERPRETATION)  # outcomes are shown
    return {"ok": True, "lines": lines}


def report_pooled(dd: DataDir, clock: Clock) -> dict:
    """Pooled report over complete sessions. Never peeks."""
    ids = [sid for sid in _all_ids(dd) if _classify(dd, sid)[0] == "complete"]
    rep = analyze(dd, ids, peek=False, clock=clock)
    ineligible = {sid: rep.ineligible_codes.get(sid, "failed") for sid in rep.ineligible}
    eligible = [sid for sid in ids if sid not in rep.ineligible]
    if not eligible:
        return {"ok": False, "code": "no_complete_sessions", "ineligible": ineligible}
    if len(eligible) == 1:
        sid = eligible[0]
        lines = rep.session_lines.get(sid, []) + [INTERPRETATION]
        return {"ok": True, "lines": lines, "ineligible": ineligible}
    lines: list[str] = []
    for sid in eligible:
        lines += rep.session_lines.get(sid, [])
    lines += rep.pooled_lines
    lines.append(INTERPRETATION)
    return {"ok": True, "lines": lines, "ineligible": ineligible}


def progress_report(dd: DataDir) -> dict:
    """Practice progress over complete sessions (section 23). Never peeks.

    Fields are the per-session and total numbers of ``antenna progress``;
    unfinished sessions are only counted."""
    from antenna.progress import progress
    from antenna.training import training_progress

    if checkpoint_log_errors(dd):
        return {"ok": False, "code": "checkpoints_damaged", "text": CODE_TEXT["checkpoints_damaged"]}
    return {"ok": True, **progress(dd, _all_ids(dd)), "training": training_progress(dd)}


# --------------------------------------------------------------------------
# Plans (section 22.5 "Plans" paragraph)
# --------------------------------------------------------------------------

_PLAN_KEYS = {
    "hi": "target_hi",
    "lo": "target_lo",
    "baseline": "baseline",
    "hold_bits": "hold_bits",
    "rate": "bits_per_second",
    "max_lateness_ms": "max_lateness_ms",
    "feedback": "feedback",
}


def plan_new(dd: DataDir, cfg: Config, overrides: dict, clock: Clock) -> dict:
    """plan new: checkpoint preflight, validate a COPY of cfg, never mutate cfg."""
    try:
        damaged = bool(checkpoint_log_errors(dd))
    except OSError:
        return {"ok": False, "code": "io_error", "text": CODE_TEXT["io_error"]}
    if damaged:
        return {"ok": False, "code": "checkpoints_damaged", "text": CODE_TEXT["checkpoints_damaged"]}
    new_cfg = copy.deepcopy(cfg)
    for key, value in overrides.items():
        attr = _PLAN_KEYS.get(key)
        if attr is None:
            return {"ok": False, "code": "bad_request", "text": f"unknown key {key!r}"}
        if key == "feedback":
            if value not in ("none", "delayed"):
                return {"ok": False, "code": "bad_request", "text": "feedback must be 'none' or 'delayed'"}
        elif not isinstance(value, int) or isinstance(value, bool):
            return {"ok": False, "code": "bad_request", "text": f"{key} must be an integer"}
        setattr(new_cfg, attr, value)
    try:
        new_cfg.validate()
    except ConfigError as exc:
        return {"ok": False, "code": "bad_request", "text": str(exc)}
    try:
        sid = new_session(dd, new_cfg, clock)
    except (OSError, SessionIdCollision):
        return {"ok": False, "code": "io_error", "text": CODE_TEXT["io_error"]}
    return {"ok": True, "id": sid}
