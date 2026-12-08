import pytest

from antenna import store as store_mod
from antenna.analysis import analyze
from antenna.recovery import RecoveryRefused, additive_recover, repair_checkpoints, repair_torn
from antenna.store import read_log
from antenna.verify import verify_session
from conftest import DeterministicSource, complete_hold, controller, make_session


class Crash(BaseException):  # like process death: not caught by `except Exception`
    pass


def scripted_run(dd, clock, src, sid=None, *, until_finished=True):
    """Create (if needed) and run a small session to completion."""
    if sid is None:
        sid = make_session(dd, clock, src, hi=1, lo=1, baseline=1, hold_bits=3, session_id="R")
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    while not c.finished:
        complete_hold(c, clock)
        clock.advance_ms(200)
    return sid


def count_appends(dd, clock):
    calls = {"n": 0}
    real = store_mod.ChainLog.append

    def wrapped(self, *a, **k):
        calls["n"] += 1
        return real(self, *a, **k)

    store_mod.ChainLog.append = wrapped
    try:
        scripted_run(dd, clock, DeterministicSource(1))
    finally:
        store_mod.ChainLog.append = real
    return calls["n"]


def crash_after(n, mode="after"):
    real = store_mod.ChainLog.append
    calls = {"n": 0}

    def wrapped(self, *a, **k):
        calls["n"] += 1
        rec = real(self, *a, **k)
        if calls["n"] == n:
            if mode == "torn":
                data = self.path.read_bytes()
                line_len = len(data) - data[:-1].rfind(b"\n") - 1
                self.path.write_bytes(data[: len(data) - line_len // 2])
            raise Crash()
        return rec

    return real, wrapped


def finish(dd, clock, sid):
    """Recover and continue the session to completion."""
    chk = verify_session(dd, sid)
    if chk.torn:
        repair_torn(dd, sid, clock)
    additive_recover(dd, sid, clock)
    chk = verify_session(dd, sid)
    assert chk.clean, (chk.errors, chk.needs)
    assert additive_recover(dd, sid, clock).actions == []  # idempotent
    c = controller(dd, sid, DeterministicSource(1), clock)
    if not c.finished:
        c.start_sitting()
        while not c.finished:
            complete_hold(c, clock)
    chk = verify_session(dd, sid)
    assert chk.clean, (chk.errors, chk.needs)


@pytest.mark.parametrize("mode", ["after", "torn"])
def test_interruption_after_every_durable_write(tmp_path, clock, mode):
    from antenna.store import DataDir

    total = count_appends(DataDir(tmp_path / "count"), clock)
    assert total > 10
    for n in range(1, total + 1):
        dd = DataDir(tmp_path / f"{mode}-{n}")
        dd.ensure()
        real, wrapped = crash_after(n, mode)
        store_mod.ChainLog.append = wrapped
        try:
            with pytest.raises(Crash):
                scripted_run(dd, clock, DeterministicSource(1))
        finally:
            store_mod.ChainLog.append = real
        if not dd.public_path("R").exists():
            assert dd.orphan_vaults() == ["R"]  # crash inside plan new
            continue
        if not read_log(dd.public_path("R")).lines:
            # the plan line itself was torn: never published, unusable
            with pytest.raises(RecoveryRefused, match="orphan"):
                repair_torn(dd, "R", clock)
            continue
        ck = read_log(dd.checkpoints_path)
        if ck.torn is not None:
            # the checkpoint log has no anchor for a genuinely torn tail
            with pytest.raises(RecoveryRefused):
                repair_checkpoints(dd)
            with pytest.raises(RecoveryRefused):
                repair_torn(dd, "R", clock)
            continue
        try:
            finish(dd, clock, "R")
        except Exception as exc:  # pragma: no cover - diagnostic
            raise AssertionError(f"interruption at append #{n} ({mode}) not recoverable: {exc!r}") from exc


def _drop_final_newline(path):
    data = path.read_bytes()
    assert data.endswith(b"\n")
    path.write_bytes(data[:-1])


def test_lost_newline_on_checkpointed_plan_is_restored(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="N")
    _drop_final_newline(dd.public_path(sid))
    assert verify_session(dd, sid).errors
    rep = repair_torn(dd, sid, clock)
    assert "restored a missing final newline" in rep.actions[0]
    assert verify_session(dd, sid).clean
    assert not any(r["type"] == "recovered" for r in read_log(dd.public_path(sid)).good_records)


def test_truncation_that_would_drop_checkpointed_record_refused(dd, clock):
    src = DeterministicSource(1)
    sid = scripted_run(dd, clock, src)
    p = dd.public_path(sid)
    before = p.read_bytes()
    p.write_bytes(before[:-10])  # damage the checkpointed session_end line
    with pytest.raises(RecoveryRefused):
        repair_torn(dd, sid, clock)
    assert p.read_bytes() == before[:-10]


def test_torn_uncheckpointed_tail_quarantined_and_audited(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, hi=1, lo=1, baseline=0, hold_bits=2, session_id="Q")
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    with open(dd.public_path(sid), "ab") as fh:
        fh.write(b'{"v":1,"type":"sho')
    rep = repair_torn(dd, sid, clock)
    assert "quarantined" in rep.actions[0]
    q = list(dd.quarantine_dir.glob("*.torn"))
    assert len(q) == 1 and q[0].read_bytes() == b'{"v":1,"type":"sho'
    additive_recover(dd, sid, clock)
    assert verify_session(dd, sid).clean
    assert any(r["type"] == "recovered" for r in read_log(dd.public_path(sid)).good_records)


def test_neither_file_written_when_one_refuses(dd, clock):
    src = DeterministicSource(1)
    sid = scripted_run(dd, clock, src)
    pub, vault = dd.public_path(sid), dd.vault_path(sid)
    with open(pub, "ab") as fh:
        fh.write(b"garbage")  # repairable on its own (uncheckpointed)
    vb = vault.read_bytes()
    vault.write_bytes(vb[:-5])  # checkpointed vault tail damaged: refuse
    pb = pub.read_bytes()
    with pytest.raises(RecoveryRefused):
        repair_torn(dd, sid, clock)
    assert pub.read_bytes() == pb and vault.read_bytes() == vb[:-5]


def test_checkpoint_log_torn(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="C")
    ckp = dd.checkpoints_path
    _drop_final_newline(ckp)
    assert repair_checkpoints(dd).actions  # newline restored
    with open(ckp, "ab") as fh:
        fh.write(b'{"v":1,"ty')
    with pytest.raises(RecoveryRefused):
        repair_checkpoints(dd)
    with pytest.raises(RecoveryRefused):
        repair_torn(dd, sid, clock)


def test_torn_peek_with_checkpoint_refused(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, hi=2, lo=2, baseline=0, hold_bits=2, session_id="P")
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    analyze(dd, [sid], peek=True, clock=clock)
    assert read_log(dd.public_path(sid)).good_records[-1]["type"] == "peek"
    p = dd.public_path(sid)
    p.write_bytes(p.read_bytes()[:-20])  # tear the displayed, checkpointed peek
    with pytest.raises(RecoveryRefused):
        repair_torn(dd, sid, clock)
    rep = analyze(dd, [sid], peek=True, clock=clock)
    assert sid in rep.ineligible


def test_interrupted_truncation_appends_missing_recovered(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, session_id="I")
    with open(dd.public_path(sid), "ab") as fh:
        fh.write(b"torn-bytes")
    st = read_log(dd.public_path(sid))
    # emulate a crash after quarantine + truncate, before the recovered record
    from antenna.canonical import sha256_hex

    dd.write_new_file(dd.quarantine_path(sid, "public", len(st.records), sha256_hex(st.torn)), st.torn)
    dd.truncate(dd.public_path(sid), st.retained_length)
    chk = verify_session(dd, sid)
    assert any("quarantine" in n for n in chk.needs)
    additive_recover(dd, sid, clock)
    assert verify_session(dd, sid).clean
    assert additive_recover(dd, sid, clock).actions == []
