"""Place lookup for P08 (weather location, flight start and end): GeoNames cities with 15,000+ people.

Source: GeoNames "cities15000" (https://download.geonames.org/export/dump/), licence Creative Commons Attribution 4.0
(https://www.geonames.org/). Each place has coordinates, elevation and its IANA time zone, which is what the jet-lag
calculation needs (offsets come from the Python time zone database, so daylight saving time on the travel date is
right). The server downloads the full list (about 34,000 places) in the background on first use and caches an index;
until then, and in the tests, a bundled subset of 215 large cities and training venues is used.
GeoNames updates the file daily, so there is no fixed checksum: the download date and SHA-256 are recorded instead.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import threading
import unicodedata
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

SOURCE = {'id': 'geonames-cities15000', 'url': 'https://download.geonames.org/export/dump/cities15000.zip',
          'landing': 'https://download.geonames.org/export/dump/', 'licence': 'CC BY 4.0',
          'licence_url': 'https://creativecommons.org/licenses/by/4.0/',
          'citation': 'GeoNames geographical database (www.geonames.org), cities15000, CC BY 4.0.'}
FIELDS = ['geonameid', 'name', 'asciiname', 'country', 'admin1', 'lat', 'lon', 'population', 'elevation_m', 'timezone']
SUBSET_FILE = Path(__file__).parent / 'fixtures' / 'geonames' / 'cities_subset.json'
CACHE_DIR: Path | None = None
_LOCK = threading.Lock()
_STATE = {'full': None, 'status': 'not started', 'error': None, 'meta': None}
_SUB: dict | None = None
_WORD = re.compile(r'[a-z0-9]+')


def _fold(s: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKD', s.lower()) if not unicodedata.combining(c))


def _index(rows: list[list]) -> dict:
    return {str(r[0]): dict(zip(FIELDS, r)) for r in rows}


def _subset() -> dict:
    global _SUB
    if _SUB is None:
        _SUB = _index(json.loads(SUBSET_FILE.read_text(encoding='utf-8'))['rows'])
    return _SUB


def build_rows(zip_bytes: bytes) -> list[list]:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        text = z.read('cities15000.txt').decode('utf-8')
    rows = []
    for line in text.splitlines():
        c = line.split('\t')
        if len(c) < 18 or not c[17]:
            continue
        el = c[15] or (c[16] if c[16] not in ('', '-9999') else '')
        rows.append([c[0], c[1], c[2], c[8], c[10], round(float(c[4]), 4), round(float(c[5]), 4), int(c[14] or 0),
                     int(el) if el else None, c[17]])
    return rows


def _cache_file() -> Path:
    return CACHE_DIR / 'cities15000_index.json.gz'


def ensure_full(background: bool = True) -> str:
    """Load or download the full list. Never raises; returns the status."""
    with _LOCK:
        if _STATE['full'] is not None:
            return 'ready'
        if CACHE_DIR is not None and _cache_file().exists():
            try:
                doc = json.loads(gzip.decompress(_cache_file().read_bytes()))
                _STATE.update(full=_index(doc['rows']), status='ready', meta=doc['meta'])
                return 'ready'
            except Exception:
                pass
        if _STATE['status'] == 'downloading' or CACHE_DIR is None:
            return _STATE['status']
        _STATE['status'] = 'downloading'

    def run():
        try:
            req = urllib.request.Request(SOURCE['url'], headers={'User-Agent': 'atlas-places/1.0'})
            data = urllib.request.urlopen(req, timeout=120).read()
            rows = build_rows(data)
            if len(rows) < 20000:
                raise ValueError(f'only {len(rows)} places in the download')
            meta = {'downloaded': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                    'sha256': hashlib.sha256(data).hexdigest(), 'places': len(rows)}
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            _cache_file().write_bytes(gzip.compress(json.dumps({'meta': meta, 'rows': rows}, separators=(',', ':')).encode()))
            with _LOCK:
                _STATE.update(full=_index(rows), status='ready', error=None, meta=meta)
        except Exception as exc:
            with _LOCK:
                _STATE.update(status='failed', error=f'{type(exc).__name__}: {str(exc)[:200]}')
    if background:
        threading.Thread(target=run, daemon=True, name='atlas-geonames-download').start()
    else:
        run()
    return _STATE['status']


def table() -> tuple[dict, str]:
    if _STATE['full'] is None:
        ensure_full()
    if _STATE['full'] is not None:
        return _STATE['full'], 'full'
    return _subset(), 'subset'


def status() -> dict:
    t, which = table()
    return {'table': which, 'places': len(t), 'download': _STATE['status'], 'error': _STATE['error'],
            'meta': _STATE['meta'], 'source': SOURCE}


def get(geonameid) -> dict | None:
    t, _ = table()
    p = t.get(str(geonameid))
    if p is None and str(geonameid) in _subset():
        p = _subset()[str(geonameid)]
    return p


def label(p: dict) -> str:
    return f'{p["name"]}, {p["country"]}' + (f' ({p["admin1"]})' if p.get('admin1') and p['country'] in ('US', 'CA', 'AU') else '')


def search(q: str, limit: int = 15) -> list[dict]:
    """Every query word must start a word of the place name (accents ignored); bigger places first."""
    words = _WORD.findall(_fold(q or ''))[:5]
    if not words:
        return []
    t, _ = table()
    hits = []
    for p in t.values():
        toks = _WORD.findall(_fold(p['name'])) + _WORD.findall(p['asciiname'].lower())
        if all(any(tok.startswith(w) for tok in toks) for w in words):
            exact = 0 if _fold(p['name']) == ' '.join(words) else 1
            hits.append(((exact, -p['population']), p))
    hits.sort(key=lambda h: h[0])
    return [{**p, 'label': label(p)} for _, p in hits[:limit]]
