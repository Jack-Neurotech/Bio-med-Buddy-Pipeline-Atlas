"""P05 Recovery and readiness: sleep, wellness questionnaire, muscle soreness, perceived recovery and the morning heart
check, from typed inputs.

Owner decisions (2026-12-05): typed inputs only, no CSV; at least 2 baseline sessions (unlimited), 1 testing session
per round; saving a testing session starts the comparison. Every part compares a morning with the SAME athlete's
earlier mornings (personal baseline, z score, +-3 SD by default). Nothing here diagnoses a sleep, heart or mood
disorder, and Atlas does not fold the markers into one "readiness score": no composite score has been validated
for that (Saw et al. 2016), so each marker is shown against the athlete's own range.

Each part stores one entry per shelf: {"atlas_entry": "p05.<part>/1", "date", ...typed values..., "synthetic"}.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

from . import render
from .adapter_base import Adapter, AdapterInputError, KIND_BY_METRIC, worst_quality
from .baseline import MetricConfig
from .perf_common import date as _date, num as _num, read_entry, split_files, truthy
from .render import esc, num

FAMILY = 'p05'


def _hhmm(v, label) -> int:
    """'23:10' -> minutes after midnight."""
    s = str(v or '').strip()
    try:
        h, m = s.split(':')[:2]
        h, m = int(h), int(m)
    except ValueError:
        raise AdapterInputError(f'{label} must be a clock time like 23:10; got {s[:10]!r}.') from None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise AdapterInputError(f'{label} must be a clock time like 23:10; got {s[:10]!r}.')
    return h * 60 + m


class _TypedAdapter(Adapter):
    """Shared intake for the P05 typed parts (one entry per shelf, no files to upload)."""
    pipeline_id = 'P05'
    suffixes = ('.json',)
    one_test_per_protocol = True
    part = ''
    noun = 'session'

    def describe_inputs(self, names):
        ok = [n for n in names if n.lower().endswith('.json')]
        return {'ready': bool(ok), 'missing': [] if ok else [f'the {self.noun} (typed in the form)']}

    def title_tag(self, params):
        return str(params.get('protocol', '')).replace('_', ' ')

    def clean(self, e: dict) -> dict:
        raise NotImplementedError

    def values_for(self, e: dict) -> tuple[dict, list[str], str]:
        raise NotImplementedError

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        entry, other = split_files(folder, names)
        if other:
            raise AdapterInputError(f'{self.name} takes no video or other files. Remove it from this shelf.')
        if not entry:
            raise AdapterInputError(self.intake_note)
        doc, fmeta = read_entry(folder / entry, self.part, family=FAMILY)
        e = self.clean(doc)
        vals, notes, quality = self.values_for(e)
        sess = {'session_id': f'{entry}#{e["date"] or 1}', 'date': e['date'], 'quality': quality, 'values': vals,
                'detail': {'entry': e}}
        return {'engine_version': self.engine_version, 'params': params, 'sessions': [sess],
                'source': {'form': fmeta['form'], 'file': entry, 'synthetic': fmeta['synthetic'] or truthy(doc.get('synthetic'))},
                'detail': {'quality': worst_quality([quality])}, 'notes': notes}

    def qc_rows(self, a):
        s = a['source']
        return [('File', s['file']), ('Input form', s['form']), ('Synthetic', 'yes' if s.get('synthetic') else 'no')]

    def trend_metrics(self, metrics):
        # Owner (2026-12-05): a trend graph (baselines + test, personal range, z) for every stat.
        return [m.metric_id for m in metrics]

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            out.append(f'<h3>{esc(sess.get("date") or "Undated")}</h3>')
            out.append(render.table(['Value', 'Result', 'Context (not a diagnosis)'],
                                    [[esc(m.label), f'{num(sess["values"].get(m.metric_id))} {esc(m.unit)}',
                                      esc(self.CONTEXT.get(m.metric_id, ''))]
                                     for m in self.metrics if sess['values'].get(m.metric_id) is not None]))
        out.append('<div class="card"><strong>Readiness.</strong> ' + esc(READINESS_NOTE) + '</div>')
        return ''.join(out)

    CONTEXT: dict = {}


READINESS_NOTE = ('Atlas shows each marker against this athlete\'s own range instead of one readiness score: no composite '
                  'score is validated, and self-reported wellness responds to training load more consistently than single '
                  'objective markers (Saw, Main & Gastin, Br J Sports Med 2016). Read a flag together with training, travel '
                  'and illness, and talk to the athlete. This is monitoring, not a medical assessment.')


# ------------------------------------------------------------------ sleep
SLEEP_SETTINGS = ('home', 'away', 'altitude')
SLEEP_METRICS = [
    MetricConfig('sleep.total_sleep_h', 'Total sleep time', 'h'),
    MetricConfig('sleep.time_in_bed_h', 'Time in bed', 'h'),
    MetricConfig('sleep.efficiency_pct', 'Sleep efficiency (sleep / time in bed)', '%'),
    MetricConfig('sleep.latency_min', 'Time to fall asleep', 'min'),
    MetricConfig('sleep.awakenings', 'Awakenings', 'count'),
    MetricConfig('sleep.quality_1_5', 'Sleep quality rating (1 poor - 5 excellent)', 'points'),
    MetricConfig('sleep.midpoint_h', 'Sleep midpoint (hours after midnight)', 'h', pct_meaningful=False),
]
KIND_BY_METRIC.update({m.metric_id: 'self-reported' for m in SLEEP_METRICS})
KIND_BY_METRIC.update({'sleep.time_in_bed_h': 'measured-derived', 'sleep.efficiency_pct': 'measured-derived',
                       'sleep.midpoint_h': 'measured-derived'})


class SleepAdapter(_TypedAdapter):
    cross_reference = True
    module_id, name, part, noun = 'sleep', 'Sleep', 'sleep', 'night of sleep'
    engine_version = 'atlas-sleep-typed/1.0.0'
    metrics = SLEEP_METRICS
    entry_form = 'sleep'
    entry_options = {'settings': list(SLEEP_SETTINGS)}
    intake_note = ('Use "+ Enter baseline session" or "+ Enter testing session": bedtime and wake time, and if you know '
                   'them the hours asleep, time to fall asleep, awakenings and a 1-5 quality rating.')
    settings = [{'id': 'protocol', 'label': 'Where the athlete slept (compatibility key)', 'type': 'text', 'default': 'night_home',
                 'help': 'Nights at home are compared with nights at home; travel and altitude nights with their own kind.'}]
    default_params = {'protocol': 'night_home'}
    CONTEXT = {
        'sleep.total_sleep_h': 'Adults: 7-9 h recommended (Hirshkowitz et al., Sleep Health 2015); athletes often need more '
                               '(Walsh et al., Br J Sports Med 2021).',
        'sleep.efficiency_pct': '85 % or more indicates good sleep quality (Ohayon et al., Sleep Health 2017).',
        'sleep.latency_min': '30 min or less indicates good sleep quality (Ohayon et al. 2017).',
        'sleep.awakenings': 'One or fewer awakenings of more than 5 min indicates good quality (Ohayon et al. 2017).',
        'sleep.midpoint_h': 'Regular timing matters as well as duration (Walsh et al. 2021).',
    }
    limitations = [
        'Values are what the athlete or coach entered (from memory or a wearable). Self-reports and consumer wearables '
        'misjudge sleep time and wake time compared with polysomnography; use the same source every night.',
        'Sleep efficiency needs the hours actually asleep; without them only time in bed is known.',
        'The published ranges are population guidance, shown for context. Atlas does not screen for or diagnose sleep '
        'disorders; persistent problems belong with a doctor.',
    ]
    method_html = ('<p class="note">Time in bed = wake time - bedtime (across midnight). Sleep efficiency = hours asleep / '
                   'time in bed x 100. Midpoint = bedtime + half the time in bed, as hours after midnight (negative = '
                   'before midnight). Each night is compared with this athlete\'s earlier nights of the same kind.</p>')

    def clean(self, e):
        bed = _hhmm(e.get('bedtime'), 'Bedtime')
        wake = _hhmm(e.get('wake_time'), 'Wake time')
        tib = (wake - bed) % 1440
        if not 60 <= tib <= 16 * 60:
            raise AdapterInputError(f'Bedtime {e.get("bedtime")} to wake time {e.get("wake_time")} is {tib / 60:.1f} h in bed; '
                                    'expected 1-16 h. Check the times (24-hour clock).')
        out = {'date': _date(e.get('date')), 'bed_min': bed, 'wake_min': wake, 'tib_min': tib,
               'bedtime': e.get('bedtime'), 'wake_time': e.get('wake_time'),
               'sleep_h': _num(e.get('sleep_h'), 'Hours asleep', 0.5, 16),
               'latency_min': _num(e.get('latency_min'), 'Time to fall asleep (min)', 0, 240),
               'awakenings': _num(e.get('awakenings'), 'Awakenings', 0, 50),
               'quality': _num(e.get('quality'), 'Sleep quality (1-5)', 1, 5),
               'setting': str(e.get('setting') or 'home').strip().lower()}
        if out['setting'] not in SLEEP_SETTINGS:
            raise AdapterInputError(f'Where slept must be one of {", ".join(SLEEP_SETTINGS)}.')
        if out['sleep_h'] is not None and out['sleep_h'] * 60 > tib + 1:
            raise AdapterInputError(f'Hours asleep ({out["sleep_h"]:g} h) is more than the time in bed ({tib / 60:.2f} h).')
        if out['awakenings'] is not None and out['awakenings'] != int(out['awakenings']):
            raise AdapterInputError('Awakenings must be a whole number.')
        return out

    def values_for(self, e):
        v = {m.metric_id: None for m in SLEEP_METRICS}
        notes = []
        v['sleep.time_in_bed_h'] = e['tib_min'] / 60
        mid = (e['bed_min'] + e['tib_min'] / 2) % 1440
        v['sleep.midpoint_h'] = (mid - 1440 if mid > 720 else mid) / 60
        if e['sleep_h'] is not None:
            v['sleep.total_sleep_h'] = e['sleep_h']
            v['sleep.efficiency_pct'] = e['sleep_h'] * 60 / e['tib_min'] * 100
        else:
            notes.append('Hours asleep not entered: total sleep time and sleep efficiency are not computed (time in bed is '
                         'not the same as sleep).')
        v['sleep.latency_min'] = e['latency_min']
        v['sleep.awakenings'] = e['awakenings']
        v['sleep.quality_1_5'] = e['quality']
        return v, notes, 'valid'

    def qc_rows(self, a):
        e = a['sessions'][0]['detail']['entry']
        return super().qc_rows(a) + [('Bedtime / wake time', f'{e["bedtime"]} / {e["wake_time"]}'), ('Where slept', e['setting'])]


# ------------------------------------------------------------------ wellness questionnaire
WELLNESS_ITEMS = [   # McLean et al. 2010: 1-5, higher = better
    ('fatigue', 'Fatigue', '1 always tired - 5 very fresh'),
    ('sleep_quality', 'Sleep quality', '1 insomnia - 5 very restful'),
    ('soreness', 'Muscle soreness', '1 very sore - 5 feeling great'),
    ('stress', 'Stress', '1 highly stressed - 5 very relaxed'),
    ('mood', 'Mood', '1 highly annoyed / irritable - 5 very positive'),
]
WELLNESS_METRICS = [MetricConfig('wellness.total', 'Wellness total (5-25, higher = better)', 'points')] + [
    MetricConfig(f'wellness.{k}', f'{label} ({anchors})', 'points') for k, label, anchors in WELLNESS_ITEMS]
KIND_BY_METRIC.update({m.metric_id: 'self-reported' for m in WELLNESS_METRICS})


class WellnessAdapter(_TypedAdapter):
    module_id, name, part, noun = 'wellness', 'Wellness', 'wellness', 'wellness questionnaire'
    engine_version = 'atlas-wellness/1.0.0'
    metrics = WELLNESS_METRICS
    entry_form = 'wellness'
    entry_options = {'items': [{'id': k, 'label': label, 'anchors': anchors} for k, label, anchors in WELLNESS_ITEMS]}
    intake_note = ('Use "+ Enter baseline session" or "+ Enter testing session": five 1-5 ratings (fatigue, sleep quality, '
                   'muscle soreness, stress, mood), answered the same way each morning.')
    settings = [{'id': 'protocol', 'label': 'Questionnaire (compatibility key)', 'type': 'text', 'default': 'mclean_5item',
                 'help': 'Only answers to the same questionnaire are compared.'}]
    default_params = {'protocol': 'mclean_5item'}
    CONTEXT = {'wellness.total': 'Sum of the five items (McLean et al., Int J Sports Physiol Perform 2010). A drop against '
                                 'the athlete\'s own range is the signal, not the number itself.'}
    limitations = [
        'Five single-item ratings: quick and responsive to training load (Saw et al. 2016), but each item is coarse and '
        'depends on honest, consistent answers. Ask at the same time of day, before training, in the same way.',
        'Not a mental-health screen. A low mood or stress score is a reason to talk with the athlete, not a diagnosis.',
    ]
    method_html = ('<p class="note">Five items rated 1-5 with the anchors of McLean et al. (Int J Sports Physiol Perform '
                   '2010;5:367-383), higher = better; total 5-25. Each morning is compared with this athlete\'s earlier '
                   'mornings. Subjective measures reflected acute and chronic training load more consistently than objective '
                   'measures in a systematic review (Saw, Main &amp; Gastin, Br J Sports Med 2016;50:281-291).</p>')

    def clean(self, e):
        out = {'date': _date(e.get('date'))}
        for k, label, _ in WELLNESS_ITEMS:
            x = _num(e.get(k), f'{label} (1-5)', 1, 5, required=True)
            if x != int(x):
                raise AdapterInputError(f'{label} must be a whole number from 1 to 5.')
            out[k] = int(x)
        return out

    def values_for(self, e):
        v = {f'wellness.{k}': float(e[k]) for k, _, _ in WELLNESS_ITEMS}
        v['wellness.total'] = float(sum(e[k] for k, _, _ in WELLNESS_ITEMS))
        low = [label.lower() for k, label, _ in WELLNESS_ITEMS if e[k] <= 2]
        notes = [f'Rated 2 or lower: {", ".join(low)}. Worth a conversation with the athlete.'] if low else []
        return v, notes, 'valid'


# ------------------------------------------------------------------ muscle soreness (0-10 perceived soreness scale)
SORENESS_ITEMS = [   # 0 = not sore at all, 10 = severely sore; higher = MORE sore
    ('overall', 'Overall muscle soreness', True),
    ('lower_body', 'Legs / lower body', False),
    ('upper_body', 'Upper body', False),
]
SORENESS_METRICS = [MetricConfig(f'soreness.{k}', f'{label} (0 not sore - 10 severely sore)', 'points')
                    for k, label, _ in SORENESS_ITEMS]
KIND_BY_METRIC.update({m.metric_id: 'self-reported' for m in SORENESS_METRICS})


def _whole(e, key, label, lo, hi, required=False):
    x = _num(e.get(key), f'{label} ({lo}-{hi})', lo, hi, required=required)
    if x is not None and x != int(x):
        raise AdapterInputError(f'{label} must be a whole number from {lo} to {hi}.')
    return None if x is None else int(x)


class SorenessAdapter(_TypedAdapter):
    module_id, name, part, noun = 'soreness', 'Muscle soreness', 'soreness', 'soreness rating'
    engine_version = 'atlas-soreness/1.0.0'
    metrics = SORENESS_METRICS
    entry_form = 'soreness'
    entry_options = {'items': [{'id': k, 'label': label, 'required': req} for k, label, req in SORENESS_ITEMS],
                     'scale': [0, 10], 'anchors': {'0': 'not sore at all', '10': 'severely sore'}}
    intake_note = ('Use "+ Enter baseline session" or "+ Enter testing session": overall muscle soreness from 0 (not sore '
                   'at all) to 10 (severely sore), and if useful legs and upper body separately.')
    settings = [{'id': 'protocol', 'label': 'Scale (compatibility key)', 'type': 'text', 'default': 'pss_0_10',
                 'help': 'Only ratings on the same scale are compared.'}]
    default_params = {'protocol': 'pss_0_10'}
    CONTEXT = {'soreness.overall': 'Higher = more sore. A rise against the athlete\'s own range is the signal; soreness '
                                   'peaks 24-72 h after unaccustomed or eccentric work (Cheung et al., Sports Med 2003).'}
    limitations = [
        'A single 0-10 rating per area: quick, but coarse and dependent on consistent, honest answers. Ask at the same '
        'time of day, before training, in the same words.',
        'Soreness does not measure the amount of muscle damage (Nosaka, Newton & Sacco, Scand J Med Sci Sports 2002), so a low '
        'rating does not prove full recovery.',
        'Pain that is sharp, one-sided, in a joint, or with swelling is an injury question for a clinician, not a '
        'soreness baseline.',
    ]
    method_html = ('<p class="note">Perceived soreness rated 0 (not sore at all) to 10 (severely sore), the 0-10 '
                   'perceived soreness scale used alongside the Perceived Recovery Status scale (Sikorski et al., J Strength '
                   'Cond Res 2013;27:2079-2085). Higher = more sore, the opposite direction to the wellness items. Each '
                   'morning is compared with this athlete\'s earlier mornings.</p>')

    def clean(self, e):
        out = {'date': _date(e.get('date'))}
        for k, label, req in SORENESS_ITEMS:
            out[k] = _whole(e, k, label, 0, 10, required=req)
        return out

    def values_for(self, e):
        v = {f'soreness.{k}': (None if e[k] is None else float(e[k])) for k, _, _ in SORENESS_ITEMS}
        return v, [], 'valid'


# ------------------------------------------------------------------ perceived recovery (PRS 0-10)
RECOVERY_METRICS = [MetricConfig('recovery.prs', 'Perceived recovery (PRS, 0 very poorly - 10 very well recovered)', 'points')]
KIND_BY_METRIC.update({'recovery.prs': 'self-reported'})
PRS_ANCHORS = {0: 'very poorly recovered / extremely tired', 5: 'adequately recovered',
               10: 'very well recovered / highly energetic'}


class RecoveryAdapter(_TypedAdapter):
    module_id, name, part, noun = 'perceived_recovery', 'Perceived recovery', 'perceived_recovery', 'recovery rating'
    engine_version = 'atlas-prs/1.0.0'
    metrics = RECOVERY_METRICS
    entry_form = 'perceived_recovery'
    entry_options = {'scale': [0, 10], 'anchors': {str(k): v for k, v in PRS_ANCHORS.items()}}
    intake_note = ('Use "+ Enter baseline session" or "+ Enter testing session": one 0-10 rating of how recovered the '
                   'athlete feels (Perceived Recovery Status scale), before training.')
    settings = [{'id': 'protocol', 'label': 'Scale (compatibility key)', 'type': 'text', 'default': 'prs_0_10',
                 'help': 'Only ratings on the same scale are compared.'}]
    default_params = {'protocol': 'prs_0_10'}
    CONTEXT = {'recovery.prs': 'Scale bands (Laurent et al. 2011): 0-2 performance expected to decline, 4-6 similar, '
                               '8-10 expected to improve. Shown for context; the athlete\'s own range is the comparison.'}
    limitations = [
        'One subjective rating. It tracked next-session performance in the development study (Laurent et al. 2011) but '
        'is still a feeling, best read next to sleep, soreness and training load.',
        'Ask before the warm-up, at the same time of day, with the scale and its words in front of the athlete.',
    ]
    method_html = ('<p class="note">Perceived Recovery Status scale, 0 (very poorly recovered / extremely tired), 5 '
                   '(adequately recovered), 10 (very well recovered / highly energetic) (Laurent et al., J Strength Cond '
                   'Res 2011;25:620-628). Higher = better recovered. Each rating is compared with this athlete\'s earlier '
                   'ratings.</p>')

    def clean(self, e):
        return {'date': _date(e.get('date')), 'prs': _whole(e, 'prs', 'Perceived recovery', 0, 10, required=True)}

    def values_for(self, e):
        notes = [f'Rated {e["prs"]}/10: in the 0-2 band of the scale ("very poorly recovered"). Worth a conversation '
                 'with the athlete before hard training.'] if e['prs'] <= 2 else []
        return {'recovery.prs': float(e['prs'])}, notes, 'valid'


# ------------------------------------------------------------------ morning heart check (resting HR, HRV from an app)
POSITIONS = ('supine', 'seated', 'standing')
HEART_METRICS = [
    MetricConfig('heart.resting_hr_bpm', 'Resting heart rate (morning)', 'bpm'),
    MetricConfig('heart.ln_rmssd', 'ln RMSSD (natural log of RMSSD in ms)', 'ln ms', pct_meaningful=False),
    MetricConfig('heart.rmssd_ms', 'RMSSD (heart-rate variability)', 'ms'),
]
KIND_BY_METRIC.update({m.metric_id: 'measured' for m in HEART_METRICS})
KIND_BY_METRIC.update({'heart.ln_rmssd': 'measured-derived'})


class MorningHeartAdapter(_TypedAdapter):
    """Owner (2026-12-05 22:48Z): the coach uploads the morning recording (RR intervals from a chest strap or app, or a
    raw ECG) and nothing else. Resting heart rate, RMSSD and ln RMSSD are computed with the P01 HRV engine."""
    cross_reference = True
    module_id, name, part, noun = 'morning_hr', 'Morning heart rate and HRV', 'morning_hr', 'morning heart check'
    engine_version = 'atlas-morning-heart/2.0.0'
    metrics = HEART_METRICS
    suffixes = ('.json', '.csv', '.txt', '.tsv')
    entry_form = 'morning_hr'
    entry_options = {'positions': list(POSITIONS)}
    intake_note = ('Upload the morning recording ("+ Upload baseline/testing recording"): the RR-interval export from the '
                   'chest strap or HRV app (Polar Sensor Logger, Polar Flow, Elite HRV, Kubios, HRV Logger, or one interval '
                   'per line) or a raw ECG CSV. Atlas computes resting heart rate, RMSSD and ln RMSSD itself.')
    settings = [{'id': 'protocol', 'label': 'Position on waking (compatibility key)', 'type': 'text', 'default': 'supine_waking',
                 'help': 'Supine, seated and standing values differ, so only the same position is compared.'}]
    default_params = {'protocol': 'supine_waking'}
    STABILISE_S, MAX_ANALYSE_S = 60.0, 300.0
    CONTEXT = {
        'heart.ln_rmssd': 'The log of RMSSD is the recommended athlete-monitoring value (Plews et al., Sports Med 2013).',
        'heart.resting_hr_bpm': 'A morning value clearly above the athlete\'s usual can follow hard training, poor sleep, '
                                'illness, heat or alcohol (Buchheit, Front Physiol 2014).',
    }
    limitations = [
        'Use the same strap or device, position and time (on waking, after emptying the bladder) every morning. Optical '
        'wrist or finger sensors give pulse intervals, not ECG RR intervals, and are less exact at rest.',
        'Single mornings are noisy. Plews et al. (2012, 2013) recommend a 7-day rolling mean of ln RMSSD; upload mornings '
        'regularly so the baseline holds many of them.',
        'App summary screens or PDFs (an app\'s own RMSSD or readiness score) are not read: each app computes them its own '
        'way, so Atlas computes the values from the recording itself.',
        'Not a cardiac assessment. Symptoms such as chest pain, fainting or palpitations need a doctor, not a baseline.',
    ]
    method_html = ('<p class="note">From the uploaded recording: when it is at least 2 min long the first 60 s are skipped '
                   'as stabilisation and up to the next 5 min are analysed; a shorter recording is analysed whole. RR '
                   'intervals go through the P01 HRV filter (300-2000 ms, more than 20 % change from the previous kept '
                   'interval excluded; intervals next to an unreadable line are never paired). Resting heart rate = 60000 / '
                   'mean NN; RMSSD from successive differences of kept NN; ln RMSSD = natural log of RMSSD (Task Force '
                   'ESC/NASPE 1996; Plews et al., Sports Med 2013;43:773-781). A 1-min ln RMSSD after 1 min of '
                   'stabilisation agrees closely with longer recordings in athletes (Esco &amp; Flatt, J Sports Sci Med '
                   '2014;13:535-541). Each morning is compared with this athlete\'s earlier mornings in the same position '
                   '(Buchheit, Front Physiol 2014;5:73).</p>')

    def describe_inputs(self, names):
        ok = [n for n in names if n.lower().endswith(self.suffixes)]
        return {'ready': bool(ok), 'missing': [] if ok else ['the morning recording (RR intervals or ECG)']}

    def clean(self, e):
        out = {'date': _date(e.get('date')),
               'resting_hr_bpm': _num(e.get('resting_hr_bpm'), 'Resting heart rate (bpm)', 25, 120, required=True),
               'rmssd_ms': _num(e.get('rmssd_ms'), 'RMSSD (ms)', 3, 300),
               'position': str(e.get('position') or 'supine').strip().lower(),
               'device': str(e.get('device') or '').strip()[:60]}
        if out['position'] not in POSITIONS:
            raise AdapterInputError(f'Position must be one of {", ".join(POSITIONS)}.')
        return out

    def values_for(self, e):
        v = {'heart.resting_hr_bpm': e['resting_hr_bpm'], 'heart.rmssd_ms': e['rmssd_ms'],
             'heart.ln_rmssd': math.log(e['rmssd_ms']) if e['rmssd_ms'] else None}
        notes = [] if e['rmssd_ms'] else ['No RMSSD entered: only resting heart rate is compared.']
        return v, notes, 'valid'

    def analyze(self, folder, names, params):
        rec = [n for n in names if n.lower().endswith(('.csv', '.txt', '.tsv'))]
        if not rec:
            return super().analyze(folder, names, params)          # mornings typed before 2026-12-05 still load
        if len(rec) > 1:
            raise AdapterInputError(f'One morning recording per session (found {len(rec)}).')
        from . import hrv
        name = rec[0]
        path = folder / name
        not_used, notes = [], []
        try:
            if hrv.is_ecg_table(path):
                b = hrv.ecg_beats(path, name)
                series, src = b['series'], b['source']
                fmt, date, date_from, synthetic = 'raw ECG (beats detected with NeuroKit2)', None, None, src.get('synthetic')
                m = re.search(r'(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})', name)
                if m:
                    date, date_from = hrv._iso(*m.groups()), 'the file name'
            else:
                r = hrv.read_rr_export(path.read_text(encoding='utf-8', errors='replace'), name)
                gaps = set(r['after_gap'])
                t, series = 0.0, []
                for i, v in enumerate(r['rr_ms']):
                    t += v / 1000.0
                    series.append((t, v, i not in gaps))
                fmt, date, date_from = r['format'], r['date'], r['date_from']
                synthetic = truthy(r['meta'].get('synthetic'))
                notes += r['notes']
                if r['skipped']:
                    not_used.append(f'{len(r["skipped"])} line(s) that are not RR intervals: ' + '; '.join(r['skipped'][:8])
                                    + (' ...' if len(r['skipped']) > 8 else ''))
        except hrv.HRVInputError as exc:
            raise AdapterInputError(str(exc)) from None
        total = series[-1][0] if series else 0.0
        skip = self.STABILISE_S if total >= 2 * self.STABILISE_S else 0.0
        length = min(self.MAX_ANALYSE_S, total - skip)
        p = {'window_start_s': skip, 'window_s': length}
        seg = [x for x in series if skip < x[0] <= skip + length]
        f = hrv.features(seg, p)
        if f['quality'] == 'insufficient':
            raise AdapterInputError(f'{name}: only {f["n_nn"]} usable beats in {total:.0f} s of recording; at least 30 are '
                                    'needed (record 2-5 min lying still on waking).')
        vals = f['values']
        rmssd = vals.get('hrv.rmssd_ms')
        v = {'heart.resting_hr_bpm': vals.get('hr.resting_bpm'), 'heart.rmssd_ms': rmssd,
             'heart.ln_rmssd': math.log(rmssd) if rmssd else None}
        if skip:
            notes.append(f'First {skip:.0f} s skipped as stabilisation; {length:.0f} s analysed of {total:.0f} s recorded.')
        else:
            notes.append(f'Recording is {total:.0f} s long, shorter than 2 min: analysed whole, no stabilisation period skipped.')
        reasons = {k: n for k, n in f['exclusion_reasons'].items() if n}
        if f['excluded']:
            not_used.append(f'{f["excluded"]} of {f["n_rr"]} intervals in the analysed part excluded by the HRV filter ('
                            + ', '.join(f'{k.replace("_", " ")} {n}' for k, n in reasons.items()) + ').')
        if date is None:
            not_used.append('Recording date: not found in the file or its name, so the session is undated.')
        if f['quality'] == 'limited':
            notes.append('Quality limited: fewer than 100 usable beats, more than 20 % excluded, or gaps in the analysed part.')
        e = {'date': date, 'position': str(params.get('protocol') or 'supine_waking').split('_')[0], 'device': '',
             'resting_hr_bpm': v['heart.resting_hr_bpm'], 'rmssd_ms': rmssd,
             'recording': {'file': name, 'format': fmt, 'date_from': date_from, 'recorded_s': round(total, 1),
                           'skipped_s': skip, 'analysed_s': round(length, 1), 'n_rr': f['n_rr'], 'n_nn': f['n_nn'],
                           'sdnn_ms': vals.get('hrv.sdnn_ms'), 'pnn50_pct': vals.get('hrv.pnn50_pct'),
                           'not_used': not_used, 'quality': f['quality']}}
        if not_used:
            notes.append(f'{len(not_used)} item(s) from the file were left out; see "Not used from the recording".')
        sess = {'session_id': f'{name}#{date or 1}', 'date': date, 'quality': 'valid' if f['quality'] == 'valid' else 'limited',
                'values': v, 'detail': {'entry': e}}
        return {'engine_version': self.engine_version, 'params': params, 'sessions': [sess],
                'source': {'form': 'morning recording, computed by Atlas', 'file': name, 'synthetic': bool(synthetic)},
                'detail': {'quality': sess['quality']}, 'notes': notes}

    def qc_rows(self, a):
        e = a['sessions'][0]['detail']['entry']
        rec = e.get('recording')
        if not rec:
            return super().qc_rows(a) + [('Position', e['position']), ('Device / app', e['device'] or 'not entered')]
        return super().qc_rows(a) + [
            ('Recording format', rec['format']),
            ('Recording date', f'{a["sessions"][0]["date"]} (from {rec["date_from"]})' if rec['date_from'] else 'not found: undated'),
            ('Recorded / skipped / analysed', f'{num(rec["recorded_s"])} s / {num(rec["skipped_s"])} s / {num(rec["analysed_s"])} s'),
            ('Intervals in the analysed part / kept', f'{rec["n_rr"]} / {rec["n_nn"]}'),
            ('SDNN, pNN50 (shown, not compared)', f'{num(rec["sdnn_ms"])} ms, {num(rec["pnn50_pct"])} %'),
            ('Not used from the recording', ' | '.join(rec['not_used']) or 'nothing'),
            ('Position (from the shelf\'s compatibility key)', e['position']),
            ('Recording quality', rec['quality'])]


# ------------------------------------------------------------------ recovery blood markers (typed lab results)
BLOOD_MARKERS = [   # (field, catalogue key in P01 biomarkers, metric id, label, units offered)
    ('ck', 'creatine_kinase', 'blood.ck', 'Creatine kinase (CK)', ('U/L', 'IU/L', 'ukat/L')),
    ('crp', 'c_reactive_protein', 'blood.crp', 'C-reactive protein (CRP)', ('mg/L', 'mg/dL')),
    ('urea', 'urea_nitrogen', 'blood.bun', 'Urea nitrogen (BUN)', ('mg/dL', 'mmol/L')),
    ('cortisol', 'cortisol', 'blood.cortisol', 'Cortisol (morning)', ('ug/dL', 'nmol/L')),
    ('testosterone', 'testosterone', 'blood.testosterone', 'Testosterone (total)', ('ng/dL', 'nmol/L')),
]
BLOOD_METRICS = [
    MetricConfig('blood.ck', 'Creatine kinase (CK)', 'U/L', transform='log'),
    MetricConfig('blood.crp', 'C-reactive protein (CRP)', 'mg/L', transform='log'),
    MetricConfig('blood.bun', 'Urea nitrogen (BUN)', 'mg/dL'),
    MetricConfig('blood.cortisol', 'Cortisol (morning)', 'ug/dL'),
    MetricConfig('blood.testosterone', 'Testosterone (total)', 'ng/dL'),
    MetricConfig('blood.t_c_ratio', 'Testosterone : cortisol molar ratio (x1000)', 'ratio x1000'),
]
KIND_BY_METRIC.update({m.metric_id: 'measured' for m in BLOOD_METRICS})
KIND_BY_METRIC.update({'blood.t_c_ratio': 'measured-derived'})
SAMPLE_TIMES = ('morning_fasted', 'after_training')


class RecoveryBloodAdapter(_TypedAdapter):
    module_id, name, part, noun = 'recovery_blood', 'Recovery blood markers', 'recovery_blood', 'blood test'
    engine_version = 'atlas-recovery-blood/1.2.0'
    metrics = BLOOD_METRICS
    suffixes = ('.json', '.pdf')
    entry_form = 'recovery_blood'
    entry_options = {'markers': [{'id': f, 'label': lab, 'units': list(units)} for f, _, _, lab, units in BLOOD_MARKERS],
                     'sample_times': list(SAMPLE_TIMES), 'sexes': ['male', 'female', 'not given']}
    intake_note = ('Upload the lab report PDF ("+ Baseline lab report" or "+ Testing lab report"). Atlas reads CK, CRP, urea, '
                   'cortisol and testosterone with their units, the lab\'s ranges and the draw date. Anything it cannot read for '
                   'sure is left out of the statistics and listed in the report.')
    settings = [{'id': 'protocol', 'label': 'Sample timing (compatibility key)', 'type': 'text', 'default': 'morning_fasted',
                 'help': 'Morning fasted samples are compared only with morning fasted samples.'}]
    default_params = {'protocol': 'morning_fasted'}
    limitations = [
        'Timing matters more than for most markers: CK, urea and CRP rise for 1-3 days after hard or eccentric work, '
        'cortisol falls through the day. Take samples at the same time (morning, fasted, rested) and note the hours since '
        'the last hard session (Hecksteden et al., PLoS One 2016;11:e0148810).',
        'Athletes often sit above general reference ranges for CK (athlete intervals 82-1083 U/L in men and 47-513 U/L '
        'in women: Mougios, Br J Sports Med 2007;41:674-678), so the personal baseline is the main comparison; the '
        'standard adult range is context only.',
        'No single blood marker diagnoses overreaching or overtraining (Meeusen et al., Med Sci Sports Exerc '
        '2013;45:186-205). The T:C criterion of a 30 % fall was defined for FREE testosterone (Adlercreutz et al. 1986); '
        'this uses total testosterone, so treat it as context.',
        'Lab methods differ: keep the same lab for one athlete. Values outside a reference range belong with a doctor.',
    ]
    method_html = ('<p class="note">Each typed value is converted to one standard unit with the P01 Biomarkers catalogue '
                   '(the same factors and Mayo Clinic Laboratories ranges as P01; for example cortisol nmol/L / 27.59 = '
                   'mcg/dL, testosterone nmol/L / 0.03467 = ng/dL, urea mmol/L x 2.801 = BUN mg/dL). CK and CRP are '
                   'compared on a log scale (right-skewed). T:C = testosterone (nmol/L) / cortisol (nmol/L) x 1000. '
                   'Fatigue-dependent markers in simulated training camps were CK (team and strength sports), urea and '
                   'CRP (endurance), with large differences between athletes, which is why the comparison is with the '
                   'athlete\'s own results (Hecksteden et al. 2016).</p>')
    CONTEXT = {}
    MARKERS = BLOOD_MARKERS
    FIELDS = None            # labpdf field map; None = labpdf.P05_FIELDS
    MARKER_WORDS = 'CK, CRP, urea, cortisol or testosterone'

    def clean(self, e):
        from . import biomarkers
        out = {'date': _date(e.get('date')), 'sex': str(e.get('sex') or 'not given').strip().lower(),
               'sample_time': str(e.get('sample_time') or 'morning_fasted').strip().lower(),
               'hours_since_training': _num(e.get('hours_since_training'), 'Hours since the last hard session', 0, 240),
               'markers': {}}
        if out['sex'] not in ('male', 'female', 'not given'):
            raise AdapterInputError('Sex must be male, female or not given (used only to pick the reference range).')
        if out['sample_time'] not in SAMPLE_TIMES:
            raise AdapterInputError(f'Sample time must be one of {", ".join(SAMPLE_TIMES)}.')
        for f, key, mid, label, units in self.MARKERS:
            v = _num(e.get(f), label, 0, 100000)
            if v is None:
                continue
            unit = str(e.get(f'{f}_unit') or units[0]).strip()
            st = biomarkers.standardise_key(key, unit)
            if st is None or unit.lower().replace('\u00b5', 'u').replace('mcg', 'ug') not in [u.lower() for u in units]:
                raise AdapterInputError(f'{label}: unit {unit!r} is not supported here (use {", ".join(units)}).')
            lo = _num(e.get(f'{f}_ref_low'), f'{label} reference low', 0, 1e6)
            hi = _num(e.get(f'{f}_ref_high'), f'{label} reference high', 0, 1e6)
            if lo is not None and hi is not None and lo > hi:
                raise AdapterInputError(f'{label}: the reference range low value is above the high value.')
            out['markers'][f] = {'value': v, 'unit': unit, 'std': v * st[3], 'std_unit': st[2], 'key': key,
                                 'ref_low': None if lo is None else lo * st[3], 'ref_high': None if hi is None else hi * st[3],
                                 'assay': str(e.get(f'{f}_assay') or '').strip()[:40],
                                 'lab_flag': str(e.get(f'{f}_lab_flag') or '').strip()[:12]}
        if not out['markers']:
            raise AdapterInputError('Type at least one lab result.')
        pdf = e.get('lab_pdf')
        if pdf is not None:
            if not isinstance(pdf, dict) or not re.fullmatch(r'[0-9a-f]{64}', str(pdf.get('sha256') or '')):
                raise AdapterInputError('The lab PDF record in this entry is incomplete (sha256 missing).')
            corr = pdf.get('corrections') or []
            out['lab_pdf'] = {'file_name': str(pdf.get('file_name') or '')[:120], 'sha256': pdf['sha256'],
                              'parser': str(pdf.get('parser') or '')[:40],
                              'corrections': [{k: str(c.get(k, ''))[:80] for k in ('field', 'read', 'saved')} for c in corr[:20] if isinstance(c, dict)],
                              'unread': [str(x)[:160] for x in (pdf.get('unread') or [])[:20]],
                              'checked_by_coach': bool(pdf.get('checked_by_coach')),
                              'automatic': bool(pdf.get('automatic')),
                              'not_used': [str(x)[:300] for x in (pdf.get('not_used') or [])[:40]],
                              'pdf_fasting': str(pdf.get('pdf_fasting') or '')[:4],
                              'pdf_collection_time': str(pdf.get('pdf_collection_time') or '')[:5]}
        return out

    def values_for(self, e):
        from . import biomarkers
        v = {m.metric_id: None for m in self.metrics}
        notes, ctx = [], {}
        for f, key, mid, label, _ in self.MARKERS:
            m = e['markers'].get(f)
            if not m:
                continue
            v[mid] = m['std']
            rng = biomarkers.standard_range(key, e['sex'])
            from_lab = m.get('ref_low') is not None or m.get('ref_high') is not None
            if from_lab:
                rng = (m.get('ref_low'), m.get('ref_high'), "the lab's own reference range from the report")
            if rng is None:
                ctx[mid] = 'Standard range needs the athlete\'s sex.'
            else:
                lo, hi, src = rng
                flag = biomarkers.lab_range_flag(m['std'], lo, hi)
                span = (f'{num(lo)} to {num(hi)}' if lo is not None and hi is not None
                        else f'up to {num(hi)}' if hi is not None else f'{num(lo)} or more')
                ctx[mid] = (f'{biomarkers.LAB_TEXT[flag]} ({span} {m["std_unit"]}, {src.split(" (")[0]}). '
                            f'{"From the lab report" if e.get("lab_pdf") else "Typed"}: {num(m["value"])} {m["unit"]}'
                            + (f', assay {m["assay"]}' if m.get('assay') else '') + '.')
                if flag != 'within_lab_range':
                    side = 'above' if flag == 'above_lab_range' else 'below'
                    which = "the lab's reference range" if from_lab else 'the standard adult reference range'
                    notes.append(f'{label} is {side} {which}: context only, not a diagnosis; '
                                 'a doctor should review values outside lab ranges.')
        t, c = e['markers'].get('testosterone'), e['markers'].get('cortisol')
        if t and c and c['std'] > 0:
            v['blood.t_c_ratio'] = (t['std'] * 0.03467) / (c['std'] * 27.59) * 1000
        if e['sample_time'] != 'morning_fasted':
            notes.append('Not a morning fasted sample: compared only with other after-training samples.')
        e['_context'] = ctx
        return v, notes, 'valid'

    def describe_inputs(self, names):
        ok = [n for n in names if n.lower().endswith(('.json', '.pdf'))]
        return {'ready': bool(ok), 'missing': [] if ok else ['the lab report PDF']}

    def _p05_key(self):
        return {k: v[0] for k, v in self._fields().items()}

    def _fields(self):
        from . import labpdf
        return self.FIELDS if self.FIELDS is not None else labpdf.P05_FIELDS

    def entry_from_pdf(self, data: bytes, file_name: str, params: dict) -> dict:
        """Owner (2026-12-05): the coach only uploads the lab report PDF. Values the reader is sure of are used; the
        rest is left out of the statistics and listed in the report. Nothing is guessed."""
        from . import labpdf
        parsed = labpdf.read_lab_pdf(data, file_name)
        p05 = labpdf.for_p05(parsed, self._fields())
        P05_KEY = self._p05_key()
        proto = str(params.get('protocol') or 'morning_fasted')
        e = {'date': labpdf.draw_date_iso(parsed), 'sex': parsed.get('sex') or 'not given',
             'sample_time': proto if proto in SAMPLE_TIMES else 'morning_fasted', 'synthetic': parsed['synthetic']}
        for f, x in p05.items():
            if x['status'] != 'ok' or x['value'] is None:
                continue
            e.update({f: x['value'], f'{f}_unit': x['unit'], f'{f}_ref_low': x['ref_low'], f'{f}_ref_high': x['ref_high'],
                      f'{f}_assay': x['assay'], f'{f}_lab_flag': x['lab_flag']})
        left = labpdf.not_used(parsed)
        for f, x in p05.items():   # mapping issues (unit not convertible, urea conversion is fine) that the generic list misses
            if x['status'] != 'ok' and not any(x['report_name'] in t for t in left):
                left.append(f'{x["report_name"]}: "{x["reported"]}". ' + ' '.join(x['issues']))
        found = {f for f in p05} | {P05_KEY.get(u['marker_key']) for u in parsed.get('unread', [])}
        for f, _, _, label, _ in self.MARKERS:
            if f not in found:
                left.append(f'{label}: not found in this PDF.')
        e['lab_pdf'] = {'file_name': file_name, 'sha256': parsed['sha256'], 'parser': parsed['parser'], 'automatic': True,
                        'not_used': left, 'unread': [], 'corrections': [], 'pdf_fasting': parsed.get('fasting') or '',
                        'pdf_collection_time': parsed.get('collection_time') or ''}
        if not any(k in e for k, *_ in self.MARKERS):
            raise AdapterInputError(f'{file_name}: no {self.MARKER_WORDS} result could be read for sure. '
                                    + ' '.join(left[:6]))
        return e

    def analyze(self, folder, names, params):
        import hashlib
        pdfs = [n for n in names if n.lower().endswith('.pdf')]
        if len(pdfs) > 1:
            raise AdapterInputError(f'One lab report PDF per session (found {len(pdfs)}).')
        if pdfs and not [n for n in names if n.lower().endswith('.json')]:
            raw = self.entry_from_pdf((folder / pdfs[0]).read_bytes(), pdfs[0], params)
            e = self.clean(raw)
            vals, notes, quality = self.values_for(e)
            rec = e['lab_pdf']
            if rec['pdf_fasting'] == 'no' or (rec['pdf_collection_time'] and rec['pdf_collection_time'] >= '10:00'):
                notes.append(f'The PDF shows collection at {rec["pdf_collection_time"] or "an unknown time"}, fasting '
                             f'{rec["pdf_fasting"] or "not stated"}; it is compared as a {e["sample_time"].replace("_", " ")} sample '
                             'because that is this shelf\'s sample timing.')
            if rec['not_used']:
                notes.append(f'{len(rec["not_used"])} item(s) from the PDF were left out of the statistics; see "Not used from '
                             'the PDF" in the quality section.')
            sess = {'session_id': f'{pdfs[0]}#{e["date"] or 1}', 'date': e['date'], 'quality': quality, 'values': vals,
                    'detail': {'entry': e, 'context': e.pop('_context', {})}}
            return {'engine_version': self.engine_version, 'params': params, 'sessions': [sess],
                    'source': {'form': 'lab report PDF, read automatically', 'file': pdfs[0], 'lab_pdf': pdfs[0],
                               'synthetic': bool(raw.get('synthetic'))},
                    'detail': {'quality': worst_quality([quality])}, 'notes': notes}
        res = super().analyze(folder, [n for n in names if n not in pdfs], params)
        sess = res['sessions'][0]
        e = sess['detail']['entry']
        sess['detail']['context'] = e.pop('_context', {})
        rec = e.get('lab_pdf')
        if pdfs and not rec:
            raise AdapterInputError(f'{pdfs[0]}: a lab PDF must go through the review step. Use "+ Enter baseline session" '
                                    'or "+ Enter testing session", read the PDF there and confirm the values.')
        if rec:
            if not pdfs:
                raise AdapterInputError(f'The entry was read from {rec["file_name"] or "a lab PDF"}, but that PDF is not on '
                                        'this shelf.')
            digest = hashlib.sha256((folder / pdfs[0]).read_bytes()).hexdigest()
            if digest != rec['sha256']:
                raise AdapterInputError(f'{pdfs[0]} is not the PDF the values were read from (SHA-256 differs).')
            res['source'].update({'form': 'lab report PDF, values checked in the entry form', 'lab_pdf': pdfs[0]})
            if rec['corrections']:
                res['notes'].append(f'{len(rec["corrections"])} value(s) were corrected by the coach after reading the PDF: '
                                    + '; '.join(f'{c["field"]} {c["read"] or "(not read)"} -> {c["saved"]}' for c in rec['corrections']) + '.')
        else:
            res['notes'].append('Values were typed without a lab report PDF.')
        return res

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            ctx = sess['detail'].get('context') or {}
            e = sess['detail']['entry']
            out.append(f'<h3>{esc(sess.get("date") or "Undated")} · {esc(e["sample_time"].replace("_", " "))}'
                       + (f' · {num(e["hours_since_training"])} h after the last hard session' if e.get('hours_since_training') is not None else '')
                       + '</h3>')
            out.append(render.table(['Marker', 'Standardised result', 'Reference range (context, not a diagnosis)'],
                                    [[esc(m.label), f'{num(sess["values"].get(m.metric_id))} {esc(m.unit)}', esc(ctx.get(m.metric_id, ''))]
                                     for m in self.metrics if sess['values'].get(m.metric_id) is not None]))
        out.append('<div class="card"><strong>Recovery reading.</strong> CK, urea and CRP above the athlete\'s own range '
                   'usually mean muscle damage or load that has not cleared yet; a falling testosterone : cortisol ratio is '
                   'associated with high training stress. These are associations to read with training, sleep and how the '
                   'athlete feels, not a diagnosis (Hecksteden et al. 2016; Meeusen et al. 2013).</div>')
        return ''.join(out)

    def qc_rows(self, a):
        e = a['sessions'][0]['detail']['entry']
        rec = e.get('lab_pdf') or {}
        if rec.get('automatic'):
            s = a['source']
            base = [('File', s['file']), ('Input form', s['form']), ('Synthetic', 'yes' if s.get('synthetic') else 'no')]
        else:
            base = super().qc_rows(a)
        if rec.get('automatic'):
            pdf_rows = [('Lab report PDF', f'{a["source"].get("lab_pdf")} (SHA-256 {rec["sha256"][:16]}..., read automatically with {rec["parser"]})'),
                        ('Not used from the PDF (left out of the statistics)', ' | '.join(rec['not_used']) or 'nothing: every result was read'),
                        ('Collection on the PDF', f'{rec["pdf_collection_time"] or "time not stated"}, fasting {rec["pdf_fasting"] or "not stated"}')]
        elif rec:
            pdf_rows = [('Lab report PDF', f'{a["source"].get("lab_pdf")} (SHA-256 {rec["sha256"][:16]}..., read with {rec["parser"]})'),
                        ('Checked against the PDF by the coach', 'yes' if rec.get('checked_by_coach') else 'no'),
                        ('Corrected after reading', '; '.join(f'{c["field"]}: {c["read"] or "not read"} -> {c["saved"]}' for c in rec['corrections']) or 'none'),
                        ('Lines the reader could not read', '; '.join(rec['unread']) or 'none')]
        else:
            pdf_rows = [('Lab report PDF', 'none (typed values)')]
        return base + pdf_rows + [('Sample time', e['sample_time']), ('Sex (for ranges)', e['sex']),
                                     ('Hours since last hard session', num(e.get('hours_since_training')) if e.get('hours_since_training') is not None else 'not entered')]


SLEEP = SleepAdapter()
WELLNESS = WellnessAdapter()
SORENESS = SorenessAdapter()
RECOVERY = RecoveryAdapter()
MORNING_HEART = MorningHeartAdapter()
RECOVERY_BLOOD = RecoveryBloodAdapter()
ADAPTERS = (SLEEP, WELLNESS, SORENESS, RECOVERY, MORNING_HEART, RECOVERY_BLOOD)
