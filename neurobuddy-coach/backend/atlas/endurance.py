"""P04 Endurance and performance / Endurance: distance and time (speed) of a run, optional heart rate, optional
oxygen uptake from a gas analyser, and a side-view video of the athlete running.

Input: one run per shelf. The Atlas entry form writes {"atlas_entry": "p04.endurance/1", "date", "distance_m",
"duration_s", "avg_hr_bpm", "body_mass_kg", "effort", "surface", "elevation_gain_m", "steady_vo2_ml_kg_min",
"rer", "video_speed_kmh"}. Required with it: one side-view video of the athlete running (inputs only, no CSV;
a pose landmark CSV stands in for the video only for SYNTHETIC athletes). The compatibility key is the session type (for example
steady_run_road or treadmill_12kmh): only like runs are compared.

Methods:
- Average speed = distance / time (km/h); pace = time per km (s/km).
- Running economy (RE), only when a gas analyser measured steady-state oxygen uptake at a constant submaximal
  speed: oxygen cost = VO2 (ml/kg/min) / speed (m/min) x 1000 = ml O2 per kg per km. RE is the steady-state
  VO2 at a submaximal speed, measured below the lactate threshold with RER below 1.0 (Barnes & Kilding, Sports
  Med Open 2015;1:8). Lower is more economical. Typical day-to-day variation 1.3-5 %.
- Without oxygen uptake, true running economy cannot be measured. Atlas then shows a heart-rate PROXY:
  metres per heartbeat = speed (m/min) / mean heart rate (bpm). Running faster at the same heart rate on a
  comparable run suggests better fitness or economy, but heart rate also changes with heat, hydration, fatigue,
  terrain and caffeine (Vesterinen et al., J Strength Cond Res 2014;28:902-908, used the heart-rate/speed
  relationship of constant-speed runs to monitor training adaptation). It is not running economy.
- Race-time equivalent (Riegel, Am Sci 1981;69:285-290): T10k = T x (10 000 / D)^1.06, only for race or
  time-trial efforts of 1.5 to 42.2 km, so a 5 km race and a 10 km race can be put on one scale.
- Video (P03 gait engine, MediaPipe Pose 2D): cadence, ground contact time and duty factor (50 frames/s or
  more), vertical oscillation of the pelvis (% leg length), trunk lean and peak knee flexion in contact. Step length =
  speed / cadence, using the speed while filmed (or the run's average speed, said so in the report). These
  technique indicators are the ones linked with running economy in 97 trained runners (Folland et al., Med Sci
  Sports Exerc 2017): less vertical oscillation, a more extended knee in contact and a higher step rate went
  with lower energy cost; still, no single technique is economical for everyone (Moore, Sports Med 2016).
"""
from __future__ import annotations

from pathlib import Path

from . import gait, render
from .adapter_base import Adapter, AdapterInputError, KIND_BY_METRIC, worst_quality
from .baseline import MetricConfig
from .perf_common import (VIDEO_DEFAULTS, VIDEO_SETTINGS, date as _date, num as _num, probe, read_entry,
                          split_files, truthy, video_analysis)
from .render import esc, num

ENGINE_VERSION = 'atlas-endurance/1.0.0'
EFFORTS = ('easy', 'steady', 'tempo', 'intervals', 'time_trial', 'race')
SURFACES = ('road', 'track', 'treadmill', 'trail', 'grass')
RIEGEL_EXP = 1.06

