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
        r = c.press("pointer")
        while r is None:
            clock.set_ns(c.next_wakeup_ns())
            r = c.tick()
        c.after_display(r)
        c.release("pointer")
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
        tree = ast.parse(p.read_text(encoding="utf-8"))
        uses = {
            n.attr
            for n in ast.walk(tree)
            if isinstance(n, ast.Attribute) and n.attr in ("vault_path", "vault_dir", "stream_path")
        }
        if uses:
            assert p.stem in allowed, f"{p.stem} touches the vault ({uses})"


# --- code review 2 --------------------------------------------------------------


def test_late_offsets_in_a_completed_hold_fail(dd, clock):
    sid = finished_session(dd, clock, "LATE1", hi=1, lo=0, baseline=0, hold_bits=2)
    dd.checkpoints_path.unlink()

    def late(recs):
        h = next(r for r in recs if r["type"] == "hold")
        h["offsets_us"] = [0, 100_000]  # deadline 50 ms, limit 40 ms
        h["max_lateness_us"] = 50_000

    rechain(dd.public_path(sid), late)
    assert any("deadline window" in e for e in verify_session(dd, sid).errors)


def test_vault_values_are_redacted_in_errors(dd, clock):
    sid = finished_session(dd, clock, "RED", hi=1, lo=0, baseline=0, hold_bits=7)
    dd.checkpoints_path.unlink()
    secret = None

    def stringify(recs):
        nonlocal secret
        sc = next(r for r in recs if r["type"] == "score")
        secret = f"{sc['matches']}-SECRET"
        sc["matches"] = secret

    rechain(dd.vault_path(sid), stringify)
    errs = verify_session(dd, sid).errors
    assert errs and all(secret not in e for e in errs) and any("<redacted>" in e for e in errs)
    rep = analyze(dd, [sid], peek=False, clock=clock)
    assert secret not in rep.text()


def test_final_sitting_must_end_session_complete_and_no_late_peek(dd, clock):
    sid = finished_session(dd, clock, "FIN", hi=1, lo=0, baseline=0, hold_bits=2)
    dd.checkpoints_path.unlink()

    def user_stop(recs):
        se = next(r for r in recs if r["type"] == "sitting_end")
        se["reason"] = "user_stop"

    rechain(dd.public_path(sid), user_stop)
    assert any("must end with session_complete" in e for e in verify_session(dd, sid).errors)


def test_invalid_calendar_date_and_pathological_lines_fail_cleanly(dd, clock):
    sid = finished_session(dd, clock, "CAL", hi=1, lo=0, baseline=0, hold_bits=2)
    dd.checkpoints_path.unlink()
    rechain(dd.public_path(sid), lambda recs: recs[-1].update(at="2026-02-30T00:00:00.000Z"))
    assert any("'at'" in e for e in verify_session(dd, sid).errors)
    p = dd.public_path(sid)
    p.write_bytes(b'{"a":' + b"9" * 5000 + b"}\n")
    assert verify_session(dd, sid).errors  # huge integer: error, not exception
    p.write_bytes(b"[" * 100_000 + b"]" * 100_000 + b"\n")
    assert verify_session(dd, sid).errors  # deep nesting: error, not exception


def test_prior_bound():
    from antenna.config import MAX_PRIOR, Config, ConfigError

    Config(prior_alpha=MAX_PRIOR, prior_beta=MAX_PRIOR).validate()
    with pytest.raises(ConfigError):
        Config(prior_alpha=MAX_PRIOR + 1).validate()


def test_identical_torn_tails_twice_are_both_audited(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="ID2", hold_bits=2)
    for _ in range(2):
        with open(dd.public_path(sid), "ab") as fh:
            fh.write(b"{")
        repair_torn(dd, sid, clock)
        additive_recover(dd, sid, clock)
    recs = [r for r in read_log(dd.public_path(sid)).good_records if r["type"] == "recovered"]
    assert len(recs) == 2 and len(dd.quarantine_files(sid, "public")) == 2
    assert verify_session(dd, sid).clean
    # third time, interrupted after truncation (no audit yet)
    with open(dd.public_path(sid), "ab") as fh:
        fh.write(b"{")
    st = read_log(dd.public_path(sid))
    k = len(st.records)
    dd.write_atomic(dd.quarantine_path(sid, "public", k, sha256_hex(st.torn)), st.torn, exclusive=True)
    dd.truncate(dd.public_path(sid), st.retained_length)
    assert any("repair interrupted" in n for n in verify_session(dd, sid).needs)
    additive_recover(dd, sid, clock)
    assert verify_session(dd, sid).clean
    assert sum(r["type"] == "recovered" for r in read_log(dd.public_path(sid)).good_records) == 3


