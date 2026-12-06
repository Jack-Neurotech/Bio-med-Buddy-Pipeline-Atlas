"""P04 Endurance and performance / Strength: the weight lifted in one exercise, compared with that athlete's own
earlier sessions of the same exercise.

Input: the coach picks the exercise from a dropdown and types the weight (reps are optional). Each entry is one
session; at least 2 baseline sessions, then a testing session entered the same way. No files, no CSV. The form
stores {"atlas_entry": "p04.strength/1", "date", "exercise", "weight_kg", "reps"}. The exercise is the
compatibility key: a squat is only compared with squats.

Methods:
- Weight lifted: the weight entered for the session (for pull-ups, chin-ups and dips: the ADDED weight). This is
  the main value compared with the baselines.
- Only when the repetitions are entered: estimated one-repetition maximum (e1RM) from the best set with 1 to 10 repetitions:
  Epley (1985): e1RM = load x (1 + reps / 30); Brzycki (1993): e1RM = load x 36 / (37 - reps).
  A single (reps = 1) is the 1RM itself. Prediction is reasonably accurate up to about 10 repetitions to failure
  (Mayhew et al., J Strength Cond Res 2008;22:1570-1577); sets of more than 10 reps get no e1RM.
- Repetitions in reserve: the formulas assume the set went to failure. When RPE is given (6 to 10 on the
  repetitions-in-reserve scale of Zourdos et al., J Strength Cond Res 2016;30:267-275) the reps the lifter could
  have done are reps + (10 - RPE). Without RPE the set is taken as to failure, so e1RM may be underestimated.
- Olympic lifts (cleans, snatches, jerks) are technique-limited: no e1RM, only top set and volume.
- Body-mass exercises (pull-up, chin-up, dip): the load moved is body mass + added load. The form does not ask for
  body mass, so the added weight is compared and no e1RM is computed for them.
- Relative strength (e1RM / body mass) and volume load need body mass or several sets; they are filled only when
  an entry carries them (data imports), never estimated.
"""
from __future__ import annotations

from pathlib import Path

from . import render
from .adapter_base import Adapter, AdapterInputError, KIND_BY_METRIC, worst_quality
from .baseline import MetricConfig
from .perf_common import date as _date, num as _num, read_entry, split_files, truthy
from .render import esc, num

ENGINE_VERSION = 'atlas-strength/1.0.0'
MAX_REPS_E1RM = 10

# id, label, kind: barbell | olympic | bodymass | unilateral | machine
EXERCISES = [
    ('back_squat', 'Back squat', 'barbell'), ('front_squat', 'Front squat', 'barbell'),
    ('deadlift', 'Deadlift', 'barbell'), ('trap_bar_deadlift', 'Trap-bar deadlift', 'barbell'),
    ('romanian_deadlift', 'Romanian deadlift', 'barbell'), ('hip_thrust', 'Hip thrust', 'barbell'),
    ('bench_press', 'Bench press', 'barbell'), ('overhead_press', 'Overhead press', 'barbell'),
    ('push_press', 'Push press', 'barbell'), ('bent_over_row', 'Bent-over row', 'barbell'),
    ('bulgarian_split_squat', 'Bulgarian split squat (per leg)', 'unilateral'),
    ('leg_press', 'Leg press', 'machine'),
    ('pull_up', 'Pull-up (body mass + added load)', 'bodymass'), ('chin_up', 'Chin-up (body mass + added load)', 'bodymass'),
    ('dip', 'Dip (body mass + added load)', 'bodymass'),
    ('power_clean', 'Power clean', 'olympic'), ('hang_clean', 'Hang clean', 'olympic'),
    ('clean_and_jerk', 'Clean and jerk', 'olympic'), ('snatch', 'Snatch', 'olympic'),
]
EX = {e[0]: {'label': e[1], 'kind': e[2]} for e in EXERCISES}

METRICS = [
    MetricConfig('strength.top_set_kg', 'Weight lifted', 'kg'),
    MetricConfig('strength.e1rm_epley_kg', 'Estimated 1RM, Epley (needs reps)', 'kg'),
    MetricConfig('strength.e1rm_brzycki_kg', 'Estimated 1RM, Brzycki (needs reps)', 'kg'),
    MetricConfig('strength.e1rm_rel_bm', 'Relative strength (Epley e1RM / body mass)', 'x body mass'),
    MetricConfig('strength.volume_load_kg', 'Volume load (sum of load x reps)', 'kg'),
    MetricConfig('strength.total_reps', 'Total repetitions', 'reps'),
]
KIND_BY_METRIC.update({m.metric_id: 'measured-derived' for m in METRICS})
KIND_BY_METRIC.update({'strength.top_set_kg': 'measured', 'strength.total_reps': 'measured'})


def exercise_key(raw) -> str:
    key = str(raw or '').strip().lower().replace(' ', '_').replace('-', '_')
    if not key:
        raise AdapterInputError('Choose the exercise.')
    if key in EX:
        return key
    if key.startswith('other_') and 6 < len(key) <= 40 and key.replace('_', '').isalnum():
        return key    # custom exercise from the form ("other_<name>"): treated as a barbell/machine lift
    raise AdapterInputError(f'Unknown exercise {str(raw)[:30]!r}. Pick one from the list or "other_<name>".')


