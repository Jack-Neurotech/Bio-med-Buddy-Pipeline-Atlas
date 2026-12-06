"""Read laboratory result PDFs (owner 2026-12-05: blood markers come from the lab's PDF report, not typed).

``read_lab_pdf(bytes)`` returns what it could read: the draw date, sex and fasting state when printed, and one
row per result line (report name, catalogue marker if known, value, unit, lab reference range, lab flag). Nothing
is guessed: a line that names a known marker but cannot be read completely is listed under ``unread`` with the
reason, a value without a unit is not used, a date that could be day/month or month/day is marked ambiguous.
The coach confirms or corrects every value in the form before it is saved (the PDF and the corrections are kept
with the session).

Text comes from the PDF's text layer (pypdf, layout mode, so table columns stay apart). Scanned PDFs (images)
have no text layer and are refused: OCR is not used, because OCR digit errors in lab values are silent.

Tested layouts (all SYNTHETIC, written by ``synthetic_lab_pdf``): a US table (test, result, flag, units, reference
interval, with a previous-result column), a US "in range / out of range" layout with units after the range, and
a European SI layout (decimal commas, ranges in brackets, dd.mm.yyyy). Real lab reports differ: anything not
recognised is listed for the coach instead of read.
"""
from __future__ import annotations

import hashlib
import io
import re
from datetime import date

from .adapter_base import AdapterInputError

PARSER_VERSION = 'atlas-labpdf/1.1.0'
MAX_BYTES = 10 * 1024 * 1024
UREA_TO_BUN = 2.144   # urea (mg/dL) / 2.144 = urea nitrogen (mg/dL): 60.06 g/mol urea, 2 x 14.007 g/mol nitrogen

MONTHS = {m: i for i, m in enumerate(('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'), 1)}
NUM = r'\d+(?:[.,]\d+)*'
VALUE_RE = re.compile(rf'^(?P<cmp>[<>]=?|≤|≥)?\s*(?P<num>{NUM})\s*(?P<flag>HH|LL|H|L|A|\*|High|Low|HIGH|LOW|Abnormal)?'
                      r'(?:\s+(?P<unit>(?:%|[^\s\d][^\s]*/[^\s]+|[^\s\d][^\s]*)))?$')
RANGE_RE = re.compile(rf'^\(?\s*(?P<lo>{NUM})\s*(?:-|–|to)\s*(?P<hi>{NUM})\s*\)?(?:\s+(?P<unit>\S+))?$')
LIMIT_RE = re.compile(rf'^\(?\s*(?P<cmp><=?|>=?|≤|≥|less than|greater than|up to)\s*(?P<v>{NUM})\s*\)?(?:\s+(?P<unit>\S+))?$', re.I)
FLAG_RE = re.compile(r'^(HH|LL|H|L|A|\*|High|Low|HIGH|LOW|Abnormal|Critical)$')
UNIT_RE = re.compile(r'^(%|[A-Za-zµμ][A-Za-z0-9µμ^*]*/[A-Za-z0-9µμ^*]+|fL|pg|ratio|index)$')
DATE_TOKEN = re.compile(r'\b\d{1,2}[/.]\d{1,2}[/.]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b')
SKIP_NAME = re.compile(r'^(page|patient|name|dob|date|collected|received|reported|specimen|account|physician|ordering|'
                       r'phone|fax|address|test|analyte|component|result|units?|reference|flag|lab|comment|note|age|sex|'
                       r'gender|fasting|id|mrn|synthetic|final|status)\b', re.I)


class LabPdfError(AdapterInputError):
    pass


