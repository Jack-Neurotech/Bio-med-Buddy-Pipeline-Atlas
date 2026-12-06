"""P06 Psychological and behavioural: the emailed mood / motivation / stress check-in.

Owner request (2026-12-05 23:31Z): the coach clicks "Send baseline check-in" or "Send testing check-in", types the
athlete's email and sends a questionnaire on mood, motivation, stress, mindset, and open questions on how the athlete
is managing an intense workload. The answers come back into the pipeline (response window) and are filed as that
baseline or testing session. Same baseline rule as everywhere: at least 2 baselines, unlimited, 1 test per round;
an answered testing check-in is compared automatically.

What is scored, and the licence of each part (checked 2026-12-05):
- BRUMS, Brunel Mood Scale (Terry, Lane, Lane & Keohane, J Sports Sci 1999;17:861-872; Terry, Lane & Fogarty,
  Psychol Sport Exerc 2003;4:125-139). 24 mood adjectives, 0-4, six subscales of 4 items (0-16). The items are
  published in the papers and distributed openly for research and applied sport use; the norm tables are in the
  BRUMS User Guide (Terry & Lane 2010) and are NOT used here, each athlete is compared with their own baseline.
- DASS-21 stress subscale, 7 items, 0-3, past week (Lovibond & Lovibond 1995). Public domain (UNSW DASS FAQ 3).
  Conditions from the same FAQ that Atlas follows: computed scores are never shown to the athlete, no automated
  interpretation (no severity bands), and the form is reachable only through a private one-off link, the results
  going to the coach and not back to the respondent (FAQ 9 and 21).
- WHO-5 Well-Being Index, 5 items, 0-5, last two weeks (WHO 1998; Topp et al., Psychother Psychosom 2015;84:167-176).
  Free to use without permission (CORC); the 2024 WHO document carries CC BY-NC-SA 3.0 IGO (non-commercial).
- Atlas items for motivation, mindset and workload: written by Atlas, rated 0-10. They are NOT a validated scale;
  every report says so. (The Sport Motivation Scale SMS-II needs permission from the CSDT for commercial use and the
  PSS-10 a free request through MAPI ePROVIDE, so neither is included until the owner has that permission.)
- Open questions: kept word for word and shown to the coach as the athlete wrote them. Atlas does not score,
  summarise or classify them.

Atlas never diagnoses. When answers are low overall or lower than usual, the report shows one neutral line asking
the coach to check in with the athlete in person, with no clinical label.

Entry JSON: {"atlas_entry": "p06.checkin/1", "form": "atlas-checkin/1", "date", "submitted_at", "answers":
{item id: int}, "open": {question id: text}, "request_id", "synthetic"}.
"""
from __future__ import annotations

from pathlib import Path

from . import render
from .adapter_base import AdapterInputError, KIND_BY_METRIC
from .baseline import MetricConfig
from .perf_common import date as _date, read_entry, split_files, truthy
from .recovery import _TypedAdapter
from .render import esc, num

FORM_VERSION = 'atlas-checkin/1'
FAMILY = 'p06'

# ------------------------------------------------------------------ BRUMS (0-4, "How do you feel right now?")
BRUMS_SCALE = ['Not at all', 'A little', 'Moderately', 'Quite a bit', 'Extremely']
BRUMS_SUBSCALES = {
    'tension': ('Tension', ['panicky', 'anxious', 'worried', 'nervous']),
    'depression': ('Depression', ['depressed', 'downhearted', 'unhappy', 'miserable']),
    'anger': ('Anger', ['annoyed', 'bitter', 'angry', 'bad tempered']),
    'vigour': ('Vigour', ['lively', 'energetic', 'active', 'alert']),
    'fatigue': ('Fatigue', ['worn out', 'exhausted', 'sleepy', 'tired']),
    'confusion': ('Confusion', ['confused', 'mixed up', 'muddled', 'uncertain']),
}
# Published BRUMS order interleaves the subscales; this fixed order does the same so no block of one mood sits together.
BRUMS_ORDER = ['panicky', 'lively', 'confused', 'worn out', 'depressed', 'downhearted', 'annoyed', 'exhausted',
               'mixed up', 'sleepy', 'bitter', 'unhappy', 'anxious', 'worried', 'energetic', 'miserable', 'muddled',
               'nervous', 'angry', 'active', 'tired', 'bad tempered', 'alert', 'uncertain']
