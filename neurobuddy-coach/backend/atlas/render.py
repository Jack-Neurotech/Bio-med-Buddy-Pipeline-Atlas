"""HTML rendering for Atlas reports. Self-contained pages (inline CSS and SVG, no scripts).

Every report carries the eight sections required by the specification (section 09):
1 identity and source, 2 protocol/parameters/QC, 3 values and charts, 4 baseline,
5 elevated/reduced metrics, 6 context and limitations, 7 method and provenance, 8 evidence IDs.
"""
from __future__ import annotations

import html as _html
import math

FLAG_TEXT = {
    'above_personal_range': 'Elevated (above personal range)',
    'below_personal_range': 'Reduced (below personal range)',
    'within_range_higher': 'Within range (higher than reference)',
    'within_range_lower': 'Within range (lower than reference)',
    'within_range': 'Within range',
    'not_established': 'Baseline not established',
    'not_available': 'Metric not available',
    'not_compared_quality': 'Not compared (quality)',
    'no_variance': 'No baseline variance (z not computed)',
    'descriptive': 'Descriptive only',
}

CSS = """
body{font:14px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#0b1020;color:#e6e9f2}
main{max-width:1040px;margin:0 auto;padding:28px}
a{color:#8fb4ff}a:visited{color:#b39dff}
h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 10px;border-bottom:1px solid #2a3350;padding-bottom:6px}
.eyebrow{font-size:11px;letter-spacing:.12em;color:#8b95b5;text-transform:uppercase}
table{border-collapse:collapse;width:100%;margin:6px 0}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #222a44;vertical-align:top}
th{color:#a7b0cf;font-weight:600;font-size:12px}
.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;background:#1c2440}
.up{background:#4a1d24;color:#ffb3bd}.down{background:#1d2f4a;color:#b3d4ff}.ok{background:#173a2a;color:#a9f0c8}
.note{color:#a7b0cf}.cutoff{border:1px solid #f87171;color:#fecaca;padding:10px;border-radius:8px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:8px}
.card{background:#121a33;border:1px solid #222a44;border-radius:8px;padding:10px}
svg{background:#0f1730;border-radius:8px;width:100%;height:auto}
code{font-size:12px;color:#c8cfe6}
"""


def esc(v) -> str:
    return _html.escape('' if v is None else str(v), quote=True)


def num(v, digits=4) -> str:
    if v is None:
        return 'Not available'
    if isinstance(v, float):
        if not math.isfinite(v):
            return 'Not available'
        return f'{v:.{digits}g}' if abs(v) >= 1e-3 or v == 0 else f'{v:.3e}'
    return str(v)


def flag_tag(flag: str) -> str:
    cls = 'up' if flag == 'above_personal_range' else 'down' if flag == 'below_personal_range' else 'ok' if flag.startswith('within') else ''
    return f'<span class="tag {cls}">{esc(FLAG_TEXT.get(flag, flag))}</span>'


def page(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)}</title><style>{CSS}</style></head><body><main>{body}</main></body></html>')


def table(header: list[str], rows: list[list[str]]) -> str:
    head = ''.join(f'<th>{esc(h)}</th>' for h in header)
    body = ''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in r) + '</tr>' for r in rows)
    return f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def kv(pairs: list[tuple[str, object]]) -> str:
    return table(['Field', 'Value'], [[esc(k), esc(v)] for k, v in pairs])


