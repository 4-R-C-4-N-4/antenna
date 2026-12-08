"""Regression tests for the codex code review (docs/reviews/codex-code-review-1.md)."""

import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from antenna.analysis import analyze
from antenna.canonical import ZERO_HASH, canonical, record_hash, sha256_hex
from antenna.channel import calibrate
from antenna.clock import FakeClock
from antenna.recovery import RecoveryRefused, additive_recover, repair_torn
from antenna.store import ChainLog, read_log
from antenna.verify import verify_session
from conftest import DeterministicSource, complete_hold, controller, make_session, run_full_session

SRC = str(Path(__file__).resolve().parents[1] / "src")


def rechain(path, mutate):
    """Apply mutate(records) and rewrite a valid canonical chain (simulates a crafted log)."""
    recs = read_log(path).good_records
    mutate(recs)
    prev = ZERO_HASH
    out = b""
    for i, r in enumerate(recs):
        r["seq"], r["prev_hash"] = i, prev
        r["hash"] = record_hash(r)
        prev = r["hash"]
        out += canonical(r) + b"\n"
    path.write_bytes(out)


def cli(dd, *args):
    return subprocess.run(
        [sys.executable, "-m", "antenna", "--data-dir", str(dd.root), "--config", "/nonexistent.toml", *args],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": SRC, "PATH": ""},
    )


def finished_session(dd, clock, sid="F", **kw):
    src = DeterministicSource(1)
    kw.setdefault("hold_bits", 3)
    sid = make_session(dd, clock, src, session_id=sid, **kw)
    run_full_session(dd, sid, src, clock)
    return sid


# --- verification ---------------------------------------------------------------


def test_verify_log_fails_when_checkpointed_public_log_is_deleted(dd, clock):
    sid = finished_session(dd, clock)
    dd.public_path(sid).unlink()
    out = cli(dd, "verify-log")
    assert out.returncode == 3 and "public log missing (it was checkpointed)" in out.stdout
    dd.vault_path(sid).unlink()
    out = cli(dd, "verify-log")
    assert out.returncode == 3


def test_empty_files_fail_verification(dd, clock):
    sid = finished_session(dd, clock)
    dd.vault_path(sid).write_bytes(b"")
    assert verify_session(dd, sid).errors


def test_canonical_but_invalid_records_fail(dd, clock):
    sid = finished_session(dd, clock, "B1")
    ck = read_log(dd.checkpoints_path)

    def bool_bits(recs):
        h = next(r for r in recs if r["type"] == "hold")
        h["n_bits"] = True

    # remove checkpoints so the rewritten chain is judged on its own content
    dd.checkpoints_path.unlink()
    rechain(dd.public_path(sid), bool_bits)
    errs = verify_session(dd, sid).errors
    assert any("invalid 'n_bits'" in e for e in errs)
    assert ck.exists


def test_missing_nullable_field_fails(dd, clock):
    sid = finished_session(dd, clock, "B2", hi=0, lo=0, baseline=2)
    dd.checkpoints_path.unlink()
    rechain(dd.vault_path(sid), lambda recs: [r.pop("matches") for r in recs if r["type"] == "score"][:1])
    assert any("missing field 'matches'" in e for e in verify_session(dd, sid).errors)


def test_extra_shown_after_final_slot_fails(dd, clock):
    sid = finished_session(dd, clock, "B3", hi=1, lo=0, baseline=0)
    dd.checkpoints_path.unlink()

    def add_shown(recs):
        end = recs.pop()  # session_end
        se = recs.pop()  # sitting_end
        recs.append({**recs[1], "type": "sitting_start", "sitting": 2, "next_slot": 1})
        recs.append({k: v for k, v in recs[2].items()} | {"slot": 1})
        recs.extend([se, end])

    rechain(dd.public_path(sid), add_shown)
    errs = verify_session(dd, sid).errors
    assert errs and any("after every slot was attempted" in e or "not the next planned slot" in e for e in errs)


