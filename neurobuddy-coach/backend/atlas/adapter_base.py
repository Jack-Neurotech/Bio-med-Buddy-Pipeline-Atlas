"""Shared adapter contract for Atlas sub-pipelines (spec section 08, "Adapter interface").

    discover_sources() / input_schema() / validate(inputs)
    extract_features(inputs, config) -> observations
    fit_or_update_baseline(history, config) -> snapshot
    compare(test, snapshot) -> deviations
    render_report(result, evidence) -> HTML + JSON

An adapter turns the files on one shelf into one or more dated *sessions* (a PSG night, a CPET test,
one row of a daily log). The shared runner in ``api.py`` fits the athlete's personal baseline from the
sessions of compatible baseline shelves, compares every session of the testing shelf against it, and
publishes the report through ``render_generic``. The test shelf's sessions are never part of their own
reference.
"""
from __future__ import annotations

import math
from pathlib import Path

from . import baseline, render
from .baseline import MetricConfig
from .render import esc, num


THRESHOLD_FIELD = {'id': 'threshold_sd', 'label': 'Flag threshold (± SD)', 'type': 'select', 'default': 3.0,
                   'options': [{'value': v, 'label': f'±{v:g} SD'} for v in (2.0, 2.5, 3.0, 3.5)],
                   'help': 'Configurable working hypothesis, not a validated cut-off. Changing it makes a new report revision.'}


class AdapterInputError(ValueError):
    """Raised for missing, malformed or incompatible input. The message is shown to the coach."""


class Adapter:
    pipeline_id: str = ''
    module_id: str = ''
    name: str = ''
    engine_version: str = ''
    metrics: list[MetricConfig] = []
    suffixes: tuple[str, ...] = ()
    intake_note: str = ''
    settings: list[dict] = []          # UI schema: {id,label,type:text|number|select,options,default,help,min,max,step}
    default_params: dict = {}
    min_baseline_shelves: int = 1
    min_baseline_sessions: int = baseline.MIN_BASELINE_SESSIONS
    synthetic_only: bool = False       # true when the spec says no real data source exists yet
    fixtures: list[dict] = []          # {id,label,note,files:[relative paths under fixtures/]}
    limitations: list[str] = []
    method_html: str = ''
    single_session_per_shelf: bool = True

    # ---- contract
    def all_settings(self) -> list[dict]:
        return list(self.settings) + [THRESHOLD_FIELD]

    def report_settings(self, analysis: dict) -> list[dict]:
        """Settings shown in a report's section 2 (an adapter can leave out ones that did not apply)."""
        return self.settings

    def clean_params(self, raw: dict | None) -> dict:
        defaults = {**self.default_params, 'threshold_sd': THRESHOLD_FIELD['default']}
        p = {**defaults, **{k: v for k, v in (raw or {}).items() if k in defaults}}
        for field in self.all_settings():
            key = field['id']
            if key not in p:
                continue
            if field['type'] == 'number':
                try:
                    p[key] = float(p[key])
                except (TypeError, ValueError) as exc:
                    raise AdapterInputError(f'{field["label"]} must be a number.') from exc
                lo, hi = field.get('min'), field.get('max')
                if (lo is not None and p[key] < lo) or (hi is not None and p[key] > hi):
                    raise AdapterInputError(f'{field["label"]} must be between {lo} and {hi}.')
            elif field['type'] == 'select':
                allowed = [o['value'] for o in field['options']]
                if all(isinstance(x, (int, float)) for x in allowed):
                    try:
                        p[key] = float(p[key])
                        p[key] = int(p[key]) if p[key].is_integer() else p[key]
                    except (TypeError, ValueError):
                        pass
                if p[key] not in allowed:
                    raise AdapterInputError(f'{field["label"]} must be one of: {", ".join(map(str, allowed))}.')
            else:
                p[key] = str(p[key])[:60].strip() or str(self.default_params.get(key, ''))
        return p

    def describe_inputs(self, names: list[str]) -> dict:
        ok = [n for n in names if n.lower().endswith(self.suffixes)]
        if not ok:
            return {'ready': False, 'missing': [self.intake_note or 'a supported input file']}
        return {'ready': True, 'missing': []}

    def inspect(self, folder: Path, names: list[str]) -> dict:
        """Deep validation right after upload or import. Raises AdapterInputError; nothing is marked ready."""
        return self.analyze(folder, names, self.clean_params({}))['source']

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        """-> {source, sessions:[{session_id,date,values,quality,detail}], detail}"""
        raise NotImplementedError

    # ---- report hooks
    def qc_rows(self, analysis: dict) -> list[tuple[str, object]]:
        return []

    def values_html(self, analysis: dict) -> str:
        return ''

    def protocol_label(self, params: dict) -> str:
        return str(params.get('protocol', ''))

    def metrics_for(self, analyses: list[dict]) -> list[MetricConfig]:
        """Metrics present in these analyses. Fixed for most adapters; biomarkers build them from the data."""
        return self.metrics

    def row_extra(self, session: dict, cfg: MetricConfig) -> dict:
        """Extra evidence fields for one (session, metric), for example a lab reference range."""
        return {}

    def trend_metrics(self, metrics: list[MetricConfig]) -> list[str]:
        """Metrics that get a baseline trend chart in comparison reports."""
        return [m.metric_id for m in metrics][:3]

    def catalogue(self) -> dict:
        return {'engine': self.engine_version, 'settings': self.all_settings(), 'accept': ','.join(self.suffixes),
                'intake_note': self.intake_note, 'synthetic_only': self.synthetic_only,
                'reference_footage': bool(getattr(self, 'reference_footage', False)),
                'entry_form': getattr(self, 'entry_form', None), 'entry_keeps_upload': getattr(self, 'entry_keeps_upload', False), 'entry_options': getattr(self, 'entry_options', {}),
                'min_baseline_shelves': self.min_baseline_shelves, 'min_baseline_sessions': self.min_baseline_sessions,
                'fixtures': [{'id': f['id'], 'label': f['label'], 'note': f.get('note', '')} for f in self.fixtures],
                'metrics': [{'id': m.metric_id, 'label': m.label, 'unit': m.unit, 'min_sessions': m.min_sessions,
                             'transform': m.transform, 'threshold_sd': m.threshold_sd} for m in self.metrics]}