BRUMS_KEY = {w: k for k, (_, words) in BRUMS_SUBSCALES.items() for w in words}


def _bid(word):
    return 'brums_' + word.replace(' ', '_')


# ------------------------------------------------------------------ DASS-21 stress items (0-3, past week)
DASS_SCALE = ['Did not apply to me at all', 'Applied to me to some degree, or some of the time',
              'Applied to me to a considerable degree, or a good part of time', 'Applied to me very much, or most of the time']
DASS_STRESS = [   # DASS-21 item numbers 1, 6, 8, 11, 12, 14, 18
    ('dass_1', 'I found it hard to wind down'),
    ('dass_6', 'I tended to over-react to situations'),
    ('dass_8', 'I felt that I was using a lot of nervous energy'),
    ('dass_11', 'I found myself getting agitated'),
    ('dass_12', 'I found it difficult to relax'),
    ('dass_14', 'I was intolerant of anything that kept me from getting on with what I was doing'),
    ('dass_18', 'I felt that I was rather touchy'),
]

# ------------------------------------------------------------------ WHO-5 (0-5, last two weeks)
WHO5_SCALE = ['At no time', 'Some of the time', 'Less than half of the time', 'More than half of the time',
              'Most of the time', 'All of the time']
WHO5 = [
    ('who5_1', 'I have felt cheerful and in good spirits'),
    ('who5_2', 'I have felt calm and relaxed'),
    ('who5_3', 'I have felt active and vigorous'),
    ('who5_4', 'I woke up feeling fresh and rested'),
    ('who5_5', 'My daily life has been filled with things that interest me'),
]

# ------------------------------------------------------------------ Atlas items (0-10, past week; NOT a validated scale)
ATLAS_ITEMS = [   # (id, group, question, 0 anchor, 10 anchor)
    ('mot_drive', 'motivation', 'How motivated have you been to train?', 'not at all', 'extremely'),
    ('mot_enjoy', 'motivation', 'How much have you enjoyed your training?', 'not at all', 'very much'),
    ('mot_purpose', 'motivation', 'How clear and meaningful do your current goals feel to you?', 'not at all', 'completely'),
    ('mind_confidence', 'mindset', 'How confident are you that you can reach your current goals?', 'not at all', 'completely'),
    ('mind_control', 'mindset', 'How much in control of your preparation do you feel?', 'not at all', 'completely'),
    ('mind_focus', 'mindset', 'How well have you been able to focus in training?', 'not at all', 'completely'),
    ('mind_setbacks', 'mindset', 'When something went wrong, how quickly did you bounce back?', 'not at all', 'straight away'),
    ('load_coping', 'workload', 'How well are you coping with your current training load?', 'not at all', 'very well'),
    ('load_balance', 'workload', 'How well are you balancing training with study, work and the rest of life?', 'not at all', 'very well'),
    ('load_demand', 'demand', 'How demanding has your training been?', 'very easy', 'extremely demanding'),
    ('life_pressure', 'demand', 'How much pressure have you felt from outside sport (study, work, family, money)?', 'none', 'a great deal'),
]
ATLAS_GROUPS = {'motivation': 'Motivation', 'mindset': 'Mindset', 'workload': 'Coping with workload',
                'demand': 'Training demand and outside pressure'}

OPEN_QUESTIONS = [   # (id, question, required)
    ('open_workload', 'How are you managing your current training workload? What is going well, and what is hard right now?', True),
    ('open_pressure', 'What has been your biggest source of pressure or stress this past week, in or outside sport?', False),
    ('open_recover', 'What helps you recover or switch off when things get intense? Have you had time for it?', False),
    ('open_mindset', 'How do you feel about your progress and your next competition or goal?', False),
    ('open_coach', 'Is there anything you would like your coach to know, or to change?', False),
]
OPEN_MAX = 2000