def epley(load, reps):
    return load if reps == 1 else load * (1 + reps / 30.0)


def brzycki(load, reps):
    return load if reps == 1 else load * 36.0 / (37.0 - reps)


def session_from(entry: dict) -> dict:
    """entry: {date, exercise, bodyweight_kg, sets:[{load_kg, reps, rpe}]} -> session values + detail."""
    ex = exercise_key(entry.get('exercise'))
    kind = EX.get(ex, {'kind': 'barbell'})['kind']
    bm = _num(entry.get('bodyweight_kg'), 'Body mass (kg)', 30, 250)
    if entry.get('sets') is None:      # the entry form: one weight (+ optional reps)
        sets_in = [{'load_kg': entry.get('weight_kg'), 'reps': entry.get('reps')}]
        label = 'Weight'
    else:                              # data import with several sets
        sets_in, label = entry.get('sets'), None
    if not isinstance(sets_in, list) or not sets_in:
        raise AdapterInputError('Enter the weight.')
    if len(sets_in) > 50:
        raise AdapterInputError('At most 50 sets per session.')
    sets, notes = [], []
    for i, s in enumerate(sets_in, start=1):
        if not isinstance(s, dict):
            raise AdapterInputError(f'Set {i} must have load_kg.')
        name = label or f'Set {i} load'
        load = _num(s.get('load_kg'), f'{name} (kg)', 0 if kind == 'bodymass' else 0.5, 600, required=True)
        reps = _num(s.get('reps'), f'{"Repetitions" if label else f"Set {i} repetitions"}', 1, 100)
        if reps is not None and reps != int(reps):
            raise AdapterInputError('Repetitions must be a whole number.')
        rpe = _num(s.get('rpe'), f'Set {i} RPE', 6, 10)
        moved = load + (bm if kind == 'bodymass' and bm is not None else 0.0)
        rir = (10.0 - rpe) if rpe is not None else 0.0
        sets.append({'set': i, 'load_kg': load, 'system_kg': moved, 'reps': None if reps is None else int(reps), 'rpe': rpe,
                     'reps_possible': None if reps is None else int(reps) + rir})
    vals = {m.metric_id: None for m in METRICS}
    vals['strength.top_set_kg'] = max(s['load_kg'] for s in sets)
    if len(sets) > 1 and all(s['reps'] for s in sets):
        vals['strength.volume_load_kg'] = sum(s['system_kg'] * s['reps'] for s in sets)
        vals['strength.total_reps'] = float(sum(s['reps'] for s in sets))
    best = None
    if all(s['reps'] is None for s in sets):
        notes.append('Only the weight was entered, so the weight itself is compared. Enter the repetitions too if you '
                     'want an estimated 1RM (formulas need reps).')
    elif kind == 'bodymass' and bm is None:
        notes.append(f'{EX[ex]["label"]}: the added weight is compared. No e1RM, because the load moved also includes '
                     'body mass, which the form does not ask for.')
    elif kind == 'olympic':
        notes.append(f'{EX[ex]["label"]} is an Olympic lift: technique limits the load, so repetition formulas do not '
                     'estimate its 1RM. Only top set and volume are reported.')
    else:
        usable = [s for s in sets if s['reps_possible'] is not None and s['reps_possible'] <= MAX_REPS_E1RM]
        for s in usable:
            s['e1rm_epley'] = epley(s['system_kg'], s['reps_possible'])
            s['e1rm_brzycki'] = brzycki(s['system_kg'], s['reps_possible'])
        if usable:
            best = max(usable, key=lambda s: s['e1rm_epley'])
            vals['strength.e1rm_epley_kg'] = best['e1rm_epley']
            vals['strength.e1rm_brzycki_kg'] = best['e1rm_brzycki']
            if bm:
                vals['strength.e1rm_rel_bm'] = best['e1rm_epley'] / bm
        else:
            notes.append(f'No set with {MAX_REPS_E1RM} or fewer repetitions (to failure): the 1RM formulas are not '
                         'accurate above that, so no e1RM is computed.')
        if usable and any(s['rpe'] is None for s in usable):
            notes.append('The e1RM assumes the reps were taken to failure. If reps were left in reserve, it underestimates the 1RM.')
    quality = 'valid'
    return {'exercise': ex, 'kind': kind, 'bodyweight_kg': bm, 'sets': sets, 'best_set': best['set'] if best else None,
            'values': vals, 'quality': quality, 'notes': notes}


