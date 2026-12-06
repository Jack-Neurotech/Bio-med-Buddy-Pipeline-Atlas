"""P09 Injury risk (owner request 2026-12-06 00:35Z): blood markers from the lab report PDF, EEG files, and the
screening tests with the best published evidence, each against the athlete's own baseline.

What the evidence supports (and what it does not):
- No test predicts an individual athlete's injury well: risk factors found in groups give poor individual prediction
  (Bahr, Br J Sports Med 2016;50:776-780). Atlas therefore shows CHANGES from the athlete's own baseline and the
  published association for each measure. It never gives an injury-risk score or a diagnosis.
- Blood (bone stress and tissue load): low 25(OH)D is associated with stress fractures (Ruohola et al. 2006, <75
  nmol/L in Finnish recruits; Davey et al. 2016, <50 nmol/L in Royal Marine recruits; supplementation lowered stress
  fractures by about 20 % in female Navy recruits, Lappe et al. 2008). Low ferritin and haemoglobin and low sex
  hormones are markers of low energy availability (REDs), which raises bone stress injury risk (Mountjoy et al., IOC
  consensus, Br J Sports Med 2023). CK and CRP reflect recent muscle damage and inflammation (load not yet cleared).
- EEG: no EEG measure is validated to predict musculoskeletal injury; brain-imaging and neurocognitive differences in
  people who later injure an ACL come from very small studies (scoping review, 16 studies, n = 295). Concussion
  roughly doubles the risk of a musculoskeletal injury in the following year (McPherson et al. 2019 meta-analysis),
  and EEG is a research tool for concussion, not a diagnostic test (Patricios et al., Amsterdam consensus, Br J Sports
  Med 2023). So the EEG part compares a resting recording with the athlete's own pre-season baseline recordings and
  says how far it moved; a change belongs with the clinical concussion assessment.
- Screening tests (typed): previous injury (the most consistent risk factor, Hagglund et al. 2006), Nordic hamstring
  eccentric force (lower force, higher hamstring strain risk: Opar et al. 2015), hip adduction : abduction strength
  (ratio below 80 % with a 17-fold groin strain risk in one NHL team: Tyler et al. 2001), single-leg hop limb
  symmetry (passing return-to-sport criteria including hop LSI >= 90 % cut re-injury after ACL reconstruction:
  Grindem et al. 2016), Y-balance anterior reach difference (> 4 cm with a 2.5-fold lower-limb injury risk in high
  school basketball: Plisky et al. 2006) and simple reaction time (slower in athletes who later injured an ACL:
  Swanik et al. 2007).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from . import render
from .adapter_base import AdapterInputError, KIND_BY_METRIC
from .baseline import MetricConfig
from .perf_common import date as _date, num as _num, read_entry, split_files, truthy
from .recovery import RecoveryBloodAdapter, _TypedAdapter
from .render import esc, num

FAMILY = 'p09'

# ------------------------------------------------------------------ blood markers from the lab report PDF
INJURY_MARKERS = [   # (field, catalogue key, metric id, label, units)
    ('vitd', '25_oh_vitamin_d', 'inj.vitd', '25-OH vitamin D', ('nmol/L', 'ng/mL')),
    ('ferritin', 'ferritin', 'inj.ferritin', 'Ferritin', ('ng/mL', 'ug/L')),
    ('hb', 'haemoglobin', 'inj.hb', 'Haemoglobin', ('g/dL', 'g/L', 'mmol/L')),
    ('ck', 'creatine_kinase', 'inj.ck', 'Creatine kinase (CK)', ('U/L', 'IU/L', 'ukat/L')),
    ('crp', 'c_reactive_protein', 'inj.crp', 'C-reactive protein (CRP)', ('mg/L', 'mg/dL')),
    ('testosterone', 'testosterone', 'inj.testosterone', 'Testosterone (total)', ('ng/dL', 'nmol/L')),
]
INJURY_FIELDS = {key: (f, units) for f, key, _, _, units in INJURY_MARKERS}
BLOOD_METRICS = [
    MetricConfig('inj.vitd', '25-OH vitamin D', 'nmol/L'),
    MetricConfig('inj.ferritin', 'Ferritin', 'ng/mL', transform='log'),
    MetricConfig('inj.hb', 'Haemoglobin', 'g/dL'),
    MetricConfig('inj.ck', 'Creatine kinase (CK)', 'U/L', transform='log'),
    MetricConfig('inj.crp', 'C-reactive protein (CRP)', 'mg/L', transform='log'),
    MetricConfig('inj.testosterone', 'Testosterone (total)', 'ng/dL'),
]
KIND_BY_METRIC.update({m.metric_id: 'measured' for m in BLOOD_METRICS})
BLOOD_EVIDENCE = {
    'inj.vitd': 'Bone stress: below 50-75 nmol/L (20-30 ng/mL) is associated with more stress fractures in recruits '
                '(Ruohola 2006; Davey 2016); vitamin D + calcium cut them by about 20 % (Lappe 2008).',
    'inj.ferritin': 'Low iron stores are a marker of low energy availability (REDs), linked to bone stress injury (IOC 2023).',
    'inj.hb': 'Low haemoglobin with low ferritin points to iron deficiency anaemia (REDs marker, IOC 2023).',
    'inj.ck': 'High CK means recent muscle damage that has not cleared; read with the training of the last 1-3 days.',
    'inj.crp': 'Raised CRP means inflammation (hard training, illness, injury); not specific.',
    'inj.testosterone': 'Low sex hormones are REDs markers (IOC 2023); in women, menstrual history is the key sign.',
}


class InjuryBloodAdapter(RecoveryBloodAdapter):
    pipeline_id = 'P09'
    module_id, name, part, noun = 'injury_blood', 'Blood markers linked to injury risk', 'injury_blood', 'blood test'
    engine_version = 'atlas-injury-blood/1.0.0'
    metrics = BLOOD_METRICS
    MARKERS = INJURY_MARKERS
    FIELDS = INJURY_FIELDS
    MARKER_WORDS = 'vitamin D, ferritin, haemoglobin, CK, CRP or testosterone'
    entry_form = 'lab_pdf'
    entry_options = {'markers': [{'id': f, 'label': lab, 'units': list(units)} for f, _, _, lab, units in INJURY_MARKERS],
                     'sample_times': ['morning_fasted', 'after_training'], 'sexes': ['male', 'female', 'not given']}
    intake_note = ('Upload the lab report PDF ("+ Upload baseline lab report" or "+ Upload testing lab report"). Atlas reads '
                   '25-OH vitamin D, ferritin, haemoglobin, CK, CRP and testosterone with their units, the lab\'s ranges and '
                   'the draw date. Anything it cannot read for sure is left out of the statistics and listed in the report.')
    limitations = [
        'No blood marker predicts an individual injury. These markers are linked in studies to bone stress injury (vitamin '
        'D, iron, sex hormones as signs of low energy availability) or to load that has not cleared (CK, CRP).',
        'Season, sun exposure and supplements change vitamin D; illness and recent hard training change ferritin, CK '
        'and CRP. Sample at the same time of day, rested, with the same lab.',
        'Estradiol, free T3, IGF-1 and bone turnover markers (also REDs or bone markers) are not read from the PDF yet.',
        'Values outside a lab range, and any concern about energy availability, belong with a doctor or sports dietitian.',
    ]
    method_html = ('<p class="note">Values are read from the lab report PDF and converted to one unit with the P01 Biomarkers '
                   'catalogue (25-OH vitamin D ng/mL x 2.496 = nmol/L; ferritin ug/L = ng/mL; haemoglobin g/L / 10 = g/dL). '
                   'Ferritin, CK and CRP are compared on a log scale. Each result is compared with the athlete\'s own '
                   'baseline tests; the lab range (or the standard adult range) and the published association are context.</p>')

    def values_for(self, e):
        v, notes, q = super().values_for(e)
        vd = e['markers'].get('vitd')
        if vd and vd['std'] < 75:
            notes.append(f'25-OH vitamin D {vd["std"]:.0f} nmol/L is below 75 nmol/L, the level below which stress '
                         'fractures were more common in recruits (Ruohola 2006): context, not a diagnosis.')
        return v, notes, q

    def values_html(self, a):
        html = super().values_html(a)
        rows = [[esc(m.label), esc(BLOOD_EVIDENCE[m.metric_id])] for m in self.metrics]
        cut = html.rfind('<div class="card"><strong>Recovery reading.')
        html = html[:cut] if cut >= 0 else html
        return (html + '<h3>Why these markers</h3>' + render.table(['Marker', 'Published link with injury (association, not prediction)'], rows)
                + '<div class="card"><strong>Not a prediction.</strong> Screening values do not predict an individual '
                  'injury (Bahr 2016). A change from the athlete\'s own baseline is a reason to look at load, energy '
                  'availability and recovery with the medical team.</div>')


# ------------------------------------------------------------------ EEG (resting recording vs own baseline)
BANDS = [('delta', 1, 4), ('theta', 4, 8), ('alpha', 8, 13), ('beta', 13, 30)]
EEG_METRICS = [
    MetricConfig('eeg.rel_delta', 'Relative delta power (1-4 Hz)', '% of 1-30 Hz'),
    MetricConfig('eeg.rel_theta', 'Relative theta power (4-8 Hz)', '% of 1-30 Hz'),
    MetricConfig('eeg.rel_alpha', 'Relative alpha power (8-13 Hz)', '% of 1-30 Hz'),
    MetricConfig('eeg.rel_beta', 'Relative beta power (13-30 Hz)', '% of 1-30 Hz'),
    MetricConfig('eeg.theta_beta', 'Theta / beta power ratio', 'ratio', transform='log'),
    MetricConfig('eeg.alpha_peak_hz', 'Alpha peak frequency', 'Hz', pct_meaningful=False),
]
KIND_BY_METRIC.update({m.metric_id: 'measured-derived' for m in EEG_METRICS})
EPOCH_S = 2.0
REJECT_UV = 150.0


def eeg_features(data_v: np.ndarray, fs: float) -> dict:
    """data_v: channels x samples in volts. 2-s epochs, epochs with any channel over 150 uV peak to peak rejected,
    Welch PSD per epoch (Hann, 2-s segments), averaged over kept epochs and channels."""
    from scipy import signal
    n = int(EPOCH_S * fs)
    if data_v.shape[1] < n * 30:
        raise AdapterInputError(f'The EEG is {data_v.shape[1] / fs:.0f} s long; at least 60 s of resting EEG is needed.')
    x = data_v * 1e6
    ep = [x[:, i:i + n] for i in range(0, x.shape[1] - n + 1, n)]
    keep = [e for e in ep if np.all(np.ptp(e, axis=1) <= REJECT_UV)]
    if len(keep) < 30:
        raise AdapterInputError(f'Only {len(keep)} of {len(ep)} 2-s segments are clean (under {REJECT_UV:.0f} uV peak to '
                                'peak); at least 30 are needed. Record again with less movement or better contact.')
    f, p = signal.welch(np.stack(keep), fs=fs, nperseg=n, axis=-1)
    psd = p.mean(axis=(0, 1))
    df = f[1] - f[0]
    tot = psd[(f >= 1) & (f < 30)].sum() * df
    band = {b: psd[(f >= lo) & (f < hi)].sum() * df for b, lo, hi in BANDS}
    a = (f >= 8) & (f <= 13)
    return {'eeg.rel_delta': band['delta'] / tot * 100, 'eeg.rel_theta': band['theta'] / tot * 100,
            'eeg.rel_alpha': band['alpha'] / tot * 100, 'eeg.rel_beta': band['beta'] / tot * 100,
            'eeg.theta_beta': band['theta'] / band['beta'], 'eeg.alpha_peak_hz': float(f[a][np.argmax(psd[a])]),
            '_kept': len(keep), '_epochs': len(ep)}


class InjuryEegAdapter(_TypedAdapter):
    pipeline_id = 'P09'
    module_id, name, part, noun = 'injury_eeg', 'Resting EEG vs own baseline', 'injury_eeg', 'EEG recording'
    engine_version = 'atlas-injury-eeg/1.0.0'
    metrics = EEG_METRICS
    suffixes = ('.edf', '.bdf', '.fif')
    entry_form = 'injury_eeg'
    entry_options = {}
    intake_note = ('Upload a resting EEG recording (EDF, BDF or FIF; eyes closed, seated, 2-5 minutes, same montage each '
                   'time). Record baselines before the season.')
    settings = [{'id': 'protocol', 'label': 'Recording condition (compatibility key)', 'type': 'text', 'default': 'rest_eyes_closed',
                 'help': 'Eyes-closed recordings are compared only with eyes-closed recordings.'}]
    default_params = {'protocol': 'rest_eyes_closed'}
    limitations = [
        'No EEG measure is validated to predict a musculoskeletal injury, and EEG does not diagnose concussion '
        '(Patricios et al. 2023). This compares a resting recording with the athlete\'s own baseline recordings only.',
        'Band power depends on the device, montage, eyes open or closed, drowsiness, caffeine and medication. Record '
        'the same way every time, ideally at the same time of day.',
        'Artefact handling is simple: 2-s segments over 150 uV peak to peak are dropped. Eye blinks and muscle activity '
        'under that level remain and raise delta and beta power.',
        'Concussion roughly doubles the risk of a musculoskeletal injury in the following year (McPherson et al. 2019): '
        'a suspected concussion needs the clinical assessment (SCAT6), not this report.',
    ]
    method_html = ('<p class="note">All EEG channels are used (MNE reader). The signal is cut into 2-s segments; segments '
                   'over 150 uV peak to peak in any channel are dropped. Power spectra (Welch, Hann window, 0.5 Hz '
                   'resolution) are averaged over segments and channels. Relative power = band power / 1-30 Hz power x 100. '
                   'Alpha peak = frequency of the highest 8-13 Hz power. Each recording is compared with the athlete\'s own '
                   'baseline recordings of the same condition.</p>')

    def describe_inputs(self, names):
        ok = [n for n in names if n.lower().endswith(self.suffixes)]
        return {'ready': len(ok) == 1, 'missing': [] if ok else ['the EEG file (EDF, BDF or FIF)']}

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        import mne
        eeg = [n for n in names if n.lower().endswith(self.suffixes)]
        if len(eeg) != 1:
            raise AdapterInputError(f'One EEG file per session (found {len(eeg)}).')
        path = folder / eeg[0]
        try:
            raw = (mne.io.read_raw_fif if path.suffix.lower() == '.fif' else
                   mne.io.read_raw_bdf if path.suffix.lower() == '.bdf' else mne.io.read_raw_edf)(path, preload=True, verbose='ERROR')
        except Exception as exc:
            raise AdapterInputError(f'{eeg[0]} could not be read as EEG ({type(exc).__name__}: {str(exc)[:120]}).') from None
        picks = mne.pick_types(raw.info, eeg=True, exclude='bads')
        if len(picks) == 0:
            raise AdapterInputError(f'{eeg[0]} has no EEG channels.')
        fs = float(raw.info['sfreq'])
        if fs < 100:
            raise AdapterInputError(f'Sampling rate {fs:g} Hz is too low (100 Hz or more is needed for 1-30 Hz).')
        raw.filter(1.0, 40.0, picks=picks, verbose='ERROR')
        feats = eeg_features(raw.get_data(picks=picks), fs)
        kept, total = feats.pop('_kept'), feats.pop('_epochs')
        meas = raw.info.get('meas_date')
        d = meas.date().isoformat() if meas else None
        quality = 'valid' if kept / total >= 0.7 else 'limited'
        notes = [] if quality == 'valid' else [f'Only {kept} of {total} segments were clean: treat the values with caution.']
        sess = {'session_id': f'{eeg[0]}#{d or 1}', 'date': d, 'quality': quality, 'values': feats,
                'detail': {'channels': [raw.ch_names[i] for i in picks][:64], 'fs': fs, 'kept': kept, 'epochs': total,
                           'duration_s': raw.n_times / fs}}
        return {'engine_version': self.engine_version, 'params': params, 'sessions': [sess],
                'source': {'form': 'EEG file', 'file': eeg[0], 'synthetic': 'synthetic' in eeg[0].lower()},
                'detail': {'quality': quality}, 'notes': notes}

    def qc_rows(self, a):
        d = a['sessions'][0]['detail']
        return super().qc_rows(a) + [('Channels', f'{len(d["channels"])}: {", ".join(d["channels"][:20])}'),
                                     ('Sampling rate', f'{d["fs"]:g} Hz'), ('Length', f'{d["duration_s"]:.0f} s'),
                                     ('Clean 2-s segments', f'{d["kept"]} of {d["epochs"]}')]

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            out.append(f'<h3>{esc(sess.get("date") or "Undated")}</h3>')
            out.append(render.table(['Value', 'Result'], [[esc(m.label), f'{num(sess["values"].get(m.metric_id))} {esc(m.unit)}']
                                                         for m in self.metrics]))
        out.append('<div class="card"><strong>Not a prediction or a diagnosis.</strong> No EEG measure is validated to predict '
                   'injury. A clear change from the athlete\'s own baseline (for example slower alpha or more slow-wave '
                   'power) is a reason to check recent head impacts, sleep and illness with the medical team.</div>')
        return ''.join(out)


# ------------------------------------------------------------------ screening tests (typed)
SCREEN_FIELDS = [   # field, metric id, label, unit, lo, hi
    ('nordic_left_n', 'scr.nordic_left_n', 'Nordic hamstring eccentric force, left', 'N', 50, 1500),
    ('nordic_right_n', 'scr.nordic_right_n', 'Nordic hamstring eccentric force, right', 'N', 50, 1500),
    ('hip_add_n', 'scr.hip_add_n', 'Hip adduction strength (squeeze)', 'N', 20, 1500),
    ('hip_abd_n', 'scr.hip_abd_n', 'Hip abduction strength', 'N', 20, 1500),
    ('hop_left_cm', 'scr.hop_left_cm', 'Single-leg hop distance, left', 'cm', 10, 400),
    ('hop_right_cm', 'scr.hop_right_cm', 'Single-leg hop distance, right', 'cm', 10, 400),
    ('ybal_ant_left_cm', 'scr.ybal_ant_left_cm', 'Y-balance anterior reach, left', 'cm', 10, 150),
    ('ybal_ant_right_cm', 'scr.ybal_ant_right_cm', 'Y-balance anterior reach, right', 'cm', 10, 150),
    ('reaction_ms', 'scr.reaction_ms', 'Simple reaction time', 'ms', 100, 1000),
]
SCREEN_METRICS = [MetricConfig(mid, lab, unit) for _, mid, lab, unit, _, _ in SCREEN_FIELDS] + [
    MetricConfig('scr.nordic_asym_pct', 'Nordic left-right difference', '%', pct_meaningful=False),
    MetricConfig('scr.add_abd_ratio', 'Hip adduction : abduction ratio', '%', pct_meaningful=False),
    MetricConfig('scr.hop_lsi_pct', 'Hop limb symmetry index (weaker / stronger)', '%', pct_meaningful=False),
    MetricConfig('scr.ybal_ant_diff_cm', 'Y-balance anterior reach difference', 'cm', pct_meaningful=False),
]
KIND_BY_METRIC.update({m.metric_id: 'measured' for m in SCREEN_METRICS})
KIND_BY_METRIC.update({k: 'measured-derived' for k in ('scr.nordic_asym_pct', 'scr.add_abd_ratio', 'scr.hop_lsi_pct', 'scr.ybal_ant_diff_cm')})
SCREEN_EVIDENCE = {
    'scr.nordic_left_n': 'Lower eccentric hamstring force at the start of pre-season was linked to more hamstring strains in '
                         'Australian football (Opar et al., Med Sci Sports Exerc 2015).',
    'scr.add_abd_ratio': 'Ratio below 80 % went with a 17-fold groin strain risk in one NHL team (Tyler et al., Am J Sports Med 2001).',
    'scr.hop_lsi_pct': 'After ACL reconstruction, passing return-to-sport tests including hop LSI >= 90 % cut re-injury (Grindem et al., '
                       'Br J Sports Med 2016).',
    'scr.ybal_ant_diff_cm': 'More than 4 cm went with a 2.5-fold lower-limb injury risk in high school basketball (Plisky et al., '
                            'J Orthop Sports Phys Ther 2006).',
    'scr.reaction_ms': 'Athletes who later injured an ACL had slower reaction time at baseline testing (Swanik et al., Am J Sports '
                       'Med 2007).',
}


class InjuryScreenAdapter(_TypedAdapter):
    pipeline_id = 'P09'
    module_id, name, part, noun = 'injury_screen', 'Injury screening tests', 'injury_screen', 'screening'
    engine_version = 'atlas-injury-screen/1.0.0'
    metrics = SCREEN_METRICS
    entry_form = 'injury_screen'
    entry_options = {'fields': [{'id': f, 'label': lab, 'unit': u, 'min': lo, 'max': hi} for f, _, lab, u, lo, hi in SCREEN_FIELDS]}
    intake_note = 'Use "+ Enter baseline session" or "+ Enter testing session" and type the tests done that day.'
    settings = [{'id': 'protocol', 'label': 'Test battery (compatibility key)', 'type': 'text', 'default': 'screen_standard',
                 'help': 'Compare the same tests, devices and set-up only.'}]
    default_params = {'protocol': 'screen_standard'}
    limitations = [
        'Screening tests do not predict an individual athlete\'s injury (Bahr, Br J Sports Med 2016); the cut-offs come '
        'from single sports and groups. Atlas shows the change from the athlete\'s own baseline and the published link.',
        'Use the same device (for example NordBord, handheld dynamometer), position and instructions each time; force '
        'from different devices is not comparable.',
        'Previous injury is the most consistent risk factor (Hagglund et al., Br J Sports Med 2006); it is kept with the '
        'session as context.',
        'Training load spikes are also linked to injury, but the acute : chronic workload ratio is disputed (Impellizzeri '
        'et al. 2020); load monitoring is planned with P04 workload.',
    ]
    method_html = ('<p class="note">Nordic difference = |left - right| / larger x 100. Adduction : abduction = adduction / '
                   'abduction x 100. Hop LSI = shorter / longer x 100. Y-balance difference = |left - right| anterior reach. '
                   'Each value is compared with the athlete\'s own baseline sessions.</p>')

    def clean(self, e):
        out = {'date': _date(e.get('date')), 'previous_injury': str(e.get('previous_injury') or '')[:300],
               'device': str(e.get('device') or '')[:80]}
        for f, _, lab, unit, lo, hi in SCREEN_FIELDS:
            out[f] = _num(e.get(f), f'{lab} ({unit})', lo, hi)
        if all(out[f] is None for f, *_ in SCREEN_FIELDS):
            raise AdapterInputError('Type at least one test result.')
        return out

    def values_for(self, e):
        v = {m.metric_id: None for m in SCREEN_METRICS}
        for f, mid, *_ in SCREEN_FIELDS:
            v[mid] = e[f]
        notes = []
        l, r = e['nordic_left_n'], e['nordic_right_n']
        if l and r:
            v['scr.nordic_asym_pct'] = abs(l - r) / max(l, r) * 100
        if e['hip_add_n'] and e['hip_abd_n']:
            v['scr.add_abd_ratio'] = e['hip_add_n'] / e['hip_abd_n'] * 100
            if v['scr.add_abd_ratio'] < 80:
                notes.append(f'Hip adduction : abduction {v["scr.add_abd_ratio"]:.0f} % (below 80 %, Tyler et al. 2001): context.')
        if e['hop_left_cm'] and e['hop_right_cm']:
            v['scr.hop_lsi_pct'] = min(e['hop_left_cm'], e['hop_right_cm']) / max(e['hop_left_cm'], e['hop_right_cm']) * 100
            if v['scr.hop_lsi_pct'] < 90:
                notes.append(f'Hop limb symmetry {v["scr.hop_lsi_pct"]:.0f} % (below 90 %, Grindem et al. 2016): context.')
        if e['ybal_ant_left_cm'] and e['ybal_ant_right_cm']:
            v['scr.ybal_ant_diff_cm'] = abs(e['ybal_ant_left_cm'] - e['ybal_ant_right_cm'])
            if v['scr.ybal_ant_diff_cm'] > 4:
                notes.append(f'Y-balance anterior difference {v["scr.ybal_ant_diff_cm"]:.1f} cm (over 4 cm, Plisky et al. 2006): context.')
        if e['previous_injury']:
            notes.append(f'Previous injury noted: {e["previous_injury"]}.')
        return v, notes, 'valid'

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        entry, other = split_files(folder, names)
        if other or not entry:
            raise AdapterInputError('A screening shelf holds one session typed in the form.')
        doc, fmeta = read_entry(folder / entry, self.part, family=FAMILY)
        e = self.clean(doc)
        vals, notes, quality = self.values_for(e)
        sess = {'session_id': f'{entry}#{e["date"] or 1}', 'date': e['date'], 'quality': quality, 'values': vals, 'detail': {'entry': e}}
        return {'engine_version': self.engine_version, 'params': params, 'sessions': [sess],
                'source': {'form': fmeta['form'], 'file': entry, 'synthetic': fmeta['synthetic'] or truthy(doc.get('synthetic'))},
                'detail': {'quality': quality}, 'notes': notes}

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            e = sess['detail']['entry']
            out.append(f'<h3>{esc(sess.get("date") or "Undated")}' + (f' · {esc(e["device"])}' if e['device'] else '') + '</h3>')
            out.append(render.table(['Test', 'Result', 'Published link with injury (association, not prediction)'],
                                    [[esc(m.label), f'{num(sess["values"][m.metric_id])} {esc(m.unit)}', esc(SCREEN_EVIDENCE.get(m.metric_id, ''))]
                                     for m in self.metrics if sess['values'].get(m.metric_id) is not None]))
            if e['previous_injury']:
                out.append(f'<p><strong>Previous injury:</strong> {esc(e["previous_injury"])}</p>')
        out.append('<div class="card"><strong>Not a prediction.</strong> These tests describe the athlete today against their '
                   'own baseline. Use a change to adjust training with the physiotherapist; it does not say an injury will '
                   'happen (Bahr 2016).</div>')
        return ''.join(out)


BLOOD = InjuryBloodAdapter()
EEG = InjuryEegAdapter()
SCREEN = InjuryScreenAdapter()
ADAPTERS = (BLOOD, EEG, SCREEN)
