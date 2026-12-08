"""Plain terminal output helpers (no curses)."""

from __future__ import annotations

import sys


def info(msg: str = "") -> None:
    print(msg)


def err(msg: str) -> None:
    print(f"antenna: {msg}", file=sys.stderr)


def check_line(name: str, ok: bool, detail: str = "") -> None:
    mark = "ok  " if ok else "FAIL"
    print(f"[{mark}] {name}" + (f": {detail}" if detail else ""))
