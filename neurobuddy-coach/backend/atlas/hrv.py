"""P01 Physiological / HRV adapter: RR intervals -> time-domain HRV and resting heart rate.

Inputs (real files only, never summary scores):
- WFDB header (.hea) plus its MIT beat annotation file (for example PhysioNet nsr2db `.ecg`);
- RR interval CSV/TXT, one interval per row, in ms or s;
- raw single-lead ECG CSV (column ecg_mv, ecg_uv or ecg; metadata line "# fs_hz: 250"). Beats are detected
  with NeuroKit2 (ecg_clean + ecg_peaks, method "neurokit", no automatic artifact correction); every
  detected beat then goes through the same NN filter.

Methods (Task Force of ESC/NASPE 1996; Shaffer & Ginsberg 2017):
- RR = time between consecutive beat annotations; NN = RR whose both beats are normal (N);
- NN outside 300-2000 ms, or differing from the previous kept NN by more than 20 %, are excluded and
  counted (corrected fraction reported);
- SDNN (sample SD, ddof=1), RMSSD and pNN50 use only successive differences between adjacent kept NN;
- mean HR = 60000 / mean NN.
- Frequency domain (short-term only, Task Force 1996): kept NN intervals are placed at their beat times,
  interpolated with a cubic spline and resampled at 4 Hz, linearly detrended, and a Welch PSD is taken
  (Hann window, 256 s segments or the whole window if shorter, 50 % overlap). LF = 0.04-0.15 Hz and
  HF = 0.15-0.40 Hz power (ms^2) by trapezoidal integration; LF/HF is their ratio. Computed only for
  windows of 120-600 s with valid quality; 24 h records and short or poor windows are refused.
  LF/HF is not a direct measure of sympathetic or parasympathetic balance.
"""
from __future__ import annotations

import csv
import io
import math
from pathlib import Path
import statistics

from . import wfdb_io
from .baseline import MetricConfig

ENGINE_VERSION = 'atlas-hrv/1.1.0'
RR_TABLE_SUFFIXES = ('.csv', '.txt', '.tsv')
ANNOTATION_SUFFIXES = ('.ecg', '.atr', '.qrs', '.ann', '.ari', '.beat')
NN_MIN_MS, NN_MAX_MS, NN_MAX_CHANGE = 300.0, 2000.0, 0.20
MIN_NN_FOR_FEATURES, MIN_NN_VALID, MAX_EXCLUDED_VALID = 30, 100, 0.20

METRICS = [
    MetricConfig('hrv.rmssd_ms', 'RMSSD', 'ms', transform='log'),
    MetricConfig('hrv.sdnn_ms', 'SDNN', 'ms', transform='log'),
    MetricConfig('hrv.pnn50_pct', 'pNN50', '%', pct_meaningful=False),
    MetricConfig('hrv.mean_nn_ms', 'Mean NN interval', 'ms'),
    MetricConfig('hr.resting_bpm', 'Resting heart rate (mean)', 'bpm'),
    MetricConfig('hrv.lf_ms2', 'LF power (0.04-0.15 Hz)', 'ms²', transform='log'),
    MetricConfig('hrv.hf_ms2', 'HF power (0.15-0.40 Hz)', 'ms²', transform='log'),
    MetricConfig('hrv.lf_hf_ratio', 'LF/HF ratio', 'ratio', transform='log'),
]
FREQ_FS, FREQ_SEG_S, FREQ_MIN_S, FREQ_MAX_S = 4.0, 256.0, 120.0, 600.0
LF_BAND, HF_BAND = (0.04, 0.15), (0.15, 0.40)
METRIC_BY_ID = {m.metric_id: m for m in METRICS}

DEFAULT_PARAMS = {'window_start_s': 0.0, 'window_s': 300.0, 'rr_unit': 'auto', 'protocol': 'resting', 'threshold_sd': 3.0}


class HRVInputError(ValueError):
    pass


