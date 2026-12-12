from datetime import timedelta

from antenna.sources import OsEntropySource
from conftest import make_session, run_full_session


def measured(dd, clock, **kw):
    source = OsEntropySource()
    sid = make_session(dd, clock, source, **kw)
    run_full_session(dd, sid, source, clock)
    return sid


def test_matched_halves(dd, clock):
    from antenna.learning import refresh
    measured(dd, clock)
    today = clock.utc_now().date()
    refresh(dd, today + timedelta(days=1))
    clock.advance_ms(2 * 86400000)
    measured(dd, clock)
    report = refresh(dd, today + timedelta(days=3))
    assert 'neutral / tally / halves / thirds' in report
    means = [line.split(': ')[-1].split(' / ') for line in report.splitlines() if 'Mean across' in line]
    assert len(means) == 2 and means[0] == means[1][:3]


def test_patterns_additive_to_halves(dd, clock):
    """A refresh that writes patterns-v1 candidates must not alter the
    halves-v1 candidate, its file, or its freeze date."""
    from antenna.learning import refresh

    measured(dd, clock)
    today = clock.utc_now().date()
    refresh(dd, today + timedelta(days=1))
    personal_before = {p.name: p.read_bytes() for p in (dd.root / 'models/personal').iterdir()}
    catalog_before = {p.name: p.read_bytes() for p in (dd.root / 'receiver-catalog').iterdir()}

    pattern_dirs_before = (dd.root / 'models/patterns').exists()
    assert pattern_dirs_before
    pattern_files = list((dd.root / 'models/patterns').iterdir())
    assert len(pattern_files) == 1
    catalog_files = list((dd.root / 'pattern-catalog').iterdir())
    assert len(catalog_files) == 1

    # second refresh on a later day must not touch either family's existing files
    refresh(dd, today + timedelta(days=2))
    personal_after = {p.name: p.read_bytes() for p in (dd.root / 'models/personal').iterdir()}
    catalog_after = {p.name: p.read_bytes() for p in (dd.root / 'receiver-catalog').iterdir()}
    assert personal_before == personal_after
    assert catalog_before == catalog_after
    assert len(list((dd.root / 'models/patterns').iterdir())) == 1


def test_patterns_and_halves_never_share_an_id(dd, clock):
    from antenna.learning import refresh

    measured(dd, clock)
    today = clock.utc_now().date()
    refresh(dd, today + timedelta(days=1))
    personal_ids = {p.stem for p in (dd.root / 'models/personal').iterdir()}
    pattern_ids = {p.stem for p in (dd.root / 'models/patterns').iterdir()}
    assert not personal_ids & pattern_ids


def test_pattern_report_shown_and_dashboard_fields(dd, clock):
    from antenna.learning import refresh

    measured(dd, clock)
    today = clock.utc_now().date()
    report = refresh(dd, today + timedelta(days=1))
    assert 'Pattern candidate ' in report
    assert 'patterns-v1' in report
    assert 'Cohort:' in report
    assert 'Learned signs:' in report
    assert 'Not tested yet' in report
    assert 'Next: sit a matching blind session for this cohort' in report


def test_corrupt_pattern_file_fails_closed_without_touching_halves(dd, clock):
    from antenna.learning import CalibrationError, refresh

    measured(dd, clock)
    today = clock.utc_now().date()
    refresh(dd, today + timedelta(days=1))
    p = next((dd.root / 'models/patterns').iterdir())
    personal_before = {p2.name: p2.read_bytes() for p2 in (dd.root / 'models/personal').iterdir()}
    p.write_bytes(b'{"payload":{}}')
    try:
        refresh(dd, today + timedelta(days=3))
        raised = False
    except CalibrationError:
        raised = True
    assert raised
    personal_after = {p2.name: p2.read_bytes() for p2 in (dd.root / 'models/personal').iterdir()}
    assert personal_before == personal_after
