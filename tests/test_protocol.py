import json
import random

import pytest

from antenna.canonical import commitment
from antenna.config import Config, ConfigError, load_config
from antenna.protocol import build_slots, new_session
from antenna.store import StoreError, read_log
from antenna.verify import verify_session
from conftest import DeterministicSource, make_session, run_full_session


def test_slot_counts_and_shuffle():
    slots = build_slots(5, 4, 3, random.Random(1))
    assert len(slots) == 12
    assert sum(1 for s in slots if s.declared_bit == 1) == 5
    assert sum(1 for s in slots if s.declared_bit == 0) == 4
    assert sum(1 for s in slots if s.condition == "baseline" and s.declared_bit is None) == 3
    assert [s.slot for s in slots] == list(range(12))
    assert [s.declared_bit for s in slots] != [1] * 5 + [0] * 4 + [None] * 3


def test_commitment_opens(dd, clock):
    src = DeterministicSource(0)
    sid = make_session(dd, clock, src)
    plan = read_log(dd.public_path(sid)).good_records[0]
    a = read_log(dd.vault_path(sid)).good_records[0]
    assert len(a["nonce"]) == 64
    assert commitment(a["nonce"], a["slots"]) == plan["assignment_commitment"]
    assert verify_session(dd, sid).clean


def test_public_log_never_reveals_bits_or_scores(dd, clock):
    src = DeterministicSource(0)
    sid = make_session(dd, clock, src, hi=3, lo=3, baseline=2, hold_bits=6)
    run_full_session(dd, sid, src, clock)
    text = dd.public_path(sid).read_text(encoding="utf-8")
    for forbidden in ('"declared_bit"', '"matches"', '"ones"', '"nonce"'):
        assert forbidden not in text
    for r in read_log(dd.public_path(sid)).good_records:
        if r["type"] == "shown":
            assert set(r) == {"v", "type", "session", "seq", "prev_hash", "hash", "at", "slot", "condition"}


def test_session_id_collision_refused(dd, clock):
    src = DeterministicSource(0)
    make_session(dd, clock, src, session_id="X")
    with pytest.raises(StoreError):
        make_session(dd, clock, src, session_id="X")


def test_config_bounds(tmp_path):
    with pytest.raises(ConfigError):
        Config(bits_per_second=501).validate()
    with pytest.raises(ConfigError):
        Config(bits_per_second=20, max_lateness_ms=50).validate()
    with pytest.raises(ConfigError):
        Config(target_hi=0, target_lo=0, baseline=0).validate()
    with pytest.raises(ConfigError):
        Config(hold_bits=True).validate()
    Config(bits_per_second=500, max_lateness_ms=1).validate()
    p = tmp_path / "c.toml"
    p.write_text("[hold]\nhold_bits = 50\n[plan]\nfeedback = 'delayed'\n[llm]\nmodel='x'\n", encoding="utf-8")
    cfg = load_config(p)
    assert cfg.hold_bits == 50 and cfg.feedback == "delayed"
    p.write_text("[hold]\nbogus = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(p)


def test_plan_record_contents(dd, clock):
    src = DeterministicSource(0)
    sid = make_session(dd, clock, src, hi=1, lo=2, baseline=3)
    plan = read_log(dd.public_path(sid)).good_records[0]
    assert plan["slots"] == {"total": 6, "target_hi": 1, "target_lo": 2, "baseline": 3}
    assert plan["primary_metric"] == "hi_lo_separation_within_session_permutation"
    assert plan["stopping_rule"] == "all_slots_attempted"
    assert plan["settings"]["channel"] == "explicit"
    json.dumps(plan)
