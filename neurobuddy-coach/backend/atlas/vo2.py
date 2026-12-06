"""P01 Physiological / VO2 max adapter: CPET time series -> peak oxygen uptake, plus HR peak and recovery.

Real CPET data comes from CPET exports through Downloads or from the PhysioNet treadmill connector (research
use only); labelled synthetic fixtures remain for known-answer tests. Laboratory tests and device estimates are
different metrics and are never blended.

CSV layout (one row per sample, comma separated). Lines starting with ``#`` carry metadata as
``# key: value`` (test_id, test_date, body_mass_kg, protocol, method, termination, synthetic).
Columns: ``time_s`` and one VO2 column whose name declares the unit: ``vo2_l_min``, ``vo2_ml_min`` or
``vo2_ml_kg_min``. Optional: ``vco2_l_min``/``vco2_ml_min``, ``hr_bpm``, ``workload_w``, ``phase``
(``exercise`` / ``recovery``).

Device estimates: a CSV with ``date`` and ``vo2max_ml_kg_min`` columns (one row per estimate).

Methods:
- VO2 is averaged with a trailing, time-based window (default 30 s): for each sample at time t, the mean
  of samples in (t - w, t]. Only windows fully inside the exercise phase are used. The highest windowed
  mean is the peak observed oxygen uptake.
- It is labelled VO2max only when the plateau criterion is met: the last averaging window rises by less
  than 150 mL/min over the window before it while workload still increased (Taylor et al. 1955, applied to
  consecutive windows). Otherwise it is labelled VO2peak. RER peak (VCO2/VO2, same window) is reported as
  a secondary effort criterion, not used for the label.
- HR peak = highest windowed HR mean. HR recovery (HRR60) = HR at the last exercise sample minus HR 60 s
  later (linear interpolation), only if the recording continues 60 s into recovery.
- Relative VO2 = absolute VO2 / body mass (mL/kg/min), only when body mass is declared.
"""
from __future__ import annotations

import csv
import io
import math
import re
import statistics
from pathlib import Path

from .adapter_base import Adapter, AdapterInputError, KIND_BY_METRIC, check_meta_date, finite
from .baseline import MetricConfig
from . import render
from .render import esc, num

ENGINE_VERSION = 'atlas-vo2/1.2.0'
PLATEAU_ML_MIN = 150.0
PLATEAU_ML_KG_MIN = 2.1
PLAUSIBLE = {'L/min': (0.1, 8.0), 'mL/min': (100.0, 8000.0), 'mL/kg/min': (2.0, 95.0)}
VO2_COLUMNS = {'vo2_l_min': 'L/min', 'vo2_ml_min': 'mL/min', 'vo2_ml_kg_min': 'mL/kg/min'}
META_KEY = re.compile(r'^#\s*([A-Za-z_][A-Za-z0-9_]{0,40})\s*:\s*(.{0,200})$')

METRICS = [
    MetricConfig('vo2.peak_ml_kg_min', 'Peak VO2 (relative)', 'mL/kg/min'),
    MetricConfig('vo2.peak_l_min', 'Peak VO2 (absolute)', 'L/min'),
    MetricConfig('hr.peak_bpm', 'Heart rate peak', 'bpm'),
    MetricConfig('power.peak_w', 'Peak workload', 'W'),
    MetricConfig('hr.recovery_60s_bpm', 'Heart-rate recovery at 60 s (HRR60)', 'bpm'),
    MetricConfig('vo2.device_estimate_ml_kg_min', 'VO2 max device estimate', 'mL/kg/min'),
]
KIND_BY_METRIC.update({'vo2.peak_ml_kg_min': 'measured-derived', 'vo2.peak_l_min': 'measured',
                       'hr.peak_bpm': 'measured', 'power.peak_w': 'measured', 'hr.recovery_60s_bpm': 'measured-derived',
                       'vo2.device_estimate_ml_kg_min': 'estimated'})


def parse_csv(text: str) -> tuple[dict, list[str], list[list[str]]]:
    meta, body = {}, []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith('#'):
            m = META_KEY.match(s)
            if m:
                meta[m.group(1).lower()] = m.group(2).strip()
            continue
        body.append(s)
    check_meta_date(meta)
    if not body:
        raise AdapterInputError('The CSV has no header row.')
    rows = list(csv.reader(io.StringIO('\n'.join(body))))
    header = [h.strip().lower() for h in rows[0]]
    return meta, header, rows[1:]