METRICS = [
    MetricConfig('endurance.speed_kmh', 'Average speed', 'km/h'),
    MetricConfig('endurance.pace_s_km', 'Average pace', 's/km'),
    MetricConfig('endurance.m_per_beat', 'Metres per heartbeat (heart-rate proxy, not running economy)', 'm/beat'),
    MetricConfig('endurance.o2_cost_ml_kg_km', 'Running economy, oxygen cost', 'ml O2/kg/km'),
    MetricConfig('endurance.riegel_10k_s', 'Riegel 10 km equivalent time', 's'),
    MetricConfig('endurance.cadence_spm', 'Cadence (video)', 'steps/min'),
    MetricConfig('endurance.step_length_m', 'Step length (video + speed)', 'm'),
    MetricConfig('endurance.contact_time_ms', 'Ground contact time (video)', 'ms'),
    MetricConfig('endurance.duty_factor_pct', 'Duty factor (video)', '%'),
    MetricConfig('endurance.vertical_osc_pct_leg', 'Vertical oscillation of the pelvis (video)', '% leg length'),
    MetricConfig('endurance.trunk_lean_deg', 'Trunk forward lean (video)', 'deg', pct_meaningful=False),
    MetricConfig('endurance.knee_flex_peak_deg', 'Peak knee flexion in contact (video)', 'deg', pct_meaningful=False),
]
KIND_BY_METRIC.update({m.metric_id: 'measured-derived' for m in METRICS})
KIND_BY_METRIC.update({'endurance.m_per_beat': 'proxy', 'endurance.riegel_10k_s': 'modelled'})
VIDEO_MAP = {'endurance.cadence_spm': 'gait.cadence_spm.pose2d', 'endurance.contact_time_ms': 'gait.contact_time_ms.pose2d',
             'endurance.duty_factor_pct': 'gait.duty_factor_pct.pose2d',
             'endurance.vertical_osc_pct_leg': 'gait.vertical_osc_pct_leg.pose2d',
             'endurance.trunk_lean_deg': 'gait.trunk_lean_deg.pose2d',
             'endurance.knee_flex_peak_deg': 'gait.knee_flex_peak_deg.pose2d'}
# what the research says about each technique indicator and running economy (shown next to the values)
ECONOMY_LINK = {   # Folland et al. 2017 (97 trained runners) and Moore 2016 review; same wording as the P03 reference
    'endurance.vertical_osc_pct_leg': 'Less vertical oscillation was the strongest technique predictor of lower energy cost (Folland 2017).',
    'endurance.knee_flex_peak_deg': 'A more extended knee during contact went with lower energy cost (Folland 2017).',
    'endurance.contact_time_ms': 'Shorter contact went with faster times but not with energy cost; across studies the link is equivocal (Folland 2017, Moore 2016).',
    'endurance.duty_factor_pct': 'A lower duty factor went with faster times, not with energy cost (Folland 2017).',
    'endurance.cadence_spm': 'A higher step rate went with lower energy cost (Folland 2017); trained runners self-select within about 3 % of their most economical rate (Moore 2016).',
    'endurance.trunk_lean_deg': 'A more upright trunk went with faster times; other studies disagree (Folland 2017, Moore 2016).',
}


def riegel(time_s, dist_m, target_m=10000.0):
    return time_s * (target_m / dist_m) ** RIEGEL_EXP


def clean_entry(e: dict) -> dict:
    out = {'date': _date(e.get('date')),
           'distance_m': _num(e.get('distance_m'), 'Distance (m)', 100, 300000, required=True),
           'duration_s': _num(e.get('duration_s'), 'Duration (s)', 20, 172800, required=True),
           'avg_hr_bpm': _num(e.get('avg_hr_bpm'), 'Mean heart rate (bpm)', 60, 225),
           'body_mass_kg': _num(e.get('body_mass_kg'), 'Body mass (kg)', 30, 200),
           'elevation_gain_m': _num(e.get('elevation_gain_m'), 'Elevation gain (m)', 0, 10000),
           'steady_vo2_ml_kg_min': _num(e.get('steady_vo2_ml_kg_min'), 'Steady-state VO2 (ml/kg/min)', 10, 90),
           'rer': _num(e.get('rer'), 'RER', 0.6, 1.4),
           'video_speed_kmh': _num(e.get('video_speed_kmh'), 'Speed while filmed (km/h)', 3, 40),
           'effort': str(e.get('effort') or 'steady').strip().lower(),
           'surface': str(e.get('surface') or 'road').strip().lower()}
    if out['effort'] not in EFFORTS:
        raise AdapterInputError(f'Effort must be one of {", ".join(EFFORTS)}.')
    if out['surface'] not in SURFACES:
        raise AdapterInputError(f'Surface must be one of {", ".join(SURFACES)}.')
    kmh = out['distance_m'] / out['duration_s'] * 3.6
    if not 3.0 <= kmh <= 30.0:
        raise AdapterInputError(f'{out["distance_m"]:g} m in {out["duration_s"]:g} s is {kmh:.1f} km/h, outside 3-30 km/h. '
                                'Check distance (metres) and duration (seconds).')
    return out


