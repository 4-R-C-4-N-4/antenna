import os
import sys
from types import SimpleNamespace

import pytest

from antenna import cli
from antenna.clock import FakeClock


def test_spell_bypasses_data(tmp_path, monkeypatch):
    root = tmp_path / 'absent'
    calls = []
    monkeypatch.setitem(sys.modules, 'antenna.spell', SimpleNamespace(run=lambda text, mode: calls.append((text, mode)) or 0))
    monkeypatch.setattr(cli, 'load_config', lambda *_: pytest.fail('config touched'))
    assert cli.main(['--data-dir', str(root), 'spell', '--text', 'HELLO', '--mode', 'neutral']) == 0
    assert not root.exists() and calls == [('HELLO', 'neutral')]


def test_round_args():
    p = cli._parser()
    assert p.parse_args(['round', 'new']).pin is None
    assert p.parse_args(['round', 'report', 'id']).rid == 'id'
    for args in [['pin', 'create', '--profile', 'foo'], ['round', 'run', 'id', '--simulate']]:
        with pytest.raises(SystemExit):
            p.parse_args(args)


@pytest.mark.skipif(os.name != 'posix', reason='terminal')
@pytest.mark.parametrize('event,reason', [(b'\x1b[32;1:3u', 'early'), (b'\x1b[O','focus_lost'), (b'\x1b[27u','pause')])
def test_abort_partial(event, reason):
    from antenna.round_term import Reader
    clock = FakeClock()
    chunks = iter([b'', b'\x1b[32;1:1u', b'', event, b''])
    reader = Reader(SimpleNamespace(_write=lambda *_: None), clock)
    reader.read = lambda timeout: next(chunks)
    bits, offsets, why = reader('hill', ['hill'], ['moon'], 0, 0)
    assert why == reason and len(bits) == 1 and offsets == [0]


@pytest.mark.skipif(os.name != 'posix', reason='terminal')
@pytest.mark.parametrize('stale', [b'\x1b[32;1:1u', b'\x1b[32;1:'])
def test_pre_cue_press(stale):
    from antenna.round_term import Reader
    reader = Reader(SimpleNamespace(_write=lambda *_: None), FakeClock())
    events = iter([stale, b'', b'' if stale.endswith(b'u') else b'1u', b'\x1b[32;1:3u', b'\x1b[27u'])
    reader.read = lambda timeout: next(events, b'')
    assert reader('hill', ['hill'], ['moon'], 1, 0) == ('', [], 'pause')


@pytest.mark.skipif(os.name != 'posix', reason='terminal')
def test_queued_release():
    from antenna.round_term import Reader
    reader = Reader(SimpleNamespace(_write=lambda *_: None), FakeClock())
    reader.read = lambda timeout: b'' if timeout == 0 else b'\x1b[32;1:1u\x1b[32;1:3u'
    assert reader('hill', ['hill'], ['moon'], 0, 0) == ('', [], 'early')


@pytest.mark.skipif(os.name != 'posix', reason='terminal')
@pytest.mark.parametrize('suffix,reason', [(b'', 'early'), (b'\x1b[27u', 'pause'), (b'\x1b[O', 'focus_lost')])
def test_split_release(suffix, reason):
    from antenna.round_term import Reader
    reader = Reader(SimpleNamespace(_write=lambda *_: None), FakeClock())
    chunks = iter([b'', b'\x1b[32;1:1u\x1b[32;', b'1:3u' + suffix, b''])
    reader.read = lambda timeout: next(chunks)
    assert reader('hill', ['hill'], ['moon'], 0, 0) == ('', [], reason)


def test_error_text_is_not_success(dd, monkeypatch):
    from antenna import rounds
    rid = rounds.new(dd)
    monkeypatch.setattr(rounds, 'verify', lambda *_: f'{rid}: INVALID\nfile: OK (terminal)')
    assert cli.main(['--data-dir', str(dd.root), 'round', 'verify', rid]) == cli.EXIT_VERIFY


@pytest.mark.parametrize('fault', ['pin', 'sync'])
def test_orphan_publication(dd, monkeypatch, fault):
    from antenna import rounds, store
    rid = rounds.new(dd)
    rdd = rounds._rounds_dd(dd)
    path = rdd.public_path(rid)
    path.unlink()
    rdd.checkpoints_path.unlink()
    if fault == 'pin':
        next((rdd.root / 'pins').glob('*.json')).unlink()
        with pytest.raises(rounds.RoundError):
            rounds.recover(dd, rid)
        assert not path.exists()
    else:
        real = store.DataDir.sync_dir_chain
        def fail(self, file):
            if file == path:
                raise OSError('session sync failed')
            real(self, file)
        monkeypatch.setattr(store.DataDir, 'sync_dir_chain', fail)
        with pytest.raises(OSError, match='session sync failed'):
            rounds.recover(dd, rid)
    assert not rdd.checkpoints_path.exists()


def test_round_exit_codes(dd):
    from antenna import rounds
    args = ['--data-dir', str(dd.root), 'round', 'verify']
    assert cli.main(args + ['bad']) == 2
    assert cli.main(args + ['r2-' + '0'*32]) == 2
    rid = rounds.new(dd)
    (dd.root / 'rounds' / 'sessions' / (rid + '.jsonl')).write_bytes(b'bad')
    assert cli.main(args + [rid]) == cli.EXIT_VERIFY == 3


@pytest.mark.skipif(os.name != 'posix', reason='terminal')
def test_incomplete_release_at_deadline():
    from antenna.round_term import Reader
    reader = Reader(SimpleNamespace(_write=lambda *_: None), FakeClock())
    chunks = iter([b'', b'\x1b[32;1:1u\x1b[32;', b'', b'1:3u', b''])
    reader.read = lambda timeout: next(chunks)
    assert reader('hill', ['hill'], ['moon'], 0, 0) == ('', [], 'early')


def test_vault_sync_before_ack(dd, monkeypatch):
    from antenna import rounds, store
    real = store._fsync_dir_strict
    def fail(path):
        if path.name == 'vault' and list(path.glob('*.jsonl')):
            raise OSError('vault sync failed')
        real(path)
    monkeypatch.setattr(store, '_fsync_dir_strict', fail)
    with pytest.raises(OSError):
        rounds.new(dd)


def test_stop_report(dd):
    from antenna import rounds
    rid = rounds.new(dd)
    rounds.stop(dd, rid)
    report = rounds.report(dd, rid)
    assert report.startswith('No preference · neutral decoder')
    assert 'HI: 0 holds' in report and 'LO: 0 holds' in report
    assert 'unavailable' in report and 'stopping' in report
