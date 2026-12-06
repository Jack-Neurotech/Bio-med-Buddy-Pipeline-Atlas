"""P11 Competition: athletic comparison per sport and event, with an optional video of the movement
(owner request 2026-12-06 00:35Z).

Each baseline or testing session is one performance in one sport and event: a time over a distance (running,
cycling, swimming, rowing) or a weight lifted (weightlifting / strength). The protocol key is the sport plus the
event, so a 5000 m run is only compared with other 5000 m runs and a back squat with other back squats.

Video (optional, side view, camera still, whole body in frame): pose tracking with the P03 engine (MediaPipe Pose,
2D, uncalibrated). What is measured depends on the sport:
- running: the P03 gait values (cadence, contact time at 50+ fps, knee flexion, trunk lean, vertical oscillation),
  with the published running-form reference (Folland et al. 2017) shown in P03;
- cycling: knee flexion at the bottom of the pedal stroke (the published fitting range is about 25-35 degrees:
  Bini, Hume & Croft, Sports Med 2011;41:463-476; Holmes et al. 1994) and at the top of the stroke;
- weightlifting / strength: deepest knee and hip flexion and the largest trunk lean in the clip (depth and posture
  against the athlete's own baseline lifts; no single "correct" angle exists across athletes);
- swimming (owner request 2026-12-06 03:48Z): stroke rate only (arm cycles per minute) from the wrist moving round the
  shoulder, above-water side view. Pose models trained on land images lose the arm under water, in splash and
  reflections (Einfalt et al. 2018 needed a swimming-specific model for full-body pose), so Atlas does NOT report
  swimming joint angles; it uses only the periodic arm recovery it can see, and refuses the value when the arm is
  tracked in too few frames or the rhythm is unclear. Stroke rate x distance per stroke = swimming speed (Craig &
  Pendergast 1979), so a change in stroke rate at a similar time is a change in stroke length.
The "standard" each video is compared with is the athlete's own baseline videos of the same event (same as every
other pipeline), plus the published reference where one exists.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np

from . import gait, render
from .adapter_base import AdapterInputError, KIND_BY_METRIC
from .baseline import MetricConfig
from .perf_common import VIDEO_DEFAULTS, date as _date, num as _num, read_entry, split_files, truthy  # noqa: F401
from .recovery import _TypedAdapter
from .render import esc, num

FAMILY = 'p11'
SPORTS = {'running': 'timed', 'swimming': 'timed', 'cycling': 'timed', 'weightlifting': 'lift', 'rowing': 'timed', 'other_timed': 'timed'}
SPORT_LABEL = {'running': 'Running', 'cycling': 'Cycling', 'swimming': 'Swimming', 'rowing': 'Rowing',
               'weightlifting': 'Lifting (weightlifting / strength)', 'other_timed': 'Other timed event'}
VIDEO_WHAT = {'running': 'Running video: cadence, ground contact (50+ fps), knee flexion, trunk lean, vertical oscillation (P03 engine).',
              'swimming': 'Swimming video: stroke rate only (arm cycles per minute, above-water side view). Joint angles are not '
                          'measured in water.',
              'cycling': 'Cycling video: knee flexion at the bottom and top of the pedal stroke (bike-fit range about 25-35 deg).',
              'weightlifting': 'Lifting video: deepest knee and hip flexion and the largest trunk lean.',
              'rowing': 'Rowing video: stored for viewing, not analysed yet.',
              'other_timed': 'Video stored for viewing, not analysed.'}
SWIM_PERIOD_S = (0.8, 3.0)      # 20-75 arm cycles per minute covers sprint to distance swimming in all four strokes
RUN_KEYS = ('cadence_spm', 'contact_time_ms', 'knee_flex_peak_deg', 'trunk_lean_deg', 'vertical_osc_pct_leg')
CYCLE_BDC = (25.0, 35.0)

METRICS = [
    MetricConfig('comp.time_s', 'Time', 's'),
    MetricConfig('comp.speed_ms', 'Average speed', 'm/s'),
    MetricConfig('comp.pace_s_per_km', 'Pace', 's/km'),
    MetricConfig('comp.weight_kg', 'Weight lifted', 'kg'),
    MetricConfig('comp.e1rm_kg', 'Estimated 1RM (Epley)', 'kg'),
    MetricConfig('vid.run_cadence_spm', 'Running cadence (video)', 'steps/min'),
    MetricConfig('vid.run_contact_time_ms', 'Ground contact time (video)', 'ms'),
    MetricConfig('vid.run_knee_flex_peak_deg', 'Peak knee flexion in contact (video)', 'deg'),
    MetricConfig('vid.run_trunk_lean_deg', 'Trunk forward lean, running (video)', 'deg', pct_meaningful=False),
    MetricConfig('vid.run_vertical_osc_pct_leg', 'Vertical oscillation (video)', '% leg length'),
    MetricConfig('vid.cyc_knee_bdc_deg', 'Knee flexion at the bottom of the pedal stroke (video)', 'deg', pct_meaningful=False),
    MetricConfig('vid.cyc_knee_tdc_deg', 'Knee flexion at the top of the pedal stroke (video)', 'deg', pct_meaningful=False),
    MetricConfig('vid.lift_knee_max_deg', 'Deepest knee flexion (video)', 'deg', pct_meaningful=False),
    MetricConfig('vid.lift_hip_max_deg', 'Deepest hip flexion (video)', 'deg', pct_meaningful=False),
    MetricConfig('vid.lift_trunk_max_deg', 'Largest trunk lean (video)', 'deg', pct_meaningful=False),
    MetricConfig('vid.swim_stroke_rate_cpm', 'Stroke rate (video)', 'cycles/min'),
]
KIND_BY_METRIC.update({m.metric_id: 'measured' for m in METRICS})
KIND_BY_METRIC.update({m.metric_id: 'video-derived' for m in METRICS if m.metric_id.startswith('vid.')})
KIND_BY_METRIC.update({'comp.speed_ms': 'measured-derived', 'comp.pace_s_per_km': 'measured-derived', 'comp.e1rm_kg': 'measured-derived'})


def slug(s: str) -> str:
    return re.sub(r'[^a-z0-9]+', '_', s.lower()).strip('_')[:40]


def angles_from_track(track: dict, sport: str) -> tuple[dict, list[str]]:
    """Cycling and lifting angles from a pose track (P03 cleaning: gaps, resampling, low-pass)."""
    t, seg, _, vis = gait._clean(track)
    side = 'left' if vis['left_knee'] + vis['left_hip'] >= vis['right_knee'] + vis['right_hip'] else 'right'
    face = seg['nose'][:, 0] - (seg['left_ear'][:, 0] + seg['right_ear'][:, 0]) / 2
    d = 1 if np.nanmedian(face) >= 0 else -1
    js = gait.joint_series(seg, d)
    knee = js[f'knee_{side}']
    knee = knee[np.isfinite(knee)]
    if len(knee) < 30:
        raise AdapterInputError('The joints were not tracked long enough (side view, whole body in frame).')
    notes = [f'Angles from the {side} side (the side nearer the camera).']
    if sport == 'cycling':
        return {'vid.cyc_knee_bdc_deg': float(np.percentile(knee, 5)), 'vid.cyc_knee_tdc_deg': float(np.percentile(knee, 95))}, notes
    hip = js[f'hip_{side}']
    trunk = np.abs(js['trunk'])
    return {'vid.lift_knee_max_deg': float(np.percentile(knee, 98)), 'vid.lift_hip_max_deg': float(np.nanpercentile(hip, 98)),
            'vid.lift_trunk_max_deg': float(np.nanpercentile(trunk, 98))}, notes


def swim_stroke(track: dict) -> tuple[dict, list[str], dict]:
    """Stroke rate from the wrist moving round the shoulder (horizontal wrist-shoulder offset), per side.
    Only frames where shoulder and wrist are both visible are used; gaps up to 0.6 s (the arm under water) are bridged,
    longer gaps are not. The period is the autocorrelation peak between 0.8 and 3.0 s; a shorter lag that is nearly as
    strong wins (so two cycles are never read as one). Refused when the arm is tracked in under 35 % of the frames,
    fewer than 3 cycles are in the clip, or the rhythm is unclear (autocorrelation below 0.4)."""
    t = np.asarray(track['t'], float)
    fps = float(track['fps'])
    if len(t) < 2:
        raise AdapterInputError('The clip is too short.')
    tu = t[0] + np.arange(int(round((t[-1] - t[0]) * fps)) + 1) / fps
    best = None
    for side in ('left', 'right'):
        sh, wr = track['xy'].get(f'{side}_shoulder'), track['xy'].get(f'{side}_wrist')
        if sh is None or wr is None:
            continue
        ok = (np.isfinite(sh).all(axis=1) & np.isfinite(wr).all(axis=1)
              & (track['vis'][f'{side}_shoulder'] >= gait.VIS_OK) & (track['vis'][f'{side}_wrist'] >= gait.VIS_OK))
        coverage = float(ok.mean())
        if ok.sum() < 10:
            continue
        sig = np.interp(tu, t[ok], (wr[ok, 0] - sh[ok, 0]))
        okt = np.interp(tu, t, ok.astype(float)) > 0.5
        gap = max(1, int(round(0.6 * fps)))
        run, start = 0, 0
        for i, g in enumerate(~okt):
            if g:
                start = i if run == 0 else start
                run += 1
            if (not g or i == len(tu) - 1) and run:
                if run > gap:
                    sig[start:start + run] = np.nan
                run = 0
        sig = sig - np.nanmean(sig)
        lags = range(int(SWIM_PERIOD_S[0] * fps), int(SWIM_PERIOD_S[1] * fps) + 1)
        r = {}
        for L in lags:
            a, b = sig[:-L], sig[L:]
            m = np.isfinite(a) & np.isfinite(b)
            if m.sum() >= max(20, int(fps)) and np.std(a[m]) > 0 and np.std(b[m]) > 0:
                r[L] = float(np.corrcoef(a[m], b[m])[0, 1])
        if not r:
            continue
        # local maxima only; the shortest strong one is the period
        peaks = [L for L in r if r[L] >= r.get(L - 1, -2) and r[L] >= r.get(L + 1, -2)]
        if not peaks:
            continue
        top = max(r[L] for L in peaks)
        L = min(L for L in peaks if r[L] >= 0.85 * top)
        frac = 0.0
        if L - 1 in r and L + 1 in r:          # parabolic interpolation between frames
            den = r[L - 1] - 2 * r[L] + r[L + 1]
            frac = 0.5 * (r[L - 1] - r[L + 1]) / den if den < 0 else 0.0
        cand = {'side': side, 'coverage': coverage, 'r': r[L], 'period_s': (L + max(-0.5, min(0.5, frac))) / fps,
                'cycles_in_clip': float((tu[-1] - tu[0]) * fps / L)}
        if best is None or cand['r'] > best['r']:
            best = cand
    if best is None:
        raise AdapterInputError('The arm was not tracked (shoulder and wrist must be visible above the water, side view).')
    if best['coverage'] < 0.35:
        raise AdapterInputError(f'The arm is tracked in only {best["coverage"] * 100:.0f} % of the frames (35 % needed).')
    if best['cycles_in_clip'] < 3:
        raise AdapterInputError('Fewer than 3 arm cycles are in the clip; film at least 3 full strokes.')
    if best['r'] < 0.4:
        raise AdapterInputError(f'The stroke rhythm is unclear (autocorrelation {best["r"]:.2f}, 0.40 needed).')
    rate = 60.0 / best['period_s']
    notes = [f'Stroke rate from the {best["side"]} arm: {rate:.1f} cycles/min (one cycle = one full turn of that arm; '
             f'arm tracked in {best["coverage"] * 100:.0f} % of the frames, rhythm autocorrelation {best["r"]:.2f}).',
             'Swimming joint angles are not measured: pose models lose the arm and legs under water.']
    return {'vid.swim_stroke_rate_cpm': rate}, notes, best


class CompetitionAdapter(_TypedAdapter):
    pipeline_id = 'P11'
    module_id, name, part, noun = 'event', 'Sport and event performance', 'event', 'performance'
    engine_version = 'atlas-competition/1.1.0'
    metrics = METRICS
    suffixes = ('.json', '.csv') + gait.VIDEO_SUFFIXES   # pose CSV only for SYNTHETIC athletes (as in P04)
    entry_form = 'event'
    entry_options = {'sports': [{'id': k, 'label': SPORT_LABEL[k], 'kind': v, 'video': VIDEO_WHAT[k]} for k, v in SPORTS.items()]}
    intake_note = ('Use "+ Enter baseline performance" or "+ Enter testing performance": sport, event, the time (or the weight '
                   'lifted) and, if you have it, a side-view video of the movement.')
    settings = [{'id': 'protocol', 'label': 'Sport and event (compatibility key)', 'type': 'text', 'default': 'running_5000_m',
                 'help': 'Only the same sport and event are compared.'}]
    default_params = {'protocol': 'running_5000_m'}
    limitations = [
        'Times depend on course, wind, pool length, temperature and competition; enter comparable events as baselines '
        '(P08 keeps the weather and travel of each day).',
        'Video angles are 2D from one camera (no calibration): camera height and angle change them by several degrees. '
        'Film from the side at hip height, camera still, the same way every time.',
        'Cycling: knee flexion at the bottom of the stroke is usually fitted to about 25-35 degrees (Bini et al. 2011); '
        'static and dynamic measures differ, so a bike fitter should confirm changes.',
        'Lifting: depth and trunk lean are compared with the athlete\'s own lifts; there is no single correct angle.',
        'Swimming: only the stroke rate is measured, from the arm above the water (side view, camera still, at least 3 '
        'strokes). Joint angles in water are not measured: land-trained pose models lose the limbs under water. Stroke '
        'rate depends on the event and pace: compare the same event.',
        'Estimated 1RM (Epley) is less accurate above about 10 reps.',
    ]
    method_html = ('<p class="note">Speed = distance / time; pace = time / distance x 1000. Estimated 1RM = weight x (1 + '
                   'reps / 30) (Epley). Video: MediaPipe Pose (P03 engine), gaps up to 0.15 s filled, low-pass filtered; '
                   'knee flexion = 180 - hip-knee-ankle angle. Cycling: 5th and 95th percentiles of knee flexion over the '
                   'clip (bottom and top of the stroke). Lifting: 98th percentile of knee and hip flexion and trunk lean '
                   '(the deepest point, robust to single-frame errors). Swimming: stroke rate = 60 / period of the wrist-shoulder '
                   'horizontal offset (autocorrelation peak, 0.8-3 s, gaps under 0.6 s bridged). Running: P03 gait values. Each performance is '
                   'compared with the athlete\'s own baselines of the same sport and event.</p>')

    def describe_inputs(self, names):
        ok = [n for n in names if n.lower().endswith('.json')]
        return {'ready': bool(ok), 'missing': [] if ok else ['the performance (typed in the form)']}

    def clean(self, e):
        sport = str(e.get('sport') or '').strip().lower()
        if sport not in SPORTS:
            raise AdapterInputError('Pick the sport.')
        event = str(e.get('event') or '').strip()[:60]
        if not event:
            raise AdapterInputError('Name the event (for example 5000 m, 100 m freestyle, back squat).')
        out = {'date': _date(e.get('date')), 'sport': sport, 'event': event, 'setting': str(e.get('setting') or '')[:40]}
        if SPORTS[sport] == 'timed':
            out['distance_m'] = _num(e.get('distance_m'), 'Distance (m)', 1, 1000000)
            out['time_s'] = _num(e.get('time_s'), 'Time (s)', 0.5, 200000, required=True)
            out['weight_kg'] = out['reps'] = None
        else:
            out['weight_kg'] = _num(e.get('weight_kg'), 'Weight lifted (kg)', 0, 600, required=True)
            out['reps'] = _num(e.get('reps'), 'Reps', 1, 50)
            out['distance_m'] = out['time_s'] = None
        return out

    def values_for(self, e):
        v = {m.metric_id: None for m in METRICS}
        if e['time_s'] is not None:
            v['comp.time_s'] = e['time_s']
            if e['distance_m']:
                v['comp.speed_ms'] = e['distance_m'] / e['time_s']
                v['comp.pace_s_per_km'] = e['time_s'] / e['distance_m'] * 1000
        if e['weight_kg'] is not None:
            v['comp.weight_kg'] = e['weight_kg']
            if e['reps'] and e['reps'] > 1:
                v['comp.e1rm_kg'] = e['weight_kg'] * (1 + e['reps'] / 30)
        return v, [], 'valid'

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        entry_name, vid_name = split_files(folder, names)
        if not entry_name:
            raise AdapterInputError('A performance shelf holds one typed entry and at most one video.')
        jsons, vids = [entry_name], ([vid_name] if vid_name else [])
        doc, fmeta = read_entry(folder / jsons[0], self.part, family=FAMILY)
        if vids and not vids[0].lower().endswith(gait.VIDEO_SUFFIXES) and not (fmeta['synthetic'] or truthy(doc.get('synthetic'))):
            raise AdapterInputError('Upload the video itself; pose landmark CSVs are used only for SYNTHETIC test athletes.')
        e = self.clean(doc)
        v, notes, quality = self.values_for(e)
        video = {'file': vids[0] if vids else None, 'status': 'none'}
        if vids:
            sport = e['sport']
            if sport not in ('running', 'cycling', 'weightlifting', 'swimming'):
                video['status'] = 'stored, not analysed (no movement model for this sport yet)'
            else:
                try:
                    if vids[0].lower().endswith(gait.VIDEO_SUFFIXES):
                        track = gait.ADAPTER._video_track(folder / vids[0], {**VIDEO_DEFAULTS, **params})
                    else:
                        track = gait.parse_pose_csv((folder / vids[0]).read_text(encoding='utf-8', errors='replace'))
                        video['form'] = 'pose landmark CSV (SYNTHETIC)'
                    video['fps'] = float(track['fps'])
                    if sport == 'swimming':
                        vals, n2, sw = swim_stroke(track)
                        v.update(vals)
                        notes += n2
                        video['swim'] = {k: (round(x, 3) if isinstance(x, float) else x) for k, x in sw.items()}
                    elif sport == 'running':
                        res = gait.analyze_track(track)
                        for k, val in res['values'].items():
                            short = k.split('.')[1] if k.count('.') >= 2 else k
                            if short in RUN_KEYS and val is not None:
                                v[f'vid.run_{short}'] = val
                        notes += res['notes']
                    else:
                        vals, n2 = angles_from_track(track, sport)
                        v.update(vals)
                        notes += n2
                        if sport == 'cycling':
                            bdc = vals['vid.cyc_knee_bdc_deg']
                            if not CYCLE_BDC[0] <= bdc <= CYCLE_BDC[1]:
                                notes.append(f'Knee flexion at the bottom of the stroke {bdc:.0f} deg is outside the usual '
                                             f'{CYCLE_BDC[0]:.0f}-{CYCLE_BDC[1]:.0f} deg fitting range (Bini et al. 2011): '
                                             'check with a bike fitter (2D video, camera angle matters).')
                    video['status'] = 'analysed'
                except (AdapterInputError, ValueError) as exc:
                    video['status'] = f'not analysed: {exc}'
                    notes.append(f'Video not analysed: {exc} The typed result is still compared.')
        sess = {'session_id': f'{jsons[0]}#{e["date"] or 1}', 'date': e['date'], 'quality': quality, 'values': v,
                'detail': {'entry': e, 'video': video}}
        return {'engine_version': self.engine_version, 'params': params, 'sessions': [sess],
                'source': {'form': fmeta['form'], 'file': jsons[0], 'video': vids[0] if vids else None,
                           'synthetic': fmeta['synthetic'] or truthy(doc.get('synthetic'))},
                'detail': {'quality': quality}, 'notes': notes}

    def qc_rows(self, a):
        d = a['sessions'][0]['detail']
        e = d['entry']
        return super().qc_rows(a) + [('Sport / event', f'{SPORT_LABEL[e["sport"]]} · {e["event"]}'),
                                     ('Video', f'{d["video"]["file"] or "none"} ({d["video"]["status"]})')]

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            e = sess['detail']['entry']
            out.append(f'<h3>{esc(sess.get("date") or "Undated")} · {esc(SPORT_LABEL[e["sport"]])} · {esc(e["event"])}</h3>')
            out.append(render.table(['Value', 'Result'], [[esc(m.label), f'{num(sess["values"][m.metric_id])} {esc(m.unit)}']
                                                         for m in METRICS if sess['values'].get(m.metric_id) is not None]))
        out.append('<div class="card"><strong>How to read it.</strong> The result and the movement are compared with the '
                   'athlete\'s own baseline performances of the same event. Video angles are 2D estimates: a change of a few '
                   'degrees can come from the camera. For running, P03 also compares the stride with the published '
                   'running-form reference.</div>')
        return ''.join(out)


ADAPTER = CompetitionAdapter()