def clean_params(raw: dict | None) -> dict:
    p = {**DEFAULT_PARAMS, **{k: v for k, v in (raw or {}).items() if k in DEFAULT_PARAMS}}
    try:
        p['window_start_s'] = float(p['window_start_s'])
        p['window_s'] = float(p['window_s'])
    except (TypeError, ValueError) as exc:
        raise HRVInputError('Window start and length must be numbers of seconds.') from exc
    if p['window_start_s'] < 0 or p['window_s'] < 0 or p['window_s'] > 7 * 86400:
        raise HRVInputError('Window start and length must be zero or positive (length 0 = whole record).')
    if p['rr_unit'] not in ('auto', 'ms', 's'):
        raise HRVInputError('RR unit must be auto, ms or s.')
    p['protocol'] = str(p['protocol'])[:40] or 'resting'
    try:
        p['threshold_sd'] = float(p['threshold_sd'])
    except (TypeError, ValueError) as exc:
        raise HRVInputError('Flag threshold must be a number of SD.') from exc
    if p['threshold_sd'] not in (2.0, 2.5, 3.0, 3.5):
        raise HRVInputError('Flag threshold must be 2, 2.5, 3 or 3.5 SD.')
    return p


def describe_inputs(names: list[str]) -> dict:
    """Which input form a shelf holds, and what is missing. Used for compatibility status."""
    lower = [n.lower() for n in names]
    headers = [n for n in names if n.lower().endswith('.hea')]
    tables = [n for n in names if n.lower().endswith(RR_TABLE_SUFFIXES)]
    if headers:
        stem = Path(headers[0]).stem
        annots = [n for n in names if Path(n).stem == stem and n.lower().endswith(ANNOTATION_SUFFIXES)]
        if not annots:
            return {'form': 'wfdb', 'ready': False, 'missing': [f'beat annotation file for {stem} (for example {stem}.ecg or {stem}.atr)']}
        return {'form': 'wfdb', 'ready': True, 'missing': [], 'header': headers[0], 'annotation': annots[0]}
    if tables:
        return {'form': 'rr_table', 'ready': True, 'missing': [], 'table': tables[0]}
    if any(n.endswith(ANNOTATION_SUFFIXES) for n in lower):
        return {'form': 'wfdb', 'ready': False, 'missing': ['WFDB header (.hea) for the annotation file']}
    return {'form': None, 'ready': False, 'missing': ['RR interval CSV/TXT, or WFDB header + beat annotation file']}


def _rr_from_table(text: str, unit: str) -> tuple[list[float], str]:
    text = '\n'.join(ln for ln in text.splitlines() if not ln.lstrip().startswith('#'))
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=',;\t ')
    except csv.Error:
        dialect = csv.excel
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if r and any(c.strip() for c in r)]
    if not rows:
        raise HRVInputError('The RR file is empty.')
    col = 0
    header = [c.strip().lower() for c in rows[0]]
    try:
        float(header[0])
        start = 0
    except ValueError:
        start = 1
        for name in ('rr_ms', 'rr', 'rr_s', 'ibi', 'ibi_ms', 'nn', 'interval'):
            if name in header:
                col = header.index(name)
                break
        if header[col] in ('rr_ms', 'ibi_ms'):
            unit = 'ms' if unit == 'auto' else unit
        if header[col] == 'rr_s':
            unit = 's' if unit == 'auto' else unit
    values = []
    for i, row in enumerate(rows[start:], start=start + 1):
        try:
            values.append(float(row[col].strip()))
        except (ValueError, IndexError) as exc:
            raise HRVInputError(f'Row {i} of the RR file is not a number.') from exc
    if not values:
        raise HRVInputError('The RR file has no intervals.')
    if any(not math.isfinite(v) or v <= 0 for v in values):
        raise HRVInputError('RR intervals must be positive numbers.')
    if unit == 'auto':
        unit = 's' if statistics.median(values) < 10 else 'ms'
    return [v * 1000.0 if unit == 's' else v for v in values], unit