def test_peek_count_must_match(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="PK", hold_bits=2)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    analyze(dd, [sid], peek=True, clock=clock)
    dd.checkpoints_path.unlink()
    rechain(dd.public_path(sid), lambda recs: recs[-1].update(slots_attempted=5))
    assert any("slots_attempted" in e for e in verify_session(dd, sid).errors)


# --- recovery -------------------------------------------------------------------


def test_two_torn_tails_same_timestamp_are_quarantined_separately(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="TT", hold_bits=2)
    with open(dd.public_path(sid), "ab") as fh:
        fh.write(b"public-torn")
    with open(dd.vault_path(sid), "ab") as fh:
        fh.write(b"vault-torn")
    repair_torn(dd, sid, clock)
    qs = sorted(q.name for q in dd.quarantine_dir.iterdir())
    assert len(qs) == 2 and any(".public." in q for q in qs) and any(".vault." in q for q in qs)
    pub_rec = [r for r in read_log(dd.public_path(sid)).good_records if r["type"] == "recovered"]
    vault_rec = [r for r in read_log(dd.vault_path(sid)).good_records if r["type"] == "recovered"]
    assert [r["torn_sha256"] for r in pub_rec] == [sha256_hex(b"public-torn")]
    assert [r["torn_sha256"] for r in vault_rec] == [sha256_hex(b"vault-torn")]
    assert verify_session(dd, sid).clean


def test_single_torn_tail_adds_no_audit_to_other_chain(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="ST", hold_bits=2)
    with open(dd.public_path(sid), "ab") as fh:
        fh.write(b"xx")
    repair_torn(dd, sid, clock)
    additive_recover(dd, sid, clock)
    assert not [r for r in read_log(dd.vault_path(sid)).good_records if r["type"] == "recovered"]


def test_missing_peer_refused_before_any_write(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="MP")
    pub = dd.public_path(sid)
    pub.write_bytes(pub.read_bytes()[:-1])  # newline-only damage, repairable on its own
    before = pub.read_bytes()
    dd.vault_path(sid).unlink()
    with pytest.raises(RecoveryRefused):
        repair_torn(dd, sid, clock)
    assert pub.read_bytes() == before


def test_uncheckpointed_recovered_record_needs_recovery(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="UR")
    ChainLog(dd.public_path(sid), sid, clock).append("recovered", torn_bytes=1, torn_sha256="0" * 64)
    chk = verify_session(dd, sid)
    assert any("checkpoint missing" in n for n in chk.needs)
    additive_recover(dd, sid, clock)
    assert verify_session(dd, sid).clean


def test_truncation_repair_makes_session_exploratory(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="EX", hold_bits=2)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    with open(dd.public_path(sid), "ab") as fh:
        fh.write(b"zz")
    repair_torn(dd, sid, clock)
    additive_recover(dd, sid, clock)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    while not c.finished:
        complete_hold(c, clock)
    rep = analyze(dd, [sid], peek=False, clock=clock)
    assert rep.sessions[sid]["label"] == "exploratory" and "truncation repair yes" in rep.text()


# --- analysis -------------------------------------------------------------------


def test_duplicate_and_reordered_ids_do_not_change_results(dd, clock):
    a = finished_session(dd, clock, "A", hi=4, lo=4, baseline=0)
    b = finished_session(dd, clock, "B", hi=4, lo=4, baseline=0)
    r1 = analyze(dd, [a, b], peek=False, clock=clock)
    r2 = analyze(dd, [b, a, a], peek=False, clock=clock)
    assert r1.pooled["p"] == r2.pooled["p"] and r1.pooled["D"] == r2.pooled["D"]
    assert r2.pooled["sessions"] == ["A", "B"]