def test_recovery_refuses_foreign_session_suffix_before_writing(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="OWN")
    dd.checkpoints_path.unlink()
    rechain(dd.vault_path(sid), lambda recs: recs[-1].update(session="OTHER"))
    pub = dd.public_path(sid)
    pub.write_bytes(pub.read_bytes()[:-1])
    before = pub.read_bytes()
    with pytest.raises(RecoveryRefused, match="another session"):
        repair_torn(dd, sid, clock)
    assert pub.read_bytes() == before


# --- code review 3 --------------------------------------------------------------


def test_torn_audit_record_during_repair_is_recoverable(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="TA", hold_bits=2)
    with open(dd.public_path(sid), "ab") as fh:
        fh.write(b"original-torn")
    st = read_log(dd.public_path(sid))
    k = len(st.records)
    # interrupted repair: quarantine published, truncated, audit record half-written
    dd.write_atomic(dd.quarantine_path(sid, "public", k, sha256_hex(st.torn)), st.torn, exclusive=True)
    dd.truncate(dd.public_path(sid), st.retained_length)
    with open(dd.public_path(sid), "ab") as fh:
        fh.write(b'{"at":"2026-12-09T15:00:00.000Z","session":"TA","to')
    repair_torn(dd, sid, clock)
    additive_recover(dd, sid, clock)
    chk = verify_session(dd, sid)
    assert chk.clean, (chk.errors, chk.needs)
    rec = [r for r in read_log(dd.public_path(sid)).good_records if r["type"] == "recovered"]
    assert [r["torn_sha256"] for r in rec][0] == sha256_hex(b"original-torn") and len(rec) == 2


def test_cross_stream_damage_refused_before_any_write(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="XS", hi=1, lo=1, baseline=0, hold_bits=2)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)  # durable hold + score, not yet checkpointed
    pub = dd.public_path(sid)
    data = pub.read_bytes()
    last = data[:-1].rfind(b"\n")
    pub.write_bytes(data[: last + 1] + data[last + 1 : -20])  # tear the hold line; its score survives
    before = pub.read_bytes()
    with pytest.raises(RecoveryRefused, match="invalid"):
        repair_torn(dd, sid, clock)
    assert pub.read_bytes() == before and not dd.quarantine_dir.exists()


def test_unrecognized_quarantine_artifact_fails(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="UQ")
    dd.write_atomic(dd.quarantine_dir / f"{sid}.jsonl.20261209T150000000Z.torn", b"old-format")
    assert any("unrecognized quarantine" in e for e in verify_session(dd, sid).errors)


def test_reencode_recursion_is_a_clean_error(dd, clock):
    from antenna.canonical import CanonicalError, parse_line

    deep = b'{"a":' * 900 + b"1" + b"}" * 900
    try:
        parse_line(deep)
    except CanonicalError:
        pass  # either decode or re-encode failure is acceptable, but never another exception


def test_cli_io_error_exits_3(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="IO")
    p = dd.public_path(sid)
    p.unlink()
    p.mkdir()  # a directory where the log should be
    out = cli(dd, "verify-log")
    assert out.returncode == 3 and "Traceback" not in out.stderr


def test_new_data_root_is_created_durably(tmp_path, clock, monkeypatch):
    from antenna import store as store_mod
    from antenna.store import DataDir

    synced = []
    real = store_mod._fsync_dir_strict
    monkeypatch.setattr(store_mod, "_fsync_dir_strict", lambda p: (synced.append(p), real(p)))
    dd = DataDir(tmp_path / "a" / "b" / "data")
    make_session(dd, clock, DeterministicSource(1), session_id="DUR")
    assert tmp_path in synced and tmp_path / "a" in synced and tmp_path / "a" / "b" in synced


# --- code review 4 --------------------------------------------------------------