FIXTURE_DIR = Path(__file__).with_name('fixtures')


def fixture_files(adapter: Adapter, fixture_id: str) -> list[tuple[str, bytes]]:
    fx = next((f for f in adapter.fixtures if f['id'] == fixture_id), None)
    if fx is None:
        raise AdapterInputError('Unknown fixture for this sub-pipeline.')
    out = []
    for rel in fx['files']:
        path = (FIXTURE_DIR / rel).resolve()
        if not path.is_relative_to(FIXTURE_DIR.resolve()) or not path.is_file():
            raise AdapterInputError('Fixture file is missing from this installation.')
        out.append((path.name, path.read_bytes()))
    return out


# ------------------------------------------------------------------ evidence + report

KIND_BY_METRIC: dict[str, str] = {}


def evidence_rows(adapter: Adapter, report_id: str, comparisons: list[dict], meta: dict) -> list[dict]:
    rows = []
    for i, c in enumerate(comparisons, start=1):
        rows.append({
            'evidence_id': f'{report_id[:8]}-ev{i:03d}', 'report_id': report_id,
            'pipeline_id': adapter.pipeline_id, 'module_id': adapter.module_id, 'metric_id': c['metric_id'],
            'label': c['label'], 'value': c['value'], 'unit': c['unit'], 'baseline': c.get('baseline'),
            'baseline_low': c.get('baseline_low'), 'baseline_high': c.get('baseline_high'), 'baseline_n': c.get('baseline_n'),
            'baseline_version': c.get('baseline_version'), 'baseline_state': c.get('baseline_state'),
            'delta': c.get('delta'), 'delta_pct': c.get('delta_pct'), 'z': c.get('z'), 'flag': c['flag'],
            'threshold_sd': c.get('threshold_sd'), 'quality': c['quality'], 'protocol': meta.get('protocol'),
            'kind': c.get('kind') or KIND_BY_METRIC.get(c['metric_id'], 'measured-derived'),
            'date': c.get('date') or meta.get('measurement_date'), 'session_id': c.get('session_id'),
            'source': meta.get('source_label'), 'synthetic': bool(meta.get('synthetic')), **(c.get('extra') or {})})
    return rows


SYNTHETIC_BANNER = ('<div class="card" style="border-color:#b8860b;background:#2a2410"><strong>SYNTHETIC FIXTURE.</strong> '
                    'The input is a labelled synthetic test fixture, not a measurement of a real athlete. It exists to '
                    'verify parsing, units and calculations. Do not interpret it.</div>')