SECTIONS = [
    {'id': 'brums', 'title': 'Your mood right now',
     'intro': 'Below is a list of words that describe feelings. Please read each one carefully. Then choose the answer '
              'which best describes HOW YOU FEEL RIGHT NOW. Make sure you answer every question.',
     'scale': BRUMS_SCALE, 'items': [(_bid(w), w) for w in BRUMS_ORDER],
     'source': 'Brunel Mood Scale (BRUMS), Terry, Lane, Lane & Keohane 1999'},
    {'id': 'dass', 'title': 'Stress over the past week',
     'intro': 'Please read each statement and choose the answer which indicates how much the statement applied to you '
              'OVER THE PAST WEEK. There are no right or wrong answers. Do not spend too much time on any statement.',
     'scale': DASS_SCALE, 'items': DASS_STRESS, 'source': 'DASS-21 stress items, Lovibond & Lovibond 1995 (public domain)'},
    {'id': 'who5', 'title': 'Well-being over the last two weeks',
     'intro': 'Please respond to each item by choosing the answer which is closest to how you have been feeling OVER '
              'THE LAST TWO WEEKS.',
     'scale': WHO5_SCALE, 'items': WHO5, 'source': 'WHO-5 Well-Being Index, World Health Organization 1998'},
]
ALL_SCALED = {i: (s['id'], len(s['scale']) - 1) for s in SECTIONS for i, _ in s['items']}
ALL_SCALED.update({i: ('atlas', 10) for i, *_ in ATLAS_ITEMS})


def questionnaire() -> dict:
    """The whole form, for the athlete page and the coach's preview."""
    return {'form': FORM_VERSION, 'sections': SECTIONS,
            'atlas_items': [{'id': i, 'group': g, 'question': q, 'lo': lo, 'hi': hi} for i, g, q, lo, hi in ATLAS_ITEMS],
            'open': [{'id': i, 'question': q, 'required': r} for i, q, r in OPEN_QUESTIONS]}


def clean_answers(answers: dict, open_answers: dict) -> tuple[dict, dict]:
    """Every scaled item must be a whole number in its range; open answers are trimmed text. Raises AdapterInputError."""
    out, missing = {}, []
    for item, (_, hi) in ALL_SCALED.items():
        v = (answers or {}).get(item)
        if v is None or (isinstance(v, str) and not v.strip()):
            missing.append(item)
            continue
        try:
            x = float(v)
        except (TypeError, ValueError):
            raise AdapterInputError(f'Answer {item} is not a number.') from None
        if x != int(x) or not 0 <= x <= hi:
            raise AdapterInputError(f'Answer {item} must be a whole number from 0 to {hi}.')
        out[item] = int(x)
    if missing:
        raise AdapterInputError(f'{len(missing)} question(s) not answered. Every rating question needs an answer.')
    texts = {}
    for qid, _, required in OPEN_QUESTIONS:
        t = str((open_answers or {}).get(qid) or '').replace('\r\n', '\n').strip()
        if len(t) > OPEN_MAX:
            raise AdapterInputError(f'Please keep each written answer under {OPEN_MAX} characters.')
        if required and not t:
            raise AdapterInputError('Please answer the first written question (how you are managing your workload).')
        texts[qid] = t
    return out, texts


def scores(a: dict) -> dict:
    v = {}
    for k, (_, words) in BRUMS_SUBSCALES.items():
        v[f'brums.{k}'] = float(sum(a[_bid(w)] for w in words))
    v['brums.tmd'] = sum(v[f'brums.{k}'] for k in ('tension', 'depression', 'anger', 'fatigue', 'confusion')) - v['brums.vigour']
    v['dass.stress_raw'] = float(sum(a[i] for i, _ in DASS_STRESS))
    v['who5.pct'] = float(sum(a[i] for i, _ in WHO5) * 4)
    for g in ATLAS_GROUPS:
        ids = [i for i, gg, *_ in ATLAS_ITEMS if gg == g]
        v[f'atlas.{g}'] = round(sum(a[i] for i in ids) / len(ids), 2)
    return v