def test_duplicate_ids_write_one_peek(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="DP", hold_bits=2)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    analyze(dd, [sid, sid], peek=True, clock=clock)
    assert sum(r["type"] == "peek" for r in read_log(dd.public_path(sid)).good_records) == 1


def test_progress_only_report_shows_peek_count(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="PC", hold_bits=2)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    analyze(dd, [sid], peek=True, clock=clock)
    rep = analyze(dd, [sid], peek=False, clock=clock)
    assert rep.sessions[sid]["peeks"] == 1 and "peeks 1" in rep.text()


def test_mixed_complete_and_incomplete_pooling(dd, clock):
    a = finished_session(dd, clock, "C1", hi=3, lo=3, baseline=0)
    src = DeterministicSource(1)
    b = make_session(dd, clock, src, session_id="C2", hold_bits=3)
    c = controller(dd, b, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    rep = analyze(dd, [a, b], peek=False, clock=clock)
    assert rep.pooled is None and rep.sessions["C2"]["progress_only"]
    rep = analyze(dd, [a, b], peek=True, clock=clock)
    assert rep.pooled["sessions"] == ["C1", "C2"]


# --- calibrate ------------------------------------------------------------------


def _session_ending_at(dd, sid, end_utc):
    clock = FakeClock(start_utc=end_utc)
    src = DeterministicSource(1)
    make_session(dd, clock, src, session_id=sid, hold_bits=1, hi=1, lo=1, baseline=0)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    # one-bit holds read at the press: the fake clock never advances, so session_end.at == end_utc
    while not c.finished:
        c.show_next()
        r = c.mouse_press()
        while r is None:
            clock.set_ns(c.next_wakeup_ns())
            r = c.tick()
        c.after_display(r)
    return read_log(dd.public_path(sid)).good_records[-1]["at"]


def test_calibrate_exact_midnight_boundary(dd, clock):
    midnight = datetime(2026, 12, 10, tzinfo=timezone.utc)
    from datetime import timedelta

    at_before = _session_ending_at(dd, "EARLY", midnight - timedelta(milliseconds=1))
    assert at_before == "2026-12-09T23:59:59.999Z"
    at_mid = _session_ending_at(dd, "LATE", midnight)
    assert at_mid == "2026-12-10T00:00:00.000Z"
    res = calibrate(dd, date(2026, 12, 10), (100, 100), clock)
    assert [i["session"] for i in res.payload["inputs"]] == ["EARLY"]
    assert "LATE" in res.skipped


def test_calibrate_digest_and_damaged_artifact_replaced(dd, clock):
    finished_session(dd, clock, "K1")
    res = calibrate(dd, date(2026, 12, 10), (100, 100), clock)
    data = res.path.read_bytes()
    assert data == canonical(res.payload)
    assert res.path.name == f"channel-{sha256_hex(data)[:12]}.json"
    res.path.write_bytes(data[:10])  # partial artifact under the final name
    res2 = calibrate(dd, date(2026, 12, 10), (100, 100), clock)
    assert res2.path.read_bytes() == data


def test_cli_calibrate_prints_skip_reasons_on_failure(dd, clock):
    src = DeterministicSource(1)
    make_session(dd, clock, src, session_id="INC")
    out = cli(dd, "calibrate", "--until", "2030-01-01")
    assert out.returncode == 2 and "skipped INC: incomplete" in out.stdout


# --- rules ----------------------------------------------------------------------


def test_vault_paths_only_in_permitted_modules():
    import ast

    allowed = {"store", "protocol", "engine", "verify", "recovery", "analysis", "channel", "cli"}
    for p in sorted((Path(SRC) / "antenna").glob("*.py")):
        tree = ast.parse(p.read_text())
        uses = {
            n.attr
            for n in ast.walk(tree)
            if isinstance(n, ast.Attribute) and n.attr in ("vault_path", "vault_dir", "stream_path")
        }
        if uses:
            assert p.stem in allowed, f"{p.stem} touches the vault ({uses})"
