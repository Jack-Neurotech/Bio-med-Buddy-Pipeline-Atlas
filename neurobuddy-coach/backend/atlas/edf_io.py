"""Minimal, dependency-free EDF / EDF+ reader for what the sleep pipeline needs: the header (start
date and time, record layout, signal labels and rates) and EDF+ annotations (TALs).

Follows the EDF specification (Kemp et al. 1992) and EDF+ (Kemp & Olivan 2003). Cross-checked
against MNE in the tests. Signal samples are decoded by MNE in the sleep-study adapter; this module
reads headers and hypnogram annotations, and writes the labelled SYNTHETIC test nights.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import re


class EDFError(ValueError):
    pass


def _field(raw: bytes, start: int, length: int) -> str:
    return raw[start:start + length].decode('ascii', errors='replace').strip()


def parse_header(raw: bytes) -> dict:
    if len(raw) < 256:
        raise EDFError('File is shorter than an EDF header (256 bytes).')
    if raw[:8].strip() != b'0':
        raise EDFError('Not an EDF file (version field is not "0").')
    try:
        hdr_bytes = int(_field(raw, 184, 8))
        n_records = int(_field(raw, 236, 8))
        rec_dur = float(_field(raw, 244, 8))
        ns = int(_field(raw, 252, 4))
    except ValueError as exc:
        raise EDFError('EDF header numbers are not readable.') from exc
    if ns < 1 or ns > 512 or hdr_bytes != 256 * (ns + 1):
        raise EDFError('EDF header size does not match its number of signals.')
    if len(raw) < hdr_bytes:
        raise EDFError('EDF header is truncated.')
    d, t = _field(raw, 168, 8), _field(raw, 176, 8)
    m1, m2 = re.fullmatch(r'(\d\d)\.(\d\d)\.(\d\d)', d), re.fullmatch(r'(\d\d)\.(\d\d)\.(\d\d)', t)
    if not m1 or not m2:
        raise EDFError('EDF start date or time is malformed.')
    dd, mm, yy = map(int, m1.groups())
    year = 1900 + yy if yy >= 85 else 2000 + yy          # EDF clipping date rule
    try:
        start = datetime(year, mm, dd, *map(int, m2.groups()))
    except ValueError as exc:
        raise EDFError('EDF start date or time is not a real date.') from exc
    reserved = _field(raw, 192, 44)

    def col(offset, length, cast=str):
        base = 256 + offset * ns
        vals = [_field(raw, base + i * length, length) for i in range(ns)]
        try:
            return [cast(v) for v in vals]
        except ValueError as exc:
            raise EDFError('EDF signal header field is not readable.') from exc

    labels = col(0, 16)
    # field offsets in units of ns: label16 transducer80 dim8 pmin8 pmax8 dmin8 dmax8 prefilter80 nsamp8 reserved32
    dims = [_field(raw, 256 + 96 * ns + i * 8, 8) for i in range(ns)]
    nsamp = []
    for i in range(ns):
        try:
            nsamp.append(int(_field(raw, 256 + 216 * ns + i * 8, 8)))
        except ValueError as exc:
            raise EDFError('EDF samples-per-record field is not readable.') from exc
    if any(n < 0 for n in nsamp):
        raise EDFError('EDF samples per record must not be negative.')
    signals = [{'label': labels[i], 'unit': dims[i], 'samples_per_record': nsamp[i],
                'fs_hz': (nsamp[i] / rec_dur) if rec_dur > 0 else None} for i in range(ns)]
    record_bytes = 2 * sum(nsamp)
    expected = hdr_bytes + record_bytes * max(n_records, 0)
    return {'start': start, 'reserved': reserved, 'edf_plus': reserved.startswith('EDF+'),
            'n_records': n_records, 'record_duration_s': rec_dur, 'header_bytes': hdr_bytes,
            'duration_s': n_records * rec_dur if n_records > 0 else None,
            'signals': signals, 'record_bytes': record_bytes, 'expected_bytes': expected,
            'patient': _field(raw, 8, 80), 'recording': _field(raw, 88, 80)}


def read_annotations(raw: bytes) -> list[tuple[float, float | None, str]]:
    """(onset_s, duration_s, text) for every EDF+ annotation, in file order. Time-keeping TALs are skipped."""
    h = parse_header(raw)
    idx = next((i for i, s in enumerate(h['signals']) if s['label'] == 'EDF Annotations'), None)
    if idx is None:
        raise EDFError('No "EDF Annotations" signal: this is not an EDF+ annotation file.')
    if len(raw) < h['expected_bytes']:
        raise EDFError('EDF data records are truncated.')
    before = 2 * sum(s['samples_per_record'] for s in h['signals'][:idx])
    size = 2 * h['signals'][idx]['samples_per_record']
    out = []
    for r in range(h['n_records']):
        start = h['header_bytes'] + r * h['record_bytes'] + before
        block = raw[start:start + size]
        for tal in block.split(b'\x00'):
            if not tal:
                continue
            parts = tal.split(b'\x14')
            stamp = parts[0].decode('latin-1')
            m = re.fullmatch(r'([+-]\d+(?:\.\d*)?)(?:\x15(\d+(?:\.\d*)?))?', stamp)
            if not m:
                raise EDFError('Malformed EDF+ annotation timestamp.')
            onset = float(m.group(1))
            dur = float(m.group(2)) if m.group(2) else None
            for text in parts[1:]:
                if text:
                    out.append((onset, dur, text.decode('utf-8', errors='replace')))
    return out


def write_annotation_edf(start: datetime, annotations: list[tuple[float, float, str]], *, record_s: float = 0.0,
                         patient: str = 'X X X X') -> bytes:
    """Write an EDF+ annotation-only file (used to build test fixtures). One data record holds every TAL."""
    tals = [b'+0\x14\x14\x00']
    for onset, dur, text in annotations:
        stamp = f'+{onset:g}' + (f'\x15{dur:g}' if dur is not None else '')
        tals.append(stamp.encode() + b'\x14' + text.encode() + b'\x14\x00')
    body = b''.join(tals)
    nsamp = (len(body) + 1) // 2 + 1
    body = body.ljust(2 * nsamp, b'\x00')
    return _header(start, 1, record_s, [('EDF Annotations', '', nsamp)], reserved='EDF+C', patient=patient) + body


def write_signal_edf(start: datetime, n_records: int, record_s: float, signals: list[tuple[str, str, int]],
                     patient: str = 'X X X X') -> bytes:
    """Write a small EDF file with zero-valued samples (test fixtures only)."""
    data = b''.join(b'\x00\x00' * n for _, _, n in signals) * n_records
    return _header(start, n_records, record_s, signals, reserved='', patient=patient) + data


def _header(start, n_records, record_s, signals, reserved, patient='X X X X', phys=500):
    ns = len(signals)
    f = lambda v, n: str(v).ljust(n)[:n].encode('ascii')
    h = (f('0', 8) + f(patient, 80) + f('Startdate X X X X', 80) + f(start.strftime('%d.%m.%y'), 8)
         + f(start.strftime('%H.%M.%S'), 8) + f(256 * (ns + 1), 8) + f(reserved, 44) + f(n_records, 8)
         + f(f'{record_s:g}', 8) + f(ns, 4))
    h += b''.join(f(lbl, 16) for lbl, _, _ in signals)
    h += b''.join(f('', 80) for _ in signals)
    h += b''.join(f(dim, 8) for _, dim, _ in signals)
    h += b''.join(f(-32768 if lbl == 'EDF Annotations' else -phys, 8) for lbl, _, _ in signals)
    h += b''.join(f(32767 if lbl == 'EDF Annotations' else phys, 8) for lbl, _, _ in signals)
    h += b''.join(f(-32768, 8) for _ in signals) + b''.join(f(32767, 8) for _ in signals)
    h += b''.join(f('', 80) for _ in signals)
    h += b''.join(f(n, 8) for _, _, n in signals)
    h += b''.join(f('', 32) for _ in signals)
    return h


def to_start(h: dict, onset_s: float) -> datetime:
    return h['start'] + timedelta(seconds=onset_s)


def write_signal_edf_data(start: datetime, record_s: float, signals: list[tuple[str, float, 'object']],
                          patient: str = 'X X X X', phys: float = 500.0) -> bytes:
    """Write an EDF file with real samples (labelled SYNTHETIC nights). signals: (label, fs_hz, samples in uV).
    Physical range +-phys uV maps to the 16-bit digital range; values outside are clipped (and reported by MNE as
    such). Every signal must cover the same whole number of records."""
    import numpy as np
    layout, arrays = [], []
    n_records = None
    for label, fs, data in signals:
        per = int(round(fs * record_s))
        if per <= 0 or abs(per - fs * record_s) > 1e-6:
            raise EDFError('Samples per record must be a whole number.')
        x = np.asarray(data, dtype=float)
        n = len(x) // per
        n_records = n if n_records is None else min(n_records, n)
        layout.append((label, 'uV', per))
        arrays.append(x)
    out = [_header(start, n_records, record_s, layout, reserved='', patient=patient, phys=phys)]
    digs = []
    for (label, _, per), x in zip(layout, arrays):
        d = np.clip(np.round((x[:n_records * per] + phys) / (2 * phys) * 65535 - 32768), -32768, 32767).astype('<i2')
        digs.append(d.reshape(n_records, per))
    out.append(np.concatenate(digs, axis=1).tobytes())
    return b''.join(out)
