from datetime import timedelta

import pytest

from antenna.sources import OsEntropySource
from conftest import make_session, run_full_session


def measured(dd, clock, **kw):
    source = OsEntropySource()
    sid = make_session(dd, clock, source, **kw)
    run_full_session(dd, sid, source, clock)
    return sid


def test_cli_absent(tmp_path, capsys):
    from antenna.cli import main
    path = tmp_path / 'absent'
    assert main(['--data-dir', str(path), 'receiver']) == 0
    assert 'Not enough blind holds' in capsys.readouterr().out
    assert not path.exists()


def test_refresh(dd, clock):
    from antenna.learning import refresh
    measured(dd, clock)
    today = clock.utc_now().date()
    assert 'Not enough blind holds' in refresh(dd, today)
    report = refresh(dd, today + timedelta(days=1))
    assert 'Not tested yet' in report
    assert '4 holds' in report
    assert refresh(dd, today + timedelta(days=2)) == report
    assert len(list((dd.root / 'models/personal').iterdir())) == 1



def test_schedule(dd, clock):
    from antenna.learning import refresh
    measured(dd, clock)
    d = clock.utc_now().date()
    refresh(dd, d + timedelta(days=1))
    clock.advance_ms(2*86400000)
    measured(dd, clock)
    measured(dd, clock, feedback='delayed')
    report = refresh(dd, d + timedelta(days=10))
    assert 'Mean across 1 days (4 holds)' in report
    assert 'feedback delayed' in report and report.count('Candidate ') == 2
    assert 'missing' in report and 'No model activated' in report


@pytest.mark.parametrize('fault', ['missing', 'stale', 'marker', 'duplicate', 'lost_peer', 'checkpoint'])
def test_integrity(dd, clock, fault):
    from antenna.learning import refresh, CalibrationError
    sid = measured(dd, clock)
    d = clock.utc_now().date() + timedelta(days=1)
    refresh(dd, d)
    p = next((dd.root / 'models/personal').iterdir())
    if fault == 'missing':
        p.unlink()
    elif fault == 'stale':
        dd.vault_path(sid).unlink()
    elif fault == 'marker':
        (dd.root / 'receiver-catalog' / p.name).write_bytes(b'{}')
    elif fault == 'duplicate':
        p.write_bytes(b'{"payload":{},"payload":{}}')
    elif fault == 'checkpoint':
        dd.checkpoints_path.write_bytes(b'broken')
    else:
        clock.advance_ms(2*86400000)
        measured(dd, clock)
        dd.public_path(measured(dd, clock)).unlink()
    with pytest.raises(CalibrationError):
        refresh(dd, d + timedelta(days=3))
    assert len(list((dd.root / 'receiver-catalog').iterdir())) == 1


def test_retry(dd, clock, monkeypatch):
    from antenna.learning import refresh
    measured(dd, clock)
    d = clock.utc_now().date() + timedelta(days=1)
    write = dd.write_atomic
    def interrupt(path, data, **kw):
        if path.parent.name == 'receiver-catalog':
            raise OSError('interrupted')
        write(path, data, **kw)
    monkeypatch.setattr(dd, 'write_atomic', interrupt)
    with pytest.raises(OSError):
        refresh(dd, d)
    monkeypatch.setattr(dd, 'write_atomic', write)
    assert f'frozen {d}' in refresh(dd, d + timedelta(days=4))


def test_cli_locked_and_preserves_inputs(dd, clock, capsys):
    from antenna.cli import main
    measured(dd, clock)
    clock.advance_ms(86400000)
    args = ['--data-dir', str(dd.root), 'receiver']
    with dd.lock():
        assert main(args) != 0
    original = {p:p.read_bytes() for p in dd.root.rglob('*.jsonl')}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr('antenna.cli.SystemClock', lambda: clock)
        assert main(args) == 0
    assert 'Not tested yet' in capsys.readouterr().out
    assert all(p.read_bytes() == data for p,data in original.items())



@pytest.mark.parametrize('directory', ['personal', 'receiver-catalog'])
def test_post_link_retry(dd, clock, monkeypatch, directory):
    from antenna.learning import refresh
    measured(dd, clock)
    day = clock.utc_now().date() + timedelta(days=1)
    sync = dd.sync_dir_chain
    seen = []
    def interrupt(path):
        seen.append(path.parent.name)
        if path.parent.name == directory:
            raise OSError('fsync')
        sync(path)
    monkeypatch.setattr(dd, 'sync_dir_chain', interrupt)
    with pytest.raises(OSError):
        refresh(dd, day)
    seen.clear()
    monkeypatch.setattr(dd, 'sync_dir_chain', lambda path: seen.append(path.parent.name))
    refresh(dd, day + timedelta(days=1))
    assert directory in seen


def test_absent_never_refreshes(tmp_path, monkeypatch):
    from antenna.cli import main
    monkeypatch.setattr('antenna.learning.refresh', lambda *_: pytest.fail('unlocked refresh'))
    assert main(['--data-dir', str(tmp_path / 'missing'), 'receiver']) == 0



def test_damaged_checkpoint_even_when_no_sessions(dd, clock):
    from antenna.learning import refresh, CalibrationError
    dd.checkpoints_path.write_bytes(b'broken')
    with pytest.raises(CalibrationError):
        refresh(dd, clock.utc_now().date())
    assert not (dd.root / 'models').exists()


def test_split_groups_and_dates(dd, clock):
    from antenna.learning import refresh
    day = clock.utc_now().date()
    measured(dd, clock, hold_bits=10)
    measured(dd, clock, hold_bits=12)
    measured(dd, clock, prior=(10, 10))
    measured(dd, clock, rate=10)
    result = refresh(dd, day+timedelta(days=1))
    assert result.count('Candidate ') == 4
    assert 'Not tested yet' in result
    clock.advance_ms(86400000)
    measured(dd, clock)
    assert 'Mean across' not in refresh(dd, day+timedelta(days=2))


def test_cross_midnight(dd):
    from datetime import datetime, timezone
    from antenna.clock import FakeClock
    from antenna.learning import refresh
    clock = FakeClock(datetime(2025, 1, 1, 23, 59, 59, tzinfo=timezone.utc))
    measured(dd, clock)
    assert 'crosses UTC day' in refresh(dd, clock.utc_now().date()+timedelta(days=1))
