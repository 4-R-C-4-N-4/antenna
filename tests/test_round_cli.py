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
    chunks = iter([b'', b'\x1b[32;1:1u', event])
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
    reader.read = lambda timeout: next(events)
    assert reader('hill', ['hill'], ['moon'], 1, 0) == ('', [], 'pause')


@pytest.mark.skipif(os.name != 'posix', reason='terminal')
def test_queued_release():
    from antenna.round_term import Reader
    reader = Reader(SimpleNamespace(_write=lambda *_: None), FakeClock())
    reader.read = lambda timeout: b'' if timeout == 0 else b'\x1b[32;1:1u\x1b[32;1:3u'
    assert reader('hill', ['hill'], ['moon'], 0, 0) == ('', [], 'early')