def line_svg(points: list[tuple[float, float]], *, title: str, x_label: str, y_label: str,
             markers: list[tuple[float, float]] | None = None, band: tuple[float, float] | None = None,
             max_points: int = 2000) -> str:
    """Simple line chart. Points are downsampled by stride (never smoothed or invented)."""
    if not points:
        return '<p class="note">No data to plot.</p>'
    if len(points) > max_points:
        stride = math.ceil(len(points) / max_points)
        points = points[::stride]
    w, h, pad = 900, 260, 46
    xs = [p[0] for p in points] + [m[0] for m in markers or []]
    ys = [p[1] for p in points] + [m[1] for m in markers or []] + (list(band) if band else [])
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    if x1 == x0:
        x1 = x0 + 1
    if y1 == y0:
        y0, y1 = y0 - 1, y1 + 1
    sx = lambda x: pad + (x - x0) / (x1 - x0) * (w - 2 * pad)
    sy = lambda y: h - pad - (y - y0) / (y1 - y0) * (h - 2 * pad)
    parts = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{esc(title)}"><title>{esc(title)}</title>']
    if band:
        parts.append(f'<rect x="{pad}" y="{sy(band[1]):.1f}" width="{w - 2 * pad}" height="{max(1, sy(band[0]) - sy(band[1])):.1f}" fill="#1f6f4a" opacity=".25"/>')
    path = ' '.join(f'{sx(x):.1f},{sy(y):.1f}' for x, y in points)
    parts.append(f'<polyline fill="none" stroke="#7fb2ff" stroke-width="1.2" points="{path}"/>')
    for x, y in markers or []:
        parts.append(f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="5" fill="#ff8a9a"/>')
    parts.append(f'<text x="{pad}" y="{h - 10}" fill="#8b95b5" font-size="12">{esc(x_label)}: {num(x0)} to {num(x1)}</text>')
    parts.append(f'<text x="{pad}" y="18" fill="#8b95b5" font-size="12">{esc(y_label)}: {num(y0)} to {num(y1)}</text>')
    parts.append('</svg>')
    return ''.join(parts)


def multi_line_svg(series: list[dict], *, title: str, x_label: str, y_label: str,
                   band: tuple[list[tuple[float, float]], list[tuple[float, float]]] | None = None) -> str:
    """Several lines on shared axes (series: {points, label, color}); optional shaded band (lower, upper points)."""
    series = [s for s in series if s.get('points')]
    if not series:
        return '<p class="note">No data to plot.</p>'
    w, h, pad = 900, 280, 46
    pts = [p for s in series for p in s['points']] + ([p for side in band for p in side] if band else [])
    xs, ys = [p[0] for p in pts], [float(p[1]) for p in pts]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    x1 = x1 if x1 != x0 else x0 + 1
    y0, y1 = (y0 - 1, y1 + 1) if y1 == y0 else (y0, y1)
    sx = lambda x: pad + (x - x0) / (x1 - x0) * (w - 2 * pad)
    sy = lambda y: h - pad - (float(y) - y0) / (y1 - y0) * (h - 2 * pad)
    parts = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{esc(title)}"><title>{esc(title)}</title>']
    if band:
        lo, hi = band
        poly = ' '.join(f'{sx(x):.1f},{sy(y):.1f}' for x, y in list(hi) + list(reversed(lo)))
        parts.append(f'<polygon points="{poly}" fill="#7fb2ff" opacity=".18"/>')
    for s in series:
        path = ' '.join(f'{sx(x):.1f},{sy(y):.1f}' for x, y in s['points'])
        parts.append(f'<polyline fill="none" stroke="{esc(s.get("color", "#7fb2ff"))}" stroke-width="1.8" points="{path}"/>')
    lx = pad
    for s in series:
        parts.append(f'<rect x="{lx}" y="26" width="14" height="4" fill="{esc(s.get("color", "#7fb2ff"))}"/>'
                     f'<text x="{lx + 18}" y="32" fill="#c8cfe6" font-size="12">{esc(s.get("label", ""))}</text>')
        lx += 30 + 7 * len(str(s.get('label', '')))
    parts.append(f'<text x="{pad}" y="{h - 10}" fill="#8b95b5" font-size="12">{esc(x_label)}: {num(x0)} to {num(x1)}</text>')
    parts.append(f'<text x="{pad}" y="16" fill="#8b95b5" font-size="12">{esc(y_label)}: {num(y0)} to {num(y1)}</text>')
    parts.append('</svg>')
    return ''.join(parts)


def evidence_table(rows: list[dict]) -> str:
    return table(['Evidence ID', 'Metric', 'Value', 'Baseline', 'Delta', 'Delta %', 'z', 'Flag', 'Quality', 'Baseline version'],
                 [[f'<code>{esc(r["evidence_id"])}</code>', esc(r['label']), f'{esc(r.get("censored") or num(r["value"]))} {esc(r["unit"])}',
                   num(r.get('baseline')), num(r.get('delta')), num(r.get('delta_pct')), num(r.get('z')),
                   flag_tag(r['flag']), esc(r['quality']), f'<code>{esc(r.get("baseline_version") or "")}</code>']
                  for r in rows])


def stats_block(*, threshold_sd: float, min_sessions: int, log_metrics: list[str], excluded: list[dict] | None,
                mode: str) -> str:
    """The statistical rules applied to this report (spec section 12), stated in the report itself."""
    rows = [
        ('Reference model', 'Mean and sample standard deviation of the athlete\'s own earlier sessions (ddof = 1, '
                            'degrees of freedom = n - 1).'),
        ('Log-scale metrics', (', '.join(log_metrics) + ': modelled as ln(value); the reference and range are reported '
                               'back-transformed (geometric mean).') if log_metrics else 'none'),
        ('Minimum sessions', f'{min_sessions} valid compatible sessions per metric. Fewer: the baseline reads "building" '
                             'and nothing is flagged. Every earlier compatible session is used (no upper limit); one test per comparison. '
                             'With only 2 sessions the SD rests on 1 degree of freedom, so the personal range is wide and '
                             'imprecise: read early flags with care.'),
        ('Flag threshold', f'±{threshold_sd:g} SD (configurable working hypothesis, not a validated clinical cut-off).'),
        ('Zero or no variance', 'z is not computed and nothing is flagged; no division by zero.'),
        ('Percent change', 'Only where the reference is a meaningful non-zero denominator.'),
        ('Independence', 'Each session counts once. The same input file on two shelves is excluded as a duplicate, and '
                         'overlapping windows of one recording are never used as separate baseline sessions.'),
        ('Leakage', 'Test sessions are never part of their own reference.'),
    ]
    if mode != 'comparison':
        rows = [('Mode', 'Single dataset: descriptive only, no baseline statistics apply.')] + rows[3:4]
    out = '<h3>Statistical method</h3>' + kv(rows)
    if excluded:
        out += '<p class="note">Excluded inputs: ' + '; '.join(f'{esc(x.get("label"))} ({esc(x.get("reason"))})' for x in excluded) + '.</p>'
    return out


def trend_chart(tr: dict) -> str:
    """Baseline sessions in order, test session(s) as red dots, personal range as a green band."""
    pts = [(i, v) for i, (_, v) in enumerate(tr['history']) if v is not None]
    if not pts and not tr['tests']:
        return ''
    if len(pts) < 2:   # one point is not a trend; say so instead of drawing an empty chart
        return (f'<p class="note">{esc(tr["label"])}: no trend chart, only {len(pts)} numeric baseline value(s)'
                + (' (censored or missing results are not plotted).' if len(tr['history']) > len(pts) else '.') + '</p>')
    n = len(tr['history'])
    markers = [(n + i, v) for i, (_, v) in enumerate(tr['tests']) if v is not None]
    label = f'{tr["label"]} ({tr["unit"]})'
    return (line_svg(pts or markers, title=f'{tr["label"]}: baseline sessions and test', x_label='Session (baseline, then test)',
                     y_label=label, markers=markers, band=tr.get('band'))
            + f'<p class="note">{esc(tr["label"])}: blue line = {len(pts)} baseline session(s)'
              + (f' from {esc(tr["history"][0][0])} to {esc(tr["history"][-1][0])}' if tr['history'] else '')
              + '; red dot(s) = test; green band = personal range.' + _z_text(tr)
              + (f' {esc(tr["caption"])}' if tr.get('caption') else '') + '</p>')


def _z_text(tr: dict) -> str:
    zs = [z for z in tr.get('z') or [] if z is not None]
    if not zs:
        return ''
    return ' Test z score: ' + ', '.join(f'{z:+.2f}' for z in zs) + ' (SD units from the personal mean).'


def cross_reference_block(rows: list[dict]) -> str:
    """Resting HRV and RHR from P01 Physiological / HRV, as P01 reported them (no re-entry, no recalculation)."""
    head = ('<h3>From P01 Physiological / HRV (resting HRV and resting heart rate)</h3>'
            '<p class="note">Taken from this athlete\'s P01 HRV reports so nothing is typed twice. Values, personal ranges '
            'and z scores are P01\'s own (RR intervals, Task Force 1996 methods); P05 does not recalculate them.</p>')
    if not rows:
        return head + ('<p class="note">No P01 HRV reports for this athlete yet. Upload RR intervals or ECG in P01 '
                       'Physiological / HRV and they appear here.</p>')
    by_metric: dict[str, list] = {}
    for r in rows:
        by_metric.setdefault(r['metric_id'], []).append(r)
    out = [head, table(['Date', 'Value', 'Result', 'P01 personal range', 'z', 'P01 flag', 'P01 report'],
                       [[esc(r.get('date') or ''), esc(r['label']), f'{num(r["value"])} {esc(r["unit"])}',
                         f'{num(r.get("baseline_low"))} to {num(r.get("baseline_high"))}' if r.get('baseline_low') is not None else '-',
                         num(r.get('z')), esc(FLAG_TEXT.get(r.get('flag'), r.get('flag') or '')),
                         f'<a href="{esc(r["report_url"])}">{esc(r["report_title"])}</a>'
                         + (' (synthetic)' if r.get('synthetic') and 'synthetic' not in r['report_title'].lower() else '')]
                        for r in rows])]
    for mid in ('hrv.rmssd_ms', 'hr.resting_bpm'):
        pts = by_metric.get(mid) or []
        if len(pts) >= 2:
            out.append(line_svg([(i, r['value']) for i, r in enumerate(pts)], title=f'P01 {pts[0]["label"]} by session',
                                x_label='P01 session (oldest first)', y_label=f'{pts[0]["label"]} ({pts[0]["unit"]})',
                                markers=[(len(pts) - 1, pts[-1]['value'])]))
            out.append(f'<p class="note">P01 {esc(pts[0]["label"])}: {len(pts)} session(s) from {esc(pts[0].get("date") or "")} '
                       f'to {esc(pts[-1].get("date") or "")}; red dot = latest.</p>')
    return ''.join(out)
