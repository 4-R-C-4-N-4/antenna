import subprocess
import sys
import textwrap

import pytest

from antenna.canonical import CanonicalError
from antenna.store import ChainLog, LockBusy, StoreError, chain_errors, read_log
from antenna.verify import verify_session
from conftest import DeterministicSource, make_session, run_full_session


def _log(dd, clock, name="t.jsonl"):
    return ChainLog(dd.root / name, "S", clock)


def test_append_and_verify_roundtrip(dd, clock):
    log = _log(dd, clock)
    log.append("a", x=1)
    log.append("b", y=[1, 2], z={"k": None})
    st = read_log(log.path)
    assert chain_errors(st, "S") == []
    assert [r["seq"] for r in st.good_records] == [0, 1]
    assert st.good_records[1]["prev_hash"] == st.good_records[0]["hash"]


def test_float_rejected_on_write(dd, clock):
    log = _log(dd, clock)
    with pytest.raises(CanonicalError):
        log.append("a", x=0.5)
    assert not log.path.exists() or log.path.read_bytes() == b""


def test_flipped_byte_fails(dd, clock):
    log = _log(dd, clock)
    log.append("a", x=1)
    log.append("b", x=2)
    data = bytearray(log.path.read_bytes())
    i = data.index(b'"x":2') + 4
    data[i] = ord("3")
    log.path.write_bytes(bytes(data))
    assert any("hash mismatch" in e for e in chain_errors(read_log(log.path), "S"))


def test_non_canonical_line_fails(dd, clock):
    log = _log(dd, clock)
    log.append("a", x=1)
    data = log.path.read_bytes().replace(b'"x":1', b'"x": 1')
    log.path.write_bytes(data)
    errs = chain_errors(read_log(log.path), "S")
    assert any("not canonical" in e for e in errs)


def test_torn_tail_fails_and_blocks_append(dd, clock):
    log = _log(dd, clock)
    log.append("a", x=1)
    with open(log.path, "ab") as fh:
        fh.write(b'{"partial":')
    errs = chain_errors(read_log(log.path), "S")
    assert any("torn tail" in e for e in errs)
    with pytest.raises(StoreError):
        _log(dd, clock)


def test_suffix_truncation_detected_via_checkpoint(dd, clock):
    src = DeterministicSource(1)
    sid = make_session(dd, clock, src, hi=1, lo=1, baseline=0, hold_bits=4)
    run_full_session(dd, sid, src, clock)
    assert verify_session(dd, sid).clean
    p = dd.public_path(sid)
    lines = p.read_bytes().split(b"\n")[:-1]
    p.write_bytes(b"\n".join(lines[:-2]) + b"\n")  # drop the last two records
    chk = verify_session(dd, sid)
    assert any("does not extend its latest checkpoint" in e for e in chk.errors)


LOCK_SCRIPT = textwrap.dedent(
    """
    import sys
    sys.path.insert(0, {src!r})
    from antenna.store import DataDir, LockBusy
    dd = DataDir({root!r})
    try:
        with dd.lock():
            print("acquired")
    except LockBusy:
        print("busy")
    """
)


def test_lock_contention_between_processes(dd, clock):
    from pathlib import Path

    src = str(Path(__file__).resolve().parents[1] / "src")
    script = LOCK_SCRIPT.format(src=src, root=str(dd.root))
    with dd.lock():
        out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
        assert out.stdout.strip() == "busy"
        with pytest.raises(LockBusy):
            dd.lock().acquire()
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "acquired"


def test_cli_lock_busy_exit_2(dd, clock, tmp_path):
    from pathlib import Path

    src = str(Path(__file__).resolve().parents[1] / "src")
    with dd.lock():
        out = subprocess.run(
            [sys.executable, "-m", "antenna", "--data-dir", str(dd.root), "--config", str(tmp_path / "none.toml"), "verify-log"],
            capture_output=True,
            text=True,
            env={"PYTHONPATH": src, "PATH": ""},
        )
    assert out.returncode == 2
    assert "another antenna process" in out.stderr