def render_generic(adapter: Adapter, ctx: dict) -> str:
    """Eight required sections (spec section 09). ctx: report_id, title, team, athlete, athlete_id, revision,
    generated_at, measurement_date, shelf{label,role,files}, provenance, analysis, comparisons, evidence, mode,
    baseline_history [(label, value)], history_metric, synthetic."""
    a = ctx['analysis']
    prov = ctx.get('provenance') or {}
    compared = ctx['mode'] == 'comparison'
    quality = ctx.get('quality')
    flagged = [r for r in ctx['evidence'] if r['flag'] in ('above_personal_range', 'below_personal_range')]
    pname = f'{adapter.pipeline_id} · {adapter.name}'
    body = [f'<div class="eyebrow">Pipeline Atlas · {esc(pname)} · {"Comparison" if compared else "Single dataset"}</div>',
            f'<h1>{esc(ctx["title"])}</h1>',
            f'<p class="note">Report <code>{esc(ctx["report_id"])}</code> · revision {ctx["revision"]} · quality '
            f'<strong>{esc(quality)}</strong></p>']
    if ctx.get('synthetic'):
        note = prov.get('synthetic_note')
        body.append(SYNTHETIC_BANNER if not note else
                    '<div class="card" style="border-color:#b8860b;background:#2a2410"><strong>SYNTHETIC DATA.</strong> '
                    f'{esc(note)}</div>')
    if prov.get('research_only'):
        body.append('<div class="card" style="border-color:#a65365;background:#2a1820"><strong>RESEARCH USE ONLY.</strong> '
                    f'Made from {esc(prov.get("provider_name"))} under the {esc(prov.get("license"))}. '
                    'Do not share this report or its data outside your research team.</div>')
    elif prov.get('dataset') and prov.get('provider', '').startswith('dataset:') and not prov.get('synthetic'):
        body.append(f'<div class="card"><strong>Public dataset.</strong> {esc(prov.get("provider_name"))} '
                    f'({esc(prov.get("version"))}), record {esc(prov.get("record"))}. Real measurements of a study '
                    f'participant, not of your athlete. Licence: {esc(prov.get("license"))}.</div>')
    body.append('<h2>1. Identity and source</h2>')
    body.append(render.kv([('Team', ctx['team']), ('Athlete', ctx['athlete']), ('Athlete ID', ctx['athlete_id']),
                           ('Shelf', ctx['shelf']['label']), ('Role', ctx['shelf']['role']),
                           ('Measurement date', ctx.get('measurement_date') or 'Not recorded'),
                           ('Generated', ctx['generated_at']),
                           ('Source', prov.get('provider_name') or ('Synthetic fixture' if ctx.get('synthetic') else 'Downloads (local file)')),
                           ('Dataset', prov.get('dataset_url') or prov.get('fixture_id') or '-'),
                           ('Record', prov.get('record') or ', '.join(f['name'] for f in ctx['shelf'].get('files') or [])),
                           ('License', prov.get('license') or '-')]))
    body.append('<h2>2. Protocol, parameters and quality control</h2>')
    params = a.get('params') or {}
    pairs = [('Protocol / compatibility key', adapter.protocol_label(params))]
    pairs += [(f['label'], params.get(f['id'])) for f in adapter.report_settings(a) if f['id'] in params and f['id'] != 'protocol']
    pairs += adapter.qc_rows(a)
    pairs.append(('Sessions in this shelf', len(a.get('sessions') or [])))
    body.append(render.kv(pairs))
    body.append('<h2>3. Measured and derived values</h2>')
    body.append(adapter.values_html(a))
    body.append('<h2>4. Baseline and comparison</h2>')
    if not compared:
        body.append('<p><strong>Baseline: Not established.</strong> This is a single-dataset descriptive report; '
                    'no deviation is computed.</p>')
    else:
        building = [c for c in ctx['comparisons'] if c.get('baseline_state') != 'established']
        if building:
            n = max((c.get('baseline_n') or 0) for c in building)
            need = max(adapter_metric(adapter, c['metric_id'], ctx).min_sessions for c in building)
            body.append(f'<p><strong>Baseline: building</strong> for {len(building)} metric(s). {n} valid compatible session(s) '
                        f'available; at least {need} needed. No deviation is computed for those metrics.</p>')
        body.append(render.table(
            ['Date', 'Metric', 'Test', 'Baseline reference', 'Personal range (±SD threshold)', 'n', 'Model', 'Version'],
            [[esc(c.get('date') or ''), esc(c['label']), f'{esc((c.get("extra") or {}).get("censored") or num(c["value"]))} {esc(c["unit"])}', num(c.get('baseline')),
              f'{num(c.get("baseline_low"))} to {num(c.get("baseline_high"))}' if c.get('baseline_low') is not None else '-',
              esc(c.get('baseline_n')), 'ln-mean/SD, back-transformed' if c.get('transform') == 'log' else 'mean/SD (ddof=1)',
              f'<code>{esc(c.get("baseline_version"))}</code>'] for c in ctx['comparisons']]))
        for tr in ctx.get('trends') or []:
            body.append(render.trend_chart(tr))
    if 'cross_refs' in ctx:
        body.append(render.cross_reference_block(ctx['cross_refs']))
    metrics = ctx.get('metrics') or adapter.metrics
    body.append(render.stats_block(threshold_sd=(a.get('params') or {}).get('threshold_sd', 3.0),
                                   min_sessions=max((m.min_sessions for m in metrics), default=baseline.MIN_BASELINE_SESSIONS),
                                   log_metrics=[m.label for m in metrics if m.transform == 'log'],
                                   excluded=ctx.get('excluded'), mode=ctx['mode']))
    body.append('<h2>5. Elevated, reduced and otherwise abnormal metrics</h2>')
    if not compared:
        body.append('<p>None flagged: no baseline, so no deviation can be stated.</p>')
    elif not flagged:
        body.append('<p>No metric is outside the personal range.</p>')
    else:
        body.append(render.table(['Date', 'Metric', 'Direction', 'Value', 'Reference', 'Delta', 'Delta %', 'z'],
                                 [[esc(r.get('date') or ''), esc(r['label']), render.flag_tag(r['flag']),
                                   f'{num(r["value"])} {esc(r["unit"])}', num(r['baseline']), num(r['delta']),
                                   num(r['delta_pct']), num(r['z'])] for r in flagged]))
    other = [r for r in ctx['evidence'] if r['flag'] in ('not_compared_quality', 'no_variance', 'not_available')]
    if compared and other:
        body.append('<p class="note">Not compared: ' + ', '.join(f'{esc(r["label"])} ({esc(render.FLAG_TEXT.get(r["flag"], r["flag"]))})'
                                                            for r in other) + '.</p>')
    body.append('<h2>6. Context and limitations</h2><ul>')
    for line in adapter.limitations + (a.get('notes') or []):
        body.append(f'<li>{esc(line)}</li>')
    body.append('</ul>')
    body.append('<h2>7. Method and artifact provenance</h2>')
    body.append(adapter.method_html + f'<p class="note">Engine {esc(adapter.engine_version)}. Baseline service '
                f'{esc(baseline.METHOD_VERSION)}: sample SD (ddof = 1), test sessions excluded from their own reference, '
                'flags at ±threshold SD (a configurable working hypothesis).</p>')
    files = ctx['shelf'].get('files') or []
    body.append(render.table(['File', 'Bytes', 'SHA-256'],
                             [[esc(x['name']), esc(x['size_bytes']), f'<code>{esc(x["sha256"])}</code>'] for x in files]))
    body.append('<h2>8. Evidence identifiers for AI</h2>')
    body.append(render.evidence_table(ctx['evidence']))
    return render.page(ctx['title'], ''.join(body))


def adapter_metric(adapter: Adapter, metric_id: str, ctx: dict | None = None) -> MetricConfig:
    return next(m for m in ((ctx or {}).get('metrics') or adapter.metrics) if m.metric_id == metric_id)


def finite(v):
    return v if isinstance(v, (int, float)) and math.isfinite(v) else None


def worst_quality(qs: list[str]) -> str:
    order = ['valid', 'limited', 'insufficient']
    qs = [q for q in qs if q in order]
    return max(qs, key=order.index) if qs else 'insufficient'


def check_meta_date(meta: dict) -> None:
    """A declared test_date must be a real ISO date; an unedited template placeholder is refused."""
    import datetime as _dt
    raw = meta.get('test_date')
    if raw is None:
        return
    try:
        _dt.date.fromisoformat(raw)
    except ValueError:
        raise AdapterInputError(f'test_date must be a date like 2026-12-01; the file says {raw[:20]!r}.') from None