def analyse_entry(e: dict) -> dict:
    vals = {m.metric_id: None for m in METRICS}
    notes, quality = [], 'valid'
    speed = e['distance_m'] / e['duration_s']                  # m/s
    vals['endurance.speed_kmh'] = speed * 3.6
    vals['endurance.pace_s_km'] = 1000.0 / speed
    if e['avg_hr_bpm']:
        vals['endurance.m_per_beat'] = speed * 60.0 / e['avg_hr_bpm']
        if e['effort'] in ('intervals', 'race', 'time_trial'):
            notes.append(f'Metres per heartbeat on a {e["effort"].replace("_", " ")} effort: heart rate lags behind pace changes, '
                         'so this proxy is most comparable on steady runs.')
    else:
        notes.append('No mean heart rate: the heart-rate proxy (metres per heartbeat) is not computed.')
    if e['steady_vo2_ml_kg_min'] is not None:
        if e['effort'] in ('race', 'time_trial', 'intervals'):
            notes.append('Oxygen uptake was entered for a race, time-trial or interval effort: running economy needs a steady '
                         'submaximal speed, so the oxygen cost is not computed.')
        elif e['rer'] is not None and e['rer'] >= 1.0:
            notes.append(f'RER {e["rer"]:g} (1.0 or more): not a steady submaximal state, so the oxygen cost is not computed.')
        else:
            vals['endurance.o2_cost_ml_kg_km'] = e['steady_vo2_ml_kg_min'] / (speed * 60.0) * 1000.0
            if e['rer'] is None:
                notes.append('No RER entered: steady state is assumed for the oxygen cost.')
    else:
        notes.append('No oxygen uptake (gas analyser): true running economy cannot be measured; only the heart-rate proxy and '
                     'the technique indicators are shown.')
    if e['effort'] in ('race', 'time_trial') and 1500 <= e['distance_m'] <= 42195:
        vals['endurance.riegel_10k_s'] = riegel(e['duration_s'], e['distance_m'])
    if e['elevation_gain_m'] and e['elevation_gain_m'] / e['distance_m'] > 0.01:
        quality = 'limited'
        notes.append(f'{e["elevation_gain_m"]:g} m of climbing (more than 1 % of the distance): hills slow the pace and raise heart '
                     'rate, so speed and the heart-rate proxy are not comparable with flat runs.')
    return {'values': vals, 'quality': quality, 'notes': notes, 'speed_m_s': speed}