# ------------------------------------------------------------------ marker names
def _norm(name: str) -> str:
    s = (name or '').lower().replace('µ', 'u').replace('μ', 'u')
    s = re.sub(r'[^a-z0-9]+', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def match_marker(name: str) -> tuple[str | None, dict]:
    """(catalogue key or None, extras). Extras: assay ('high-sensitivity'), molecule ('urea'), note."""
    n = _norm(name)
    words = set(n.split())
    if 'testosterone' in words:
        if words & {'free', 'bioavailable', 'bioavail', 'shbg', 'weakly', 'calculated'}:
            return None, {'note': 'Free or bioavailable testosterone is a different measure from total testosterone.'}
        return 'testosterone', {}
    if 'cortisol' in words:
        if words & {'urine', 'urinary', 'saliva', 'salivary', 'free'}:
            return None, {'note': 'Urine, saliva or free cortisol is not serum cortisol.'}
        ex = {'note': 'Labelled as an afternoon/evening sample.'} if words & {'pm', 'evening', 'afternoon'} else {}
        return 'cortisol', ex
    if 'ck' in words or 'cpk' in words or 'creatine kinase' in n or 'creatine phosphokinase' in n:
        if words & {'mb', 'ckmb', 'isoenzymes', 'isoenzyme', 'bb', 'mm'} or 'ck mb' in n:
            return None, {'note': 'CK-MB / isoenzymes are not total CK.'}
        return 'creatine_kinase', {}
    if 'crp' in words or 'hscrp' in words or 'c reactive protein' in n:
        hs = bool(words & {'hs', 'hscrp', 'sensitivity', 'cardio', 'cardiac'})
        return 'c_reactive_protein', ({'assay': 'high-sensitivity'} if hs else {})
    if 'bun' in words or 'urea nitrogen' in n:
        if 'ratio' in words or 'creatinine' in words:
            return None, {}
        return 'urea_nitrogen', {}
    if 'urea' in words:
        if words & {'ratio', 'creatinine', 'urine', 'breath'}:
            return None, {}
        return 'urea_nitrogen', {'molecule': 'urea'}
    if 'ferritin' in words:
        return 'ferritin', {}
    if 'vitamin d' in n or '25 oh' in n or 'hydroxyvitamin d' in n or 'calcidiol' in words:
        if '1 25' in n or 'dihydroxy' in n or 'calcitriol' in words:
            return None, {'note': '1,25-dihydroxyvitamin D is not 25-OH vitamin D.'}
        return '25_oh_vitamin_d', {}
    if words & {'hemoglobin', 'haemoglobin', 'hgb', 'hb'}:
        if words & {'a1c', 'glycated', 'glycosylated', 'mean', 'mch', 'mchc', 'corpuscular', 'urine', 'plasma'} or 'hba1c' in words:
            return None, {}
        return 'haemoglobin', {}
    return None, {}


# ------------------------------------------------------------------ numbers, units, dates
def _number(s: str) -> tuple[float, list[str]]:
    """Read a lab number. '1,150' is read as 1150 (thousands) and flagged; '4,2' is read as 4.2 (decimal comma)."""
    issues = []
    if ',' in s and '.' not in s:
        if re.fullmatch(r'\d{1,3}(,\d{3})+', s):
            issues.append(f'"{s}" read as {s.replace(",", "")} (comma as thousands separator): check.')
            s = s.replace(',', '')
        else:
            s = s.replace(',', '.')
    elif ',' in s:
        s = s.replace(',', '')
    if s.count('.') > 1:
        raise ValueError(s)
    return float(s), issues


def unit_key(unit: str) -> str:
    u = (unit or '').strip().lower().replace('µ', 'u').replace('μ', 'u').replace('mcg', 'ug').replace(' ', '')
    return u


def _parse_date(tok: str) -> dict | None:
    tok = tok.strip()
    m = re.fullmatch(r'(\d{4})-(\d{2})-(\d{2})', tok)
    if m:
        return _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)), tok)
    m = re.fullmatch(r'(\d{1,2})\.(\d{1,2})\.(\d{4})', tok)           # European dd.mm.yyyy
    if m:
        return _mk(int(m.group(3)), int(m.group(2)), int(m.group(1)), tok)
    m = re.fullmatch(r'(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})', tok)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        y = y + 2000 if y < 100 else y
        us = _mk(y, a, b, tok)          # month/day (US reports)
        eu = _mk(y, b, a, tok)          # day/month
        if us and eu and a != b:
            return {**us, 'ambiguous': True, 'alternative': eu['iso'],
                    'issue': f'"{tok}" could be {us["iso"]} (month/day) or {eu["iso"]} (day/month): check the draw date.'}
        return us or eu
    m = re.fullmatch(r'(\d{1,2})[ -]([A-Za-z]{3})[a-z]*[ -,]*(\d{4})', tok)
    if m and m.group(2).lower() in MONTHS:
        return _mk(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)), tok)
    m = re.fullmatch(r'([A-Za-z]{3})[a-z]*\.? (\d{1,2}),? (\d{4})', tok)
    if m and m.group(1).lower() in MONTHS:
        return _mk(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)), tok)
    return None


