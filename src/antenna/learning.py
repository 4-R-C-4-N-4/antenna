"""Offline, candidate-only receiver refresh. Caller holds the data lock.

Two independent, additive candidate families share this module:
 - 'halves-v1' (R1, antenna.personal): models/personal/, receiver-catalog/
 - 'patterns-v1' (R1.5, antenna.patterns): models/patterns/, pattern-catalog/
Neither family's files, freeze dates or schedules affect the other.
"""
from __future__ import annotations

import math
from datetime import date, timedelta
from pathlib import Path
from statistics import fmean

from antenna.canonical import canonical, parse_line, sha256_hex
from antenna.channel import CalibrationError, Sample, blind_samples
from antenna import patterns as pat
from antenna.personal import fit, loss, odds
from antenna.store import DataDir


def _check_group_and_both_directions(samples: list[Sample], frozen: date) -> list[tuple]:
    group = samples[0].group
    if any(s.group != group or s.day >= frozen for s in samples):
        raise ValueError('incompatible group or date')
    rows = [row for s in samples for row in s.rows]
    if len({y for _, y in rows}) != 2:
        raise ValueError('both directions required')
    return rows


def snapshot(samples: list[Sample], frozen: date) -> tuple[str, dict, bytes]:
    group = samples[0].group
    rows = _check_group_and_both_directions(samples, frozen)
    identity = dict(recipe='halves-v1', group=list(group), inputs=[s.pin for s in samples])
    key = sha256_hex(canonical(identity))
    payload = dict(identity=identity, frozen=frozen.isoformat(), schedule='next-7-utc-days',
                   status='candidate', model=fit(rows, (group[3], group[4])))
    digest = sha256_hex(canonical(payload))
    marker = canonical(dict(id=key, frozen=payload['frozen'], sha256=digest))
    return key, dict(payload=payload, sha256=digest), marker


def pattern_snapshot(samples: list[Sample], frozen: date) -> tuple[str, dict, bytes]:
    group = samples[0].group
    rows = _check_group_and_both_directions(samples, frozen)
    identity = dict(recipe='patterns-v1', group=list(group), inputs=[s.pin for s in samples])
    key = sha256_hex(canonical(identity))
    payload = dict(identity=identity, frozen=frozen.isoformat(), schedule='next-7-utc-days',
                   status='candidate', model=pat.fit(rows, (group[3], group[4])))
    digest = sha256_hex(canonical(payload))
    marker = canonical(dict(id=key, frozen=payload['frozen'], sha256=digest))
    return key, dict(payload=payload, sha256=digest), marker


def files(root: Path) -> dict[str, Path]:
    try:
        paths = list(root.iterdir())
    except FileNotFoundError:
        return {}
    return {p.name: p for p in paths if p.name.endswith('.json')}


def _verified(dd: DataDir, samples: dict[str, Sample], today: date,
              models_subdir: str, catalog_subdir: str, make_snapshot) -> dict:
    """Derive expected bytes from verified inputs, never use stored weights directly."""
    candidates = files(dd.root / models_subdir)
    catalog = files(dd.root / catalog_subdir)
    if catalog.keys() - candidates.keys():
        raise CalibrationError('missing cataloged candidate')
    result = {}
    for name, path in sorted(candidates.items()):
        try:
            raw = path.read_bytes()
            payload = parse_line(raw)['payload']
            ids = [item['session'] for item in payload['identity']['inputs']]
            frozen = date.fromisoformat(payload['frozen'])
            if not ids or ids != sorted(set(ids)) or frozen > today:
                raise ValueError
            key, envelope, marker = make_snapshot([samples[i] for i in ids], frozen)
            if name != key + '.json' or raw != canonical(envelope):
                raise ValueError
            if name in catalog and catalog[name].read_bytes() != marker:
                raise ValueError
        except (KeyError, ValueError, TypeError, RecursionError) as exc:
            raise CalibrationError(f'{name}: invalid candidate, catalog or training inputs') from exc
        result[key] = (envelope, marker, name in catalog)
    return result


def verified(dd: DataDir, samples: dict[str, Sample], today: date) -> dict:
    return _verified(dd, samples, today, 'models/personal', 'receiver-catalog', snapshot)


def verified_patterns(dd: DataDir, samples: dict[str, Sample], today: date) -> dict:
    return _verified(dd, samples, today, 'models/patterns', 'pattern-catalog', pattern_snapshot)


def _daily_scores(model, group, samples, today, frozen, score_fn, keys):
    daily = []
    count = 0
    lines = []
    for offset in range(1, 8):
        day = frozen + timedelta(days=offset)
        prefix = f'  {day}: '
        if day >= today:
            lines.append(prefix + 'pending')
            continue
        rows = [row for s in samples.values() if s.group == group and s.day == day for row in s.rows]
        if not rows:
            lines.append(prefix + 'missing')
            continue
        scores = [score_fn(model, bits, label) for bits, label in rows]
        means = tuple(fmean(col) for col in zip(*scores))
        daily.append(means)
        count += len(rows)
        lines.append(prefix + f'{len(rows)} holds: ' + ' / '.join(f'{x:.6f}' for x in means))
    return lines, daily, count, keys