def load_beats(folder: Path, names: list[str], params: dict) -> dict:
    """Beat series as (time_s, rr_ms, normal_pair) for every RR interval, plus source details."""
    info = describe_inputs(names)
    if not info['ready']:
        raise HRVInputError('Missing input: ' + '; '.join(info['missing']))
    if info['form'] == 'wfdb':
        header = wfdb_io.parse_header((folder / info['header']).read_text(encoding='utf-8', errors='replace'))
        annots = wfdb_io.read_annotations((folder / info['annotation']).read_bytes())
        beats = [(s, c) for s, c in annots if c in wfdb_io.BEAT_CODES]
        if len(beats) < 2:
            raise HRVInputError('The annotation file has fewer than two beats.')
        fs = header['fs']
        series = []
        for (s0, c0), (s1, c1) in zip(beats, beats[1:]):
            series.append((s1 / fs, (s1 - s0) * 1000.0 / fs, c0 == wfdb_io.NORMAL and c1 == wfdb_io.NORMAL))
        source = {'form': 'WFDB beat annotations', 'record': header['record'], 'fs_hz': fs,
                  'header_file': info['header'], 'annotation_file': info['annotation'],
                  'n_annotations': len(annots), 'n_beats': len(beats),
                  'beat_labels': sorted({wfdb_io.CODE_SYMBOLS.get(c, str(c)) for _, c in beats}),
                  'base_time': header['base_time'], 'base_date': header['base_date'], 'rr_unit': 'ms (from samples / fs)'}
    elif is_ecg_table(folder / info['table']):
        return ecg_beats(folder / info['table'], info['table'])
    else:
        rr, unit = _rr_from_table((folder / info['table']).read_text(encoding='utf-8', errors='replace'), params['rr_unit'])
        t, series = 0.0, []
        for v in rr:
            t += v / 1000.0
            series.append((t, v, True))   # a plain RR table carries no beat labels: treated as NN, then range-filtered
        source = {'form': 'RR interval table', 'file': info['table'], 'rr_unit': unit, 'n_beats': len(rr) + 1,
                  'beat_labels': ['unlabelled']}
    return {'series': series, 'source': source}


ECG_COLUMNS = {'ecg_mv': 'mV', 'ecg_uv': 'µV', 'ecg': 'unspecified'}
ECG_MIN_FS, ECG_MAX_FS = 100.0, 2000.0


def is_ecg_table(path: Path) -> bool:
    with path.open(encoding='utf-8', errors='replace') as fh:
        for line in fh:
            s = line.strip()
            if s and not s.startswith('#'):
                return any(c.strip().lower() in ECG_COLUMNS for c in s.split(','))
    return False


def ecg_beats(path: Path, name: str) -> dict:
    """Detect R peaks in a raw ECG CSV. Returns the same beat series shape as the annotation reader."""
    meta, header, rows = {}, None, []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith('#'):
            if ':' in s:
                k, v = s[1:].split(':', 1)
                meta[k.strip().lower()] = v.strip()
            continue
        if header is None:
            header = [c.strip().lower() for c in s.split(',')]
            continue
        rows.append(s.split(','))
    col = next(c for c in header if c in ECG_COLUMNS)
    ci = header.index(col)
    try:
        fs = float(meta.get('fs_hz', 'nan'))
    except ValueError:
        fs = float('nan')
    if not (ECG_MIN_FS <= fs <= ECG_MAX_FS):
        raise HRVInputError('Raw ECG needs a "# fs_hz: <sampling rate>" line between 100 and 2000 Hz.')
    try:
        sig = [float(r[ci]) for r in rows]
    except (ValueError, IndexError) as exc:
        raise HRVInputError('ECG samples must be numbers.') from exc
    if len(sig) < fs * 60:
        raise HRVInputError('Raw ECG shorter than 60 s: too short for HRV.')
    if any(not math.isfinite(v) for v in sig):
        raise HRVInputError('ECG samples must be finite.')
    import numpy as np
    import neurokit2 as nk
    clean = nk.ecg_clean(np.asarray(sig, float), sampling_rate=int(round(fs)), method='neurokit')
    _, info = nk.ecg_peaks(clean, sampling_rate=int(round(fs)), method='neurokit', correct_artifacts=False)
    peaks = [int(x) for x in info['ECG_R_Peaks']]
    if len(peaks) < 2:
        raise HRVInputError('Fewer than two heartbeats were detected in the ECG.')
    series = [(b / fs, (b - a) * 1000.0 / fs, True) for a, b in zip(peaks, peaks[1:])]
    return {'series': series, 'source': {'form': 'raw ECG (beats detected)', 'file': name, 'fs_hz': fs,
                                         'ecg_unit': ECG_COLUMNS[col], 'n_samples': len(sig), 'n_beats': len(peaks),
                                         'beat_labels': ['detected'], 'rr_unit': 'ms (from samples / fs)',
                                         'detector': f'NeuroKit2 {nk.__version__} ecg_peaks(method="neurokit")',
                                         'synthetic': str(meta.get('synthetic', '')).lower() == 'true'}}


