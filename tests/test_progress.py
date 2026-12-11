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
    assert "No finished test sessions yet" in capsys.readouterr().out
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


# -- review 12 -----------------------------------------------------------------


def test_luck_range_is_exact_for_small_sessions_and_bounded():
    assert luck_range(1) == (0.0, 1.0)
    assert luck_range(10) == (0.2, 0.8)
    for n in (1, 2, 3, 7, 100, 4999, 5000, 5001, 20000):
        lo, hi = luck_range(n)
        assert 0.0 <= lo <= 0.5 <= hi <= 1.0
    # the exact range and the approximation agree where they meet
    assert abs(luck_range(5000)[1] - luck_range(5001)[1]) < 0.001


def test_finished_session_without_target_bits_still_shows(dd, clock, capsys):
    src = DeterministicSource(7)
    sid = make_session(dd, clock, src, hi=0, lo=0, baseline=2, hold_bits=20)
    run_full_session(dd, sid, src, clock)
    data = progress(dd, dd.session_ids())
    (row,) = data["sessions"]
    assert row["id"] == sid and row["rate"] is None and row["luck"] is None and row["bits"] == 0
    assert data["totals"]["measured"]["rate"] is None
    assert cli.main(["--data-dir", str(dd.root), "progress"]) == 0
    out = capsys.readouterr().out
    assert "No finished test sessions" not in out and "no completed HI or LO holds" in out


def test_running_order_follows_completion_time(dd, clock):
    first_planned = make_session(dd, clock, DeterministicSource(8), hi=2, lo=2, baseline=0, hold_bits=20)
    second_planned = make_session(dd, clock, DeterministicSource(9), hi=2, lo=2, baseline=0, hold_bits=20)
    run_full_session(dd, second_planned, DeterministicSource(9), clock)
    clock.advance_ms(1000)
    run_full_session(dd, first_planned, DeterministicSource(8), clock)
    rows = progress(dd, dd.session_ids())["sessions"]
    assert [r["id"] for r in rows] == [second_planned, first_planned]
    m, n = _expected(dd, second_planned)
    assert rows[0]["running_rate"] == m / n


def test_unfinished_sessions_are_never_verified_for_scores(dd, clock, monkeypatch):
    import antenna.progress as progress_mod

    done = _finished(dd, clock, 10)
    src = DeterministicSource(11)
    open_sid = make_session(dd, clock, src, hi=2, lo=2, baseline=0, hold_bits=20)
    real = progress_mod.verify_session

    def guarded(dd_, sid):
        assert sid != open_sid, "an unfinished session was verified for scores"
        return real(dd_, sid)

    monkeypatch.setattr(progress_mod, "verify_session", guarded)
    data = progress(dd, dd.session_ids())
    assert [r["id"] for r in data["sessions"]] == [done] and data["unfinished"] == 1


def test_one_unreadable_session_does_not_blank_progress(dd, clock, monkeypatch):
    import antenna.progress as progress_mod

    good = _finished(dd, clock, 12)
    bad = _finished(dd, clock, 13)
    real = progress_mod.verify_session

    def failing(dd_, sid):
        if sid == bad:
            raise PermissionError("private read error")
        return real(dd_, sid)

    monkeypatch.setattr(progress_mod, "verify_session", failing)
    data = progress(dd, dd.session_ids())
    assert [r["id"] for r in data["sessions"]] == [good] and data["unreadable"] == 1


def test_read_only_commands_never_create_the_data_directory(tmp_path, capsys):
    where = tmp_path / "absent"
    for argv in (["list"], ["progress"], ["verify-log"], ["analyze"]):
        assert cli.main(["--data-dir", str(where), *argv]) == 0, argv
        assert not where.exists(), argv


