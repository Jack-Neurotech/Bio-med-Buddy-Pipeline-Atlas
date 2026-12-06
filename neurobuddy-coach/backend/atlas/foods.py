"""Food composition for P07: USDA FoodData Central, SR Legacy (April 2018 release, 7,793 foods).

Licence: FoodData Central is a U.S. Government work in the public domain (data.gov lists the U.S. Public Domain
mark, https://www.usa.gov/publicdomain/label/1.0/). Suggested citation: U.S. Department of Agriculture,
Agricultural Research Service. FoodData Central, 2019. fdc.nal.usda.gov.

How Atlas uses it:
- The full table is downloaded once from fdc.nal.usda.gov on the server (6.1 MB zip, SHA-256 checked) and condensed
  to the nutrients below, per 100 g of the food as described (raw, cooked, etc. is part of the food's name).
- A small bundled subset (fixtures/fdc/sr_legacy_subset.json, values copied unchanged from the same release) is used
  until the download finishes, and by the tests.
- A nutrient the table does not report for a food is UNKNOWN, never zero: the day's total is then a lower bound and
  the report says how many grams of the day's food had no value for that nutrient.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import re
import threading
import urllib.request
import zipfile
from pathlib import Path

SOURCE = {'id': 'usda-fdc-sr-legacy', 'version': '2018-04',
          'url': 'https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_sr_legacy_food_csv_2018-04.zip',
          'sha256': 'b80817294b8850530aaedf2e515c02593b1824f763a0ff356e5c2081643e6fd0',
          'landing': 'https://fdc.nal.usda.gov/download-datasets',
          'licence': 'U.S. public domain (U.S. Government work)', 'licence_url': 'https://www.usa.gov/publicdomain/label/1.0/',
          'citation': 'U.S. Department of Agriculture, Agricultural Research Service. FoodData Central: SR Legacy, April 2018. fdc.nal.usda.gov.'}

# key, FDC nutrient id, label, unit (per 100 g in the table, per day in the report)
NUTRIENTS = [
    ('energy_kcal', 1008, 'Energy', 'kcal'),
    ('protein_g', 1003, 'Protein', 'g'),
    ('carb_g', 1005, 'Carbohydrate', 'g'),
    ('fat_g', 1004, 'Fat', 'g'),
    ('sat_fat_g', 1258, 'Saturated fat', 'g'),
    ('fibre_g', 1079, 'Fibre', 'g'),
    ('sugars_g', 2000, 'Sugars', 'g'),
    ('water_g', 1051, 'Water in food', 'g'),
    ('caffeine_mg', 1057, 'Caffeine', 'mg'),
    ('calcium_mg', 1087, 'Calcium', 'mg'),
    ('iron_mg', 1089, 'Iron', 'mg'),
    ('magnesium_mg', 1090, 'Magnesium', 'mg'),
    ('phosphorus_mg', 1091, 'Phosphorus', 'mg'),
    ('potassium_mg', 1092, 'Potassium', 'mg'),
    ('sodium_mg', 1093, 'Sodium', 'mg'),
    ('zinc_mg', 1095, 'Zinc', 'mg'),
    ('copper_mg', 1098, 'Copper', 'mg'),
    ('selenium_ug', 1103, 'Selenium', 'µg'),
    ('vit_a_ug', 1106, 'Vitamin A (RAE)', 'µg'),
    ('vit_c_mg', 1162, 'Vitamin C', 'mg'),
    ('vit_d_ug', 1114, 'Vitamin D (D2 + D3)', 'µg'),
    ('vit_e_mg', 1109, 'Vitamin E (alpha-tocopherol)', 'mg'),
    ('vit_k_ug', 1185, 'Vitamin K (phylloquinone)', 'µg'),
    ('thiamin_mg', 1165, 'Thiamin (B1)', 'mg'),
    ('riboflavin_mg', 1166, 'Riboflavin (B2)', 'mg'),
    ('niacin_mg', 1167, 'Niacin (B3)', 'mg'),
    ('vit_b6_mg', 1175, 'Vitamin B6', 'mg'),
    ('folate_dfe_ug', 1190, 'Folate (DFE)', 'µg'),
    ('vit_b12_ug', 1178, 'Vitamin B12', 'µg'),
]
KEYS = [k for k, *_ in NUTRIENTS]
BY_ID = {i: k for k, i, *_ in NUTRIENTS}
SUBSET_PATH = Path(__file__).with_name('fixtures') / 'fdc' / 'sr_legacy_subset.json'
CACHE_DIR: Path | None = None          # set by api.install: ROOT/datasets/usda-fdc-sr-legacy
_LOCK = threading.Lock()
_STATE = {'full': None, 'subset': None, 'status': 'not downloaded', 'error': None}


def build_index(zip_bytes: bytes) -> dict:
    """SR Legacy CSV zip -> {'source': ..., 'foods': {fdc_id: {'name', 'category', 'n': {key: per 100 g}}}}."""
    zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    member = lambda tail: next(n for n in zf.namelist() if n.endswith('/' + tail) or n == tail)
    rd = lambda tail: csv.DictReader(io.TextIOWrapper(zf.open(member(tail)), encoding='utf-8'))
    cats = {r['id']: r['description'] for r in rd('food_category.csv')}
    foods = {r['fdc_id']: {'name': r['description'], 'category': cats.get(r['food_category_id'], ''), 'n': {}}
             for r in rd('food.csv')}
    for r in rd('food_nutrient.csv'):
        key = BY_ID.get(int(r['nutrient_id']))
        f = foods.get(r['fdc_id'])
        if key and f is not None and r['amount'] not in ('', None):
            f['n'][key] = float(r['amount'])
    return {'source': SOURCE, 'foods': foods}


def _subset() -> dict:
    if _STATE['subset'] is None:
        _STATE['subset'] = json.loads(SUBSET_PATH.read_text(encoding='utf-8'))
    return _STATE['subset']


def _cache_file() -> Path | None:
    return (CACHE_DIR / f'sr_legacy_{SOURCE["version"]}_index.json.gz') if CACHE_DIR else None


def _load_cached() -> dict | None:
    p = _cache_file()
    if p and p.is_file():
        return json.loads(gzip.decompress(p.read_bytes()))
    return None


def ensure_full(background: bool = True) -> str:
    """Load or download the full table. Never raises; returns the status."""
    with _LOCK:
        if _STATE['full'] is not None:
            return 'ready'
        cached = _load_cached()
        if cached:
            _STATE['full'], _STATE['status'] = cached, 'ready'
            return 'ready'
        if _STATE['status'] == 'downloading' or CACHE_DIR is None:
            return _STATE['status']
        _STATE['status'] = 'downloading'

    def run():
        try:
            req = urllib.request.Request(SOURCE['url'], headers={'User-Agent': 'atlas-nutrition/1.0'})
            data = urllib.request.urlopen(req, timeout=120).read()
            if hashlib.sha256(data).hexdigest() != SOURCE['sha256']:
                raise ValueError('the downloaded file does not match the expected SHA-256')
            idx = build_index(data)
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            _cache_file().write_bytes(gzip.compress(json.dumps(idx, separators=(',', ':')).encode()))
            with _LOCK:
                _STATE.update(full=idx, status='ready', error=None)
        except Exception as exc:            # network or format problem: keep using the subset, report it
            with _LOCK:
                _STATE.update(status='failed', error=f'{type(exc).__name__}: {str(exc)[:200]}')
    if background:
        threading.Thread(target=run, daemon=True, name='atlas-fdc-download').start()
    else:
        run()
    return _STATE['status']


def table() -> tuple[dict, str]:
    """-> (foods dict, 'full' | 'subset')."""
    if _STATE['full'] is None:
        ensure_full()
    if _STATE['full'] is not None:
        return _STATE['full']['foods'], 'full'
    return _subset()['foods'], 'subset'


def status() -> dict:
    foods, which = table()
    return {'table': which, 'foods': len(foods), 'download': _STATE['status'], 'error': _STATE['error'], 'source': SOURCE}


def get(fdc_id) -> dict | None:
    fid = str(fdc_id).strip()
    foods, _ = table()
    f = foods.get(fid) or _subset()['foods'].get(fid)
    return {'fdc_id': fid, **f} if f else None


_WORD = re.compile(r'[a-z0-9]+')


def _matches(words: list[str], tokens: list[str]) -> bool:
    """Whole words, except the last query word, which may be the start of a word (typing as you go)."""
    toks = set(tokens)
    return all((w in toks or w + 's' in toks or w + 'es' in toks or (w.endswith('s') and w[:-1] in toks))
               if i < len(words) - 1 else any(t.startswith(w) for t in tokens) for i, w in enumerate(words))


def search(q: str, limit: int = 25) -> list[dict]:
    """Every word of the query must be a word of the food name; shorter, earlier matches first."""
    words = _WORD.findall((q or '').lower())[:8]
    if not words:
        return []
    foods, _ = table()
    hits = []
    for fid, f in foods.items():
        name = f['name'].lower()
        tokens = _WORD.findall(name)
        if _matches(words, tokens):
            first = _WORD.findall(name.split(',')[0])
            score = (0 if any(t.startswith(words[0]) for t in first) else 1, len(name))
            hits.append((score, fid, f))
    hits.sort(key=lambda h: h[0])
    return [{'fdc_id': fid, 'name': f['name'], 'category': f['category'],
             'per_100g': {k: f['n'].get(k) for k in ('energy_kcal', 'protein_g', 'carb_g', 'fat_g')}}
            for _, fid, f in hits[:limit]]


def totals(items: list[dict]) -> dict:
    """items: [{'fdc_id', 'grams'}] -> {'total': {key: sum}, 'missing_g': {key: grams of food without a value},
    'grams': total grams, 'foods': [{fdc_id, name, grams, n: {key: amount}}]}. Unknown foods raise KeyError."""
    total = {k: 0.0 for k in KEYS}
    missing = {k: 0.0 for k in KEYS}
    rows, grams = [], 0.0
    for it in items:
        f = get(it['fdc_id'])
        if f is None:
            raise KeyError(str(it['fdc_id']))
        g = float(it['grams'])
        grams += g
        amt = {}
        for k in KEYS:
            v = f['n'].get(k)
            if v is None:
                missing[k] += g
            else:
                amt[k] = v * g / 100.0
                total[k] += amt[k]
        rows.append({'fdc_id': f['fdc_id'], 'name': f['name'], 'grams': g, 'n': amt})
    return {'total': total, 'missing_g': missing, 'grams': grams, 'foods': rows}
