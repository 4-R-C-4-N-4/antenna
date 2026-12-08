import pytest

from antenna.canonical import (
    CanonicalError,
    canonical,
    commitment,
    parse_line,
    record_hash,
)

GOLDEN_RECORD = {
    "v": 1,
    "type": "shown",
    "session": "20261209-150000-abcd",
    "seq": 3,
    "prev_hash": "0" * 64,
    "at": "2026-12-09T15:00:00.000Z",
    "slot": 2,
    "condition": "target",
}
GOLDEN_BYTES = (
    b'{"at":"2026-12-09T15:00:00.000Z","condition":"target","prev_hash":"'
    + b"0" * 64
    + b'","seq":3,"session":"20261209-150000-abcd","slot":2,"type":"shown","v":1}'
)


def test_golden_bytes_and_hash():
    assert canonical(GOLDEN_RECORD) == GOLDEN_BYTES
    # Pinned once from the reference implementation; any change to the canonical
    # encoding breaks every existing log, so this must never change silently.
    assert record_hash(GOLDEN_RECORD) == GOLDEN_HASH


GOLDEN_HASH = "c6bd2006641802caa97c70eaa9c2fe44097ab2d16228cfd6c86f64adefdff920"


def test_hash_ignores_hash_field():
    r = dict(GOLDEN_RECORD, hash="x")
    assert record_hash(r) == record_hash(GOLDEN_RECORD)


def test_non_ascii_is_utf8_not_escaped():
    assert canonical({"a": "é"}) == '{"a":"é"}'.encode("utf-8")


def test_floats_rejected():
    with pytest.raises(CanonicalError):
        canonical({"a": 0.5})
    with pytest.raises(CanonicalError):
        canonical({"a": [1, {"b": 1.0}]})


def test_parse_rejects_non_canonical_and_duplicates():
    assert parse_line(GOLDEN_BYTES) == GOLDEN_RECORD
    with pytest.raises(CanonicalError):
        parse_line(b'{"b":1, "a":2}')
    with pytest.raises(CanonicalError):
        parse_line(b'{"b":1,"a":2}')  # not sorted
    with pytest.raises(CanonicalError):
        parse_line(b'{"a":1,"a":1}')


def test_commitment_depends_on_nonce():
    slots = [{"slot": 0, "condition": "target", "declared_bit": 1}]
    assert commitment("00" * 32, slots) != commitment("01" * 32, slots)
