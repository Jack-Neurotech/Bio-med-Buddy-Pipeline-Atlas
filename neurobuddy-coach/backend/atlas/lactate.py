"""P01 Physiological / Lactate adapter: graded-exercise lactate curve -> thresholds with explicit methods.

Input: one incremental test per CSV, one row per stage, in increasing intensity. Lines ``# key: value``
carry metadata (test_id, test_date, protocol, sport, synthetic). Columns: one intensity column that
declares its unit, ``workload_w`` (W) or ``speed_kmh`` (km/h); ``lactate_mmol_l``; optional ``hr_bpm`` and
``stage``. A resting sample may be given with intensity 0; it is shown but not used for thresholds.

Methods (each threshold is a separate metric, never mixed):
- Fixed concentrations 2.0 and 4.0 mmol/L (4.0 = OBLA, Sjödin & Jacobs 1981): intensity at the first
  upward crossing, by linear interpolation between the two bracketing stages. "Not reached" if the curve
  never crosses.
- Baseline + 1.0 mmol/L: baseline = lowest exercise-stage lactate; first upward crossing after that stage.
- Dmax (Cheng et al. 1992): least-squares 3rd-order polynomial of lactate on intensity; the point of the
  curve farthest (perpendicular) from the straight line joining the first and last exercise stages.
  Needs at least 4 exercise stages.
- Peak lactate = highest measured value. HR at 4.0 mmol/L by the same linear interpolation, if HR is given.
Thresholds are protocol-dependent: compare only tests with the same protocol, stage length and sport.
"""
from __future__ import annotations

import csv
import io
import math
import re
from pathlib import Path

import numpy as np

from . import render
from .adapter_base import Adapter, AdapterInputError, KIND_BY_METRIC, check_meta_date
from .baseline import MetricConfig
from .render import esc, num

ENGINE_VERSION = 'atlas-lactate/1.0.0'
UNITS = {'workload_w': ('W', 'w'), 'speed_kmh': ('km/h', 'kmh')}
FIXED = (2.0, 4.0)
DELTA_BASELINE = 1.0


def _metrics():
    out = []
    for unit, slug in UNITS.values():
        out += [MetricConfig(f'lactate.at_2mmol_{slug}', f'Intensity at 2.0 mmol/L ({unit})', unit),
                MetricConfig(f'lactate.at_4mmol_{slug}', f'Intensity at 4.0 mmol/L, OBLA ({unit})', unit),
                MetricConfig(f'lactate.at_baseline_plus1_{slug}', f'Intensity at baseline + 1.0 mmol/L ({unit})', unit),
                MetricConfig(f'lactate.dmax_{slug}', f'Dmax threshold ({unit})', unit)]
    out += [MetricConfig('lactate.peak_mmol_l', 'Peak lactate', 'mmol/L'),
            MetricConfig('lactate.hr_at_4mmol_bpm', 'Heart rate at 4.0 mmol/L', 'bpm')]
    return out


METRICS = _metrics()
KIND_BY_METRIC.update({m.metric_id: 'measured-derived' for m in METRICS})
KIND_BY_METRIC['lactate.peak_mmol_l'] = 'measured'


def parse(text: str) -> dict:
    meta, body = {}, []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith('#'):
            m = re.match(r'^#\s*([A-Za-z_]\w{0,40})\s*:\s*(.{0,200})$', s)
            if m:
                meta[m.group(1).lower()] = m.group(2).strip()
            continue
        body.append(s)
    check_meta_date(meta)
    rows = list(csv.reader(io.StringIO('\n'.join(body))))
    if len(rows) < 2:
        raise AdapterInputError('The lactate CSV has no stages.')
    header = [h.strip().lower() for h in rows[0]]
    icol = [h for h in header if h in UNITS]
    if len(icol) != 1:
        raise AdapterInputError('Declare exactly one intensity column: workload_w (W) or speed_kmh (km/h).')
    if 'lactate_mmol_l' not in header:
        raise AdapterInputError('Lactate column must be lactate_mmol_l (mmol/L).')
    ii, li = header.index(icol[0]), header.index('lactate_mmol_l')
    hi = header.index('hr_bpm') if 'hr_bpm' in header else None
    stages = []
    for n, r in enumerate(rows[1:], start=2):
        try:
            x, lac = float(r[ii]), float(r[li])
            hr = float(r[hi]) if hi is not None and r[hi].strip() else None
        except (ValueError, IndexError) as exc:
            raise AdapterInputError(f'Row {n}: intensity, lactate and HR must be numbers.') from exc
        if not (math.isfinite(x) and math.isfinite(lac)) or x < 0:
            raise AdapterInputError(f'Row {n}: values must be finite and intensity not negative.')
        if not 0.3 <= lac <= 30:
            raise AdapterInputError(f'Row {n}: lactate {lac:g} mmol/L is outside the plausible range 0.3-30. Check the unit.')
        stages.append({'x': x, 'lac': lac, 'hr': hr})
    rest = [s for s in stages if s['x'] == 0]
    ex = [s for s in stages if s['x'] > 0]
    if len(rest) > 1:
        raise AdapterInputError('Only one resting sample (intensity 0) is allowed.')
    if any(b['x'] <= a['x'] for a, b in zip(ex, ex[1:])):
        raise AdapterInputError('Exercise stages must be in strictly increasing intensity.')
    if len(ex) < 3:
        raise AdapterInputError('At least 3 exercise stages are needed for a lactate curve.')
    unit, slug = UNITS[icol[0]]
    return {'meta': meta, 'unit': unit, 'slug': slug, 'rest': rest[0] if rest else None, 'stages': ex}