def _col(header, *names):
    return next((header.index(n) for n in names if n in header), None)


def _float(row, i, line, name):
    try:
        v = float(row[i])
    except (ValueError, IndexError) as exc:
        raise AdapterInputError(f'Row {line}: {name} is not a number.') from exc
    if not math.isfinite(v):
        raise AdapterInputError(f'Row {line}: {name} is not finite.')
    return v


def _opt(row, i, line, name):
    """Optional channel (HR, VCO2): an empty cell is a missing sample, not an error."""
    if i is None or i >= len(row) or not row[i].strip():
        return None
    return _float(row, i, line, name)


def load(text: str, unit_override: str = 'auto') -> dict:
    meta, header, rows = parse_csv(text)
    if 'vo2max_ml_kg_min' in header and 'date' in header:
        di, vi = header.index('date'), header.index('vo2max_ml_kg_min')
        dev = _col(header, 'device', 'source')
        out = []
        for n, r in enumerate(rows, start=2):
            d = (r[di] if di < len(r) else '').strip()
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', d):
                raise AdapterInputError(f'Row {n}: date must be YYYY-MM-DD.')
            v = _float(r, vi, n, 'vo2max_ml_kg_min')
            lo, hi = PLAUSIBLE['mL/kg/min']
            if not lo <= v <= hi:
                raise AdapterInputError(f'Row {n}: {v} mL/kg/min is outside the plausible range {lo}-{hi}.')
            out.append({'date': d, 'value': v, 'device': (r[dev].strip() if dev is not None and dev < len(r) else '')})
        if not out:
            raise AdapterInputError('The device-estimate file has no rows.')
        return {'form': 'device_estimates', 'meta': meta, 'estimates': out}
    ti = _col(header, 'time_s', 't_s', 'time')
    if ti is None:
        raise AdapterInputError('CPET file needs a time_s column (seconds).')
    found = [(i, VO2_COLUMNS[h]) for i, h in enumerate(header) if h in VO2_COLUMNS]
    if unit_override != 'auto':
        plain = _col(header, 'vo2')
        if plain is not None and not found:
            found = [(plain, unit_override)]
        elif found and found[0][1] != unit_override:
            raise AdapterInputError(f'The column name declares {found[0][1]} but the setting says {unit_override}.')
    if not found:
        raise AdapterInputError('No VO2 column with a declared unit. Use vo2_l_min, vo2_ml_min or vo2_ml_kg_min '
                                '(or set the VO2 unit for a plain "vo2" column).')
    vi, unit = found[0]
    ci = _col(header, 'vco2_l_min', 'vco2_ml_min')
    c_scale = 1000.0 if ci is not None and header[ci] == 'vco2_l_min' else 1.0
    hi_ = _col(header, 'hr_bpm', 'hr')
    wi = _col(header, 'workload_w', 'power_w')
    si = _col(header, 'speed_kmh') if wi is None else None   # treadmill: speed is the intensity for the plateau rule
    pi = _col(header, 'phase')
    samples, prev_t = [], -math.inf
    for n, r in enumerate(rows, start=2):
        t = _float(r, ti, n, 'time_s')
        if t <= prev_t:
            raise AdapterInputError(f'Row {n}: time must increase strictly.')
        prev_t = t
        phase = (r[pi].strip().lower() if pi is not None and pi < len(r) else 'exercise') or 'exercise'
        if phase not in ('exercise', 'recovery', 'warmup', 'rest'):
            raise AdapterInputError(f'Row {n}: phase must be exercise, recovery, warmup or rest.')
        samples.append({'t': t, 'phase': phase, 'vo2': _float(r, vi, n, 'VO2'),
                        'vco2': (lambda v: v * c_scale if v is not None else None)(_opt(r, ci, n, 'VCO2')),
                        'hr': _opt(r, hi_, n, 'HR'),
                        'w': _float(r, wi, n, 'workload') if wi is not None else None,
                        'speed': _float(r, si, n, 'speed') if si is not None else None})
    ex = [s for s in samples if s['phase'] == 'exercise']
    if len(ex) < 10:
        raise AdapterInputError('Fewer than 10 exercise samples: not a CPET recording.')
    lo, hi = PLAUSIBLE[unit]
    peak_raw = max(s['vo2'] for s in ex)
    if not lo <= peak_raw <= hi:
        raise AdapterInputError(f'Peak VO2 sample {peak_raw:g} is not plausible for {unit} (expected {lo}-{hi}). '
                                'Check the unit.')
    mass = meta.get('body_mass_kg')
    if mass is not None:
        try:
            mass = float(mass)
        except ValueError as exc:
            raise AdapterInputError('body_mass_kg metadata is not a number.') from exc
        if not 25.0 <= mass <= 250.0:
            raise AdapterInputError('body_mass_kg must be between 25 and 250 kg.')
    return {'form': 'cpet_timeseries', 'meta': meta, 'unit': unit, 'mass_kg': mass, 'samples': samples,
            'has_vco2': ci is not None, 'has_hr': hi_ is not None, 'has_workload': wi is not None, 'has_speed': si is not None}