def test_cli_plan_new_creates_nested_data_root_durably(tmp_path):
    root = tmp_path / "x" / "y" / "data"
    out = subprocess.run(
        [sys.executable, "-c", (
            "import sys; sys.path.insert(0, %r)\n"
            "from antenna import store\n"
            "seen = []\n"
            "real = store._fsync_dir_strict\n"
            "store._fsync_dir_strict = lambda p: (seen.append(str(p)), real(p))\n"
            "from antenna.cli import main\n"
            "rc = main(['--data-dir', %r, '--config', '/nonexistent.toml', 'plan', 'new', '--hi', '1', '--lo', '0', '--baseline', '0'])\n"
            "print(rc); print('\\n'.join(seen))"
        ) % (SRC, str(root))],
        capture_output=True, text=True,
    )
    lines = out.stdout.split("\n")
    assert "0" in lines and out.returncode == 0, out.stderr
    for d in (tmp_path, tmp_path / "x", tmp_path / "x" / "y"):
        assert str(d) in lines


def test_recover_checkpoints_fails_on_corrupt_untorn_log(dd, clock):
    make_session(dd, clock, DeterministicSource(1), session_id="CK")
    data = bytearray(dd.checkpoints_path.read_bytes())
    i = data.index(b'"target_session":"CK"') + len('"target_session":"')
    data[i] = ord("D")
    dd.checkpoints_path.write_bytes(bytes(data))
    out = cli(dd, "recover", "--checkpoints")
    assert out.returncode == 3 and "inspect it by hand" in out.stderr


def test_bad_config_exits_2(dd, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_bytes(b"\xff\xfe[hold]")
    out = subprocess.run(
        [sys.executable, "-m", "antenna", "--data-dir", str(dd.root), "--config", str(bad), "verify-log"],
        capture_output=True, text=True, env={"PYTHONPATH": SRC, "PATH": ""},
    )
    assert out.returncode == 2 and "Traceback" not in out.stderr
    out = subprocess.run(
        [sys.executable, "-m", "antenna", "--data-dir", str(dd.root), "--config", str(tmp_path), "verify-log"],
        capture_output=True, text=True, env={"PYTHONPATH": SRC, "PATH": ""},
    )
    assert out.returncode == 2 and "Traceback" not in out.stderr


def test_decodable_but_unencodable_nesting_exits_3(dd, clock):
    import json

    from antenna.canonical import canonical

    depth = None
    for d in range(200, 20_000, 100):
        doc = '{"a":' * d + "1" + "}" * d
        try:
            obj = json.loads(doc)
        except RecursionError:
            break
        try:
            canonical(obj)
        except RecursionError:
            depth = d
            break
    if depth is None:
        pytest.skip("this runtime encodes whatever it decodes")
    sid = make_session(dd, clock, DeterministicSource(1), session_id="NEST")
    with open(dd.public_path(sid), "ab") as fh:
        fh.write(('{"a":' * depth + "1" + "}" * depth).encode() + b"\n")
    out = cli(dd, "verify-log", sid)
    assert out.returncode == 3 and "Traceback" not in out.stderr


# --- spec review 8 (found while reviewing section 22) ---------------------------


def test_peek_shows_nothing_if_reverification_fails(dd, clock, monkeypatch):
    import antenna.analysis as analysis
    from antenna.verify import SessionCheck

    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="PK", hi=3, lo=3, baseline=0, hold_bits=4)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    complete_hold(c, clock)
    c.stop("user_stop")
    real = analysis.verify_session
    calls = []

    def flaky(dd_, s):
        calls.append(s)
        if len(calls) == 1:
            return real(dd_, s)
        bad = SessionCheck(s)
        bad.errors.append("simulated corruption after the peek")
        return bad

    monkeypatch.setattr(analysis, "verify_session", flaky)
    rep = analyze(dd, [sid], peek=True, clock=clock)
    assert len(calls) == 2
    assert read_log(dd.public_path(sid)).good_records[-1]["type"] == "peek"  # the peek itself stays recorded
    assert sid not in rep.sessions and "after peek" in rep.ineligible[sid]
    text = rep.text()
    assert "Ones fraction" not in text and "separation" not in text.lower()


def test_unhashable_input_modes_fail_verification_cleanly(dd, clock):
    sid = finished_session(dd, clock, "IM")
    dd.checkpoints_path.unlink()

    def nested(recs):
        recs[0]["settings"]["input_modes"] = [["key"]]

    rechain(dd.public_path(sid), nested)
    errs = verify_session(dd, sid).errors
    assert any("plan settings" in e for e in errs)  # a clean error, not a TypeError


def test_huge_posteriors_have_stable_intervals():
    from antenna.stats import beta_interval

    lo, hi = beta_interval(10**10, 10**10)
    assert lo < 0.5 < hi and hi - lo < 1e-4