def _mk(y, mo, d, raw):
    try:
        return {'iso': date(y, mo, d).isoformat(), 'raw': raw, 'ambiguous': False}
    except ValueError:
        return None


DATE_ANY = re.compile(r'\d{4}-\d{2}-\d{2}|\d{1,2}[./]\d{1,2}[./]\d{2,4}|\d{1,2}[ -][A-Za-z]{3}[a-z]*[ -,]*\d{4}|[A-Za-z]{3}[a-z]*\.? \d{1,2},? \d{4}')


# ------------------------------------------------------------------ text
def pdf_pages(data: bytes) -> list[str]:
    if len(data) > MAX_BYTES:
        raise LabPdfError('The PDF is larger than 10 MB.')
    if not data.startswith(b'%PDF'):
        raise LabPdfError('This is not a PDF file.')
    try:
        from pypdf import PdfReader
    except ImportError as exc:   # pragma: no cover
        raise LabPdfError('Reading lab PDFs needs the pypdf package on the server.') from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise LabPdfError('The PDF is password protected. Ask the lab for an unprotected copy.')
        pages = []
        for p in reader.pages[:20]:
            try:
                pages.append(p.extract_text(extraction_mode='layout') or '')
            except Exception:    # noqa: BLE001 - fall back to plain extraction for unusual pages
                pages.append(p.extract_text() or '')
    except LabPdfError:
        raise
    except Exception as exc:     # noqa: BLE001
        raise LabPdfError(f'The PDF could not be read ({type(exc).__name__}).') from exc
    if not any(re.search(r'[A-Za-z]{3}', t) for t in pages):
        raise LabPdfError('The PDF has no text layer (a scan or photo). Atlas does not use OCR for lab values; ask the lab '
                          'for the electronic PDF report.')
    return pages


def _cells(line: str) -> list[str]:
    cells = [c.strip() for c in re.split(r'\s{2,}|\t|\|', line.strip()) if c.strip()]
    if len(cells) == 1:   # single-spaced line: the name is everything before the first number
        m = re.match(r'^(?P<name>[A-Za-z][^\d<>]*?)\s+(?P<rest>[<>≤≥]?\s*\d.*)$', cells[0])
        if m:
            cells = [m.group('name')] + [c for c in re.split(r'\s+(?=[<>(]?\d)', m.group('rest')) if c]
    return cells


def _row(cells: list[str]) -> dict | None:
    name = cells[0]
    if not re.search(r'[A-Za-z]{2}', name) or SKIP_NAME.match(name):
        return None
    out = {'name': name, 'value': None, 'censored': None, 'unit': None, 'ref_low': None, 'ref_high': None,
           'ref_text': '', 'lab_flag': '', 'issues': [], 'ignored': []}
    for c in cells[1:]:
        got = out['value'] is not None or out['censored'] is not None   # a censored result (<0.5) also has a unit and range
        if DATE_TOKEN.search(c):
            out['ignored'].append(c)            # a previous result with its date, or a date column
            continue
        if got and FLAG_RE.match(c):
            out['lab_flag'] = c
            continue
        if got and UNIT_RE.match(c) and not out['unit']:
            out['unit'] = c
            continue
        rm, lm = RANGE_RE.match(c), LIMIT_RE.match(c)
        if got and (rm or lm) and not out['ref_text']:
            out['ref_text'] = c
            try:
                if rm:
                    out['ref_low'], i1 = _number(rm.group('lo'))
                    out['ref_high'], i2 = _number(rm.group('hi'))
                    u = rm.group('unit')
                else:
                    v, i1 = _number(lm.group('v'))
                    i2 = []
                    (out.__setitem__('ref_high', v) if lm.group('cmp').lower().startswith(('<', '≤', 'less', 'up'))
                     else out.__setitem__('ref_low', v))
                    u = lm.group('unit')
            except ValueError:
                out['issues'].append(f'Reference range "{c}" could not be read.')
                continue
            if u and UNIT_RE.match(u) and not out['unit']:
                out['unit'] = u
            continue
        vm = VALUE_RE.match(c)
        if vm and out['value'] is None and out['censored'] is None:
            try:
                v, iss = _number(vm.group('num'))
            except ValueError:
                out['issues'].append(f'Value "{c}" could not be read.')
                continue
            out['issues'] += iss
            if vm.group('cmp'):
                out['censored'] = f'{vm.group("cmp")}{v:g}'
            else:
                out['value'] = v
            if vm.group('flag'):
                out['lab_flag'] = vm.group('flag')
            if vm.group('unit') and UNIT_RE.match(vm.group('unit')):
                out['unit'] = vm.group('unit')
            continue
        if vm:
            out['ignored'].append(c)            # a second number: previous result or another column
            continue
        out['ignored'].append(c)
    if out['value'] is None and out['censored'] is None:
        return None
    return out