METRICS = [
    MetricConfig('brums.tension', 'BRUMS tension (0-16, higher = more tense)', 'points'),
    MetricConfig('brums.depression', 'BRUMS depressed mood (0-16, higher = lower mood)', 'points'),
    MetricConfig('brums.anger', 'BRUMS anger (0-16)', 'points'),
    MetricConfig('brums.vigour', 'BRUMS vigour (0-16, higher = more energetic)', 'points'),
    MetricConfig('brums.fatigue', 'BRUMS fatigue (0-16, higher = more tired)', 'points'),
    MetricConfig('brums.confusion', 'BRUMS confusion (0-16)', 'points'),
    MetricConfig('brums.tmd', 'BRUMS total mood disturbance (negative moods minus vigour, -16 to 80)', 'points', pct_meaningful=False),
    MetricConfig('dass.stress_raw', 'DASS-21 stress items, raw sum (0-21, higher = more stress)', 'points'),
    MetricConfig('who5.pct', 'WHO-5 well-being (0-100, higher = better)', '%'),
    MetricConfig('atlas.motivation', 'Motivation (Atlas items, 0-10, not a validated scale)', 'points'),
    MetricConfig('atlas.mindset', 'Mindset: confidence, control, focus, bouncing back (Atlas items, 0-10, not validated)', 'points'),
    MetricConfig('atlas.workload', 'Coping with workload and life balance (Atlas items, 0-10, not validated)', 'points'),
    MetricConfig('atlas.demand', 'Training demand and outside pressure (Atlas items, 0-10, higher = more demand)', 'points'),
]
KIND_BY_METRIC.update({m.metric_id: 'self-reported' for m in METRICS})
# direction where a change is the less favourable one, used only to word the neutral follow-up line
WORSE_WHEN = {'brums.tension': 1, 'brums.depression': 1, 'brums.anger': 1, 'brums.vigour': -1, 'brums.fatigue': 1,
              'brums.confusion': 1, 'brums.tmd': 1, 'dass.stress_raw': 1, 'who5.pct': -1, 'atlas.motivation': -1,
              'atlas.mindset': -1, 'atlas.workload': -1, 'atlas.demand': 1}
FOLLOW_UP = ('Some answers in this check-in are low, or lower than usual for this athlete. Consider checking in with '
             'the athlete in person. This is a prompt for a conversation, not an assessment.')
SAFEGUARDING = ('Read the athlete\'s own words below. Atlas does not analyse them. If anything the athlete wrote worries '
                'you about their safety, follow your club\'s or organisation\'s safeguarding procedure.')