def trailing_means(points: list[tuple[float, float]], w: float, t0: float) -> list[tuple[float, float, int]]:
    """(t, mean of values in (t - w, t], n) for every t with t - w >= t0. Two-pointer, O(n)."""
    out, lo, acc = [], 0, 0.0
    for hi_, (t, v) in enumerate(points):
        acc += v
        while points[lo][0] <= t - w:
            acc -= points[lo][1]
            lo += 1
        if t - w >= t0 - 1e-9:
            n = hi_ - lo + 1
            out.append((t, acc / n, n))
    return out


ARTIFACT_BPM = 25.0
ARTIFACT_HALF_WINDOW_S = 30.0  # wide enough that a 10-15 s strap dropout stays a minority of the window


def hr_artifacts(points: list[tuple[float, float]]) -> set[int]:
    """Indices of HR samples more than 25 bpm away from the median of all samples within +-30 s (dropouts and
    spikes from chest-strap or breath-by-breath HR). Needs at least 5 samples in the window; otherwise the sample is kept."""
    out, lo, hi = set(), 0, 0
    for i, (t, h) in enumerate(points):
        while points[lo][0] < t - ARTIFACT_HALF_WINDOW_S:
            lo += 1
        while hi < len(points) and points[hi][0] <= t + ARTIFACT_HALF_WINDOW_S:
            hi += 1
        win = [v for _, v in points[lo:hi]]
        if len(win) >= 5 and abs(h - statistics.median(win)) > ARTIFACT_BPM:
            out.add(i)
    return out


END_DROPOUT_HALF_WINDOW_S = 15.0
END_DROPOUT_MIN_SAMPLES = 3


def end_dropout(points: list[tuple[float, float]], bad: set[int], t_end: float) -> int:
    """Number of artifact samples within +-15 s of the end of exercise. From 3 on, the strap was dropping out exactly
    when end-exercise HR is read (real treadmill test 506_26: 160 -> 124 bpm for 12 s), so the remaining samples
    there cannot be trusted either and HR recovery is not computed. A single removed spike is fine."""
    n = sum(1 for i in bad if abs(points[i][0] - t_end) <= END_DROPOUT_HALF_WINDOW_S)
    return n if n >= END_DROPOUT_MIN_SAMPLES else 0


def end_mean(points, t_end, w=10.0):
    """Mean of samples in (t_end - w, t_end]; the last sample alone if none other is in the window."""
    vals = [v for t, v in points if t_end - w < t <= t_end]
    return statistics.fmean(vals) if vals else None


def window_mean(points, start, end):
    vals = [v for t, v in points if start < t <= end]
    return (statistics.fmean(vals), len(vals)) if vals else (None, 0)


def interp(points, t):
    for (ta, va), (tb, vb) in zip(points, points[1:]):
        if ta <= t <= tb:
            return va + (vb - va) * (t - ta) / (tb - ta)
    return None


