"""Command-line interface (spec sections 15, 21.1)."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from antenna import ui_term
from antenna.clock import SystemClock
from antenna.config import Config, ConfigError, load_config
from antenna.store import DataDir, LockBusy, StoreError, chain_errors, read_log

EXIT_OK, EXIT_USAGE, EXIT_VERIFY, EXIT_LLM = 0, 2, 3, 4
DATA_DIR_ENV = "ANTENNA_DATA_DIR"
QUICK_PLAN = {"target_hi": 25, "target_lo": 25, "baseline": 10, "hold_bits": 100}

WORKFLOW = f"""\
typical use:
  antenna plan new --quick        create a short session: 60 holds of 5 s (prints its id)
  antenna session run ID          sit: hold through the slots (stop any time, resume later)
  antenna list                    your sessions, with the next command for each
  antenna receiver                refresh personal candidates (close Home first)
  antenna round new               create a blind word round (neutral, real samples)
  antenna round list              see rounds and next steps
  antenna spell --text "HI"       simulate spelling with a local language model
  antenna progress                how finished sessions went, and the running total
  antenna home                    all of this as a page in your browser
  antenna --version               version and install location

Session IDs can be shortened to any unique ending, e.g. `antenna session run 14b3`.
Data lives in ~/.antenna. Use --data-dir PATH or {DATA_DIR_ENV}=PATH for another place.
"""


def default_data_dir() -> str:
    return os.environ.get(DATA_DIR_ENV) or str(Path.home() / ".antenna")


def default_config(data_dir: str) -> Path:
    """./config.toml when present, else config.toml in the data directory."""
    local = Path("config.toml")
    try:
        os.stat(local)  # not Path.exists: newer Pythons hide permission errors there
    except FileNotFoundError:
        return Path(data_dir) / "config.toml"
    except OSError as exc:
        raise ConfigError(f"{local}: cannot check config ({type(exc).__name__}: {exc})") from exc
    return local


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="antenna",
        description="Psychic antenna: practise holding intention over a live random bit stream",
        epilog=WORKFLOW,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "--data-dir",
        default=None,
        help=f"data directory (default: ${DATA_DIR_ENV}, else ~/.antenna)",
    )
    p.add_argument("--config", default=None, help="config file (default: ./config.toml if present, else DATA_DIR/config.toml)")
    p.add_argument("-V", "--version", action="version", version=version_text())
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="list sessions with status, progress and the next command to run")
    sub.add_parser("receiver", help="fit and evaluate personal candidates on closed UTC days")
    spell = sub.add_parser("spell", help="simulate spelling with a local Ollama model")
    spell.add_argument("--text", help="simulate this phrase instead of prompting")
    spell.add_argument("--mode", choices=("planted", "reversed", "neutral"), default="planted")
    pin = sub.add_parser("pin", help="create a neutral decoder pin")
    pin.add_subparsers(dest="action", required=True).add_parser("create")
    rounds = sub.add_parser("round", help="blind word rounds with real samples, neutral decoder")
    actions = rounds.add_subparsers(dest="action", required=True)
    actions.add_parser("new", help="create a blind round").add_argument("--pin", metavar="SHA256")
    actions.add_parser("list", help="show round IDs and next steps")
    for action in ("run", "verify", "recover", "stop", "report"):
        actions.add_parser(action).add_argument("rid", metavar="ID")
    sub.add_parser("progress", help="how finished sessions went, one line each, plus running totals")
    tr = sub.add_parser("train", help="train with live feedback: pick HI or LO, hold as long as you like")
    tr.add_argument("--port", type=int, default=0, help="loopback port (default: any free port)")
    tr.add_argument("--no-browser", action="store_true", help="print the URL instead of opening a browser")

    d = sub.add_parser("doctor", help="check the install, the data dir and its lock")
    d.add_argument("--entropy-check", action="store_true", help="informational OS-entropy balance check")

    plan = sub.add_parser("plan", help="create a pre-registered session: plan new")
    plan_sub = plan.add_subparsers(dest="plan_cmd", required=True)
    pn = plan_sub.add_parser("new", help="create a pre-registered session")
    pn.add_argument("--quick", action="store_true", help="25 HI + 25 LO + 10 baseline holds of 100 bits (5 s at 20/s); other flags still apply")
    pn.add_argument("--hi", type=int)
    pn.add_argument("--lo", type=int)
    pn.add_argument("--baseline", type=int)
    pn.add_argument("--feedback", choices=["none", "delayed"])
    pn.add_argument("--hold-bits", type=int)
    pn.add_argument("--rate", type=int, help="bits per second")
    pn.add_argument("--max-lateness-ms", type=int, help="per-sample timing tolerance (< 1000/rate)")

    sess = sub.add_parser("session", help="sit through a session: session run ID")
    sess_sub = sess.add_subparsers(dest="session_cmd", required=True)
    sr = sess_sub.add_parser("run", help="run one sitting (browser page, or this terminal with --ui term)")
    sr.add_argument("session_id")
    sr.add_argument("--ui", choices=["web", "term"], default="web", help="front end (default web)")
    sr.add_argument("--port", type=int, default=0, help="web: loopback port (default: any free port)")
    sr.add_argument("--no-browser", action="store_true", help="web: print the URL instead of opening a browser")

    an = sub.add_parser("analyze", help="reports (outcomes only once a session is complete)")
    an.add_argument("session_ids", nargs="*")
    an.add_argument("--peek", action="store_true", help="show outcomes of incomplete sessions (recorded)")

    ca = sub.add_parser("calibrate", help="fit and freeze a channel model")
    ca.add_argument("--until", required=True, help="YYYY-MM-DD (exclusive UTC cutoff)")

    vl = sub.add_parser("verify-log", help="verify hash chains, checkpoints and records")
    vl.add_argument("session_ids", nargs="*")

    rc = sub.add_parser("recover", help="repair an interrupted session or a torn checkpoint log")
    g = rc.add_mutually_exclusive_group(required=True)
    g.add_argument("session_id", nargs="?")
    g.add_argument("--checkpoints", action="store_true")

    ho = sub.add_parser("home", help="serve the session home page (list, plan, sit, verify, repair)")
    ho.add_argument("--port", type=int, default=0, help="loopback port (default: any free port)")
    ho.add_argument("--no-browser", action="store_true", help="print the URL instead of opening a browser")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        _parser().print_help()
        return EXIT_USAGE
    args = _parser().parse_args(argv)
    if args.cmd == "spell":
        from antenna.spell import run
        try:
            return run(args.text, args.mode)
        except (KeyboardInterrupt, EOFError):
            return 130
    if args.data_dir is None:
        args.data_dir = default_data_dir()
    try:
        if args.config is None:
            args.config = str(default_config(args.data_dir))
        cfg = load_config(Path(args.config))
    except ConfigError as exc:
        ui_term.err(f"config: {exc}")
        return EXIT_USAGE
    dd = DataDir(args.data_dir)
    clock = SystemClock()
    if args.cmd == "doctor":
        return cmd_doctor(dd, args.entropy_check)
    read_only = args.cmd in ("list", "progress", "verify-log") or (args.cmd == "analyze" and not args.peek)
    try:
        from antenna.store import mkdirs_durable

        if read_only or args.cmd == "receiver":
            try:
                os.stat(dd.root)
            except FileNotFoundError:
                if args.cmd == "receiver":
                    print(f"data: {dd.root.resolve()}\nNot enough blind holds. Start with antenna home.")
                    return 0
                # Reading never creates a data directory; an absent one reads
                # as empty. Inside an existing one, readers take the lock like
                # everyone else (which may create the empty .lock file).
                return _dispatch(args, cfg, dd, clock)
        mkdirs_durable(dd.root)
        with dd.lock():
            return _dispatch(args, cfg, dd, clock)
    except LockBusy as exc:
        ui_term.err(str(exc))
        return EXIT_USAGE
    except ConfigError as exc:
        ui_term.err(f"config: {exc}")
        return EXIT_USAGE
    except OSError as exc:
        where = f" ({exc.filename})" if getattr(exc, "filename", None) else ""
        ui_term.err(f"I/O error{where}: {exc.strerror or exc}; nothing further was written")
        return EXIT_VERIFY


def _round_command(args, dd, clock):
    from antenna import rounds
    print(f"data: {dd.root.resolve()}", flush=True)
    try:
        if getattr(args, "rid", None) is not None:
            from antenna.verify_r2 import RID_RE
            if not RID_RE.fullmatch(args.rid) or args.rid not in rounds.round_ids(dd):
                ui_term.err("Unknown round. Use antenna round list.")
                return EXIT_USAGE
        if args.cmd == "pin":
            print(rounds.pin(dd))
        elif args.action == "new":
            rid = rounds.new(dd, args.pin)
            print(f"{rid}\nNext: antenna round run {rid}")
        elif args.action == "list":
            print(rounds.listing(dd))
        elif args.action == "run":
            if os.name != "posix":
                ui_term.err("Use a POSIX terminal with kitty keyboard reporting.")
                return EXIT_USAGE
            from antenna.round_term import sit, Unsupported
            try:
                sit(rounds.run, dd, args.rid, clock)
                status = rounds.verify(dd, args.rid)
                print(status)
                if status not in (f"{args.rid}: OK (terminal)", f"{args.rid}: OK (in progress)"):
                    return EXIT_VERIFY
                action = "report" if "(terminal)" in status else "run"
                print(f"Next: antenna round {action} {args.rid}")
            except Unsupported as exc:
                ui_term.err(f"round: {exc}. Use a POSIX terminal with kitty keyboard reporting.")
                return EXIT_USAGE
        else:
            result = getattr(rounds, args.action)(dd, args.rid)
            print(result)
            if args.action == "verify" and result not in (f"{args.rid}: OK (terminal)", f"{args.rid}: OK (in progress)"):
                return EXIT_VERIFY
        return 0
    except rounds.RoundError as exc:
        ui_term.err(f"round: {exc}")
        return exc.exit_code
    except KeyboardInterrupt:
        ui_term.err("Interrupted. Check antenna round list before resuming.")
        return EXIT_VERIFY


def _dispatch(args, cfg: Config, dd: DataDir, clock) -> int:
    if args.cmd in ("pin", "round"):
        return _round_command(args, dd, clock)
    if args.cmd == "list":
        return cmd_list(dd)
    if args.cmd == "receiver":
        from antenna.learning import refresh
        from antenna.channel import CalibrationError

        print(f"data: {dd.root.resolve()}")
        try:
            print(refresh(dd, clock.utc_now().date()))
        except CalibrationError as exc:
            ui_term.err(f"receiver: {exc}")
            return EXIT_VERIFY
        return 0
    if args.cmd == "progress":
        return cmd_progress(dd)
    try:
        if getattr(args, "session_id", None):
            args.session_id = resolve_session_id(dd, args.session_id)
        if getattr(args, "session_ids", None):
            args.session_ids = [resolve_session_id(dd, s) for s in args.session_ids]
    except _UnknownSession as exc:
        ui_term.err(str(exc))
        return EXIT_USAGE
    if args.cmd == "plan":
        return cmd_plan_new(args, cfg, dd, clock)
    if args.cmd == "train":
        return cmd_train(args, cfg, dd, clock)
    if args.cmd == "session":
        return cmd_session_run(args, dd, clock)
    if args.cmd == "analyze":
        return cmd_analyze(args, dd, clock)
    if args.cmd == "calibrate":
        return cmd_calibrate(args, cfg, dd, clock)
    if args.cmd == "verify-log":
        return cmd_verify(args.session_ids, dd)
    if args.cmd == "recover":
        return cmd_recover(args, dd, clock)
    if args.cmd == "home":
        return cmd_home(args, cfg, dd, clock)
    return EXIT_USAGE


# --- version ------------------------------------------------------------------


def version_text() -> str:
    """Version plus where this copy is installed, so a stale install is obvious."""
    import antenna

    return f"antenna {antenna.__version__}\n  installed at {Path(antenna.__file__).resolve().parent}"


# --- session ids ----------------------------------------------------------------


class _UnknownSession(Exception):
    pass


def resolve_session_id(dd: DataDir, given: str) -> str:
    """Exact id, else the one listed id ending with (or starting with) ``given``."""
    from antenna.home_core import _all_ids

    ids = _all_ids(dd)
    if given in ids:
        return given
    # Endings and beginnings count together: a shortcut is accepted only when
    # exactly one session matches it either way.
    matches = sorted({s for s in ids if s.endswith(given) or s.startswith(given)})
    if len(matches) == 1:
        return matches[0]
    where = dd.root.resolve()
    if matches:
        raise _UnknownSession(f"{given!r} matches {len(matches)} sessions: {', '.join(matches)}")
    raise _UnknownSession(f"no session {given!r} in {where}; run `antenna list` to see the sessions there")


# --- commands -----------------------------------------------------------------


_NEXT_STEP = {
    "planned": "antenna session run {id}",
    "in progress": "antenna session run {id}",
    "needs recovery": "antenna session run {id}  (recovers first)",
    "torn": "antenna recover {id}",
    "complete": "antenna analyze {id}",
    "failed": "antenna verify-log {id}",
    "missing": "antenna verify-log {id}",
}


def cmd_list(dd: DataDir) -> int:
    """Sessions in this data directory. Shows only blind-safe fields (section 22.4)."""
    from antenna.home_core import session_list

    root = dd.root.resolve()
    listing = session_list(dd)
    rows = listing["rows"]
    ui_term.info(f"data: {root}")
    if listing["banner"]:
        ui_term.err("the checkpoint log is damaged; run `antenna verify-log`, then `antenna recover --checkpoints`")
    if not rows:
        ui_term.info("no sessions here.")
        others = _find_data_dirs(dd)
        if others:
            ui_term.info("sessions found in:")
            for path, count in others:
                ui_term.info(f"  {path}  ({count} session{'s' if count != 1 else ''})")
            ui_term.info(f"use one with --data-dir PATH, or export {DATA_DIR_ENV}=PATH")
        else:
            ui_term.info("create one with: antenna plan new --quick")
        return EXIT_OK
    ui_term.info("")
    table = [("ID", "STATUS", "HOLDS", "PLANNED", "NEXT")]
    for r in rows:
        if "slots" in r:
            total = r["slots"]["total"]
            holds = f"{r['attempted']}/{total}" + (f" ({r['aborted']} aborted)" if r["aborted"] else "")
            planned = r["plan_time"][:10]
        else:
            holds = planned = "-"
        nxt = _NEXT_STEP.get(r["status"], "").format(id=_short_id(r["id"], rows))
        if r.get("can_start") is False and r["status"] in ("planned", "in progress", "needs recovery"):
            nxt = "cannot resume here (see `antenna home`)"
        table.append((r["id"], r["status"], holds, planned, nxt))
    widths = [max(len(row[i]) for row in table) for i in range(4)]
    for row in table:
        ui_term.info("  ".join(c.ljust(w) for c, w in zip(row, widths)) + "  " + row[4])
    return EXIT_OK


def cmd_progress(dd: DataDir) -> int:
    """Practice progress over finished sessions (section 23). Read-only."""
    from antenna.home_core import _all_ids
    from antenna.progress import progress, text_lines

    from antenna.verify import checkpoint_log_errors

    ui_term.info(f"data: {dd.root.resolve()}")
    if checkpoint_log_errors(dd):  # chain and schema, the same gate as home
        ui_term.err("checkpoints.jsonl is damaged; run `antenna recover --checkpoints`")
        return EXIT_VERIFY
    ids = _all_ids(dd)
    data = progress(dd, ids)
    rows = [{"id": sid} for sid in ids]
    ui_term.info("")
    for line in text_lines(data, lambda sid: _short_id(sid, rows)):
        ui_term.info(line)
    from antenna.training import text_lines as training_lines, training_progress

    tlines = training_lines(training_progress(dd))
    if tlines:
        ui_term.info("")
        for line in tlines:
            ui_term.info(line)
    return EXIT_OK


def _short_id(sid: str, rows: list[dict]) -> str:
    """The 4-hex ending when it is unique in this directory, else the full id."""
    tail = sid.rsplit("-", 1)[-1]
    return tail if sum(1 for r in rows if r["id"].endswith(tail) or r["id"].startswith(tail)) == 1 else sid


def _find_data_dirs(dd: DataDir) -> list[tuple[Path, int]]:
    """Directories near the current one that hold sessions (for the empty-list hint)."""
    found: dict[Path, int] = {}
    starts = {dd.root.resolve(), Path.cwd().resolve(), (Path.cwd() / "data").resolve()}
    for start in starts:
        for sessions in [start / "sessions", *start.glob("*/sessions"), *start.glob("*/*/sessions")]:
            try:
                count = len(DataDir(sessions.parent).session_ids())
            except OSError:
                continue
            if count:
                found[sessions.parent.resolve()] = count
    return sorted(found.items())



def cmd_doctor(dd: DataDir, entropy_check: bool) -> int:
    ui_term.info(version_text())
    ok = True
    py_ok = sys.version_info >= (3, 12)
    ui_term.check_line("python >= 3.12", py_ok, sys.version.split()[0])
    ok &= py_ok
    try:
        from antenna.web import page_bytes

        ok_page = b"antenna" in page_bytes()
        ui_term.check_line("web page packaged", ok_page)
        ok &= ok_page
    except Exception as exc:  # noqa: BLE001
        ui_term.check_line("web page packaged", False, str(exc))
        ok = False
    try:
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
        ui_term.check_line("loopback socket", True)
    except OSError as exc:
        ui_term.check_line("loopback socket", False, str(exc))
        ok = False
    ui_term.info(f"[info] terminal front end: {_term_support()}")
    try:
        with dd.lock():
            ui_term.check_line("data lock free", True)
            dd.probe_writable()
            ui_term.check_line("data dir writable", True, str(dd.root.resolve()))
    except LockBusy as exc:
        ui_term.check_line("data lock free", False, str(exc))
        ok = False
    except OSError as exc:
        ui_term.check_line("data dir writable", False, str(exc))
        ok = False
    if entropy_check:
        from antenna.sources import OsEntropySource

        n = 1_000_000
        try:
            ones = sum(OsEntropySource().read_bits(n))
            z = (ones - n / 2) / (n**0.5 / 2)
            ui_term.info(f"[info] OS entropy balance: {ones}/{n} ones, z = {z:+.2f} (informational only)")
        except Exception as exc:  # noqa: BLE001 - informational only
            ui_term.info(f"[info] OS entropy balance check could not run: {exc} (informational only)")
    return EXIT_OK if ok else EXIT_USAGE


def _term_support() -> str:
    if sys.platform == "win32":
        return "not available on Windows (use the web front end)"
    from antenna.tui import TermFrontEnd, Unsupported

    fe = TermFrontEnd()
    try:
        fe.enter()
    except Unsupported as exc:
        return f"unavailable here ({exc})"
    except Exception as exc:  # noqa: BLE001
        return f"unavailable here ({exc})"
    fe.exit()
    return "available (kitty keyboard protocol detected)"


def cmd_plan_new(args, cfg: Config, dd: DataDir, clock) -> int:
    from antenna.protocol import SessionIdCollision, new_session

    if args.quick:
        for attr, val in QUICK_PLAN.items():
            setattr(cfg, attr, val)
    for attr, val in (
        ("target_hi", args.hi),
        ("target_lo", args.lo),
        ("baseline", args.baseline),
        ("feedback", args.feedback),
        ("hold_bits", args.hold_bits),
        ("bits_per_second", args.rate),
        ("max_lateness_ms", args.max_lateness_ms),
    ):
        if val is not None:
            setattr(cfg, attr, val)
    cfg.validate()
    if _checkpoints_damaged(dd):
        return EXIT_VERIFY
    try:
        sid = new_session(dd, cfg, clock)
    except SessionIdCollision as exc:
        ui_term.err(str(exc))
        return EXIT_VERIFY
    ui_term.info(sid)
    ui_term.info(f"  data: {dd.root.resolve()}")
    ui_term.info(
        f"  {cfg.target_hi} HI + {cfg.target_lo} LO + {cfg.baseline} baseline slots, "
        f"{cfg.hold_bits} bits at {cfg.bits_per_second}/s, feedback {cfg.feedback}"
    )
    from antenna.home_core import _all_ids

    short = _short_id(sid, [{"id": s} for s in _all_ids(dd)])
    ui_term.info(f"  run it with: antenna session run {short}")
    return EXIT_OK


def _checkpoints_damaged(dd: DataDir) -> bool:
    st = read_log(dd.checkpoints_path)
    if st.exists and chain_errors(st, "*"):
        ui_term.err("checkpoints.jsonl is damaged; run `antenna recover --checkpoints`")
        return True
    return False


def session_preflight(dd: DataDir, sid: str, clock, ui: str):
    """Checks + additive recovery of `session run` (spec 22.6 reuses this).

    Returns (code, payload, recovered_actions). recovered_actions carries
    whatever additive recovery already did, for every code (including
    'complete' and later failures), so callers can report it:
      'checkpoints_damaged', None, []
      'verify_errors', chk (SessionCheck, chk.errors non-empty), []
      'refused', exc (RecoveryRefused), []
      'controller_error', exc (EngineError|StoreError), recovered_actions
      'complete', controller, recovered_actions
      'tk1', controller, recovered_actions
      'unsupported_input', controller, recovered_actions
      'ok', (controller, recovered_actions), recovered_actions
    """
    from antenna.engine import EngineError, SessionController
    from antenna.recovery import RecoveryRefused, additive_recover
    from antenna.sources import OsEntropySource
    from antenna.verify import verify_session

    if _checkpoints_damaged(dd):
        return "checkpoints_damaged", None, []
    chk = verify_session(dd, sid)
    if chk.errors:
        return "verify_errors", chk, []
    recovered_actions: list[str] = []
    if chk.needs:
        try:
            rep = additive_recover(dd, sid, clock)
            recovered_actions = rep.actions
        except RecoveryRefused as exc:
            return "refused", exc, []
    try:
        controller = SessionController(dd, sid, OsEntropySource(), clock, ui=ui)
    except (EngineError, StoreError) as exc:
        return "controller_error", exc, recovered_actions
    if controller.finished:
        return "complete", controller, recovered_actions
    if controller.plan["v"] == 1:
        return "tk1", controller, recovered_actions
    supported = {"web": {"key", "pointer"}, "term": {"key"}}[ui]
    if not supported & set(controller.settings["input_modes"]):
        return "unsupported_input", controller, recovered_actions
    return "ok", (controller, recovered_actions), recovered_actions


def cmd_session_run(args, dd: DataDir, clock) -> int:
    sid = args.session_id
    if not dd.public_path(sid).exists():
        ui_term.err(f"no such session: {sid}")
        return EXIT_USAGE
    code, payload, recovered_actions = session_preflight(dd, sid, clock, args.ui)
    for a in recovered_actions:
        ui_term.info(f"recovered: {a}")
    if code == "checkpoints_damaged":
        return EXIT_VERIFY
    if code == "verify_errors":
        chk = payload
        for e in chk.errors[:10]:
            ui_term.err(e)
        if chk.torn:
            ui_term.err(f"run `antenna recover {sid}` to repair the torn tail")
        return EXIT_VERIFY
    if code == "refused":
        ui_term.err(f"recovery refused: {payload}")
        return EXIT_VERIFY
    if code == "controller_error":
        ui_term.err(str(payload))
        return EXIT_USAGE
    if code == "complete":
        ui_term.info(f"session {sid} is already complete")
        return EXIT_OK
    if code == "tk1":
        ui_term.err("Tk-era sessions can be verified and analyzed, but cannot resume; create a new plan")
        return EXIT_USAGE
    if code == "unsupported_input":
        controller = payload
        ui_term.err(f"this plan's inputs {controller.settings['input_modes']} cannot be used with --ui {args.ui}")
        return EXIT_USAGE
    controller, _recovered_actions = payload
    reason = _run_web(args, controller, clock) if args.ui == "web" else _run_term(controller, clock)
    if reason is None:
        return EXIT_USAGE
    if controller.failed is not None:
        ui_term.err(f"the sitting stopped on a write failure: {controller.failed!r}")
        ui_term.err(f"run `antenna recover {sid}` before the next sitting")
        return EXIT_VERIFY
    if reason == "failed":
        ui_term.err("the sitting stopped on an error")
        return EXIT_VERIFY
    done = len([r for r in controller.public.records if r["type"] in ("hold", "aborted")])
    ui_term.info(f"sitting ended ({reason}): {done}/{controller.total} slots attempted")
    return EXIT_OK


def cmd_train(args, cfg: Config, dd: DataDir, clock) -> int:
    """A training sitting with live feedback (section 24)."""
    from antenna.sources import OsEntropySource
    from antenna.training import TrainingController

    controller = TrainingController(
        dd,
        OsEntropySource(),
        clock,
        bits_per_second=cfg.bits_per_second,
        max_lateness_ms=cfg.max_lateness_ms,
        input_modes=cfg.input_modes,
    )
    reason = _run_web(args, controller, clock, training=True)
    if reason is None:
        return EXIT_USAGE
    if reason == "failed" or controller.failed is not None:
        ui_term.err("the training sitting stopped on an error; holds written before it are kept")
        return EXIT_VERIFY
    t = controller.tally
    share = f"{100 * t.matches / t.bits:.1f}% of {t.bits:,} bits went your way" if t.bits else "no bits recorded"
    ui_term.info(f"training {controller.tid} saved ({reason}): {controller.holds} holds, {share}")
    ui_term.info(f"  data: {dd.root.resolve()}")
    return EXIT_OK


def _open_quietly(webbrowser, uri: str) -> None:
    try:
        webbrowser.open(uri)
    except Exception:  # noqa: BLE001 - the printed URL still works
        pass


def _run_web(args, controller, clock, *, training: bool = False) -> str | None:
    import threading
    import webbrowser

    from antenna.runner import Runner
    from antenna.web import LIVENESS_S, WebFrontEnd

    try:
        fe = WebFrontEnd(port=args.port, training=training)
    except OSError as exc:
        ui_term.err(f"cannot listen on 127.0.0.1:{args.port}: {exc.strerror or exc}")
        return None
    if training:
        from antenna.training import TrainingRunner

        runner = TrainingRunner(controller, clock, fe.render, liveness_s=LIVENESS_S)
    else:
        runner = Runner(controller, clock, fe.render, liveness_s=LIVENESS_S)
    fe.attach(runner)
    fe.start()
    try:
        if not args.no_browser:
            # The launcher may block until the browser exits: run it off this
            # thread so the attach deadline and the sitting never wait on it.
            uri = fe.launch_file().as_uri()
            threading.Thread(target=_open_quietly, args=(webbrowser, uri), name="antenna-browser", daemon=True).start()
            ui_term.info("opening the page in your browser (Ctrl-C here, or esc on the page, to stop); if it does not open:")
            ui_term.info(f"  {fe.url}")
        else:
            ui_term.info(f"open this in a browser on this machine:\n  {fe.url}")
            ui_term.info(f"over SSH: ssh -L {fe.port}:127.0.0.1:{fe.port} <host>, then open the same URL locally")
        sys.stdout.flush()  # a piped stdout must show the URL now, not at exit
        try:
            connected = fe.connected.wait(60.0)
        except KeyboardInterrupt:
            connected = False
        if not connected:
            ui_term.err("no browser connected; nothing was recorded")
            return None
        with _interrupts_to(runner):
            return runner.run()
    finally:
        fe.close()


class _interrupts_to:
    """Ctrl-C, SIGTERM and SIGHUP end the sitting cleanly through the runner
    instead of raising in the middle of a log write."""

    def __init__(self, runner):
        self.runner = runner
        self.old: dict = {}

    def __enter__(self):
        import signal

        def handler(signum, frame):
            self.runner.interrupted = True

        for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
            if sig is not None:
                try:
                    self.old[sig] = signal.signal(sig, handler)
                except (ValueError, OSError):
                    pass
        return self

    def __exit__(self, *exc):
        import signal

        for sig, h in self.old.items():
            signal.signal(sig, h)


def _run_term(controller, clock) -> str | None:
    from antenna.runner import Runner
    from antenna.tui import TermFrontEnd, Unsupported

    if sys.platform == "win32":
        ui_term.err("--ui term is POSIX only; use the web front end on Windows")
        return None
    fe = TermFrontEnd()
    try:
        fe.enter()
    except Unsupported as exc:
        ui_term.err(f"{exc}. Use a terminal with the kitty keyboard protocol (kitty, foot, WezTerm, "
                    "Ghostty, recent iTerm2) or --ui web.")
        return None
    runner = Runner(controller, clock, fe.render, arm_hint="hold space")
    fe.attach(runner)
    try:
        with _interrupts_to(runner):
            fe.start(install_signals=False)
            return runner.run()
    finally:
        fe.exit()


def cmd_analyze(args, dd: DataDir, clock) -> int:
    from antenna.analysis import analyze

    ids = args.session_ids or dd.session_ids()
    missing = [s for s in ids if not dd.public_path(s).exists()]
    if missing:
        ui_term.err(f"no such session(s): {', '.join(missing)}")
        return EXIT_USAGE
    if not ids:
        ui_term.info("no sessions")
        return EXIT_OK
    if _checkpoints_damaged(dd):
        return EXIT_VERIFY
    rep = analyze(dd, ids, peek=args.peek, clock=clock)
    ui_term.info(rep.text())
    return EXIT_VERIFY if "io_error" in rep.ineligible_codes.values() else EXIT_OK


def cmd_calibrate(args, cfg: Config, dd: DataDir, clock) -> int:
    from antenna.channel import CalibrationError, calibrate

    try:
        until = date.fromisoformat(args.until)
    except ValueError:
        ui_term.err("--until must be YYYY-MM-DD")
        return EXIT_USAGE
    if _checkpoints_damaged(dd):
        return EXIT_VERIFY
    try:
        res = calibrate(dd, until, (cfg.prior_alpha, cfg.prior_beta), clock)
    except CalibrationError as exc:
        ui_term.err(str(exc))
        for sid, why in sorted(exc.skipped.items()):
            ui_term.info(f"  skipped {sid}: {why}")
        return EXIT_USAGE
    ui_term.info(f"wrote {res.path}")
    for key, k in res.payload["keys"].items():
        s = res.summaries.get(key)
        line = f"  {key}: {k['holds']} holds, {k['bits']} bits, Beta({k['alpha']},{k['beta']})"
        if s:
            line += (
                f", q = {s['mean']:.5f} [{s['ci'][0]:.5f}, {s['ci'][1]:.5f}],"
                f" strength {s['strength']}, lean {s['lean']}"
            )
        ui_term.info(line)
    for sid, why in sorted(res.skipped.items()):
        ui_term.info(f"  skipped {sid}: {why}")
    return EXIT_OK


def cmd_verify(ids: list[str], dd: DataDir) -> int:
    from antenna.verify import checkpoint_log_errors, verify_session

    failed = False
    for e in checkpoint_log_errors(dd):
        ui_term.err(e)
        failed = True
    explicit = bool(ids)
    checkpointed = set(dd.checkpoint_targets()) if not failed else set()
    if not ids:
        ids = sorted(set(dd.session_ids()) | checkpointed)
    for sid in ids:
        if not dd.public_path(sid).exists():
            if sid in checkpointed or explicit:
                ui_term.info(f"{sid}: FAIL")
                ui_term.info("  public log missing" + (" (it was checkpointed)" if sid in checkpointed else ""))
                failed = True
            continue
        chk = verify_session(dd, sid)
        if chk.errors:
            failed = True
            ui_term.info(f"{sid}: FAIL")
            for e in chk.errors:
                ui_term.info(f"  {e}")
        else:
            ui_term.info(f"{sid}: ok" + (" (needs recovery)" if chk.needs else ""))
        for n in chk.needs:
            ui_term.info(f"  needs recovery: {n}")
    for o in dd.orphan_vaults():
        if o not in checkpointed:
            ui_term.info(f"warning: orphan vault {o} (plan never published); never analysed")
    if not explicit:
        from antenna.training import read_training, training_ids

        for tid in training_ids(dd):
            try:
                log = read_training(dd, tid)
            except OSError as exc:
                failed = True
                ui_term.info(f"training {tid}: FAIL")
                ui_term.info(f"  cannot read: {exc.strerror or exc}")
                continue
            if not log.valid:
                failed = True
                ui_term.info(f"training {tid}: FAIL")
                ui_term.info(f"  {log.error}")
            else:
                ui_term.info(f"training {tid}: ok" + (f" ({', '.join(log.warnings)})" if log.warnings else ""))
    return EXIT_VERIFY if failed else EXIT_OK


def cmd_recover(args, dd: DataDir, clock) -> int:
    from antenna.recovery import RecoveryRefused, additive_recover, repair_checkpoints, repair_torn

    try:
        if args.checkpoints:
            rep = repair_checkpoints(dd)
        else:
            sid = args.session_id
            if not dd.public_path(sid).exists():
                ui_term.err(f"no such session: {sid}")
                return EXIT_USAGE
            rep = repair_torn(dd, sid, clock)
            rep.actions += additive_recover(dd, sid, clock).actions
    except RecoveryRefused as exc:
        ui_term.err(f"recovery refused: {exc}")
        return EXIT_VERIFY
    for a in rep.actions or ["nothing to do"]:
        ui_term.info(a)
    return EXIT_OK


def cmd_home(args, cfg: Config, dd: DataDir, clock) -> int:
    from antenna.home import HomeServer

    with _interrupts_to_home() as sig:
        try:
            hs = HomeServer(dd, cfg, clock, port=args.port)
        except OSError as exc:
            ui_term.err(f"cannot listen on 127.0.0.1:{args.port}: {exc.strerror or exc}")
            return EXIT_USAGE
        started = False
        try:
            hs.start()
            started = True
            ui_term.info(f"antenna home: {dd.root.resolve()}")
            ui_term.info(f"open this in a browser on this machine:\n  {hs.url}")
            sys.stdout.flush()
            if not args.no_browser and not sig.flag and not hs.shutdown_requested.is_set():
                _launch_home_browser(hs)
            while not sig.flag and not hs.shutdown_requested.is_set():
                hs.shutdown_requested.wait(0.2)
        finally:
            hs.request_shutdown()
            # The data lock must outlive every admitted operation.
            hs.worker.shutdown()
            if started:
                hs.close()
            else:
                # BaseServer.shutdown() needs a running serve_forever loop.
                hs.server.server_close()
    return EXIT_OK


def _launch_home_browser(hs) -> None:
    import threading
    import webbrowser

    def open_browser(uri):
        try:
            webbrowser.open(uri)
        except Exception:
            ui_term.err("could not open the home page in a browser")

    try:
        # Keep launch-file creation and cleanup on the same thread. Only the
        # external browser command may continue running during shutdown.
        uri = hs.launch_file().as_uri()
        threading.Thread(target=open_browser, args=(uri,), name="antenna-browser", daemon=True).start()
    except (OSError, RuntimeError):
        ui_term.err("could not open the home page in a browser")


class _interrupts_to_home:
    """SIGINT, SIGTERM and SIGHUP are shutdown requests (section 22.1/22.2).

    The handler runs on the main thread (as all Python signal handlers do)
    but must never acquire a lock or call Event.set() itself -- it only
    flips a plain attribute. Ordinary code (the wait loop in cmd_home)
    polls that flag with a short-timeout Event.wait() and converts it to
    hs.request_shutdown() outside of signal-handler context.
    """

    def __init__(self):
        self.flag = False
        self.old: dict = {}

    def __enter__(self):
        import signal

        def handler(signum, frame):
            self.flag = True

        for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", None)):
            if sig is not None:
                try:
                    self.old[sig] = signal.signal(sig, handler)
                except (ValueError, OSError):
                    pass
        return self

    def __exit__(self, *exc):
        import signal

        for sig, h in self.old.items():
            signal.signal(sig, h)


if __name__ == "__main__":
    sys.exit(main())