def crossing(xs, ys, level, start=0):
    """First upward crossing of ``level`` at or after index ``start``, linear interpolation."""
    for i in range(max(start, 0), len(xs) - 1):
        if ys[i] < level <= ys[i + 1]:
            return xs[i] + (xs[i + 1] - xs[i]) * (level - ys[i]) / (ys[i + 1] - ys[i])
    return None


def interp(xs, ys, x):
    if x is None:
        return None
    for i in range(len(xs) - 1):
        if xs[i] <= x <= xs[i + 1] and ys[i] is not None and ys[i + 1] is not None:
            return ys[i] + (ys[i + 1] - ys[i]) * (x - xs[i]) / (xs[i + 1] - xs[i])
    return None


def dmax(xs, ys):
    if len(xs) < 4:
        return None
    coef = np.polyfit(np.asarray(xs, float), np.asarray(ys, float), 3)
    grid = np.linspace(xs[0], xs[-1], 2001)
    curve = np.polyval(coef, grid)
    x0, y0, x1, y1 = xs[0], ys[0], xs[-1], ys[-1]
    # perpendicular distance to the chord; the curve lies below it, so take the signed maximum
    dist = ((y1 - y0) * grid - (x1 - x0) * curve + x1 * y0 - y1 * x0) / math.hypot(y1 - y0, x1 - x0)
    k = int(np.argmax(dist))
    return float(grid[k]) if dist[k] > 0 else None


def features(data: dict) -> dict:
    xs = [s['x'] for s in data['stages']]
    ys = [s['lac'] for s in data['stages']]
    hrs = [s['hr'] for s in data['stages']]
    slug = data['slug']
    vals = {m.metric_id: None for m in METRICS}
    notes = []
    for level in FIXED:
        x = crossing(xs, ys, level)
        vals[f'lactate.at_{int(level)}mmol_{slug}'] = x
        if x is None:
            why = 'already exceeded at the first stage' if ys[0] >= level else 'never reached'
            notes.append(f'{level:.1f} mmol/L: {why} (tested range {ys[0]:g} to {max(ys):g} mmol/L); not computed.')
    imin = int(np.argmin(ys))
    base = ys[imin]
    x = crossing(xs, ys, base + DELTA_BASELINE, imin)
    vals[f'lactate.at_baseline_plus1_{slug}'] = x
    vals[f'lactate.dmax_{slug}'] = dmax(xs, ys)
    if len(xs) < 4:
        notes.append('Dmax needs at least 4 exercise stages.')
    vals['lactate.peak_mmol_l'] = max(ys)
    if all(h is not None for h in hrs):
        vals['lactate.hr_at_4mmol_bpm'] = interp(xs, hrs, vals[f'lactate.at_4mmol_{slug}'])
    quality = 'valid' if len(xs) >= 5 else 'limited'
    if len(xs) < 5:
        notes.append(f'Only {len(xs)} exercise stages: thresholds are coarse.')
    return {'values': vals, 'quality': quality, 'notes': notes, 'baseline_lactate': base, 'baseline_stage': imin}