def parse_pages(pages: list[str]) -> dict:
    draw, received, sex, fasting, clock, results, unread, notes = None, None, '', '', '', [], [], []
    for pno, text in enumerate(pages, 1):
        for lno, line in enumerate(text.splitlines(), 1):
            s = line.strip()
            if not s:
                continue
            low = s.lower()
            if re.search(r'collect|drawn|draw date|date of collection|specimen date|sample date', low) and draw is None:
                for dm in DATE_ANY.finditer(s):
                    d = _parse_date(dm.group(0))
                    if d:
                        draw = {**d, 'line': s[:120]}
                        tm = re.search(r'\b(\d{1,2}):(\d{2})\s*(am|pm)?\b', s, re.I)
                        if tm:
                            h = int(tm.group(1)) % 12 + (12 if (tm.group(3) or '').lower() == 'pm' else 0) if tm.group(3) else int(tm.group(1))
                            clock = f'{h:02d}:{tm.group(2)}'
                        break
            elif re.search(r'received|reported|report date', low) and received is None:
                dm = DATE_ANY.search(s)
                received = _parse_date(dm.group(0)) if dm else None
            sm = re.search(r'\b(?:sex|gender)\s*[:/]?\s*(male|female|m|f)\b', low)
            if sm and not sex:
                sex = 'male' if sm.group(1).startswith('m') else 'female'
            fm = re.search(r'\bfasting\s*[:]?\s*(yes|no|y|n)\b', low)
            if fm and not fasting:
                fasting = 'yes' if fm.group(1).startswith('y') else 'no'
            cells = _cells(s)
            row = _row(cells) if cells else None
            key, extra = match_marker(cells[0]) if cells else (None, {})
            if row is None:
                if key and not SKIP_NAME.match(cells[0]) and len(s) < 160:
                    unread.append({'page': pno, 'line': lno, 'text': s[:160], 'marker_key': key,
                                   'reason': 'Names a known marker but no result value could be read on this line.'})
                continue
            if not row['unit'] and key is None and row['ref_text'] == '':
                continue        # a number on a line that is not a result (address, phone, page counter)
            row.update({'page': pno, 'line': lno, 'text': s[:200], 'marker_key': key, **{k: v for k, v in extra.items() if k != 'note'}})
            if extra.get('note'):
                row['issues'].append(extra['note'])
            if not row['unit']:
                row['issues'].append('No unit found on this line: the value is not used until a unit is chosen.')
            if row['ignored']:
                row['issues'].append('Not used from this line (a previous result or another column): ' + ', '.join(row['ignored'][:3]) + '.')
            row['status'] = 'ok' if (row['unit'] and (row['value'] is not None or row['censored'])
                                     and not any('check' in i or 'not used until' in i for i in row['issues'])) else 'check'
            results.append(row)
    if draw and draw.get('ambiguous'):
        # other slash dates in the same report can settle the order (a first number above 12 means day/month)
        order = set()
        for text in pages:
            for a, b in re.findall(r'\b(\d{1,2})/(\d{1,2})/\d{2,4}\b', text):
                if int(a) > 12:
                    order.add('dmy')
                if int(b) > 12:
                    order.add('mdy')
        if len(order) == 1:
            pick = draw['iso'] if order == {'mdy'} else draw['alternative']
            draw = {**draw, 'iso': pick, 'ambiguous': False, 'resolved_by': 'other dates in the report are '
                    + ('month/day' if order == {'mdy'} else 'day/month')}
    if draw is None and received:
        notes.append('No collection date found; the report date is NOT used as the draw date. Enter the draw date.')
    if draw and draw.get('ambiguous'):
        notes.append(draw['issue'])
    if not results:
        notes.append('No result lines were recognised in this PDF.')
    return {'draw_date': draw, 'sex': sex, 'fasting': fasting, 'collection_time': clock, 'results': results,
            'unread': unread, 'notes': notes}