def cpet_features(data: dict, w: float) -> dict:
    ex = [s for s in data['samples'] if s['phase'] == 'exercise']
    t0, t_end = ex[0]['t'], ex[-1]['t']
    unit, mass = data['unit'], data['mass_kg']
    to_ml_min = {'L/min': 1000.0, 'mL/min': 1.0}.get(unit)
    vo2 = [(s['t'], s['vo2']) for s in ex]
    means = trailing_means(vo2, w, t0)
    if not means:
        raise AdapterInputError(f'The exercise phase ({t_end - t0:g} s) is shorter than the {w:g} s averaging window.')
    t_peak, peak, n_peak = max(means, key=lambda x: x[1])
    vals = {m.metric_id: None for m in METRICS}
    if unit == 'mL/kg/min':
        vals['vo2.peak_ml_kg_min'] = peak
        vals['vo2.peak_l_min'] = peak * mass / 1000.0 if mass else None
    else:
        abs_ml = peak * to_ml_min
        vals['vo2.peak_l_min'] = abs_ml / 1000.0
        vals['vo2.peak_ml_kg_min'] = abs_ml / mass if mass else None
    # plateau: last window vs the window before it, workload must still rise
    last, n_last = window_mean(vo2, t_end - w, t_end)
    before, n_before = window_mean(vo2, t_end - 2 * w, t_end - w)
    plateau = {'assessable': False, 'met': False, 'delta': None, 'unit': None, 'reason': ''}
    if last is not None and before is not None and t_end - 2 * w >= t0 - 1e-9:
        if unit == 'mL/kg/min':
            delta, thr, du = last - before, PLATEAU_ML_KG_MIN, 'mL/kg/min'
        else:
            delta, thr, du = (last - before) * to_ml_min, PLATEAU_ML_MIN, 'mL/min'
        plateau.update(delta=delta, unit=du, threshold=thr)
        if data['has_workload'] or data.get('has_speed'):
            key, what = ('w', 'workload') if data['has_workload'] else ('speed', 'treadmill speed')
            wl = [(s['t'], s[key]) for s in ex]
            w_last, _ = window_mean(wl, t_end - w, t_end)
            w_before, _ = window_mean(wl, t_end - 2 * w, t_end - w)
            if w_last > w_before:
                plateau.update(assessable=True, met=delta < thr)
            else:
                plateau['reason'] = f'{what} did not increase over the last two windows'
        else:
            plateau['reason'] = 'no workload or speed column'
    else:
        plateau['reason'] = 'exercise phase shorter than two averaging windows'
    rer_peak = None
    if data['has_vco2']:
        rer = [(s['t'], s['vco2'] / s['vo2']) for s in ex if s['vo2'] > 0 and s['vco2'] is not None]
        if unit == 'mL/kg/min':
            rer = []   # VCO2 is absolute; RER needs absolute VO2
        rm = trailing_means(rer, w, t0) if rer else []
        rer_peak = max(x[1] for x in rm) if rm else None
    all_hr = [(s['t'], s['hr']) for s in data['samples'] if s['hr'] is not None]
    bad = hr_artifacts(all_hr)
    clean_hr = [p for i, p in enumerate(all_hr) if i not in bad]
    hr_pts = [p for p in clean_hr if t0 <= p[0] <= t_end]
    if hr_pts:
        hm = trailing_means(hr_pts, w, t0)
        vals['hr.peak_bpm'] = max(x[1] for x in hm) if hm else None
    if data['has_workload']:
        vals['power.peak_w'] = max(s['w'] for s in ex)
    hrr = None
    rec = [p for p in clean_hr if p[0] >= t_end]
    dropout = end_dropout(all_hr, bad, t_end)
    if dropout:
        issues_hr = f'{dropout} HR artifact samples within 15 s of the end of exercise: HRR60 not computed'
    else:
        issues_hr = None
    if not dropout and data['has_hr'] and rec and rec[-1][0] >= t_end + 60.0 and any(s['phase'] == 'recovery' for s in data['samples']):
        h_end = end_mean(hr_pts, t_end)
        h60 = interp(rec, t_end + 60.0)
        if h_end is not None and h60 is not None:
            hrr = h_end - h60
    vals['hr.recovery_60s_bpm'] = hrr
    duration = t_end - t0
    dt = statistics.median(b['t'] - a['t'] for a, b in zip(ex, ex[1:]))
    issues = []
    if mass is None:
        issues.append('body mass not declared: relative VO2 not computed')
    if duration < 360:
        issues.append(f'exercise phase {duration:g} s is shorter than 6 min')
    if n_peak < 3:
        issues.append(f'only {n_peak} sample(s) in the peak averaging window')
    quality = 'valid' if not issues else 'limited'
    label = 'VO2max' if plateau['met'] else 'VO2peak'
    return {'values': vals, 'quality': quality, 'issues': issues, 'label': label, 'plateau': plateau,
            'rer_peak': rer_peak, 't_peak': t_peak, 'n_peak_window': n_peak, 'duration_s': duration,
            'sample_interval_s': dt, 'window_s': w, 'series': means, 'hr_artifacts': len(bad),
            'hr_note': issues_hr}


