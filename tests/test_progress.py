"""Practice progress (section 23), quick plans and the ~/.antenna default."""

from pathlib import Path

from antenna import cli, home_core
from antenna.config import Config
from antenna.progress import luck_range, progress
from antenna.protocol import new_session
from antenna.sources import DeterministicSource
from antenna.store import DataDir, read_log
from conftest import controller, complete_hold, make_session, run_full_session


def _finished(dd, clock, seed, **kw):
    src = DeterministicSource(seed)
    sid = make_session(dd, clock, src, hi=3, lo=3, baseline=1, hold_bits=20, **kw)
    run_full_session(dd, sid, src, clock)
    clock.advance_ms(60_000)
    return sid


def _expected(dd, sid):
    vault = read_log(dd.vault_path(sid)).good_records
    scores = [r for r in vault if r["type"] == "score" and r["declared_bit"] is not None]
    return sum(r["matches"] for r in scores), sum(r["n_bits"] for r in scores)


def test_progress_scores_only_finished_sessions(dd, clock):
    a = _finished(dd, clock, 1)
    b = _finished(dd, clock, 2, feedback="delayed")
    src = DeterministicSource(3)
    unfinished = make_session(dd, clock, src, hi=3, lo=3, baseline=1, hold_bits=20)
    c = controller(dd, unfinished, src, clock)
    c.start_sitting()
    complete_hold(c, clock)
    c.stop("user_stop")
    public_before = dd.public_path(unfinished).read_bytes()

    data = progress(dd, dd.session_ids())
    ids = [r["id"] for r in data["sessions"]]
    assert ids == sorted([a, b]) and unfinished not in ids
    assert data["unfinished"] == 1 and data["unreadable"] == 0
    rows = {r["id"]: r for r in data["sessions"]}
    for sid in (a, b):
        m, n = _expected(dd, sid)
        assert (rows[sid]["matches"], rows[sid]["bits"]) == (m, n)
        assert rows[sid]["holds"] == 6
        assert rows[sid]["luck"] == list(luck_range(n))
    assert rows[a]["kind"] == "measured" and rows[b]["kind"] == "practice"
    assert data["totals"]["measured"]["sessions"] == 1
    assert data["totals"]["practice"]["sessions"] == 1
    # Reading progress never writes, and an unfinished session gets no peek.
    assert dd.public_path(unfinished).read_bytes() == public_before


def test_running_total_accumulates_per_kind(dd, clock):
    a = _finished(dd, clock, 1)
    b = _finished(dd, clock, 2)
    data = progress(dd, dd.session_ids())
    (ma, na), (mb, nb) = _expected(dd, a), _expected(dd, b)
    first, second = data["sessions"]
    assert first["running_rate"] == ma / na
    assert second["running_rate"] == (ma + mb) / (na + nb)
    assert data["totals"]["measured"]["rate"] == (ma + mb) / (na + nb)


def test_progress_cli_lines_are_plain_and_read_only(dd, clock, capsys):
    sid = _finished(dd, clock, 4)
    def snapshot():
        return {p: p.read_bytes() for p in dd.root.rglob("*") if p.is_file() and p.name != ".lock"}

    before = snapshot()
    assert cli.main(["--data-dir", str(dd.root), "progress"]) == 0
    out = capsys.readouterr().out
    assert "went the way you asked" in out
    assert sid.rsplit("-", 1)[-1] in out
    assert "All measured sessions:" in out and "luck range" in out
    assert snapshot() == before


def test_progress_with_no_sessions_and_no_directory(tmp_path, capsys):
    where = tmp_path / "none"
    assert cli.main(["--data-dir", str(where), "progress"]) == 0
    assert "No finished sessions yet" in capsys.readouterr().out
    assert not where.exists()


def test_home_progress_report_blocked_by_damaged_checkpoints(dd, clock):
    _finished(dd, clock, 5)
    assert home_core.progress_report(dd)["ok"] is True
    with open(dd.checkpoints_path, "ab") as fh:
        fh.write(b"not json\n")
    result = home_core.progress_report(dd)
    assert result["code"] == "checkpoints_damaged" and "sessions" not in result


def test_quick_plan_sets_short_sizes_and_flags_still_win(dd, capsys):
    assert cli.main(["--data-dir", str(dd.root), "plan", "new", "--quick"]) == 0
    assert cli.main(["--data-dir", str(dd.root), "plan", "new", "--quick", "--hi", "5"]) == 0
    plans = [read_log(dd.public_path(s)).good_records[0] for s in dd.session_ids()]
    sizes = sorted((p["slots"]["target_hi"], p["slots"]["target_lo"], p["slots"]["baseline"], p["settings"]["hold_bits"]) for p in plans)
    assert sizes == [(5, 25, 10, 100), (25, 25, 10, 100)]


def test_default_data_dir_is_dot_antenna_in_home(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(cli.DATA_DIR_ENV)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert cli.default_data_dir() == str(Path.home() / ".antenna")
    assert cli.main(["plan", "new", "--quick"]) == 0
    assert len(DataDir(tmp_path / ".antenna").session_ids()) == 1
    assert "data: " + str((tmp_path / ".antenna").resolve()) in capsys.readouterr().out


def test_config_falls_back_to_the_data_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = tmp_path / "d"
    assert cli.default_config(str(data)) == data / "config.toml"
    (tmp_path / "config.toml").write_text("")
    assert cli.default_config(str(data)) == Path("config.toml")


def test_progress_over_http(dd, clock):
    from antenna.home import HomeServer
    import antenna.home as home_mod
    from test_home_http import _local_request

    class Listener:
        def __init__(self, _address, handler):
            self.server_address = ("127.0.0.1", 12345)
            self.handler = handler

        def serve_forever(self):
            pass

        def server_close(self):
            pass

    original = home_mod._BoundedServer
    home_mod._BoundedServer = Listener
    try:
        h = HomeServer(dd, Config(), clock)
    finally:
        home_mod._BoundedServer = original
    try:
        sid = _finished(dd, clock, 6)
        status, data, _ = _local_request(h, "GET", "/api/progress", headers={"X-Antenna-Token": "wrong"})
        assert status == 403
        status, data, _ = _local_request(h, "GET", "/api/progress")
        assert status == 200 and data["ok"] and [r["id"] for r in data["sessions"]] == [sid]
        with open(dd.checkpoints_path, "ab") as fh:
            fh.write(b"not json\n")
        status, data, _ = _local_request(h, "GET", "/api/progress")
        assert status == 409 and data["code"] == "checkpoints_damaged"
    finally:
        h.request_shutdown()
        assert h.worker.shutdown(timeout=2)
        h.close()