def read_lab_pdf(data: bytes, filename: str = 'lab.pdf') -> dict:
    pages = pdf_pages(data)
    out = parse_pages(pages)
    out.update({'parser': PARSER_VERSION, 'file_name': filename, 'sha256': hashlib.sha256(data).hexdigest(),
                'pages': len(pages), 'synthetic': bool(re.search(r'SYNTHETIC', ''.join(pages[:1])))})
    out['p05'] = for_p05(out)
    return out


# ------------------------------------------------------------------ mapping for the P05 recovery blood form
P05_FIELDS = {'creatine_kinase': ('ck', ('U/L', 'IU/L', 'ukat/L')), 'c_reactive_protein': ('crp', ('mg/L', 'mg/dL')),
              'urea_nitrogen': ('urea', ('mg/dL', 'mmol/L')), 'cortisol': ('cortisol', ('ug/dL', 'nmol/L')),
              'testosterone': ('testosterone', ('ng/dL', 'nmol/L'))}


def for_p05(parsed: dict, fields: dict | None = None) -> dict:
    """Prefill for the P05 form: field -> {value, unit, ref_low, ref_high, row, issues}. First matching row wins;
    a second result for the same marker is reported, not merged."""
    fields = P05_FIELDS if fields is None else fields
    out = {}
    for i, r in enumerate(parsed['results']):
        if r['marker_key'] not in fields:
            continue
        f, units = fields[r['marker_key']]
        if f in out:
            out[f]['issues'].append(f'A second {r["name"]} line (page {r["page"]}) was not used: check which result is right.')
            continue
        issues = list(r['issues'])
        unit = next((u for u in units if unit_key(u) == unit_key(r['unit'] or '')), None)
        value, lo, hi = r['value'], r['ref_low'], r['ref_high']
        if r.get('molecule') == 'urea' and unit_key(r['unit'] or '') == 'mg/dl':
            # urea (not urea nitrogen) in mg/dL: convert to BUN
            value, lo, hi = [None if x is None else round(x / UREA_TO_BUN, 3) for x in (value, lo, hi)]
            issues.append(f'Reported as urea {r["value"]:g} mg/dL; converted to urea nitrogen (BUN) / {UREA_TO_BUN}.')
        if r['censored']:
            issues.append(f'Result {r["censored"]} is at the assay limit: not used as a number.')
            value = None
        if unit is None:
            issues.append(f'Unit "{r["unit"] or "none"}" is not one Atlas converts for this marker; choose the unit from the PDF.')
        out[f] = {'value': value if unit else None, 'unit': unit, 'reported': f'{r["censored"] or (format(r["value"], "g") if r["value"] is not None else "")} {r["unit"] or ""}'.strip(),
                  'ref_low': lo if unit else None, 'ref_high': hi if unit else None, 'lab_flag': r['lab_flag'],
                  'assay': r.get('assay', ''), 'row': i, 'report_name': r['name'], 'issues': issues,
                  'status': 'ok' if unit and value is not None and r['status'] == 'ok' else 'check'}
    return out


# ------------------------------------------------------------------ automatic use (owner 2026-12-05: upload the PDF, nothing to fill in)
def draw_date_iso(parsed: dict) -> str | None:
    """The draw date only when it is certain; an ambiguous or missing date gives None (the session stays undated)."""
    d = parsed.get('draw_date')
    return d['iso'] if d and not d.get('ambiguous') else None


