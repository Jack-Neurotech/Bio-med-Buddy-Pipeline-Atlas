"""HTML report and structured evidence for one HRV run (single or comparison)."""
from __future__ import annotations

from . import hrv, render
from .render import esc, num

LIMITATIONS = [
    'HRV depends strongly on measurement protocol (posture, time of day, breathing, recent exercise, caffeine, illness). '
    'Compare only recordings taken under the same protocol.',
    'Deviation flags use the athlete\'s own baseline. The SD threshold is a configurable working hypothesis, not a validated clinical cut-off.',
    'Frequency-domain HRV (LF, HF, LF/HF) is computed only for 120-600 s windows of valid quality. LF/HF is not a direct measure of sympathetic or parasympathetic activity.',
    'This report does not diagnose any medical condition, overtraining or readiness.',
]
NSR2DB_NOTE = ('Source data are long-term (about 24 h) Holter beat annotations from adults in normal sinus rhythm '
               '(PhysioNet nsr2db). They validate the software; they are not athlete morning recordings.')


def evidence_rows(report_id: str, comparisons: list[dict], meta: dict) -> list[dict]:
    rows = []
    for i, c in enumerate(comparisons, start=1):
        rows.append({
            'evidence_id': f'{report_id[:8]}-ev{i:03d}', 'report_id': report_id,
            'pipeline_id': 'P01', 'module_id': 'hrv', 'metric_id': c['metric_id'], 'label': c['label'],
            'value': c['value'], 'unit': c['unit'], 'baseline': c.get('baseline'), 'baseline_low': c.get('baseline_low'),
            'baseline_high': c.get('baseline_high'), 'baseline_n': c.get('baseline_n'),
            'baseline_version': c.get('baseline_version'), 'baseline_state': c.get('baseline_state'),
            'delta': c.get('delta'), 'delta_pct': c.get('delta_pct'), 'z': c.get('z'), 'flag': c['flag'],
            'threshold_sd': c.get('threshold_sd'), 'quality': c['quality'], 'protocol': meta.get('protocol'),
            'kind': 'measured-derived', 'date': meta.get('measurement_date'), 'source': meta.get('source_label')})
    return rows