class EnduranceAdapter(Adapter):
    pipeline_id, module_id, name = 'P04', 'endurance', 'Endurance'
    engine_version = ENGINE_VERSION
    metrics = METRICS
    suffixes = ('.json', '.csv', '.txt') + gait.VIDEO_SUFFIXES   # .csv/.txt only as a pose landmark file (synthetic / import)
    max_upload_mb = 200
    one_test_per_protocol = True   # athlete run: one comparison per exercise / event / session type
    entry_form = 'endurance'
    entry_options = {'efforts': list(EFFORTS), 'surfaces': list(SURFACES)}
    intake_note = ('Use "+ Enter baseline session" or "+ Enter testing session": type the distance and time and attach a '
                   'side-view video of the athlete running (heart rate and oxygen uptake optional).')
    settings = [{'id': 'protocol', 'label': 'Session type (compatibility key)', 'type': 'text', 'default': 'steady_run_road',
                 'help': 'Only runs of the same type are compared (effort and surface, e.g. steady_run_road, race_5k).'}] + VIDEO_SETTINGS
    default_params = {'protocol': 'steady_run_road', **VIDEO_DEFAULTS}
    limitations = [
        'Running economy needs oxygen uptake measured by a gas analyser at a steady submaximal speed. Without it, '
        'Atlas reports a heart-rate proxy (metres per heartbeat), which also moves with heat, fatigue, hydration and terrain.',
        'Distance, time and heart rate are what the coach entered (from a watch, track or treadmill); GPS distance can '
        'be off by a few per cent.',
        'The Riegel equivalent is a population rule of thumb (exponent 1.06), not a prediction for this athlete.',
        'Video values are 2D, from one side camera; film every session the same way (camera still, at hip height, same speed).',
        'This report describes performance. It does not prescribe training and is not a medical assessment.',
    ]
    method_html = '<p class="note">' + esc(__doc__.split('Methods:')[1].strip()).replace('\n', '<br>') + '</p>'

    def report_settings(self, a):
        return self.settings if (a.get('source') or {}).get('video_file') else self.settings[:1]

    def trend_metrics(self, metrics):
        return ['endurance.speed_kmh', 'endurance.m_per_beat', 'endurance.o2_cost_ml_kg_km', 'endurance.cadence_spm']

    def title_tag(self, params):
        return str(params.get('protocol', '')).replace('_', ' ')

    def describe_inputs(self, names):
        low = [n.lower() for n in names]
        missing = []
        if not any(n.endswith('.json') for n in low):
            missing.append('the run entry (distance and time, typed in the form)')
        if not any(n.endswith(gait.VIDEO_SUFFIXES + ('.csv', '.txt')) for n in low):
            missing.append('the video of the athlete running (side view)')
        return {'ready': not missing, 'missing': missing}

    def _entries(self, folder, entry):
        doc, fmeta = read_entry(folder / entry, 'endurance')
        raw = [doc]
        return [clean_entry(r) for r in raw], {'form': fmeta['form'], 'file': entry,
                                               'synthetic': fmeta['synthetic'] or any(truthy(r.get('synthetic')) for r in raw)}

    def inspect(self, folder, names):
        entry, vid = split_files(folder, names)
        if not entry:
            raise AdapterInputError('Add the run entry (distance and time) first.')
        src = self._entries(folder, entry)[1]
        if vid:
            src['video_check'] = probe(folder, vid)
        return src

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        entry, vid = split_files(folder, names)
        if not entry:
            raise AdapterInputError(self.intake_note)
        if not vid:
            raise AdapterInputError('This run has no video. ' + self.intake_note)
        es, src = self._entries(folder, entry)
        sessions, notes, video = [], [], None
        for k, e in enumerate(es, start=1):
            r = analyse_entry(e)
            q = r['quality']
            vnotes = []
            if vid:
                video = video_analysis(folder, vid, params)
                q = worst_quality([q, self._video_values(video, e, r, vnotes)])
            sessions.append({'session_id': f'{entry}#{e["date"] or k}', 'date': e['date'], 'quality': q, 'values': r['values'],
                             'detail': {'entry': e, 'speed_m_s': r['speed_m_s']}})
            notes += [n for n in r['notes'] + vnotes if n not in notes]
        src.update(video_file=vid, video=(video or {}).get('video'), video_fps=(video or {}).get('fps'),
                   synthetic=src['synthetic'] or truthy(((video or {}).get('meta') or {}).get('synthetic')))
        return {'engine_version': ENGINE_VERSION, 'params': params, 'sessions': sessions, 'source': src,
                'detail': {'video': {k: v for k, v in (video or {}).items() if k in ('ok', 'error', 'fps', 'form', 'quality')}},
                'notes': notes}

    @staticmethod
    def _video_values(video, e, r, notes):
        if not video['ok']:
            notes.append(f'Video not analysed: {video["error"]} Distance and time are still compared.')
            return 'valid'
        if not video['tracking_ok']:
            notes.append('Video values are not used because the tracking is not reliable enough (see the video notes). '
                         'Distance and time are still compared.')
            notes += [f'Video: {n}' for n in video['notes']]
            return 'valid'
        out = r['values']
        for mid, gid in VIDEO_MAP.items():
            out[mid] = video['values'].get(gid)
        cad = out['endurance.cadence_spm']
        vs = e['video_speed_kmh'] or _num((video.get('meta') or {}).get('speed_kmh'), 'speed_kmh', 3, 40)
        if cad:
            if vs:
                out['endurance.step_length_m'] = vs / 3.6 * 60.0 / cad
            else:
                out['endurance.step_length_m'] = r['speed_m_s'] * 60.0 / cad
                notes.append('Step length uses the run\'s average speed (no speed while filmed was entered); enter the speed '
                             'during the clip for a better value.')
        notes += [f'Video: {n}' for n in video['notes']]
        return 'valid'   # a low frame rate only removes contact time and duty factor (said in the notes)

    def qc_rows(self, a):
        s = a['source']
        e = a['sessions'][0]['detail']['entry']
        rows = [('File', s['file']), ('Input form', s['form']), ('Synthetic', 'yes' if s.get('synthetic') else 'no'),
                ('Effort', e['effort']), ('Surface', e['surface']),
                ('Elevation gain', f'{num(e["elevation_gain_m"])} m' if e['elevation_gain_m'] is not None else 'not entered'),
                ('Body mass', f'{num(e["body_mass_kg"])} kg' if e['body_mass_kg'] else 'not entered'),
                ('Oxygen uptake source', 'gas analyser value entered' if e['steady_vo2_ml_kg_min'] else 'none (economy not measurable)')]
        if s.get('video_file'):
            v = s.get('video')
            rows += [('Video file', s['video_file']), ('Video frame rate', f'{num(s.get("video_fps"))} frames/s'),
                     ('Speed while filmed', f'{num(e["video_speed_kmh"])} km/h' if e['video_speed_kmh'] else 'not entered')]
            if v:
                rows.append(('Video', f'{v["width"]} x {v["height"]} px, {num(v["duration_s"])} s, pose model {v["model"]}'))
        return rows

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            e = sess['detail']['entry']
            h, mnt = divmod(int(round(e['duration_s'])), 3600)
            out.append(f'<h3>{esc(sess.get("date") or "Undated")} · {num(e["distance_m"] / 1000)} km in '
                       f'{h:d}:{mnt // 60:02d}:{mnt % 60:02d} · {esc(e["effort"].replace("_", " "))}, {esc(e["surface"])}</h3>')
            out.append(render.table(['Value', 'Result', 'What the research says'],
                                    [[esc(m.label), f'{num(sess["values"].get(m.metric_id))} {esc(m.unit)}' + _clock(m, sess),
                                      esc(ECONOMY_LINK.get(m.metric_id, ''))]
                                     for m in METRICS if sess['values'].get(m.metric_id) is not None]))
        has_o2 = any(s['values'].get('endurance.o2_cost_ml_kg_km') is not None for s in a['sessions'])
        out.append('<div class="card"><strong>Running economy.</strong> '
                   + ('Measured: the oxygen cost above comes from steady-state oxygen uptake at a submaximal speed (lower is '
                      'more economical; Barnes &amp; Kilding 2015).' if has_o2 else
                      'Not measured: running economy is the oxygen cost of running at a steady submaximal speed and needs a '
                      'gas analyser (Barnes &amp; Kilding 2015). Shown instead: metres per heartbeat, a heart-rate PROXY that '
                      'also moves with heat, fatigue and terrain, and video technique indicators linked with economy in '
                      'trained runners (Folland et al. 2017).') + '</div>')
        return ''.join(out)


def _clock(m, sess):
    v = sess['values'].get(m.metric_id)
    if m.metric_id in ('endurance.pace_s_km', 'endurance.riegel_10k_s') and v:
        h, r = divmod(int(round(v)), 3600)
        return f' ({h}:{r // 60:02d}:{r % 60:02d})' if h else f' ({r // 60}:{r % 60:02d})'
    return ''


ADAPTER = EnduranceAdapter()