def test_shortcuts_count_endings_and_beginnings_together(dd, clock, capsys):
    a = new_session(dd, Config(), clock, session_id="20260101-000000-2026")
    b = new_session(dd, Config(), clock, session_id="20260202-000000-beef")
    assert cli.main(["--data-dir", str(dd.root), "verify-log", "2026"]) == cli.EXIT_USAGE
    assert a in capsys.readouterr().err
    assert cli.resolve_session_id(dd, "beef") == b
    rows = [{"id": a}, {"id": b}]
    assert cli._short_id(a, rows) == a and cli._short_id(b, rows) == "beef"


def test_unreadable_config_location_is_a_config_error(tmp_path, monkeypatch, capsys):
    import os

    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if Path(path).name == "config.toml":
            raise PermissionError(13, "denied", str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(os, "stat", stat)
    assert cli.main(["--data-dir", str(tmp_path / "d"), "list"]) == cli.EXIT_USAGE
    assert "config" in capsys.readouterr().err
    assert cli.main(["--data-dir", str(tmp_path / "d"), "--config", str(tmp_path / "x" / "config.toml"), "list"]) == cli.EXIT_USAGE


def test_uninspectable_data_root_is_an_io_error(tmp_path, monkeypatch, capsys):
    import os

    root = tmp_path / "locked"
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if Path(path) == root:
            raise PermissionError(13, "denied", str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)
    assert cli.main(["--data-dir", str(root), "--config", str(tmp_path / "none.toml"), "progress"]) == cli.EXIT_VERIFY
    assert "Traceback" not in capsys.readouterr().err


def test_lost_or_torn_finished_sessions_need_attention_not_unfinished(dd, clock):
    lost = _finished(dd, clock, 20)
    torn = _finished(dd, clock, 21)
    kept = _finished(dd, clock, 22)
    dd.public_path(lost).unlink()
    data = dd.public_path(torn).read_bytes()
    dd.public_path(torn).write_bytes(data[:-1])  # lose the final newline
    result = progress(dd, [lost, torn, kept])
    assert [r["id"] for r in result["sessions"]] == [kept]
    assert result["unfinished"] == 0 and result["unreadable"] == 2


def test_shared_checkpoint_read_errors_fail_the_request(dd, clock, monkeypatch):
    import pytest

    import antenna.progress as progress_mod

    sid = _finished(dd, clock, 23)

    def failing(dd_, sid_):
        raise OSError(5, "I/O error", str(dd_.checkpoints_path))

    monkeypatch.setattr(progress_mod, "verify_session", failing)
    with pytest.raises(OSError):
        progress(dd, [sid])


def test_minutes_include_holds_released_early(dd, clock):
    src = DeterministicSource(24)
    sid = make_session(dd, clock, src, hi=2, lo=2, baseline=0, hold_bits=200, rate=20)
    c = controller(dd, sid, src, clock)
    c.start_sitting()
    c.show_next()
    c.press("pointer")
    for _ in range(190):  # 190 of 200 bits, then an early release
        clock.set_ns(c.next_wakeup_ns())
        c.tick()
    c.release("pointer")
    while not c.finished:
        complete_hold(c, clock)
        clock.advance_ms(500)
    (row,) = progress(dd, [sid])["sessions"]
    public = read_log(dd.public_path(sid)).good_records
    sampled = sum(r["n_bits"] for r in public if r["type"] in ("hold", "aborted"))
    assert row["aborted"] == 1 and sampled > 3 * 200
    assert row["minutes"] == round(sampled / 20 / 60, 1) == 0.7  # 30 s completed + 9.5 s released early


def test_cli_progress_uses_the_schema_checking_checkpoint_gate(dd, clock, monkeypatch, capsys):
    import antenna.verify as verify_mod

    _finished(dd, clock, 30)
    monkeypatch.setattr(verify_mod, "checkpoint_log_errors", lambda _dd: ["checkpoints.jsonl: schema"])
    assert cli.main(["--data-dir", str(dd.root), "progress"]) == cli.EXIT_VERIFY
    assert "damaged" in capsys.readouterr().err