def render_report(ctx: dict) -> str:
    """ctx: report_id, title, team, athlete, role, revision, generated_at, measurement_date, shelf, provenance,
    analysis (hrv.analyze output), comparisons, evidence, baseline_history (list of (label, rmssd)), mode."""
    a, f = ctx['analysis'], ctx['analysis']['features']
    src = a['source']
    prov = ctx.get('provenance') or {}
    compared = ctx['mode'] == 'comparison'
    flagged = [r for r in ctx['evidence'] if r['flag'] in ('above_personal_range', 'below_personal_range')]
    body = [f'<div class="eyebrow">Pipeline Atlas · P01 Physiological · HRV · {"Comparison" if compared else "Single dataset"}</div>',
            f'<h1>{esc(ctx["title"])}</h1>',
            f'<p class="note">Report <code>{esc(ctx["report_id"])}</code> · revision {ctx["revision"]} · quality '
            f'<strong>{esc(f["quality"])}</strong></p>']
    # 1 identity and source
    body.append('<h2>1. Identity and source</h2>')
    body.append(render.kv([('Team', ctx['team']), ('Athlete', ctx['athlete']), ('Athlete ID', ctx['athlete_id']),
                           ('Shelf', ctx['shelf']['label']), ('Role', ctx['shelf']['role']),
                           ('Measurement date', ctx.get('measurement_date') or 'Not recorded'),
                           ('Generated', ctx['generated_at']), ('Source', prov.get('provider_name') or 'Downloads (local file)'),
                           ('Dataset', prov.get('dataset_url') or '-'), ('Record', src.get('record') or src.get('file')),
                           ('License', prov.get('license') or '-')]))
    # 2 protocol and QC
    p = a['params']
    reasons = f['exclusion_reasons']
    body.append('<h2>2. Protocol, parameters and quality control</h2>')
    body.append(render.kv([('Protocol', p['protocol']), ('Input form', src['form']),
                           ('Sampling frequency', f'{src["fs_hz"]} Hz' if src.get('fs_hz') else 'Not applicable (RR table)'),
                           ('RR unit', src.get('rr_unit')),
                           ('Analysis window', f'{num(p["window_start_s"])} s + {"whole record" if not p["window_s"] else num(p["window_s"]) + " s"}'),
                           ('Beat labels present', ', '.join(src.get('beat_labels') or [])),
                           ('RR intervals in window', f['n_rr']), ('NN intervals kept', f['n_nn']),
                           ('Excluded (non-normal beat / out of 300-2000 ms / >20 % change)',
                            f'{reasons["non_normal_beat"]} / {reasons["out_of_range"]} / {reasons["sudden_change"]}'),
                           ('Corrected fraction', num(f['excluded_fraction'])), ('Quality', f['quality'])]))
    # 3 values and charts
    body.append('<h2>3. Measured values and charts</h2>')
    rows = [[esc(m.label), f'{num(f["values"].get(m.metric_id))} {esc(m.unit)}'] for m in hrv.METRICS]
    body.append(render.table(['Metric', 'Value'], rows))
    fd = f.get('frequency') or {}
    if fd.get('reason'):
        body.append(f'<p class="note">Frequency-domain HRV not computed: {esc(fd["reason"])}.</p>')
    elif fd:
        body.append(f'<p class="note">Frequency domain: {esc(fd["method"])}, resolution {num(fd["resolution_hz"])} Hz, '
                    f'span {num(fd["span_s"])} s.</p>')
        if fd.get('psd'):
            body.append(render.line_svg([tuple(x) for x in fd['psd']], title='Power spectral density of NN intervals',
                                        x_label='Frequency (Hz)', y_label='PSD (ms²/Hz)'))
            body.append('<p class="note">LF band 0.04-0.15 Hz, HF band 0.15-0.40 Hz. Welch PSD of the 4 Hz spline-resampled NN series.</p>')
    tach = [(t, rr) for t, rr, ok in a['tachogram']]
    body.append(render.line_svg(tach, title='RR tachogram', x_label='Time (s)', y_label='RR (ms)'))
    body.append('<p class="note">Tachogram of every RR interval in the window, including excluded ones.</p>')
    # 4 baseline
    body.append('<h2>4. Baseline and comparison</h2>')
    if not compared:
        body.append('<p><strong>Baseline: Not established.</strong> This is a single-dataset descriptive report; no deviation is computed.</p>')
    else:
        first = ctx['comparisons'][0] if ctx['comparisons'] else {}
        if first.get('baseline_state') != 'established':
            body.append(f'<p><strong>Baseline: building.</strong> {first.get("baseline_n", 0)} valid session(s) available; '
                        f'at least {hrv.METRICS[0].min_sessions} needed. No deviation is computed.</p>')
        body.append(render.table(['Metric', 'Test', 'Baseline reference', f'Personal range (±SD threshold)', 'n', 'Model', 'Version'],
                                 [[esc(c['label']), f'{num(c["value"])} {esc(c["unit"])}', num(c.get('baseline')),
                                   f'{num(c.get("baseline_low"))} to {num(c.get("baseline_high"))}' if c.get('baseline_low') is not None else '-',
                                   esc(c.get('baseline_n')), 'ln-mean/SD, back-transformed' if c.get('transform') == 'log' else 'mean/SD (ddof=1)',
                                   f'<code>{esc(c.get("baseline_version"))}</code>'] for c in ctx['comparisons']]))
        histories = ctx.get('baseline_histories') or {}
        for mid in ('hrv.rmssd_ms', 'hr.resting_bpm', 'hrv.sdnn_ms', 'hrv.hf_ms2'):
            hist = histories.get(mid) or []
            if not any(v is not None for _, v in hist):
                continue
            cfg = hrv.METRIC_BY_ID[mid]
            c = next((x for x in ctx['comparisons'] if x['metric_id'] == mid), {})
            band = (c['baseline_low'], c['baseline_high']) if c.get('baseline_low') is not None else None
            body.append(render.trend_chart({'label': cfg.label, 'unit': cfg.unit, 'history': hist, 'band': band,
                                            'tests': [(ctx.get('measurement_date'), f['values'].get(mid))],
                                            'caption': 'Log-scale model; band back-transformed.' if cfg.transform == 'log' else ''}))
    body.append(render.stats_block(threshold_sd=a['params'].get('threshold_sd', 3.0), min_sessions=hrv.METRICS[0].min_sessions,
                                   log_metrics=[m.label for m in hrv.METRICS if m.transform == 'log'],
                                   excluded=ctx.get('excluded'), mode='comparison' if compared else 'single'))
    # 5 abnormal
    body.append('<h2>5. Elevated, reduced and otherwise abnormal metrics</h2>')
    if not compared:
        body.append('<p>None flagged: no baseline, so no deviation can be stated.</p>')
    elif not flagged:
        body.append('<p>No metric is outside the personal range.</p>')
    else:
        body.append(render.table(['Metric', 'Direction', 'Value', 'Reference', 'Delta', 'Delta %', 'z'],
                                 [[esc(r['label']), render.flag_tag(r['flag']), f'{num(r["value"])} {esc(r["unit"])}',
                                   num(r['baseline']), num(r['delta']), num(r['delta_pct']), num(r['z'])] for r in flagged]))
    # 6 context
    body.append('<h2>6. Context and limitations</h2><ul>')
    for line in LIMITATIONS + ([NSR2DB_NOTE] if prov.get('provider') == 'physionet_nsr2db' else []):
        body.append(f'<li>{esc(line)}</li>')
    body.append('</ul>')
    # 7 method and provenance
    body.append('<h2>7. Method and artifact provenance</h2>')
    body.append(f'<p>{esc(hrv.__doc__.strip().splitlines()[0])}</p>')
    body.append('<p class="note">RR = time between consecutive beat annotations. NN = RR between two normal (N) beats, '
                'kept if within 300-2000 ms and within 20 % of the previous kept NN. SDNN uses the sample SD (ddof = 1). '
                'RMSSD and pNN50 use successive differences of adjacent kept NN only. Mean HR = 60000 / mean NN. '
                f'Engine {esc(a["engine_version"])}.</p>')
    files = ctx['shelf'].get('files') or []
    body.append(render.table(['File', 'Bytes', 'SHA-256'], [[esc(x['name']), esc(x['size_bytes']), f'<code>{esc(x["sha256"])}</code>'] for x in files]))
    # 8 evidence
    body.append('<h2>8. Evidence identifiers for AI</h2>')
    body.append(render.evidence_table(ctx['evidence']))
    return render.page(ctx['title'], ''.join(body))
