"""Command-line interface (spec sections 15, 21.1)."""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from antenna import ui_term
from antenna.clock import SystemClock
from antenna.config import Config, ConfigError, load_config
from antenna.store import DataDir, LockBusy, StoreError, chain_errors, read_log

EXIT_OK, EXIT_USAGE, EXIT_VERIFY, EXIT_LLM = 0, 2, 3, 4


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="antenna", description="Psychic antenna, Phase 0 measurement")
    p.add_argument("--data-dir", default="data", help="data directory (default ./data)")
    p.add_argument("--config", default="config.toml", help="config file (default ./config.toml)")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("doctor", help="check Python, Tk, data dir and lock")
    d.add_argument("--entropy-check", action="store_true", help="informational OS-entropy balance check")

    plan = sub.add_parser("plan", help="plans")
    plan_sub = plan.add_subparsers(dest="plan_cmd", required=True)
    pn = plan_sub.add_parser("new", help="create a pre-registered session")
    pn.add_argument("--hi", type=int)
    pn.add_argument("--lo", type=int)
    pn.add_argument("--baseline", type=int)
    pn.add_argument("--feedback", choices=["none", "delayed"])
    pn.add_argument("--hold-bits", type=int)
    pn.add_argument("--rate", type=int, help="bits per second")
    pn.add_argument("--max-lateness-ms", type=int, help="per-sample timing tolerance (< 1000/rate)")

    sess = sub.add_parser("session", help="sessions")
    sess_sub = sess.add_subparsers(dest="session_cmd", required=True)
    sr = sess_sub.add_parser("run", help="run one sitting in the hold window")
    sr.add_argument("session_id")

    an = sub.add_parser("analyze", help="reports")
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
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        cfg = load_config(Path(args.config))
    except ConfigError as exc:
        ui_term.err(f"config: {exc}")
        return EXIT_USAGE
    dd = DataDir(args.data_dir)
    clock = SystemClock()
    if args.cmd == "doctor":
        return cmd_doctor(dd, args.entropy_check)
    try:
        from antenna.store import mkdirs_durable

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


def _dispatch(args, cfg: Config, dd: DataDir, clock) -> int:
    if args.cmd == "plan":
        return cmd_plan_new(args, cfg, dd, clock)
    if args.cmd == "session":
        return cmd_session_run(args.session_id, dd, clock)
    if args.cmd == "analyze":
        return cmd_analyze(args, dd, clock)
    if args.cmd == "calibrate":
        return cmd_calibrate(args, cfg, dd, clock)
    if args.cmd == "verify-log":
        return cmd_verify(args.session_ids, dd)
    if args.cmd == "recover":
        return cmd_recover(args, dd, clock)
    return EXIT_USAGE


# --- commands -----------------------------------------------------------------


def cmd_doctor(dd: DataDir, entropy_check: bool) -> int:
    ok = True
    py_ok = sys.version_info >= (3, 12)
    ui_term.check_line("python >= 3.12", py_ok, sys.version.split()[0])
    ok &= py_ok
    try:
        import tkinter

        root = tkinter.Tk()
        ws = root.tk.call("tk", "windowingsystem")
        root.destroy()
        ui_term.check_line("tkinter + display", True, f"Tk {tkinter.TkVersion}, windowing system {ws}")
        if ws == "x11":
            ui_term.info("       note: on X11, Space auto-repeat handling relies on paired event times;"
                         " if the manual checklist fails, set hold.input_modes = [\"mouse\"]")
    except Exception as exc:  # noqa: BLE001 - report any Tk failure
        ui_term.check_line("tkinter + display", False, str(exc))
        ok = False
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


def cmd_plan_new(args, cfg: Config, dd: DataDir, clock) -> int:
    from antenna.protocol import new_session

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
    sid = new_session(dd, cfg, clock)
    ui_term.info(sid)
    ui_term.info(
        f"  {cfg.target_hi} HI + {cfg.target_lo} LO + {cfg.baseline} baseline slots, "
        f"{cfg.hold_bits} bits at {cfg.bits_per_second}/s, feedback {cfg.feedback}"
    )
    ui_term.info(f"  run it with: antenna session run {sid}")
    return EXIT_OK


def _checkpoints_damaged(dd: DataDir) -> bool:
    st = read_log(dd.checkpoints_path)
    if st.exists and chain_errors(st, "*"):
        ui_term.err("checkpoints.jsonl is damaged; run `antenna recover --checkpoints`")
        return True
    return False


def cmd_session_run(sid: str, dd: DataDir, clock) -> int:
    from antenna.engine import EngineError, SessionController
    from antenna.recovery import RecoveryRefused, additive_recover
    from antenna.sources import OsEntropySource
    from antenna.verify import verify_session

    if not dd.public_path(sid).exists():
        ui_term.err(f"no such session: {sid}")
        return EXIT_USAGE
    if _checkpoints_damaged(dd):
        return EXIT_VERIFY
    chk = verify_session(dd, sid)
    if chk.errors:
        for e in chk.errors[:10]:
            ui_term.err(e)
        if chk.torn:
            ui_term.err(f"run `antenna recover {sid}` to repair the torn tail")
        return EXIT_VERIFY
    if chk.needs:
        try:
            rep = additive_recover(dd, sid, clock)
        except RecoveryRefused as exc:
            ui_term.err(f"recovery refused: {exc}")
            return EXIT_VERIFY
        for a in rep.actions:
            ui_term.info(f"recovered: {a}")
    try:
        controller = SessionController(dd, sid, OsEntropySource(), clock)
    except (EngineError, StoreError) as exc:
        ui_term.err(str(exc))
        return EXIT_USAGE
    if controller.finished:
        ui_term.info(f"session {sid} is already complete")
        return EXIT_OK
    from antenna.ui_hold import HoldWindow

    try:
        win = HoldWindow(controller, clock)
    except EngineError as exc:
        ui_term.err(f"could not start the sitting: {exc}")
        ui_term.err(f"run `antenna recover {sid}` before the next sitting")
        return EXIT_VERIFY
    win.run()
    if controller.failed is not None:
        ui_term.err(f"the sitting stopped on a write failure: {controller.failed!r}")
        ui_term.err(f"run `antenna recover {sid}` before the next sitting")
        return EXIT_VERIFY
    done = len([r for r in controller.public.records if r["type"] in ("hold", "aborted")])
    ui_term.info(f"sitting ended: {done}/{controller.total} slots attempted")
    return EXIT_OK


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
    return EXIT_OK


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


if __name__ == "__main__":
    sys.exit(main())
