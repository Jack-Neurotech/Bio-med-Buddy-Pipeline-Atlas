"""P04 Endurance and performance / Sprints: sprint time, split times and a side-view sprint video.

Input: one sprint per shelf. The Atlas entry form writes {"atlas_entry": "p04.sprint/1", "date", "distance_m",
"time_s", "splits": [{"distance_m", "time_s"}], "start", "timing", "time_offset_s", "body_mass_kg", "height_m",
"temperature_c", "pressure_torr", "wind_m_s", "video_phase"}. Required with it: one side-view video of the
athlete sprinting (inputs only, no CSV; a pose landmark CSV stands in for the video only for SYNTHETIC athletes). The compatibility key is distance + start + timing (for example
30m_standing_gates): times from different starts or timing systems are never compared.

Methods:
- Sprint time and average speed = distance / time over the declared distance.
- Sprint acceleration profile, simple method of Samozino et al. (Scand J Med Sci Sports 2016;26:648-658) from
  3 or more positions (splits + finish), standing or crouch/block start only:
  x(t) = vmax (t + tau e^(-t/tau)) - vmax tau is fitted to (time, distance) by least squares.
  a(t) = (vmax / tau) e^(-t/tau); horizontal force per kg FH/m = a + Faero/m, with Faero = k (v - wind)^2,
  k = 0.5 rho Af Cd, Cd = 0.9, Af = 0.266 x 0.2025 h^0.725 m^0.425, rho = 1.293 (P / 760) (273 / (273 + T)).
  Air drag needs height and body mass (otherwise it is left out, and the report says so); T and P default to
  20 C and 760 Torr as in the paper. Modelled every 0.1 s: linear FH-v regression gives F0 (N/kg, force axis
  intercept) and V0 (m/s, velocity axis intercept); Pmax = F0 V0 / 4 (W/kg).
  Ratio of forces RF = FH / sqrt(FH^2 + (m g)^2), for t > 0.3 s (Samozino 2016); RFmax = its first value (t = 0.4 s),
  DRF = slope of RF against speed (% per m/s). RF and DRF describe how effectively force is directed
  forward (Morin et al., Med Sci Sports Exerc 2011;43:1680-1688).
  Split times must start at first movement; enter a time offset if your timing starts later (the method's
  authors add the delay between the start of force production and the timer trigger).
- Video (P03 gait engine, MediaPipe Pose 2D), only at 60 frames/s or more: step frequency, ground contact time
  and flight time, trunk lean and knee flexion at contact. Step length = vmax / step frequency, only when the
  clip shows the maximal-velocity phase and vmax comes from the splits.
- Running economy: running economy is the oxygen cost of running at a steady SUBMAXIMAL speed (Barnes & Kilding,
  Sports Med Open 2015;1:8). A maximal sprint has no steady state and relies largely on anaerobic energy, so
  oxygen-cost economy does not apply. The sprint report uses the mechanical-effectiveness measures above
  (RFmax, DRF, step frequency / length, contact time) instead.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from . import gait, render
from .adapter_base import Adapter, AdapterInputError, KIND_BY_METRIC, worst_quality
from .baseline import MetricConfig
from .perf_common import (VIDEO_DEFAULTS, VIDEO_SETTINGS, date as _date, num as _num, probe, read_entry,
                          split_files, truthy, video_analysis)
from .render import esc, num

ENGINE_VERSION = 'atlas-sprint/1.0.0'
MIN_FPS_VIDEO = 60.0
G = 9.81
CD = 0.9
STARTS = ('standing', 'crouch', 'block', 'flying')
TIMINGS = ('gates', 'radar', 'laser', 'video', 'stopwatch')
PHASES = ('acceleration', 'max_velocity')

METRICS = [
    MetricConfig('sprint.time_s', 'Sprint time', 's'),
    MetricConfig('sprint.avg_speed_m_s', 'Average speed', 'm/s'),
    MetricConfig('sprint.vmax_m_s', 'Maximal speed (model)', 'm/s'),
    MetricConfig('sprint.tau_s', 'Acceleration time constant tau', 's'),
    MetricConfig('sprint.f0_n_kg', 'F0, theoretical maximal horizontal force', 'N/kg'),
    MetricConfig('sprint.v0_m_s', 'V0, theoretical maximal speed', 'm/s'),
    MetricConfig('sprint.pmax_w_kg', 'Pmax, maximal horizontal power', 'W/kg'),
    MetricConfig('sprint.rfmax_pct', 'RFmax, maximal ratio of forces', '%'),
    MetricConfig('sprint.drf_pct', 'DRF, decrease in ratio of forces', '% per m/s', pct_meaningful=False),
    MetricConfig('sprint.step_freq_hz', 'Step frequency (video)', 'steps/s'),
    MetricConfig('sprint.step_length_m', 'Step length (video + vmax)', 'm'),
    MetricConfig('sprint.contact_time_ms', 'Ground contact time (video)', 'ms'),
    MetricConfig('sprint.flight_time_ms', 'Flight time (video)', 'ms'),
    MetricConfig('sprint.trunk_lean_deg', 'Trunk forward lean (video)', 'deg', pct_meaningful=False),
    MetricConfig('sprint.knee_flex_contact_deg', 'Knee flexion at contact (video)', 'deg', pct_meaningful=False),
]
KIND_BY_METRIC.update({m.metric_id: 'measured-derived' for m in METRICS})
KIND_BY_METRIC.update({'sprint.time_s': 'measured', 'sprint.vmax_m_s': 'modelled', 'sprint.tau_s': 'modelled',
                       'sprint.f0_n_kg': 'modelled', 'sprint.v0_m_s': 'modelled', 'sprint.pmax_w_kg': 'modelled',
                       'sprint.rfmax_pct': 'modelled', 'sprint.drf_pct': 'modelled'})


def position(t, vmax, tau):
    t = np.asarray(t, float)
    return vmax * (t + tau * np.exp(-t / tau)) - vmax * tau


def air_k(mass, height, temp_c=20.0, p_torr=760.0):
    rho = 1.293 * (p_torr / 760.0) * (273.0 / (273.0 + temp_c))
    af = 0.266 * 0.2025 * height ** 0.725 * mass ** 0.425
    return 0.5 * rho * af * CD


def fit_profile(points, *, mass=None, height=None, temp_c=20.0, p_torr=760.0, wind=0.0, t_end=None):
    """points [(distance_m, time_s)] incl. the finish -> model values. Known-answer tested in test_p04."""
    from scipy.optimize import curve_fit
    d = np.array([p[0] for p in points], float)
    t = np.array([p[1] for p in points], float)
    (vmax, tau), _ = curve_fit(position, t, d, p0=(9.0, 1.0), bounds=([2.0, 0.2], [13.0, 4.0]), maxfev=20000)
    rmse = float(np.sqrt(np.mean((position(t, vmax, tau) - d) ** 2)))
    drag = mass is not None and height is not None
    k_per_kg = air_k(mass, height, temp_c, p_torr) / mass if drag else 0.0
    tt = np.round(np.arange(0.0, (t_end or float(t.max())) + 1e-9, 0.1), 2)
    v = vmax * (1 - np.exp(-tt / tau))
    a = (vmax / tau) * np.exp(-tt / tau)
    fh = a + k_per_kg * (v - wind) ** 2
    slope, icpt = np.polyfit(v, fh, 1)
    f0, v0 = float(icpt), float(-icpt / slope)
    late = tt > 0.3
    rf = 100.0 * fh / np.sqrt(fh ** 2 + G ** 2)
    drf = float(np.polyfit(v[late], rf[late], 1)[0]) if late.sum() >= 3 else None
    return {'vmax': float(vmax), 'tau': float(tau), 'f0': f0, 'v0': v0, 'pmax': f0 * v0 / 4.0,
            'rfmax': float(rf[late][0]) if late.any() else None, 'drf': drf, 'rmse_m': rmse, 'drag': drag,
            'curve': [(round(float(x), 2), round(float(y), 3)) for x, y in zip(tt, v)],
            'fv': [(round(float(x), 3), round(float(y), 3)) for x, y in zip(v, fh)]}


def clean_entry(e: dict) -> dict:
    out = {'date': _date(e.get('date')),
           'distance_m': _num(e.get('distance_m'), 'Sprint distance (m)', 5, 400, required=True),
           'time_s': _num(e.get('time_s'), 'Sprint time (s)', 0.5, 60, required=True),
           'start': str(e.get('start') or 'standing').strip().lower(),
           'timing': str(e.get('timing') or 'gates').strip().lower(),
           'time_offset_s': _num(e.get('time_offset_s'), 'Time offset (s)', 0, 1.5) or 0.0,
           'body_mass_kg': _num(e.get('body_mass_kg'), 'Body mass (kg)', 30, 200),
           'height_m': _num(e.get('height_m'), 'Height (m)', 1.2, 2.3),
           'temperature_c': _num(e.get('temperature_c'), 'Air temperature (C)', -20, 50),
           'pressure_torr': _num(e.get('pressure_torr'), 'Air pressure (Torr)', 500, 800),
           'wind_m_s': _num(e.get('wind_m_s'), 'Wind (m/s, head wind negative)', -10, 10) or 0.0,
           'video_phase': str(e.get('video_phase') or 'max_velocity').strip().lower()}
    if out['start'] not in STARTS:
        raise AdapterInputError(f'Start must be one of {", ".join(STARTS)}.')
    if out['timing'] not in TIMINGS:
        raise AdapterInputError(f'Timing must be one of {", ".join(TIMINGS)}.')
    if out['video_phase'] not in PHASES:
        raise AdapterInputError(f'Video phase must be one of {", ".join(PHASES)}.')
    if out['distance_m'] / out['time_s'] > 12.5:
        raise AdapterInputError(f'{out["distance_m"]:g} m in {out["time_s"]:g} s is faster than the world record pace. Check the entry.')
    splits = []
    for i, s in enumerate(e.get('splits') or [], start=1):
        if not isinstance(s, dict):
            raise AdapterInputError(f'Split {i} needs distance_m and time_s.')
        dd = _num(s.get('distance_m'), f'Split {i} distance (m)', 1, out['distance_m'], required=True)
        tt = _num(s.get('time_s'), f'Split {i} time (s)', 0.1, out['time_s'], required=True)
        if dd < out['distance_m']:
            splits.append((dd, tt))
    splits.sort()
    if any(b[1] <= a[1] for a, b in zip(splits, splits[1:])) or (splits and splits[-1][1] >= out['time_s']):
        raise AdapterInputError('Split times must increase with distance and be shorter than the finish time.')
    out['splits'] = splits
    return out


def analyse_entry(e: dict) -> dict:
    vals = {m.metric_id: None for m in METRICS}
    vals['sprint.time_s'] = e['time_s']
    vals['sprint.avg_speed_m_s'] = e['distance_m'] / e['time_s']
    notes, model, quality = [], None, 'valid'
    pts = [(d, t + e['time_offset_s']) for d, t in e['splits']] + [(e['distance_m'], e['time_s'] + e['time_offset_s'])]
    if e['start'] == 'flying':
        notes.append('Flying start: the acceleration profile (vmax, tau, F0, V0, Pmax, RF, DRF) needs a start from rest; '
                     'it is not computed.')
    elif len(pts) < 3:
        notes.append(f'{len(pts)} timed position(s): the acceleration profile needs at least 3 (two splits and the finish).')
    else:
        model = fit_profile(pts, mass=e['body_mass_kg'], height=e['height_m'], temp_c=e['temperature_c'] or 20.0,
                            p_torr=e['pressure_torr'] or 760.0, wind=e['wind_m_s'], t_end=pts[-1][1])
        vals.update({'sprint.vmax_m_s': model['vmax'], 'sprint.tau_s': model['tau'], 'sprint.f0_n_kg': model['f0'],
                     'sprint.v0_m_s': model['v0'], 'sprint.pmax_w_kg': model['pmax'], 'sprint.rfmax_pct': model['rfmax'],
                     'sprint.drf_pct': model['drf']})
        if not model['drag']:
            notes.append('No height or body mass: air resistance is left out of the force values (F0, Pmax, RF are slightly lower).')
        if e['distance_m'] < 30:
            quality = 'limited'
            notes.append(f'{e["distance_m"]:g} m sprint: maximal speed is usually not reached before 30-40 m, so vmax, V0 and '
                         'DRF are extrapolated. Sprint 30 m or more for a full profile.')
        if model['rmse_m'] > 0.3:
            quality = 'limited'
            notes.append(f'The model fits the timed positions loosely (RMSE {model["rmse_m"]:.2f} m): check the split times.')
        if not e['time_offset_s'] and e['timing'] in ('gates', 'laser'):
            notes.append('No time offset entered: if the first gate starts the clock after the first movement, the model '
                         'overestimates acceleration. Enter the offset your setup uses, and keep it the same every session.')
    if e['timing'] == 'stopwatch':
        quality = 'limited'
        notes.append('Hand timing (stopwatch): reaction time of the timer adds error of the order of a tenth of a second. '
                     'Use gates, radar, laser or video for comparisons.')
    return {'values': vals, 'quality': quality, 'notes': notes, 'model': model, 'points': pts}


class SprintAdapter(Adapter):
    pipeline_id, module_id, name = 'P04', 'sprint', 'Sprints'
    engine_version = ENGINE_VERSION
    metrics = METRICS
    suffixes = ('.json', '.csv', '.txt') + gait.VIDEO_SUFFIXES   # .csv/.txt only as a pose landmark file (synthetic / import)
    max_upload_mb = 200
    one_test_per_protocol = True   # athlete run: one comparison per exercise / event / session type
    entry_form = 'sprint'
    entry_options = {'starts': list(STARTS), 'timings': list(TIMINGS), 'phases': list(PHASES)}
    intake_note = ('Use "+ Enter baseline session" or "+ Enter testing session": type the distance and time and attach a '
                   'side-view video of the athlete sprinting (60 frames/s or more).')
    settings = [{'id': 'protocol', 'label': 'Sprint protocol (distance_start_timing)', 'type': 'text', 'default': '30m_standing_gates',
                 'help': 'Only sprints with the same distance, start and timing are compared. The entry form builds it.'}] + VIDEO_SETTINGS
    default_params = {'protocol': '30m_standing_gates', **VIDEO_DEFAULTS}
    limitations = [
        'The acceleration profile is a model fitted to a few timed positions. It depends on where timing starts; '
        'keep the start, the timing system and the time offset identical across sessions.',
        'F0 from a normal sprint is a model intercept, not a measured force; ratio-of-force values from the simple '
        'method are not directly comparable with force-platform values.',
        'Video values are 2D, from one side camera, without calibration. At 60 frames/s one frame is 17 ms, so a '
        'contact time of about 100 ms is only accurate to roughly 15-20 %; film at 120-240 frames/s when you can.',
        'Running economy (oxygen cost at a steady submaximal speed) does not apply to maximal sprints; see section 3.',
        'Sprint values describe performance; they do not diagnose or predict injury.',
    ]
    method_html = '<p class="note">' + esc(__doc__.split('Methods:')[1].strip()).replace('\n', '<br>') + '</p>'

    def report_settings(self, a):
        return self.settings if (a.get('source') or {}).get('video_file') else self.settings[:1]

    def trend_metrics(self, metrics):
        return ['sprint.time_s', 'sprint.vmax_m_s', 'sprint.f0_n_kg', 'sprint.step_freq_hz']

    def title_tag(self, params):
        return str(params.get('protocol', '')).replace('_', ' ')

    def describe_inputs(self, names):
        low = [n.lower() for n in names]
        missing = []
        if not any(n.endswith('.json') for n in low):
            missing.append('the sprint entry (distance and time, typed in the form)')
        if not any(n.endswith(gait.VIDEO_SUFFIXES + ('.csv', '.txt')) for n in low):
            missing.append('the video of the athlete running (side view)')
        return {'ready': not missing, 'missing': missing}

    def inspect(self, folder, names):
        entry, vid = split_files(folder, names)
        if not entry:
            raise AdapterInputError('Add the sprint entry (distance and time) first.')
        src = self._entries(folder, entry)[1]
        if vid:
            src['video_check'] = probe(folder, vid)
        return src

    def _entries(self, folder, entry):
        doc, fmeta = read_entry(folder / entry, 'sprint')
        raw = [doc]
        es = [clean_entry(r) for r in raw]
        return es, {'form': fmeta['form'], 'file': entry, 'synthetic': fmeta['synthetic'] or any(truthy(r.get('synthetic')) for r in raw)}

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        entry, vid = split_files(folder, names)
        if not entry:
            raise AdapterInputError(self.intake_note)
        if not vid:
            raise AdapterInputError('This sprint has no video. ' + self.intake_note)
        es, src = self._entries(folder, entry)
        sessions, notes, video = [], [], None
        for k, e in enumerate(es, start=1):
            r = analyse_entry(e)
            q = r['quality']
            if vid:
                video = video_analysis(folder, vid, params)
                q = worst_quality([q, self._video_values(video, e, r)])
            sessions.append({'session_id': f'{entry}#{e["date"] or k}', 'date': e['date'], 'quality': q, 'values': r['values'],
                             'detail': {'entry': e, 'model': r['model'], 'points': r['points']}})
            notes += [n for n in r['notes'] if n not in notes]
        if video:
            notes += video['notes_out']
        src.update(video_file=vid, video=(video or {}).get('video'), video_fps=(video or {}).get('fps'),
                   synthetic=src['synthetic'] or truthy(((video or {}).get('meta') or {}).get('synthetic')))
        return {'engine_version': ENGINE_VERSION, 'params': params, 'sessions': sessions, 'source': src,
                'detail': {'video': {k: v for k, v in (video or {}).items() if k in ('ok', 'error', 'fps', 'form', 'quality')},
                           'video_detail': (video or {}).get('detail')}, 'notes': notes}

    @staticmethod
    def _video_values(video, e, r):
        """Adds sprint video values to r['values']; returns the video quality. Sets video['notes_out']."""
        notes = []
        video['notes_out'] = notes
        if not video['ok']:
            notes.append(f'Video not analysed: {video["error"]} The typed times are still compared.')
            return 'valid'
        if video['fps'] < MIN_FPS_VIDEO:
            notes.append(f'Video at {video["fps"]:g} frames/s: sprint step frequency, step length and contact time need at '
                         f'least {MIN_FPS_VIDEO:g} frames/s, so no video values are reported (the typed times are still compared). '
                         'Film in 120 or 240 fps slow-motion mode.')
            return 'valid'
        if not video['tracking_ok']:
            notes.append('Video values are not used because the tracking is not reliable enough (see the video notes). '
                         'The typed times are still compared.')
            notes += [f'Video: {n}' for n in video['notes']]
            return 'valid'
        v, out = video['values'], r['values']
        cad = v.get('gait.cadence_spm.pose2d')
        ct = v.get('gait.contact_time_ms.pose2d')
        if cad:
            out['sprint.step_freq_hz'] = cad / 60.0
            if ct:
                out['sprint.flight_time_ms'] = 60000.0 / cad - ct
            vmax = (r['model'] or {}).get('vmax')
            if e['video_phase'] == 'max_velocity' and vmax:
                out['sprint.step_length_m'] = vmax / out['sprint.step_freq_hz']
            elif e['video_phase'] != 'max_velocity':
                notes.append('The clip shows the acceleration phase: step length is not computed (speed in the clip unknown).')
            else:
                notes.append('No maximal speed from split times: step length is not computed.')
        out['sprint.contact_time_ms'] = ct
        out['sprint.trunk_lean_deg'] = v.get('gait.trunk_lean_deg.pose2d')
        out['sprint.knee_flex_contact_deg'] = v.get('gait.knee_flex_contact_deg.pose2d')
        q = 'valid'   # tracking checked above; frame-rate limits are stated in the notes
        if video['fps'] < 100:
            notes.append(f'Video at {video["fps"]:g} frames/s: contact and flight times are coarse (one frame = '
                         f'{1000 / video["fps"]:.0f} ms). 120-240 frames/s is better for sprints.')
        notes += [f'Video: {n}' for n in video['notes']]
        return q

    def qc_rows(self, a):
        s = a['source']
        e = a['sessions'][0]['detail']['entry']
        m = a['sessions'][0]['detail']['model']
        rows = [('File', s['file']), ('Input form', s['form']), ('Synthetic', 'yes' if s.get('synthetic') else 'no'),
                ('Distance', f'{num(e["distance_m"])} m'), ('Start', e['start']), ('Timing', e['timing']),
                ('Time offset added', f'{num(e["time_offset_s"])} s'),
                ('Body mass / height', f'{num(e["body_mass_kg"])} kg / {num(e["height_m"])} m'),
                ('Air', f'{num(e["temperature_c"] or 20)} C, {num(e["pressure_torr"] or 760)} Torr, wind {num(e["wind_m_s"])} m/s'
                        + ('' if e['temperature_c'] and e['pressure_torr'] else ' (defaults of the method where not entered)')),
                ('Timed positions', len(a['sessions'][0]['detail']['points']))]
        if m:
            rows += [('Model fit RMSE', f'{num(m["rmse_m"])} m'), ('Air resistance', 'included' if m['drag'] else 'left out (no height or body mass)')]
        if s.get('video_file'):
            v = s.get('video')
            rows += [('Video file', s['video_file']), ('Video frame rate', f'{num(s.get("video_fps"))} frames/s'),
                     ('Video phase (declared)', e['video_phase'])]
            if v:
                rows.append(('Video', f'{v["width"]} x {v["height"]} px, {num(v["duration_s"])} s, pose model {v["model"]}'))
        return rows

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            d = sess['detail']
            e, m = d['entry'], d['model']
            out.append(f'<h3>{esc(sess.get("date") or "Undated")} · {num(e["distance_m"])} m, {esc(e["start"])} start, {esc(e["timing"])}</h3>')
            out.append(render.table(['Position (m)', 'Time used (s)', 'Model time (s)' if m else ''],
                                    [[num(p[0]), num(p[1]), num(_model_time(p[0], m)) if m else ''] for p in d['points']]))
            out.append(render.table(['Value', 'Result'], [[esc(x.label), f'{num(sess["values"].get(x.metric_id))} {esc(x.unit)}']
                                                          for x in METRICS if sess['values'].get(x.metric_id) is not None]))
            if m:
                out.append(render.line_svg(m['curve'], title='Modelled speed during the sprint', x_label='Time (s)',
                                           y_label='Speed (m/s)', markers=[]))
                out.append(render.line_svg(m['fv'], title='Horizontal force-velocity profile (per kg)', x_label='Speed (m/s)',
                                           y_label='Horizontal force (N/kg)', markers=[(0.0, m['f0']), (m['v0'], 0.0)]))
                out.append(f'<p class="note">Red dots: F0 {num(m["f0"])} N/kg on the force axis and V0 {num(m["v0"])} m/s on the speed axis '
                           f'(linear extrapolation of the modelled points). Pmax = F0 x V0 / 4 = {num(m["pmax"])} W/kg.</p>')
        out.append('<div class="card"><strong>Running economy and sprints.</strong> Running economy is the oxygen cost of '
                   'running at a steady submaximal speed (Barnes &amp; Kilding, Sports Med Open 2015). A maximal sprint has '
                   'no steady state and relies mostly on anaerobic energy, so oxygen-cost economy cannot be measured here. '
                   'This report shows how effectively the athlete turns force into forward speed instead: RFmax and DRF '
                   '(Morin et al. 2011), step frequency and length, and contact time.</div>')
        return ''.join(out)


def _model_time(dist, m):
    from scipy.optimize import brentq
    try:
        return brentq(lambda t: float(position(t, m['vmax'], m['tau'])) - dist, 1e-6, 120)
    except ValueError:
        return None


ADAPTER = SprintAdapter()
