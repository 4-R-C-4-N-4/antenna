"""Offline, candidate-only receiver refresh. Caller holds the data lock."""
from __future__ import annotations

import math
from datetime import date, timedelta
from pathlib import Path
from statistics import fmean

from antenna.canonical import canonical, parse_line, sha256_hex
from antenna.channel import CalibrationError, Sample, blind_samples
from antenna.personal import fit, loss, odds
from antenna.store import DataDir


def snapshot(samples: list[Sample], frozen: date) -> tuple[str, dict, bytes]:
    group = samples[0].group
    if any(s.group != group or s.day >= frozen for s in samples):
        raise ValueError('incompatible group or date')
    rows = [row for s in samples for row in s.rows]
    if len({y for _, y in rows}) != 2:
        raise ValueError('both directions required')
    identity = dict(recipe='halves-v1', group=list(group), inputs=[s.pin for s in samples])
    key = sha256_hex(canonical(identity))
    payload = dict(identity=identity, frozen=frozen.isoformat(), schedule='next-7-utc-days',
                   status='candidate', model=fit(rows, (group[3], group[4])))
    digest = sha256_hex(canonical(payload))
    marker = canonical(dict(id=key, frozen=payload['frozen'], sha256=digest))
    return key, dict(payload=payload, sha256=digest), marker


def files(root: Path) -> dict[str, Path]:
    try:
        paths = list(root.iterdir())
    except FileNotFoundError:
        return {}
    return {p.name: p for p in paths if p.name.endswith('.json')}


def verified(dd: DataDir, samples: dict[str, Sample], today: date) -> dict:
    """Derive expected bytes from verified inputs, never use stored weights directly."""
    candidates = files(dd.root / 'models/personal')
    catalog = files(dd.root / 'receiver-catalog')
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
            key, envelope, marker = snapshot([samples[i] for i in ids], frozen)
            if name != key + '.json' or raw != canonical(envelope):
                raise ValueError
            if name in catalog and catalog[name].read_bytes() != marker:
                raise ValueError
        except (KeyError, ValueError, TypeError, RecursionError) as exc:
            raise CalibrationError(f'{name}: invalid candidate, catalog or training inputs') from exc
        result[key] = (envelope, marker, name in catalog)
    return result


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
    daily = []
    count = 0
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
        scores = [(math.log(2), *(loss(z, label) for z in odds(model, bits))) for bits, label in rows]
        means = tuple(map(fmean, zip(*scores)))
        daily.append(means)
        count += len(rows)
        lines.append(prefix + f'{len(rows)} holds: ' + ' / '.join(f'{x:.6f}' for x in means))
    if daily:
        lines.append(f'  Mean across {len(daily)} days ({count} holds): ' +
                     ' / '.join(f'{fmean(col):.6f}' for col in zip(*daily)))
    else:
        lines.append('  Not tested yet')
    return lines


def refresh(dd: DataDir, today: date) -> str:
    samples, notes = blind_samples(dd, today)
    existing = verified(dd, samples, today)
    pending = existing.copy()
    for group in sorted({s.group for s in samples.values()}):
        members = [s for s in samples.values() if s.group == group]
        if len({y for s in members for _, y in s.rows}) < 2:
            notes.append(f'{group}: Not enough blind holds (need HI and LO)')
            continue
        key, envelope, marker = snapshot(members, today)
        pending.setdefault(key, (envelope, marker, False))
    lines = ['Personal receiver · development only. No model activated.'] + notes
    if not pending:
        lines.append('Not enough blind holds')
    for key, (envelope, marker, published) in pending.items():
        if key not in existing:
            dd.write_atomic(dd.root / 'models/personal' / (key + '.json'), canonical(envelope), exclusive=True)
        elif not published:
            # A failed directory sync can leave an already-linked file visible.
            dd.sync_dir_chain(dd.root / 'models/personal' / (key + '.json'))
        catalog_path = dd.root / 'receiver-catalog' / (key + '.json')
        if not published:
            dd.write_atomic(catalog_path, marker, exclusive=True)
        else:
            dd.sync_dir_chain(catalog_path)
        lines.extend(report(key, envelope['payload'], samples, today))
    lines.append('Next: sit a matching blind session and run antenna receiver after its UTC day closes.')
    return '\n'.join(lines)