def not_used(parsed: dict) -> list[str]:
    """Plain-language list of what was left out of the statistics, for the report."""
    out = []
    d = parsed.get('draw_date')
    if d is None:
        out.append('Draw date: no collection date found in the PDF, so the session is undated (the report date is never used).')
    elif d.get('ambiguous'):
        out.append(f'Draw date: {(d.get("issue") or d.get("raw")).replace(": check the draw date", "").rstrip(".")}. The session is undated.')
    for r in parsed.get('results', []):
        if r['status'] != 'ok' or r['censored'] or r['value'] is None:
            why = [i for i in r['issues'] if not i.startswith('Not used from this line')] or \
                  ([f'Result {r["censored"]} is at the assay limit, not a number.'] if r['censored'] else ['the reader was not sure of this line'])
            why = [w.replace(': the value is not used until a unit is chosen', ', so the value is not used') for w in why]
            out.append(f'{r["name"]} (page {r["page"]}): "{" ".join(r["text"].split())[:90]}". ' + ' '.join(why))
    for u in parsed.get('unread', []):
        out.append(f'Page {u["page"]}, line {u["line"]}: "{" ".join(u["text"].split())[:90]}". {u["reason"]}')
    return out


# ------------------------------------------------------------------ SYNTHETIC sample PDFs (tests and the demo)
def _pdf_escape(s: str) -> str:
    return s.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')


