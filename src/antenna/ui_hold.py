"""The press-and-hold window (spec sections 21.5, 21.9). The only tkinter module."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk

from antenna.clock import Clock
from antenna.engine import ARMED, SAMPLING, SealResult, SessionController

INSTRUCTIONS = {
    1: ("HI", "push the stream up"),
    0: ("LO", "push the stream down"),
    None: ("BASELINE", "hold, don't send"),
}

ABORT_TEXT = {
    "release": "released early",
    "focus_lost": "window lost focus",
    "window_closed": "window closed",
    "timing": "timing fault (the computer was too slow)",
}


class HoldWindow:
    def __init__(self, controller: SessionController, clock: Clock, root: tk.Tk | None = None):
        self.c = controller
        self.clock = clock
        self.root = root or tk.Tk()
        self.root.title(f"antenna - {controller.session}")
        self.root.geometry("480x360")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._after_id: str | None = None
        self._token = 0
        self.closed = False

        self.instruction = tk.Label(self.root, text="", font=("TkDefaultFont", 22, "bold"))
        self.instruction.pack(pady=(18, 2))
        self.subtitle = tk.Label(self.root, text="", font=("TkDefaultFont", 12))
        self.subtitle.pack()
        self.hold = tk.Label(
            self.root,
            text="Press and hold to send",
            relief="raised",
            borderwidth=3,
            width=24,
            height=4,
            font=("TkDefaultFont", 14),
            bg="#dddddd",
        )
        self.hold.pack(pady=14)
        self.progress = ttk.Progressbar(self.root, length=360, mode="determinate")
        self.progress.pack()
        self.status = tk.Label(self.root, text="")
        self.status.pack(pady=6)
        bar = tk.Frame(self.root)
        bar.pack(pady=4)
        self.next_btn = tk.Button(bar, text="Next", width=10, command=self.on_next, takefocus=0)
        self.next_btn.pack(side="left", padx=6)
        self.stop_btn = tk.Button(bar, text="Stop for now", width=12, command=self.on_stop, takefocus=0)
        self.stop_btn.pack(side="left", padx=6)

        self.hold.bind("<ButtonPress-1>", lambda e: self._handle(self.c.mouse_press()))
        self.hold.bind("<ButtonRelease-1>", lambda e: self._handle(self.c.mouse_release()))
        self.root.bind("<KeyPress-space>", lambda e: self._handle(self.c.space_press(_etime(e))))
        self.root.bind("<KeyRelease-space>", lambda e: self._handle(self.c.space_release(_etime(e))))
        self.root.bind("<FocusOut>", self._on_focus_out)

        self.c.start_sitting()
        self._between(
            "Ready",
            f"slot {self.c.next_slot + 1} of {self.c.total} is next. Click Next to begin.",
        )
        self.root.after(50, self.root.focus_force)

    # --- states ------------------------------------------------------------

    def _between(self, title: str, text: str) -> None:
        self.instruction.config(text=title)
        self.subtitle.config(text="")
        self.hold.config(bg="#eeeeee", text="")
        self.progress["value"] = 0
        self.status.config(text=text)
        self.next_btn.config(state="normal")
        self.stop_btn.config(state="normal")

    def on_next(self) -> None:
        if self.c.finished or self.c.machine is not None:
            return
        view = self.c.show_next()
        word, sub = INSTRUCTIONS[view.declared_bit] if view.condition == "target" else INSTRUCTIONS[None]
        self.instruction.config(text=word)
        self.subtitle.config(text=sub)
        self.hold.config(bg="#dddddd", text="Press and hold to send\n(mouse or space)")
        self.progress["maximum"] = self.c.progress[1]
        self.progress["value"] = 0
        self.status.config(text=f"slot {view.slot + 1} of {view.total}")
        self.next_btn.config(state="disabled")
        self.stop_btn.config(state="disabled")
        self.root.focus_force()

    def on_stop(self) -> None:
        if self.c.machine is not None:
            return
        self.c.stop("user_stop")
        self._destroy()

    def on_close(self) -> None:
        if not self.c.finished:
            self.c.stop("window_closed")
        self._destroy()

    def _destroy(self) -> None:
        self.closed = True
        self._cancel()
        self.root.destroy()

    # --- events --------------------------------------------------------------

    def _on_focus_out(self, _e) -> None:
        # FocusOut also fires when focus moves between our own widgets; only a
        # real loss (no widget of ours has focus) counts.
        def check() -> None:
            if self.closed:
                return
            try:
                has = self.root.focus_get() is not None
            except (KeyError, tk.TclError):
                has = False
            if not has:
                self._handle(self.c.focus_out())

        self.root.after_idle(check)

    def _handle(self, result: SealResult | None) -> None:
        if self.closed:
            return
        if result is not None:
            self._sealed(result)
        elif self.c.state == SAMPLING:
            done, total = self.c.progress
            self.progress["value"] = done
            self.hold.config(bg="#b8d8b8", text="holding...")
        elif self.c.state == ARMED:
            self.hold.config(bg="#dddddd")
        self._reschedule()

    def _sealed(self, r: SealResult) -> None:
        self.progress["value"] = self.progress["maximum"] if r.completed else self.progress["value"]
        if self.c.finished:
            self._between("Session complete", "All slots attempted. You can close the window.")
            self.next_btn.config(state="disabled")
            self.stop_btn.config(state="disabled")
            self.status.config(text="Session complete. Close the window.")
            return
        if r.completed:
            msg = "Sealed."
            if r.feedback_matches is not None:
                msg = f"Sealed. matches: {r.feedback_matches} / {r.feedback_n}"
        else:
            msg = f"Aborted ({ABORT_TEXT.get(r.reason, r.reason)}). Slot consumed."
        self._between("Release", msg + "  Release the input, then click Next.")
        if r.feedback_matches is not None:
            self.root.update_idletasks()
            self.c.revealed(r.slot)

    # --- timer ---------------------------------------------------------------

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _reschedule(self) -> None:
        self._cancel()
        w = self.c.next_wakeup_ns()
        if w is None:
            return
        self._token += 1
        token = self._token
        delay_ms = max(0, math.ceil((w - self.clock.monotonic_ns()) / 1_000_000))
        self._after_id = self.root.after(delay_ms, self._on_timer, token)

    def _on_timer(self, token: int) -> None:
        if token != self._token or self.closed:
            return  # stale callback
        self._after_id = None
        self._handle(self.c.tick())

    def run(self) -> None:
        self.root.mainloop()


def _etime(e) -> int | None:
    t = getattr(e, "time", None)
    return t if isinstance(t, int) else None
