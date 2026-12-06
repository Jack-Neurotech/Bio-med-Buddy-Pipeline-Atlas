"""P01 Physiological / Cardiovascular response adapter: heart-rate response to a standard exercise bout and
heart-rate recovery (HRR).

Input: HR time-series CSV, one row per sample: ``time_s, hr_bpm, phase`` (``rest``, ``exercise``,
``recovery``; an optional ``warmup`` between rest and exercise is kept but never counted as rest) and optional
``workload_w``. Metadata lines ``# key: value`` (test_id, test_date, protocol,
recovery_posture, synthetic). Phases must appear in that order: optional rest, then exercise, then
recovery.

Methods:
- Pre-exercise resting HR = mean HR over the last 60 s of the rest phase (needs at least 60 s of rest).
- HR artifacts: a sample more than 25 bpm away from the median of the samples within +-30 s is excluded
  (strap dropouts, spikes); the count is reported.
- Exercise peak HR = highest trailing 10 s mean during exercise. End-exercise HR = mean of the last 10 s of
  exercise (not a single sample, which a dropout can corrupt).
- HRR30, HRR60, HRR120 = end-exercise HR minus HR 30, 60 and 120 s later (linear interpolation between
  samples). Each is computed only if the recording covers that time.
- HR rise = exercise peak HR minus pre-exercise resting HR.
HRR depends strongly on exercise intensity, recovery posture (active, seated, supine) and time of day.
Only tests with the same protocol (shelf protocol) are compared. Nothing here is a cardiac diagnosis.
"""
from __future__ import annotations

import csv
import io
import math
import re
import statistics
from pathlib import Path

from . import render
from .adapter_base import Adapter, AdapterInputError, KIND_BY_METRIC, check_meta_date
from .baseline import MetricConfig
from .render import esc, num
from .vo2 import end_dropout, end_mean, hr_artifacts, trailing_means

ENGINE_VERSION = 'atlas-cardio/1.2.0'
PHASES = ('rest', 'warmup', 'exercise', 'recovery')
METRICS = [
    MetricConfig('hr.rest_pre_exercise_bpm', 'Pre-exercise resting HR', 'bpm'),
    MetricConfig('hr.exercise_peak_bpm', 'Exercise peak HR (10 s mean)', 'bpm'),
    MetricConfig('hr.end_exercise_bpm', 'End-exercise HR', 'bpm'),
    MetricConfig('hr.hrr30_bpm', 'HR recovery at 30 s (HRR30)', 'bpm'),
    MetricConfig('hr.hrr60_bpm', 'HR recovery at 60 s (HRR60)', 'bpm'),
    MetricConfig('hr.hrr120_bpm', 'HR recovery at 120 s (HRR120)', 'bpm'),
    MetricConfig('hr.rise_bpm', 'HR rise (peak minus rest)', 'bpm'),
]
KIND_BY_METRIC.update({m.metric_id: 'measured-derived' for m in METRICS})
KIND_BY_METRIC.update({'hr.end_exercise_bpm': 'measured'})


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
        raise AdapterInputError('The HR file has no samples.')
    header = [h.strip().lower() for h in rows[0]]
    for need in ('time_s', 'hr_bpm', 'phase'):
        if need not in header:
            raise AdapterInputError('HR file needs columns time_s, hr_bpm and phase (rest, exercise, recovery).')
    ti, hi, pi = header.index('time_s'), header.index('hr_bpm'), header.index('phase')
    samples, prev_t, order = [], -math.inf, -1
    for n, r in enumerate(rows[1:], start=2):
        try:
            t, hr = float(r[ti]), float(r[hi])
        except (ValueError, IndexError) as exc:
            raise AdapterInputError(f'Row {n}: time_s and hr_bpm must be numbers.') from exc
        ph = r[pi].strip().lower() if pi < len(r) else ''
        if ph not in PHASES:
            raise AdapterInputError(f'Row {n}: phase must be rest, warmup, exercise or recovery.')
        if t <= prev_t:
            raise AdapterInputError(f'Row {n}: time must increase strictly.')
        if PHASES.index(ph) < order:
            raise AdapterInputError(f'Row {n}: phases must run rest -> warmup -> exercise -> recovery.')
        if not 25 <= hr <= 240:
            raise AdapterInputError(f'Row {n}: HR {hr:g} bpm is outside the plausible range 25-240.')
        order, prev_t = PHASES.index(ph), t
        samples.append((t, hr, ph))
    if not any(p == 'exercise' for _, _, p in samples):
        raise AdapterInputError('No exercise phase in the HR file.')
    return {'meta': meta, 'samples': samples}