class VO2Adapter(Adapter):
    pipeline_id, module_id, name = 'P01', 'vo2max', 'VO2 max'
    engine_version = ENGINE_VERSION
    metrics = METRICS
    suffixes = ('.csv', '.txt')
    intake_note = ('CPET time-series CSV (time_s + vo2_l_min / vo2_ml_min / vo2_ml_kg_min, optional vco2, hr_bpm, '
                   'workload_w, phase; metadata lines "# body_mass_kg: 70") or a device-estimate CSV (date, vo2max_ml_kg_min).')
    settings = [
        {'id': 'protocol', 'label': 'Test protocol', 'type': 'text', 'default': 'ramp_cycle',
         'help': 'Only tests with the same protocol are compared (for example ramp_cycle, treadmill_bruce).'},
        {'id': 'vo2_unit', 'label': 'VO2 unit', 'type': 'select', 'default': 'auto',
         'options': [{'value': 'auto', 'label': 'From column name'}, {'value': 'L/min', 'label': 'L/min'},
                     {'value': 'mL/min', 'label': 'mL/min'}, {'value': 'mL/kg/min', 'label': 'mL/kg/min'}]},
        {'id': 'averaging_s', 'label': 'Averaging window (s)', 'type': 'select', 'default': 30,
         'options': [{'value': v, 'label': f'{v} s'} for v in (10, 15, 20, 30, 60)],
         'help': 'Trailing time-based mean. Keep it the same across compared tests.'},
    ]
    default_params = {'protocol': 'ramp_cycle', 'vo2_unit': 'auto', 'averaging_s': 30}
    min_baseline_shelves = 1
    synthetic_only = False
    fixtures = [
        {'id': 'cpet_A', 'label': 'Synthetic CPET A (VO2 59.0 mL/kg/min, 2026-10-01)', 'files': ['vo2/cpet_fixture_A.csv']},
        {'id': 'cpet_B', 'label': 'Synthetic CPET B (VO2 60.0 mL/kg/min, 2026-10-15)', 'files': ['vo2/cpet_fixture_B.csv']},
        {'id': 'cpet_C', 'label': 'Synthetic CPET C (VO2 61.0 mL/kg/min, 2026-11-01)', 'files': ['vo2/cpet_fixture_C.csv']},
        {'id': 'cpet_D', 'label': 'Synthetic CPET D (VO2 53.0 mL/kg/min, 2026-12-01)', 'files': ['vo2/cpet_fixture_D.csv']},
        {'id': 'cpet_E', 'label': 'Synthetic CPET E (ramp without plateau: VO2peak)', 'files': ['vo2/cpet_fixture_E_no_plateau.csv']},
        {'id': 'device', 'label': 'Synthetic device VO2 max estimates (4 weeks)', 'files': ['vo2/device_vo2_estimates_fixture.csv']},
    ]
    limitations = [
        'The public treadmill tests (PhysioNet, research use only) are breath by breath with HR from the same system; '
        'speed, not power, is the intensity, and test dates are not released, so tests are ordered by test number.',
        'Laboratory CPET values and wearable/device estimates are separate metrics and are never blended into one baseline.',
        'Compare only tests with the same protocol, ergometer and averaging window. Peak workload depends on the protocol.',
        'VO2max is stated only when the plateau criterion is met; otherwise the value is VO2peak. RER is a secondary effort indicator.',
        'HR recovery depends on the recovery protocol (active or passive, posture). It is not a diagnosis.',
    ]
    method_html = ('<p class="note">' + esc(__doc__.split('Methods:')[1].strip()).replace('\n', '<br>') + '</p>')

    def describe_inputs(self, names):
        if not any(n.lower().endswith(self.suffixes) for n in names):
            return {'ready': False, 'missing': ['CPET time-series CSV or device-estimate CSV']}
        return {'ready': True, 'missing': []}

    def _file(self, names):
        return next(n for n in sorted(names) if n.lower().endswith(self.suffixes))

    def protocol_label(self, params):
        return f'{params.get("protocol")} · averaging {num(float(params.get("averaging_s", 30)))} s'

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        name = self._file(names)
        data = load((folder / name).read_text(encoding='utf-8', errors='replace'), params['vo2_unit'])
        meta = data['meta']
        synthetic = str(meta.get('synthetic', '')).lower() == 'true'
        source = {'form': data['form'], 'file': name, 'synthetic': synthetic,
                  'meta': {k: meta[k] for k in sorted(meta)}}
        if data['form'] == 'device_estimates':
            sessions = [{'session_id': f'{name}#{i}', 'date': e['date'], 'quality': 'valid',
                         'values': {**{m.metric_id: None for m in METRICS}, 'vo2.device_estimate_ml_kg_min': e['value']},
                         'detail': {'device': e['device']}} for i, e in enumerate(data['estimates'], start=1)]
            return {'engine_version': ENGINE_VERSION, 'params': params, 'source': source, 'sessions': sessions,
                    'detail': {'form': 'device_estimates'}, 'notes': ['Device estimates are provider model outputs, not measured oxygen uptake.']}
        f = cpet_features(data, float(params['averaging_s']))
        session = {'session_id': meta.get('test_id') or name, 'date': meta.get('test_date'), 'quality': f['quality'],
                   'values': f['values'], 'detail': {k: f[k] for k in ('label', 'plateau', 'rer_peak', 't_peak', 'n_peak_window',
                                                                       'duration_s', 'sample_interval_s', 'issues')}}
        source.update(unit=data['unit'], mass_kg=data['mass_kg'], n_samples=len(data['samples']))
        return {'engine_version': ENGINE_VERSION, 'params': params, 'source': source, 'sessions': [session],
                'detail': {'form': 'cpet_timeseries', 'series': f['series'], 'unit': data['unit'], **session['detail']},
                'notes': [f'Classification: {f["label"]}.'] + [f'Quality issue: {i}.' for i in f['issues']]
                + ([f'{f["hr_note"]} (strap dropout at the end of exercise; VO2 is not affected).'] if f['hr_note'] else [])}

    def qc_rows(self, a):
        src, d = a['source'], a['detail']
        meta = src.get('meta', {})
        rows = [('Input form', src['form']), ('File', src['file']), ('Synthetic fixture', 'yes' if src.get('synthetic') else 'no'),
                ('Method (declared)', meta.get('method', 'not declared')), ('Protocol (file)', meta.get('protocol', 'not declared')),
                ('Test ID', meta.get('test_id', '-'))]
        if d['form'] == 'cpet_timeseries':
            p = d['plateau']
            rows += [('VO2 unit (declared)', d['unit']), ('Body mass', f'{num(src.get("mass_kg"))} kg'),
                     ('Samples', src.get('n_samples')), ('Median sample interval', f'{num(d["sample_interval_s"])} s'),
                     ('Exercise duration', f'{num(d["duration_s"])} s'), ('Samples in peak window', d['n_peak_window']),
                     ('Termination (declared)', meta.get('termination', 'not declared')),
                     ('Plateau criterion', ('met' if p['met'] else 'not met') + f' (Δ last two windows {num(p["delta"])} {p["unit"] or ""}, '
                      f'threshold < {num(p.get("threshold"))})' if p['assessable'] else f'not assessable: {p["reason"]}'),
                     ('Classification', d['label']), ('RER peak (secondary)', num(d.get('rer_peak'))),
                     ('HR samples excluded as artifacts (>25 bpm from the +-30 s median)', d.get('hr_artifacts', 0)),
                     ('Quality issues', '; '.join(d['issues']) or 'none')]
        return rows

    def values_html(self, a):
        rows = []
        for s in a['sessions']:
            for m in METRICS:
                v = s['values'].get(m.metric_id)
                if v is not None:
                    label = m.label.replace('Peak VO2', s['detail'].get('label', 'VO2peak'))
                    rows.append([esc(s.get('date') or ''), esc(label), f'{num(v)} {esc(m.unit)}', esc(KIND_BY_METRIC[m.metric_id])])
        out = render.table(['Date', 'Metric', 'Value', 'Kind'], rows)
        if a['detail'].get('series'):
            pts = [(t, v) for t, v, _ in a['detail']['series']]
            out += render.line_svg(pts, title=f'VO2, {num(a["params"]["averaging_s"])} s trailing mean',
                                   x_label='Time (s)', y_label=f'VO2 ({a["detail"]["unit"]})',
                                   markers=[(a['detail']['t_peak'], max(v for _, v in pts))])
            out += '<p class="note">Red dot: highest averaged VO2 (peak).</p>'
        return out


ADAPTER = VO2Adapter()