def window(series: list[tuple[float, float, bool]], params: dict) -> list[tuple[float, float, bool]]:
    start = params['window_start_s']
    end = start + params['window_s'] if params['window_s'] > 0 else math.inf
    return [x for x in series if start < x[0] <= end]


def features(series: list[tuple[float, float, bool]], params: dict) -> dict:
    """Time-domain HRV features with exclusion bookkeeping. Pure function: tested with known numbers."""
    kept: list[tuple[int, float]] = []   # (index in series, nn_ms)
    reasons = {'non_normal_beat': 0, 'out_of_range': 0, 'sudden_change': 0}
    prev = None
    for i, (_, rr, normal) in enumerate(series):
        if not normal:
            reasons['non_normal_beat'] += 1
            continue
        if not NN_MIN_MS <= rr <= NN_MAX_MS:
            reasons['out_of_range'] += 1
            continue
        if prev is not None and abs(rr - prev) > NN_MAX_CHANGE * prev:
            reasons['sudden_change'] += 1
            continue
        kept.append((i, rr))
        prev = rr
    n_rr = len(series)
    nn = [v for _, v in kept]
    diffs = [b[1] - a[1] for a, b in zip(kept, kept[1:]) if b[0] == a[0] + 1]
    excluded = n_rr - len(nn)
    out = {'n_rr': n_rr, 'n_nn': len(nn), 'n_successive_diffs': len(diffs), 'excluded': excluded,
           'excluded_fraction': (excluded / n_rr) if n_rr else None, 'exclusion_reasons': reasons,
           'duration_s': (series[-1][0] - series[0][0] + series[0][1] / 1000.0) if series else 0.0,
           'values': {m.metric_id: None for m in METRICS}}
    if len(nn) < MIN_NN_FOR_FEATURES or len(diffs) < 2:
        out['quality'] = 'insufficient'
        return out
    mean_nn = statistics.fmean(nn)
    out['values'] = {
        'hrv.mean_nn_ms': mean_nn,
        'hrv.sdnn_ms': statistics.stdev(nn),
        'hrv.rmssd_ms': math.sqrt(statistics.fmean([d * d for d in diffs])),
        'hrv.pnn50_pct': 100.0 * sum(1 for d in diffs if abs(d) > 50.0) / len(diffs),
        'hr.resting_bpm': 60000.0 / mean_nn,
    }
    nn_time = sum(nn) / 1000.0
    covered = (nn_time / params['window_s']) if params.get('window_s') else 1.0
    if len(nn) >= MIN_NN_VALID and out['excluded_fraction'] <= MAX_EXCLUDED_VALID and covered >= 0.8:
        out['quality'] = 'valid'
    else:
        out['quality'] = 'limited'
    out['nn_coverage'] = covered
    out['frequency'] = frequency_domain(series, kept, out['quality'], params)
    out['values'].update({k: out['frequency'].get(k) for k in ('hrv.lf_ms2', 'hrv.hf_ms2', 'hrv.lf_hf_ratio')})
    return out