def _at(points, t):
    for (ta, va), (tb, vb) in zip(points, points[1:]):
        if ta <= t <= tb:
            return va + (vb - va) * (t - ta) / (tb - ta)
    return None


def features(data: dict) -> dict:
    raw = data['samples']
    t_end = [t for t, _, p in raw if p == 'exercise'][-1]
    bad = hr_artifacts([(t, h) for t, h, _ in raw])
    s = [x for i, x in enumerate(raw) if i not in bad]
    rest = [(t, h) for t, h, p in s if p == 'rest']
    ex = [(t, h) for t, h, p in s if p == 'exercise']
    if not ex:
        raise AdapterInputError('Every exercise HR sample was excluded as an artifact.')
    dropout = end_dropout([(t, h) for t, h, _ in raw], bad, t_end)
    h_end = None if dropout else end_mean(ex, t_end)
    after = [(t, h) for t, h, p in s if t >= t_end]
    if h_end is not None and (not after or after[0][0] > t_end):
        after = [(t_end, h_end)] + after
    vals = {m.metric_id: None for m in METRICS}
    notes = [f'{len(bad)} HR sample(s) excluded as artifacts (more than 25 bpm from the median of samples within +-30 s).'] if bad else []
    if rest and rest[-1][0] - rest[0][0] >= 60:
        vals['hr.rest_pre_exercise_bpm'] = statistics.fmean(h for t, h in rest if t > rest[-1][0] - 60)
    else:
        notes.append('Pre-exercise rest is shorter than 60 s: resting HR not computed.')
    tm = trailing_means(ex, 10.0, ex[0][0])
    vals['hr.exercise_peak_bpm'] = max(x[1] for x in tm) if tm else None
    vals['hr.end_exercise_bpm'] = h_end
    if dropout:
        notes.append(f'{dropout} HR samples within 15 s of the end of exercise are artifacts (strap dropout): '
                     'end-exercise HR and HRR not computed rather than guessed.')
    elif h_end is None:
        notes.append('No artifact-free HR in the last 10 s of exercise: end-exercise HR and HRR not computed.')
    for lag, key in ((30, 'hr.hrr30_bpm'), (60, 'hr.hrr60_bpm'), (120, 'hr.hrr120_bpm')):
        h = _at(after, t_end + lag) if after and after[-1][0] >= t_end + lag else None
        vals[key] = h_end - h if h is not None and h_end is not None else None
        if h is None:
            notes.append(f'Recovery recording shorter than {lag} s: HRR{lag} not computed.')
    if vals['hr.exercise_peak_bpm'] is not None and vals['hr.rest_pre_exercise_bpm'] is not None:
        vals['hr.rise_bpm'] = vals['hr.exercise_peak_bpm'] - vals['hr.rest_pre_exercise_bpm']
    quality = 'valid' if vals['hr.hrr60_bpm'] is not None else 'limited'
    return {'values': vals, 'quality': quality, 'notes': notes, 't_end': t_end, 'artifacts': len(bad)}