class StrengthAdapter(Adapter):
    pipeline_id, module_id, name = 'P04', 'strength', 'Strength'
    engine_version = ENGINE_VERSION
    metrics = METRICS
    suffixes = ('.json',)
    one_test_per_protocol = True   # athlete run: one comparison per exercise / event / session type
    entry_form = 'strength'
    entry_options = {'exercises': [{'id': e[0], 'label': e[1], 'kind': e[2]} for e in EXERCISES]}
    intake_note = ('Use "+ Enter baseline session" or "+ Enter testing session": pick the exercise and type the weight '
                   '(reps optional).')
    settings = [{'id': 'protocol', 'label': 'Exercise (compatibility key)', 'type': 'text', 'default': 'back_squat',
                 'help': 'Only sessions of the same exercise are compared. The entry form sets it from the exercise you pick.'}]
    default_params = {'protocol': 'back_squat'}
    limitations = [
        'The main value is the weight entered. e1RM (only with reps) is an estimate, not a tested 1RM. Different formulas give different numbers; they are '
        'kept as separate metrics. Accuracy falls with more repetitions, and the formulas were derived for sets to failure.',
        'Technique, range of motion, equipment (belt, sleeves, bar) and rest between sets change what a load means. '
        'Log every session the same way.',
        'Weights are what the coach entered; Atlas does not check them against video or a force plate.',
        'This report describes training data. It does not prescribe loads and is not a medical assessment.',
    ]
    method_html = '<p class="note">' + esc(__doc__.split('Methods:')[1].strip()).replace('\n', '<br>') + '</p>'

    def trend_metrics(self, metrics):
        return ['strength.top_set_kg', 'strength.e1rm_epley_kg']

    def protocol_label(self, params):
        p = str(params.get('protocol', ''))
        return f'{p} ({EX[p]["label"]})' if p in EX else p

    def title_tag(self, params):
        p = str(params.get('protocol', ''))
        return EX[p]['label'] if p in EX else p.removeprefix('other_').replace('_', ' ')

    def describe_inputs(self, names):
        ok = [n for n in names if n.lower().endswith(self.suffixes)]
        return {'ready': bool(ok), 'missing': [] if ok else ['a strength session (exercise + weight, entered in the form)']}

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        entry_name, other = split_files(folder, names)
        if other:
            raise AdapterInputError('Strength takes no video. Remove it from this shelf.')
        if not entry_name:
            raise AdapterInputError(self.intake_note)
        doc, fmeta = read_entry(folder / entry_name, 'strength')
        entries = [doc]
        sessions, notes = [], []
        for k, e in enumerate(entries, start=1):
            s = session_from(e)
            d = _date(e.get('date'))
            sessions.append({'session_id': f'{entry_name}#{d or k}', 'date': d, 'quality': s['quality'], 'values': s['values'],
                             'detail': {k2: s[k2] for k2 in ('exercise', 'kind', 'bodyweight_kg', 'sets', 'best_set')}})
            notes += [n for n in s['notes'] if n not in notes]
        exs = {s['detail']['exercise'] for s in sessions}
        return {'engine_version': ENGINE_VERSION, 'params': params, 'sessions': sessions,
                'source': {'form': fmeta['form'], 'file': entry_name, 'exercise': next(iter(exs)),
                           'synthetic': fmeta['synthetic'] or any(truthy(e.get('synthetic')) for e in entries)},
                'detail': {'quality': worst_quality([s['quality'] for s in sessions])}, 'notes': notes}

    def qc_rows(self, a):
        s = a['source']
        ex = s['exercise']
        return [('File', s['file']), ('Input form', s['form']), ('Synthetic', 'yes' if s.get('synthetic') else 'no'),
                ('Exercise', EX.get(ex, {'label': ex})['label']), ('Exercise type', EX.get(ex, {'kind': 'barbell'})['kind']),
                ('Sets entered', sum(len(x['detail']['sets']) for x in a['sessions']))]

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            d = sess['detail']
            bm = d['kind'] == 'bodymass' and d['bodyweight_kg'] is not None
            out.append(f'<h3>{esc(sess.get("date") or "Undated")} · {esc(EX.get(d["exercise"], {"label": d["exercise"]})["label"])}'
                       f'{" · body mass " + num(d["bodyweight_kg"]) + " kg" if d["bodyweight_kg"] else ""}</h3>')
            if len(d['sets']) == 1:
                s1 = d['sets'][0]
                out.append(render.table(['Input', 'Value'], [['Weight (kg)' + (' added' if d['kind'] == 'bodymass' else ''), num(s1['load_kg'])],
                                                             ['Repetitions', num(s1['reps']) if s1['reps'] else 'not entered']]))
            else:
                out.append(render.table(
                ['Set', 'Load (kg)'] + (['Load moved incl. body mass (kg)'] if bm else []) + ['Reps', 'RPE', 'Reps possible', 'e1RM Epley', 'e1RM Brzycki'],
                [[('<strong>%d (best)</strong>' % s['set']) if s['set'] == d['best_set'] else str(s['set']), num(s['load_kg'])]
                 + ([num(s['system_kg'])] if bm else [])
                 + [num(s['reps']), num(s['rpe']), num(s['reps_possible']), num(s.get('e1rm_epley')), num(s.get('e1rm_brzycki'))]
                 for s in d['sets']]))
            out.append(render.table(['Value', 'Result'], [[esc(m.label), f'{num(sess["values"].get(m.metric_id))} {esc(m.unit)}']
                                                          for m in METRICS if sess['values'].get(m.metric_id) is not None]))
        return ''.join(out)


ADAPTER = StrengthAdapter()
