"""CLI usability: list, short session ids, data dir from the environment."""

from antenna import cli, protocol
from antenna.config import Config
from antenna.store import DataDir


def _plan(dd, clock):
    return protocol.new_session(dd, Config(), clock)


def test_no_arguments_prints_workflow_help(capsys):
    assert cli.main([]) == cli.EXIT_USAGE
    out = capsys.readouterr().out
    assert "antenna list" in out and "ANTENNA_DATA_DIR" in out


def test_list_shows_sessions_with_next_step(dd, clock, capsys):
    sid = _plan(dd, clock)
    assert cli.main(["--data-dir", str(dd.root), "list"]) == 0
    out = capsys.readouterr().out
    assert str(dd.root.resolve()) in out
    line = next(l for l in out.splitlines() if l.startswith(sid))
    assert "planned" in line and "0/120" in line
    assert f"antenna session run {sid.rsplit('-', 1)[-1]}" in line


def test_list_never_shows_outcome_fields(dd, clock, capsys):
    _plan(dd, clock)
    cli.main(["--data-dir", str(dd.root), "list"])
    out = capsys.readouterr().out.lower()
    for word in ("ones", "bits", "score", "match", "nonce", "hash"):
        assert word not in out


def test_empty_list_points_at_nearby_data_dirs_without_creating_one(tmp_path, clock, monkeypatch, capsys):
    other = DataDir(tmp_path / "data" / "phase0")
    _plan(other, clock)
    monkeypatch.chdir(tmp_path)
    empty = tmp_path / "nowhere"
    assert cli.main(["--data-dir", str(empty), "list"]) == 0
    out = capsys.readouterr().out
    assert "no sessions here" in out
    assert str(other.root.resolve()) in out and "(1 session)" in out
    assert not empty.exists()


def test_data_dir_from_environment(tmp_path, clock, monkeypatch, capsys):
    dd = DataDir(tmp_path / "chosen")
    sid = _plan(dd, clock)
    monkeypatch.setenv(cli.DATA_DIR_ENV, str(dd.root))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["list"]) == 0
    assert sid in capsys.readouterr().out


def test_short_ids_resolve_to_one_session(dd, clock, capsys):
    sid = _plan(dd, clock)
    tail = sid.rsplit("-", 1)[-1]
    assert cli.resolve_session_id(dd, sid) == sid
    assert cli.resolve_session_id(dd, tail) == sid
    assert cli.resolve_session_id(dd, sid[:8]) == sid
    assert cli.main(["--data-dir", str(dd.root), "verify-log", tail]) == 0
    assert f"{sid}: ok" in capsys.readouterr().out


def test_ambiguous_or_unknown_ids_are_usage_errors(dd, clock, capsys):
    a = protocol.new_session(dd, Config(), clock, session_id="20260101-000000-aaaa")
    b = protocol.new_session(dd, Config(), clock, session_id="20260101-000001-aaaa")
    assert cli.main(["--data-dir", str(dd.root), "verify-log", "aaaa"]) == cli.EXIT_USAGE
    err = capsys.readouterr().err
    assert a in err and b in err
    assert cli.main(["--data-dir", str(dd.root), "session", "run", "zzzz"]) == cli.EXIT_USAGE
    assert "antenna list" in capsys.readouterr().err


def test_version_flag_names_version_and_install_location(capsys):
    import pytest

    import antenna

    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith(f"antenna {antenna.__version__}\n")
    assert "installed at" in out


def test_package_metadata_version_matches_source():
    from importlib.metadata import PackageNotFoundError, version

    import pytest

    import antenna

    try:
        installed = version("antenna")
    except PackageNotFoundError:
        pytest.skip("antenna is not installed in this environment")
    assert installed == antenna.__version__