def frequency_domain(series, kept, quality, params) -> dict:
    """LF/HF band power from kept NN intervals. Returns the values or the reason they were not computed."""
    empty = {'hrv.lf_ms2': None, 'hrv.hf_ms2': None, 'hrv.lf_hf_ratio': None, 'method': 'spline 4 Hz + Welch'}
    span = (series[kept[-1][0]][0] - series[kept[0][0]][0]) if len(kept) > 1 else 0.0
    if not params.get('window_s'):
        return {**empty, 'reason': 'whole-record analysis: frequency-domain HRV is computed for 120-600 s windows only'}
    if span < FREQ_MIN_S or span > FREQ_MAX_S + 1:
        return {**empty, 'reason': f'analysed span {span:.0f} s is outside 120-600 s'}
    if quality != 'valid':
        return {**empty, 'reason': f'time-domain quality is {quality}'}
    import numpy as np
    from scipy.interpolate import CubicSpline
    from scipy.signal import detrend, welch
    t = np.array([series[i][0] for i, _ in kept], float)
    nn = np.array([v for _, v in kept], float)
    grid = np.arange(t[0], t[-1], 1.0 / FREQ_FS)
    y = detrend(CubicSpline(t, nn)(grid), type='linear')
    nper = min(len(y), int(FREQ_SEG_S * FREQ_FS))
    f, pxx = welch(y, fs=FREQ_FS, window='hann', nperseg=nper, noverlap=nper // 2, detrend=False, scaling='density')

    def band(lo, hi):
        m = (f >= lo) & (f <= hi)
        return float(np.trapezoid(pxx[m], f[m])) if m.sum() >= 2 else None
    lf, hf = band(*LF_BAND), band(*HF_BAND)
    return {'hrv.lf_ms2': lf, 'hrv.hf_ms2': hf, 'hrv.lf_hf_ratio': (lf / hf) if lf and hf else None,
            'method': 'spline 4 Hz + Welch', 'resolution_hz': float(f[1] - f[0]), 'span_s': span, 'reason': None,
            'psd': [(float(a), float(b)) for a, b in zip(f, pxx) if a <= 0.5]}


def analyze(folder: Path, names: list[str], params: dict) -> dict:
    loaded = load_beats(folder, names, params)
    seg = window(loaded['series'], params)
    if not seg:
        raise HRVInputError('No beats fall inside the chosen analysis window. Check window start and length.')
    feats = features(seg, params)
    return {'engine_version': ENGINE_VERSION, 'params': params, 'source': loaded['source'], 'features': feats,
            'tachogram': [(t, rr, ok) for t, rr, ok in seg]}


# ------------------------------------------------------------------ app and strap RR exports (P05 morning check, owner 2026-12-05)
# Layouts documented by RRational's data-format guide (rrational.readthedocs.io, user-guide/data-formats) and the apps' help
# pages: Polar Sensor Logger "Phone timestamp,RR-interval [ms]"; Polar Flow two tab-separated columns (elapsed s, RR ms);
# Elite HRV and Kubios series export: one RR per line; Kubios report: values after "RR Intervals (ms)"; HRV Logger
# "date,rr,since start". Anything that is not a number is skipped and listed, never guessed.
import re as _re

_RR_HEAD = _re.compile(r'(^|[^a-z])(rr|ibi|nn)([^a-z]|$)|rr[-_ ]?interval|inter[- ]?beat|^interval', _re.I)
_NOT_RR_HEAD = _re.compile(r'since start|timestamp|time|date|elapsed', _re.I)
_DATE_RE = _re.compile(r'(20\d{2})[-_.](\d{2})[-_.](\d{2})')
_MON = {m: i for i, m in enumerate(('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'), 1)}


def _num_cell(s: str):
    try:
        v = float(s.strip().replace(',', '.') if s.count(',') == 1 and '.' not in s else s.strip())
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _iso(y, m, d):
    import datetime as _dt
    try:
        return _dt.date(int(y), int(m), int(d)).isoformat()
    except ValueError:
        return None


def read_rr_export(text: str, file_name: str) -> dict:
    """RR intervals from a strap/app export. -> {rr_ms, format, unit, date, date_from, skipped, notes, meta}."""
    meta, skipped, notes = {}, [], []
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    data = []
    for no, ln in enumerate(lines, 1):
        s = ln.strip().lstrip('﻿')
        if not s:
            continue
        if s.startswith('#'):
            m = _re.match(r'#\s*([A-Za-z_]\w{0,40})\s*:\s*(.*)$', s)
            if m:
                meta[m.group(1).lower()] = m.group(2).strip()
            continue
        data.append((no, s))
    if not data:
        raise HRVInputError(f'{file_name}: the file has no data lines.')
    fmt, unit, col, tcol, date, date_from = None, 'auto', 0, None, None, None
    if any('kubios hrv analysis report' in s.lower() for _, s in data[:5]):
        fmt = 'Kubios HRV report (RR section)'
        for _, s in data:
            m = _re.match(r'date:\s*,?\s*(\d{1,2})-([A-Za-z]{3})-(\d{4})', s, _re.I)
            if m and m.group(2).lower() in _MON:
                date, date_from = _iso(m.group(3), _MON[m.group(2).lower()], m.group(1)), 'the report\'s Date line'
                break
        start = next((i for i, (_, s) in enumerate(data) if s.lower().startswith('rr interval')), None)
        if start is None:
            raise HRVInputError(f'{file_name}: a Kubios report without an "RR Intervals" section (export the RR data).')
        unit = 's' if '(s)' in data[start][1].lower() else 'ms'
        rows = []
        for no, s in data[start + 1:]:
            if set(s) <= set('-= '):
                continue
            if _num_cell(s.split(',')[0]) is None:
                break
            rows.append((no, [s.split(',')[0]]))
    else:
        first = data[0][1]
        delim = '\t' if '\t' in first else (';' if ';' in first else (',' if ',' in first else None))
        split = (lambda s: [c.strip() for c in s.split(delim)]) if delim else (lambda s: [s.strip()])
        head = split(first)
        rows = [(no, split(s)) for no, s in data]
        if any(_num_cell(c) is None for c in head):        # a header row
            rows = rows[1:]
            pick = [i for i, c in enumerate(head) if _RR_HEAD.search(c) and not _NOT_RR_HEAD.search(c)]
            if not pick:
                raise HRVInputError(f'{file_name}: no RR / IBI column in the header {first[:80]!r}.')
            col = pick[0]
            h = head[col].lower()
            unit = 'ms' if _re.search(r'\[ms\]|\(ms\)|_ms\b|\bms\b', h) else ('s' if _re.search(r'\[s\]|\(s\)|_s\b', h) else 'auto')
            tcol = next((i for i, c in enumerate(head) if _re.search(r'timestamp|date', c, _re.I) and i != col), None)
            fmt = ('Polar Sensor Logger RR file' if 'rr-interval [ms]' in first.lower() else
                   'HRV Logger RR file' if head[:2] == ['date', 'rr'] else f'RR table (column "{head[col]}")')
        elif len(head) == 1:
            fmt = 'one RR interval per line (Elite HRV, Kubios series export and similar)'
        elif len(head) == 2:
            c0 = [_num_cell(r[0]) for _, r in rows[:50] if len(r) > 1]
            if all(v is not None for v in c0) and all(b > a for a, b in zip(c0, c0[1:])):
                col, fmt = 1, 'two columns: elapsed time, RR interval (Polar Flow export)'
                unit = 'ms' if statistics.median([_num_cell(r[1]) or 0 for _, r in rows[:50]]) > 10 else 's'
            else:
                raise HRVInputError(f'{file_name}: two number columns, and the first is not a running time: '
                                    'Atlas cannot tell which one is the RR interval.')
        else:
            raise HRVInputError(f'{file_name}: {len(head)} columns without a header: Atlas cannot tell which one is the RR interval.')
    rr, after_gap = [], set()
    for no, r in rows:
        v = _num_cell(r[col]) if col < len(r) else None
        if v is None or v <= 0:
            skipped.append(f'line {no}: "{" ".join(r)[:60]}"')
            after_gap.add(len(rr))      # the next interval does not follow a known beat: never paired across the gap
            continue
        rr.append(v)
        if tcol is not None and date is None and tcol < len(r):
            m = _DATE_RE.search(r[tcol])
            if m:
                date, date_from = _iso(*m.groups()), 'the first timestamp in the file'
    if not rr:
        raise HRVInputError(f'{file_name}: no RR interval could be read.')
    if unit == 'auto':
        unit = 's' if statistics.median(rr) < 10 else 'ms'
        notes.append(f'RR unit not stated in the file: read as {"seconds" if unit == "s" else "milliseconds"} from the typical value.')
    rr = [v * 1000.0 if unit == 's' else v for v in rr]
    if date is None and meta.get('date'):
        m = _DATE_RE.search(meta['date'])
        if m:
            date, date_from = _iso(*m.groups()), 'the "# date" line'
    if date is None:
        m = _DATE_RE.search(file_name) or _re.search(r'(20\d{2})(\d{2})(\d{2})', file_name)
        if m:
            date, date_from = _iso(*m.groups()), 'the file name'
    return {'rr_ms': rr, 'after_gap': sorted(i for i in after_gap if 0 < i < len(rr)), 'format': fmt, 'unit': unit, 'date': date, 'date_from': date_from, 'skipped': skipped,
            'notes': notes, 'meta': meta}
