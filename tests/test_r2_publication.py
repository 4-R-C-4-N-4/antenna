import pytest

from antenna import rounds, r2_checkpoint, store


def test_question_checkpoint_before_capture(dd):
    rid = rounds.new(dd)
    def capture(*_):
        assert r2_checkpoint.validate(rounds._rounds_dd(dd), rid)
        return '', [], 'pause'
    rounds.run(dd, rid, capture)


def test_short_write_before_replace(dd, monkeypatch):
    rid = rounds.new(dd)
    path = rounds._rounds_dd(dd).checkpoints_path
    before = path.read_bytes()
    def short(fh, data):
        fh.write(data[:-1])
        return len(data) - 1
    monkeypatch.setattr(store, '_write_checked', short, raising=False)
    with pytest.raises(OSError):
        rounds.stop(dd, rid)
    assert path.read_bytes() == before


def test_every_durable_boundary(tmp_path, monkeypatch):
    """Inject one loss of control after each persisted record or checkpoint."""
    class Interrupt(Exception):
        pass

    def capture(*_):
        return '01' * 50, list(range(0, 5000000, 50000)), None

    for cut in range(1, 100):
        dd = store.DataDir(tmp_path / str(cut))
        dd.ensure()
        count = 0

        def step():
            nonlocal count
            count += 1
            if count == cut:
                raise Interrupt

        append = store.ChainLog.append
        publish = store.DataDir.write_atomic

        def record(self, *args, **kwargs):
            result = append(self, *args, **kwargs)
            step()
            return result

        def atomic(self, path, *args, **kwargs):
            result = publish(self, path, *args, **kwargs)
            if path == self.checkpoints_path:
                step()
            return result

        try:
            with monkeypatch.context() as m:
                m.setattr(store.ChainLog, 'append', record)
                m.setattr(store.DataDir, 'write_atomic', atomic)
                rid = rounds.new(dd)
                rounds.run(dd, rid, capture)
        except Interrupt:
            rid, = rounds.round_ids(dd)
            rounds.recover(dd, rid)
            assert 'already clean' in rounds.recover(dd, rid), cut
            assert ': OK (' in rounds.verify(dd, rid), cut
            if '(terminal)' not in rounds.verify(dd, rid):
                rounds.run(dd, rid, capture)
            assert 'completed=10' in rounds.report(dd, rid), cut
        else:
            assert count > 30
            return
    pytest.fail('fault matrix did not reach a clean run')


def test_missing_checkpoint_lf(dd):
    rid = rounds.new(dd)
    rounds.stop(dd, rid)
    path = rounds._rounds_dd(dd).checkpoints_path
    before = path.read_bytes()
    path.write_bytes(before[:-1])
    with pytest.raises(rounds.RoundError):
        rounds.report(dd, rid)
    rounds.recover(dd, rid)
    rounds.recover(dd, rid)
    assert path.read_bytes() == before
