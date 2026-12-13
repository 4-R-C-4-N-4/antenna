"""Disposable cross-namespace and decoder noninterference checks."""
import json
import random
from datetime import timedelta

import pytest

from antenna import rounds, speller
from antenna.channel import calibrate
from antenna.learning import refresh
from antenna.sources import OsEntropySource
from antenna.store import DataDir
from conftest import make_session, run_full_session


def capture(*args):
    return '10' * 50, list(range(0, 5_000_000, 50_000)), None


def test_namespaces(dd, clock):
    source = OsEntropySource()
    sid = make_session(dd, clock, source)
    run_full_session(dd, sid, source, clock)
    day = clock.utc_now().date() + timedelta(days=1)

    def measurement():
        return dd.session_ids(), refresh(dd, day), calibrate(dd, day, (100, 100), clock).payload

    before = measurement()
    rid = rounds.new(dd)
    rounds.run(dd, rid, capture)
    report = rounds.report(dd, rid)
    pending = rounds.new(dd)
    assert before == measurement()
    DataDir(dd.root / 'rounds').public_path(pending).write_bytes(b'damaged')
    assert before == measurement()
    dd.public_path(sid).write_bytes(b'damaged')
    assert rounds.report(dd, rid) == report


def test_every_assignment_same_decoder_calls(tmp_path, monkeypatch):
    trace = []

    def observe(name, fn):
        def call(*args, **kwargs):
            result = fn(*args, **kwargs)
            trace.append(json.dumps([name, args, kwargs, result], sort_keys=True))
            return result
        return call

    for name in ('split', 'label_hi_lo', 'update'):
        monkeypatch.setattr(speller, name, observe(name, getattr(speller, name)))
    expected = []
    ranks = []
    for target in range(32):
        dd = DataDir(tmp_path / str(target))
        dd.ensure()
        with monkeypatch.context() as patch:
            patch.setattr(rounds.secrets, 'randbelow', lambda n: target if n == 32 else 1)
            patch.setattr(rounds.secrets, 'SystemRandom', lambda: random.Random(53))
            rid = rounds.new(dd)
        trace.clear()
        rounds.run(dd, rid, capture)
        report = rounds.report(dd, rid)
        ranks.append(int(report.split('final rank: ')[1].splitlines()[0]))
        if target == 0:
            expected = trace.copy()
            assert any('update' in item for item in expected)
        assert trace == expected
    assert sorted(ranks) == list(range(1, 33))


@pytest.mark.parametrize('hi,lo', [([0], []), ([0, 0], [1]), ([0], [1, 2])])
def test_partition_must_cover_once(hi, lo):
    with pytest.raises(ValueError):
        speller.update([1, 1], hi, lo, (1, 2), '01')