class CheckinAdapter(_TypedAdapter):
    pipeline_id = 'P06'
    module_id, name, part, noun = 'checkin', 'Mood / motivation / stress check-in', 'checkin', 'check-in'
    engine_version = 'atlas-checkin/1.0.0'
    metrics = METRICS
    entry_form = 'checkin'
    entry_options = {'questions': 24 + len(DASS_STRESS) + len(WHO5) + len(ATLAS_ITEMS), 'open_questions': len(OPEN_QUESTIONS)}
    intake_note = ('Use "+ Send baseline check-in" or "+ Send testing check-in", type the athlete\'s email and send. '
                   'The athlete answers through a private link; the answers are filed here automatically.')
    settings = [{'id': 'protocol', 'label': 'Questionnaire (compatibility key)', 'type': 'text', 'default': 'atlas_checkin_v1',
                 'help': 'Only answers to the same questionnaire version are compared.'}]
    default_params = {'protocol': 'atlas_checkin_v1'}
    limitations = [
        'Self-report: the answers depend on the athlete answering honestly and in the same situation each time '
        '(same day of the training week, before training). Athletes who expect selection consequences may under-report.',
        'BRUMS, DASS-21 stress items and WHO-5 are validated questionnaires; Atlas compares each athlete with their own '
        'earlier check-ins and does not use population norms or severity bands. The motivation, mindset and workload '
        'items were written by Atlas and are NOT a validated scale: read them as structured conversation prompts.',
        'This is monitoring, not a mental-health assessment. Atlas does not diagnose anything and does not interpret the '
        'written answers. The athlete never sees any score.',
        'BRUMS asks about mood "right now", DASS stress about the past week and WHO-5 about the last two weeks, so a single '
        'hard day moves BRUMS more than the others.',
    ]
    method_html = ('<p class="note">BRUMS (Terry et al., J Sports Sci 1999;17:861-872): 24 adjectives rated 0-4, six '
                   'subscales of 4 items (0-16); total mood disturbance = tension + depression + anger + fatigue + confusion '
                   '- vigour. DASS-21 stress items 1, 6, 8, 11, 12, 14, 18 (Lovibond &amp; Lovibond 1995, public domain) '
                   'rated 0-3, raw sum 0-21; no severity bands are applied (the DASS authors advise against automated '
                   'interpretation). WHO-5 (Topp et al., Psychother Psychosom 2015;84:167-176): five items 0-5, raw sum x 4 '
                   '= 0-100. Atlas items: mean of the 0-10 ratings in each group. Each check-in is compared with this '
                   'athlete\'s earlier check-ins of the same questionnaire version (personal baseline, z score). '
                   'Mood monitoring in athletes: Saw, Main &amp; Gastin, Br J Sports Med 2016;50:281-291.</p>')

    def clean(self, e):
        if e.get('form') not in (None, FORM_VERSION):
            raise AdapterInputError(f'This check-in was answered on form {str(e.get("form"))[:30]!r}; this engine reads {FORM_VERSION}.')
        answers, texts = clean_answers(e.get('answers') or {}, e.get('open') or {})
        return {'date': _date(e.get('date')), 'answers': answers, 'open': texts, 'submitted_at': str(e.get('submitted_at') or '')[:40],
                'request_id': str(e.get('request_id') or '')[:40], 'synthetic_note': str(e.get('synthetic_note') or '')[:400]}

    def values_for(self, e):
        v = scores(e['answers'])
        notes = []
        if v['who5.pct'] < 50:
            notes.append(FOLLOW_UP)
        return v, notes, 'valid'

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        entry, other = split_files(folder, names)
        if other or not entry:
            raise AdapterInputError('A check-in shelf holds one answered questionnaire (filed automatically when the athlete answers).')
        doc, fmeta = read_entry(folder / entry, self.part, family=FAMILY)
        e = self.clean(doc)
        vals, notes, quality = self.values_for(e)
        sess = {'session_id': f'{entry}#{e["date"] or 1}', 'date': e['date'], 'quality': quality, 'values': vals,
                'detail': {'entry': e}}
        return {'engine_version': self.engine_version, 'params': params, 'sessions': [sess],
                'source': {'form': 'emailed check-in' if e['request_id'] else fmeta['form'], 'file': entry,
                           'synthetic': fmeta['synthetic'] or truthy(doc.get('synthetic'))},
                'detail': {'quality': quality}, 'notes': notes}

    def qc_rows(self, a):
        e = a['sessions'][0]['detail']['entry']
        return super().qc_rows(a) + [('Questionnaire', FORM_VERSION), ('Answered', e['submitted_at'] or e['date'] or 'unknown'),
                                     ('Rating questions answered', f'{len(e["answers"])} of {len(ALL_SCALED)}')]

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            e, v = sess['detail']['entry'], sess['values']
            out.append(f'<h3>Check-in {esc(sess.get("date") or "undated")}</h3>')
            rows = [[esc(m.label), f'{num(v.get(m.metric_id))} {esc(m.unit)}'] for m in self.metrics if v.get(m.metric_id) is not None]
            out.append(render.table(['Score', 'Result'], rows))
            out.append('<h3>Atlas items, one by one (0-10)</h3>')
            out.append(render.table(['Question', 'Answer'], [[esc(q), f'{e["answers"][i]} <small>(0 {esc(lo)} - 10 {esc(hi)})</small>']
                                                              for i, _, q, lo, hi in ATLAS_ITEMS]))
            out.append('<h3>In the athlete\'s own words</h3><p class="note">' + esc(SAFEGUARDING) + '</p>')
            for qid, q, _ in OPEN_QUESTIONS:
                t = e['open'].get(qid) or ''
                body = esc(t).replace('\n', '<br>') if t else '<em>(left blank)</em>'
                out.append(f'<div class="card"><strong>{esc(q)}</strong><p>{body}</p></div>')
        out.append('<div class="card"><strong>Not a diagnosis.</strong> Scores are compared only with this athlete\'s own '
                   'earlier check-ins. A change is a reason to talk with the athlete, not a label. The athlete does not see '
                   'these scores.</div>')
        return ''.join(out)


ADAPTER = CheckinAdapter()