class CardioAdapter(Adapter):
    pipeline_id, module_id, name = 'P01', 'cardio_response', 'Cardiovascular response'
    engine_version = ENGINE_VERSION
    metrics = METRICS
    suffixes = ('.csv', '.txt')
    intake_note = 'HR time-series CSV: time_s, hr_bpm, phase (rest, exercise, recovery), optional workload_w.'
    settings = [{'id': 'protocol', 'label': 'Test protocol', 'type': 'text', 'default': 'submax_cycle_seated_recovery',
                 'help': 'Same exercise bout and recovery posture for every compared test.'}]
    default_params = {'protocol': 'submax_cycle_seated_recovery'}
    synthetic_only = False
    fixtures = [{'id': f'hr_{k}', 'label': f'Synthetic HR response test {k} ({d})', 'files': [f'cardio/hr_test_{k}.csv']}
                for k, d in (('A', '2026-10-01, HRR60 36'), ('B', '2026-10-15, HRR60 34'), ('C', '2026-11-01, HRR60 38'),
                             ('D', '2026-12-01, HRR60 24'))]
    limitations = [
        'Real public data: the PhysioNet treadmill tests (research use only) end with active recovery, walking at 5 km/h, '
        'and start with a walking warm-up, so their HRR is not comparable with seated or supine recovery, and resting HR '
        'is computed only when the file has a real rest phase.',
        'HR recovery depends on exercise intensity, recovery posture, hydration, heat, caffeine and time of day.',
        'Values are compared only with the athlete\'s own tests of the same protocol. This is not a cardiac diagnosis.',
    ]
    method_html = '<p class="note">' + esc(__doc__.split('Methods:')[1].strip()).replace('\n', '<br>') + '</p>'

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        name = next(n for n in sorted(names) if n.lower().endswith(self.suffixes))
        data = parse((folder / name).read_text(encoding='utf-8', errors='replace'))
        f = features(data)
        meta = data['meta']
        return {'engine_version': ENGINE_VERSION, 'params': params,
                'sessions': [{'session_id': meta.get('test_id') or name, 'date': meta.get('test_date'),
                              'quality': f['quality'], 'values': f['values'], 'detail': {}}],
                'source': {'form': 'HR time series', 'file': name, 'meta': meta, 'n_samples': len(data['samples']),
                           'synthetic': str(meta.get('synthetic', '')).lower() == 'true'},
                'detail': {'samples': data['samples'], 't_end': f['t_end'], 'artifacts': f['artifacts']}, 'notes': f['notes']}

    def qc_rows(self, a):
        s, meta = a['source'], a['source'].get('meta', {})
        counts = {p: sum(1 for x in a['detail']['samples'] if x[2] == p) for p in PHASES}
        return [('File', s['file']), ('Synthetic fixture', 'yes' if s.get('synthetic') else 'no'),
                ('Protocol (file)', meta.get('protocol', 'not declared')),
                ('Recovery posture (declared)', meta.get('recovery_posture', 'not declared')),
                ('Samples rest / warm-up / exercise / recovery', f'{counts["rest"]} / {counts["warmup"]} / {counts["exercise"]} / {counts["recovery"]}'),
                ('End of exercise', f'{num(a["detail"]["t_end"])} s'),
                ('HR samples excluded as artifacts', a['detail'].get('artifacts', 0))]

    def values_html(self, a):
        v = a['sessions'][0]['values']
        out = render.table(['Metric', 'Value'], [[esc(m.label), f'{num(v[m.metric_id])} {esc(m.unit)}'] for m in METRICS
                                                  if v[m.metric_id] is not None])
        pts = [(t, h) for t, h, _ in a['detail']['samples']]
        out += render.line_svg(pts, title='Heart rate', x_label='Time (s)', y_label='HR (bpm)',
                               markers=[(a['detail']['t_end'], v['hr.end_exercise_bpm'])] if v['hr.end_exercise_bpm'] is not None else [])
        out += ('<p class="note">Red dot: end of exercise; HRR is measured from this point.</p>' if v['hr.end_exercise_bpm'] is not None
                else '<p class="note">No end-of-exercise HR (see quality notes), so HR recovery is not measured. The curve shows the raw samples.</p>')
        t_end = a['detail']['t_end']
        rec = [(t - t_end, h) for t, h, _ in a['detail']['samples'] if t >= t_end]
        marks = [(lag, v['hr.end_exercise_bpm'] - v[k]) for lag, k in ((30, 'hr.hrr30_bpm'), (60, 'hr.hrr60_bpm'), (120, 'hr.hrr120_bpm'))
                 if v[k] is not None]
        if len(rec) > 1:
            out += render.line_svg(rec, title='Heart-rate recovery', x_label='Time after end of exercise (s)', y_label='HR (bpm)',
                                   markers=marks)
            out += '' if not marks else ('<p class="note">Red dots: HR at +30, +60 and +120 s. '
                    + '; '.join(f'HRR{lag} = {num(v["hr.end_exercise_bpm"] - y)} bpm' for lag, y in marks) + '.</p>')
        return out

    def trend_metrics(self, metrics):
        return [m for m in ('hr.hrr60_bpm', 'hr.hrr30_bpm', 'hr.rest_pre_exercise_bpm') if m in {x.metric_id for x in metrics}]


ADAPTER = CardioAdapter()