def write_text_pdf(pages: list[list[tuple[float, float, float, str]]]) -> bytes:
    """A minimal PDF (Helvetica text at x, y in points, A4 portrait). Enough for SYNTHETIC lab reports."""
    objs = ['<< /Type /Catalog /Pages 2 0 R >>', None, '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>']
    kids = []
    for items in pages:
        stream = 'BT\n' + ''.join(f'/F1 {sz:g} Tf 1 0 0 1 {x:.1f} {y:.1f} Tm ({_pdf_escape(t)}) Tj\n' for x, y, sz, t in items) + 'ET'
        data = stream.encode('cp1252', errors='replace')
        objs.append(f'<< /Length {len(data)} >>\nstream\n' + data.decode('latin-1') + '\nendstream')
        objs.append(f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>')
        kids.append(len(objs))
    objs[1] = f'<< /Type /Pages /Kids [{" ".join(f"{k} 0 R" for k in kids)}] /Count {len(kids)} >>'
    out, offs = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n'), []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f'{i} 0 obj\n{o}\nendobj\n'.encode('latin-1')
    x = len(out)
    out += f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode() + b''.join(f'{o:010d} 00000 n \n'.encode() for o in offs)
    out += f'trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n'.encode()
    return bytes(out)


def synthetic_lab_pdf(layout: str, when: date, sex: str, results: dict, patient: str = 'SYNTHETIC ATHLETE',
                      previous: dict | None = None, collected: str = '07:40') -> bytes:
    """A SYNTHETIC lab report (no real patient, no real laboratory). results: catalogue key -> value in the
    layout's own units. layout: 'us_table' (with a previous-result column), 'us_inrange' (in range / out of range,
    units after the range) or 'eu_si' (SI units, decimal commas, dd.mm.yyyy)."""
    L = []
    def t(x, y, s, size=9):
        L.append((x, y, size, s))
    t(40, 800, 'SYNTHETIC LAB REPORT - generated by Atlas for testing. Not a real patient or laboratory.', 8)
    sx = {'male': 'Male', 'female': 'Female'}.get(sex, 'Not stated')
    if layout == 'eu_si':
        t(40, 775, 'Atlas Synthetic Laboratory  (demo)', 13)
        t(40, 752, f'Patient: {patient}'); t(330, 752, f'Sex: {sx}')
        t(40, 738, f'Sample collected: {when.strftime("%d.%m.%Y")} {collected}'); t(330, 738, 'Fasting: yes')
        t(40, 724, f'Report date: {(when).strftime("%d.%m.%Y")}')
        y = 690
        t(40, y, 'Analysis'); t(230, y, 'Result'); t(320, y, 'Unit'); t(400, y, 'Reference range')
        spec = {'creatine_kinase': ('Creatine kinase (CK)', 'U/L', '(40 - 320)' if sex != 'female' else '(25 - 190)'),
                'c_reactive_protein': ('CRP', 'mg/L', '(< 5,0)'), 'urea_nitrogen': ('Urea', 'mmol/L', '(2,5 - 7,8)'),
                'cortisol': ('Cortisol (morning)', 'nmol/L', '(166 - 507)'),
                'testosterone': ('Testosterone, total', 'nmol/L', '(8,6 - 29,0)' if sex != 'female' else '(0,3 - 2,1)'),
                'ferritin': ('Ferritin', 'ug/L', '(30 - 400)'), 'haemoglobin': ('Haemoglobin', 'g/L', '(130 - 170)'),
                '25_oh_vitamin_d': ('25-OH vitamin D', 'nmol/L', '(50 - 125)')}
        for k, v in results.items():
            y -= 18
            name, unit, rng = spec[k]
            t(40, y, name); t(230, y, f'{v:g}'.replace('.', ',')); t(320, y, unit); t(400, y, rng)
    else:
        t(40, 775, 'ATLAS SYNTHETIC LAB  (demo, US units)', 13)
        t(40, 752, f'Patient: {patient}'); t(330, 752, f'Sex: {sx}')
        t(40, 738, f'Date Collected: {when.strftime("%m/%d/%Y")} {collected}'); t(330, 738, 'Fasting: Yes')
        t(40, 724, f'Date Reported: {when.strftime("%m/%d/%Y")}')
        spec = {'creatine_kinase': ('CK, Total', 'U/L', '44-196' if sex != 'female' else '29-143'),
                'c_reactive_protein': ('C-Reactive Protein, Cardiac (hs-CRP)', 'mg/L', '<3.0'),
                'urea_nitrogen': ('Urea Nitrogen (BUN)', 'mg/dL', '7-25'),
                'cortisol': ('Cortisol, A.M.', 'mcg/dL', '4.0-22.0'),
                'testosterone': ('Testosterone, Total, MS', 'ng/dL', '250-1100' if sex != 'female' else '2-45'),
                'ferritin': ('Ferritin', 'ng/mL', '38-380' if sex != 'female' else '16-232'),
                'haemoglobin': ('Hemoglobin', 'g/dL', '13.2-17.1' if sex != 'female' else '11.7-15.5'),
                '25_oh_vitamin_d': ('Vitamin D, 25-OH, Total', 'ng/mL', '30-100')}
        y = 690
        if layout == 'us_inrange':
            t(40, y, 'Test Name'); t(260, y, 'In Range'); t(330, y, 'Out Of Range'); t(420, y, 'Reference Range')
            for k, v in results.items():
                y -= 18
                name, unit, rng = spec[k]
                lo_hi = re.findall(r'[\d.]+', rng)
                out = (rng.startswith('<') and v >= float(lo_hi[0])) or (len(lo_hi) == 2 and not float(lo_hi[0]) <= v <= float(lo_hi[1]))
                flag = '' if not out else (' L' if len(lo_hi) == 2 and v < float(lo_hi[0]) else ' H')
                t(40, y, name)
                t(330 if out else 260, y, f'{v:,.0f}{flag}' if v >= 1000 else f'{v:g}{flag}')
                t(420, y, f'{rng} {unit}')
        else:
            t(40, y, 'Test'); t(250, y, 'Current Result and Flag'); t(370, y, 'Previous Result and Date'); t(470, y, 'Units'); t(520, y, 'Reference Interval')
            for k, v in results.items():
                y -= 18
                name, unit, rng = spec[k]
                lo_hi = re.findall(r'[\d.]+', rng)
                flag = ''
                if len(lo_hi) == 2 and v > float(lo_hi[1]):
                    flag = ' High'
                elif len(lo_hi) == 2 and v < float(lo_hi[0]):
                    flag = ' Low'
                t(40, y, name[:40]); t(250, y, f'{v:g}{flag}')
                if previous and k in previous:
                    t(370, y, f'{previous[k]:g} {previous.get("_date", "10/01/2026")}')
                t(470, y, unit); t(520, y, rng)
    t(40, 80, 'Values are SYNTHETIC. Reference ranges in this demo report are illustrative, not a laboratory\'s.', 7)
    return write_text_pdf([L])
