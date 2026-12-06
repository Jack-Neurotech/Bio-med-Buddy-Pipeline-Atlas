"""Minimal, dependency-free readers for PhysioNet WFDB headers and MIT-format beat annotations.

Only what the HRV pipeline needs: the record's sampling frequency and the beat annotation
times and codes. Follows the WFDB specification (header(5), annot(5)).
"""
from __future__ import annotations

import re
import struct

# MIT annotation codes (ecgcodes.h).
NORMAL = 1
BEAT_CODES = frozenset({1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 16, 25, 30, 31, 34, 35, 38})
CODE_SYMBOLS = {1: 'N', 2: 'L', 3: 'R', 4: 'a', 5: 'V', 6: 'F', 7: 'J', 8: 'A', 9: 'S', 10: 'E', 11: 'j',
                12: '/', 13: 'Q', 14: '~', 16: '|', 25: 'e', 28: '+', 30: 'n', 31: 'f', 34: 'r', 35: '?', 38: 'B'}
SKIP, NUM, SUB, CHN, AUX = 59, 60, 61, 62, 63

RECORD_NAME = re.compile(r'^[A-Za-z0-9_-]{1,64}$')


class WFDBError(ValueError):
    pass


def parse_header(text: str) -> dict:
    """Record line of a WFDB header: name, number of signals, sampling frequency, samples, start time."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith('#')]
    if not lines:
        raise WFDBError('Header is empty.')
    fields = lines[0].split()
    if len(fields) < 2:
        raise WFDBError('Header record line is incomplete.')
    name = fields[0].split('/')[0]
    if not RECORD_NAME.fullmatch(name):
        raise WFDBError('Header record name is not valid.')
    try:
        nsig = int(fields[1])
        fs = float(re.split(r'[/(]', fields[2])[0]) if len(fields) > 2 else 250.0
        nsamp = int(fields[3]) if len(fields) > 3 else None
    except ValueError as exc:
        raise WFDBError('Header record line has a non-numeric field.') from exc
    if not 0 < fs <= 100000:
        raise WFDBError('Header sampling frequency is out of range.')
    comments = [ln.lstrip('#').strip() for ln in text.splitlines() if ln.lstrip().startswith('#')]
    return {'record': name, 'n_signals': nsig, 'fs': fs, 'n_samples': nsamp,
            'base_time': fields[4] if len(fields) > 4 else None,
            'base_date': fields[5] if len(fields) > 5 else None, 'comments': comments}


def read_annotations(data: bytes) -> list[tuple[int, int]]:
    """(sample, code) for every annotation in an MIT-format annotation file."""
    out: list[tuple[int, int]] = []
    pos, time, n = 0, 0, len(data)
    while pos + 2 <= n:
        word = data[pos] | (data[pos + 1] << 8)
        pos += 2
        code, value = word >> 10, word & 0x3FF
        if code == 0 and value == 0:
            return out
        if code == SKIP:
            if pos + 4 > n:
                raise WFDBError('Annotation file ends inside a SKIP record.')
            hi = data[pos] | (data[pos + 1] << 8)
            lo = data[pos + 2] | (data[pos + 3] << 8)
            skip = (hi << 16) | lo
            if skip & 0x80000000:
                skip -= 1 << 32
            time += skip
            pos += 4
        elif code in (NUM, SUB, CHN):
            continue
        elif code == AUX:
            pos += value + (value & 1)
        else:
            time += value
            if code:  # code 0 (NOTQRS) carries no annotation; WFDB writers use it to reset time after a SKIP
                out.append((time, code))
    if pos > n:
        raise WFDBError('Annotation file is truncated.')
    return out


def write_annotations(items: list[tuple[int, int]]) -> bytes:
    """Encode (sample, code) pairs as an MIT annotation file. Used for test fixtures."""
    buf, time = bytearray(), 0
    for sample, code in items:
        delta = sample - time
        if delta < 0:
            raise WFDBError('Annotations must be in time order.')
        if delta > 0x3FF:
            buf += struct.pack('<H', SKIP << 10)
            buf += struct.pack('<HH', (delta >> 16) & 0xFFFF, delta & 0xFFFF)
            delta = 0
        buf += struct.pack('<H', (code << 10) | delta)
        time = sample
    buf += b'\x00\x00'
    return bytes(buf)