def report(key: str, payload: dict, samples: dict[str, Sample], today: date) -> list[str]:
    model = payload['model']
    identity = payload['identity']
    group = tuple(identity['group'])
    frozen = date.fromisoformat(payload['frozen'])
    training = [samples[i['session']] for i in identity['inputs']]
    lines = [f'Candidate {key} (frozen {frozen})',
             f'  Fit: {sum(len(s.rows) for s in training)} holds; UTC days: {len({s.day for s in training})}; '
             f'{group[1]} bits at {group[2]} bit/s, Beta{group[3:]}',
             '  Fitted match rates: ' + ', '.join(f'{k} {a/(a+b):.3%}' for k, (a,b) in model.items()),
             '  Later days: loss in nats (lower is better); neutral / tally / two windows']

    def score_fn(model, bits, label):
        z = odds(model, bits)
        return (math.log(2), *(loss(zi, label) for zi in z))

    daily_lines, daily, count, _ = _daily_scores(model, group, samples, today, frozen, score_fn, None)
    lines.extend(daily_lines)
    if daily:
        lines.append(f'  Mean across {len(daily)} days ({count} holds): ' +
                     ' / '.join(f'{fmean(col):.6f}' for col in zip(*daily)))
    else:
        lines.append('  Not tested yet')
    return lines


def pattern_report(key: str, payload: dict, samples: dict[str, Sample], today: date) -> list[str]:
    model = payload['model']
    identity = payload['identity']
    group = tuple(identity['group'])
    frozen = date.fromisoformat(payload['frozen'])
    training = [samples[i['session']] for i in identity['inputs']]
    counts, signs = model['counts'], model['signs']
    lines = [
        f'Pattern candidate {key} (frozen {frozen}) [patterns-v1, additive to halves-v1]',
        f'  Cohort: key={group[0]!r}, hold_bits={group[1]}, bits/s={group[2]}, Beta{group[3:]}',
        f'  Fit: {sum(len(s.rows) for s in training)} holds; UTC days: {len({s.day for s in training})}',
        '  Fitted match rates: ' + ', '.join(f'{k} {a/(a+b):.3%}' for k, (a, b) in counts.items()),
        '  Learned signs: ' + ', '.join(f'{k} {"direct" if v == 1 else "inverted"}' for k, v in signs.items()),
        '  Later days: loss in nats, lower is better, vs chance=%.6f; order neutral / tally / thirds / lag_runs / combined'
        % math.log(2),
    ]

    def score_fn(model, bits, label):
        z = pat.odds(model, bits)
        return (math.log(2), *(pat.loss(z[k], label) for k in ('tally', 'thirds', 'lag_runs', 'combined')))

    daily_lines, daily, count, _ = _daily_scores(model, group, samples, today, frozen, score_fn, None)
    lines.extend(daily_lines)
    if daily:
        lines.append(f'  Mean across {len(daily)} days ({count} holds): ' +
                     ' / '.join(f'{fmean(col):.6f}' for col in zip(*daily)))
        best = min(daily_set := list(zip(('neutral', 'tally', 'thirds', 'lag_runs', 'combined'),
                                          (fmean(col) for col in zip(*daily)))), key=lambda kv: kv[1])
        lines.append(f'  Next: best-scoring column this window is {best[0]!r} ({best[1]:.6f} nats); '
                     'sit another matching blind session for this cohort and rerun after its UTC day closes.')
    else:
        lines.append('  Not tested yet')
        lines.append('  Next: sit a matching blind session for this cohort and rerun antenna receiver '
                      'after its UTC day closes.')
    return lines


def refresh(dd: DataDir, today: date) -> str:
    samples, notes = blind_samples(dd, today)
    existing = verified(dd, samples, today)
    existing_patterns = verified_patterns(dd, samples, today)
    pending = existing.copy()
    pending_patterns = existing_patterns.copy()
    for group in sorted({s.group for s in samples.values()}):
        members = [s for s in samples.values() if s.group == group]
        if len({y for s in members for _, y in s.rows}) < 2:
            notes.append(f'{group}: Not enough blind holds (need HI and LO)')
            continue
        key, envelope, marker = snapshot(members, today)
        pending.setdefault(key, (envelope, marker, False))
        pkey, penvelope, pmarker = pattern_snapshot(members, today)
        pending_patterns.setdefault(pkey, (penvelope, pmarker, False))
    lines = ['Personal receiver · development only. No model activated.'] + notes
    if not pending:
        lines.append('Not enough blind holds')

    def publish(pending_map, models_subdir, catalog_subdir, existing_map):
        for key, (envelope, marker, published) in pending_map.items():
            if key not in existing_map:
                dd.write_atomic(dd.root / models_subdir / (key + '.json'), canonical(envelope), exclusive=True)
            elif not published:
                # A failed directory sync can leave an already-linked file visible.
                dd.sync_dir_chain(dd.root / models_subdir / (key + '.json'))
            catalog_path = dd.root / catalog_subdir / (key + '.json')
            if not published:
                dd.write_atomic(catalog_path, marker, exclusive=True)
            else:
                dd.sync_dir_chain(catalog_path)

    publish(pending, 'models/personal', 'receiver-catalog', existing)
    publish(pending_patterns, 'models/patterns', 'pattern-catalog', existing_patterns)

    for key, (envelope, marker, published) in pending.items():
        lines.extend(report(key, envelope['payload'], samples, today))
    for key, (envelope, marker, published) in pending_patterns.items():
        lines.extend(pattern_report(key, envelope['payload'], samples, today))

    lines.append('Next: sit a matching blind session and run antenna receiver after its UTC day closes.')
    return '\n'.join(lines)