class LactateAdapter(Adapter):
    pipeline_id, module_id, name = 'P01', 'lactate', 'Lactate'
    engine_version = ENGINE_VERSION
    metrics = METRICS
    suffixes = ('.csv', '.txt')
    intake_note = ('Incremental test CSV: workload_w or speed_kmh, lactate_mmol_l, optional hr_bpm and stage; one row per '
                   'stage; metadata lines like "# test_date: 2026-12-01".')
    settings = [{'id': 'protocol', 'label': 'Test protocol', 'type': 'text', 'default': 'cycle_3min_50w',
                 'help': 'Only tests with the same protocol (sport, stage length, increment) are compared.'}]
    default_params = {'protocol': 'cycle_3min_50w'}
    synthetic_only = False
    fixtures = [{'id': f'lac_{k}', 'label': label, 'files': [f'lactate/{name}']} for k, label, name in (
        ('A', 'Synthetic cycling lactate test A (2026-09-01)', 'lactate_cycle_A.csv'),
        ('B', 'Synthetic cycling lactate test B (2026-10-01)', 'lactate_cycle_B.csv'),
        ('C', 'Synthetic cycling lactate test C (2026-11-01)', 'lactate_cycle_C.csv'),
        ('D', 'Synthetic cycling lactate test D, curve shifted left (2026-12-01)', 'lactate_cycle_D.csv'),
        ('T', 'Synthetic treadmill lactate test (km/h)', 'lactate_treadmill.csv'))]
    limitations = [
        'The public Trinity College Dublin tests are anonymous single tests (no repeated tests per person). Their own '
        'published "Load @ 2mmol" comes from a graphical method and can differ by a few watts from linear interpolation.',
        'Each threshold method gives a different number. They are separate metrics; none is "the" threshold.',
        'Thresholds depend on protocol (stage length, increment), sampling site and analyser. Compare like with like.',
        'This report does not prescribe training zones and is not a medical assessment.',
    ]
    method_html = '<p class="note">' + esc(__doc__.split('Methods (each threshold is a separate metric, never mixed):')[1].strip()).replace('\n', '<br>') + '</p>'

    def trend_metrics(self, metrics):
        order = ('at_4mmol', 'dmax', 'at_2mmol', 'at_baseline_plus1')
        return [m.metric_id for o in order for m in metrics if f'.{o}_' in m.metric_id][:3]

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        name = next(n for n in sorted(names) if n.lower().endswith(self.suffixes))
        data = parse((folder / name).read_text(encoding='utf-8', errors='replace'))
        f = features(data)
        meta = data['meta']
        session = {'session_id': meta.get('test_id') or name, 'date': meta.get('test_date'), 'quality': f['quality'],
                   'values': f['values'], 'detail': {}}
        return {'engine_version': ENGINE_VERSION, 'params': params, 'sessions': [session],
                'source': {'form': 'lactate stage table', 'file': name, 'unit': data['unit'], 'meta': meta,
                           'synthetic': str(meta.get('synthetic', '')).lower() == 'true'},
                'detail': {'stages': data['stages'], 'rest': data['rest'], 'unit': data['unit'],
                           'baseline_lactate': f['baseline_lactate']}, 'notes': f['notes']}

    def qc_rows(self, a):
        s, d = a['source'], a['detail']
        meta = s.get('meta', {})
        return [('File', s['file']), ('Synthetic fixture', 'yes' if s.get('synthetic') else 'no'),
                ('Sport (declared)', meta.get('sport', 'not declared')), ('Protocol (file)', meta.get('protocol', 'not declared')),
                ('Intensity unit (declared)', d['unit']), ('Exercise stages', len(d['stages'])),
                ('Resting lactate', f'{num(d["rest"]["lac"])} mmol/L' if d['rest'] else 'not given'),
                ('Baseline (lowest exercise lactate)', f'{num(d["baseline_lactate"])} mmol/L')]

    def values_html(self, a):
        d = a['detail']
        out = render.table(['Stage', f'Intensity ({d["unit"]})', 'Lactate (mmol/L)', 'HR (bpm)'],
                           [[str(i + 1), num(s['x']), num(s['lac']), num(s['hr'])] for i, s in enumerate(d['stages'])])
        rows = []
        for sess in a['sessions']:
            for m in METRICS:
                v = sess['values'].get(m.metric_id)
                if v is not None:
                    rows.append([esc(m.label), f'{num(v)} {esc(m.unit)}'])
        out += render.table(['Threshold / value', 'Result'], rows)
        sl = 'w' if d['unit'] == 'W' else 'kmh'
        v = a['sessions'][0]['values']
        xs, ys = [s['x'] for s in d['stages']], [s['lac'] for s in d['stages']]
        marks = []
        for key, name in ((f'lactate.at_2mmol_{sl}', '2.0 mmol/L'), (f'lactate.at_4mmol_{sl}', '4.0 mmol/L (OBLA)'),
                          (f'lactate.at_baseline_plus1_{sl}', 'baseline + 1.0'), (f'lactate.dmax_{sl}', 'Dmax')):
            if v.get(key) is not None:
                y = interp(xs, ys, v[key])
                if key.startswith('lactate.dmax'):
                    c = np.polyfit(xs, ys, 3)
                    y = float(np.polyval(c, v[key]))
                marks.append((v[key], y, name))
        out += render.line_svg(list(zip(xs, ys)), title='Lactate curve with thresholds', x_label=f'Intensity ({d["unit"]})',
                               y_label='Lactate (mmol/L)', markers=[(x, y) for x, y, _ in marks])
        out += ('<p class="note">Line: measured stages joined. Red dots, left to right: '
                + '; '.join(f'{esc(n)} at {num(x)} {esc(d["unit"])}' for x, _, n in sorted(marks)) + '.</p>')
        return out


ADAPTER = LactateAdapter()
