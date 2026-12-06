"""P05 Recovery and readiness / Sleep study: an overnight PSG EDF with its scored hypnogram -> sleep architecture,
sleep-EEG band power by stage, spindles and slow waves, against the athlete's own earlier nights.

Owner request (2026-12-05 20:07Z): "include a way to use sleep files and gather in-depth statistical information
based on sleep - use the same logic from Neuro-Buddy with sleep". The EEG parts therefore call Neuro-Buddy's own
code (``neurobuddy_v2``): the stage band definitions and Welch settings of ``analysis.sleep`` (delta 0.5-4,
theta 4-8, sigma 11-16, beta 13-30 Hz; one 30 s window per scored epoch, 4 s Welch segments; band power by
``legacy_combined.band_power``), its mains-noise audit (``line_noise_audit``), its EEG channel choice
(``sleep_advanced._eeg_candidates``) and its YASA spindle / slow-wave detector (``sleep_advanced.microstructure``,
N2/N3 only, 2-min windows, gross-artifact windows skipped). The same artifact rule as that detector (any sample
beyond +-500 uV, or a flat epoch with SD < 0.3 uV) excludes an epoch from band power.

Inputs (one night per shelf):
- PSG signal EDF (``*-PSG.edf`` in the PhysioNet Sleep-EDF layout, or any EDF with EEG channels);
- its scored hypnogram: EDF+ annotations (``*-Hypnogram.edf``, "Sleep stage W/1/2/3/4/R/?", "Movement time")
  or a CSV/TXT with one stage per 30 s epoch (W, N1, N2, N3, REM; R&K 1-4 and R accepted).
Without a hypnogram the night can be staged by YASA (Neuro-Buddy's "if_missing" policy) only when the shelf's
protocol says so (``psg_auto_yasa``): estimated stages are never compared with manually scored nights.

Architecture (30 s epochs; WIP sleep adapter, paused 2026-12-04): sleep period = first to last sleep epoch;
TST = N1+N2+N3+REM epochs; SPT = sleep period time; sleep maintenance efficiency = TST / SPT; WASO = wake
inside the sleep period; awakenings = wake bouts inside it; REM latency from sleep onset; stage shares are % of
TST; R&K stages 3 + 4 = N3. Sleep efficiency and sleep-onset latency need lights-off and lights-on (settings).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from scipy import signal

from . import edf_io, render
from .adapter_base import Adapter, AdapterInputError, KIND_BY_METRIC
from .baseline import MetricConfig
from .render import esc, num

ENGINE_VERSION = 'atlas-sleep-study/1.0.0'
EPOCH_S = 30.0
SLEEP = ('N1', 'N2', 'N3', 'REM')
STAGES = ('W', 'N1', 'N2', 'N3', 'REM')
EDF_STAGE = {'Sleep stage W': 'W', 'Sleep stage 1': 'N1', 'Sleep stage 2': 'N2', 'Sleep stage 3': 'N3',
             'Sleep stage 4': 'N3', 'Sleep stage R': 'REM', 'Movement time': 'MT', 'Sleep stage ?': '?',
             'Sleep stage N1': 'N1', 'Sleep stage N2': 'N2', 'Sleep stage N3': 'N3'}
TEXT_STAGE = {'W': 'W', 'WAKE': 'W', '0': 'W', 'N1': 'N1', '1': 'N1', 'S1': 'N1', 'N2': 'N2', '2': 'N2', 'S2': 'N2',
              'N3': 'N3', '3': 'N3', '4': 'N3', 'S3': 'N3', 'S4': 'N3', 'R': 'REM', 'REM': 'REM', '5': 'REM',
              'MT': 'MT', 'M': 'MT', '?': '?', 'UNSCORED': '?', 'U': '?'}
BANDS = {'delta': (0.5, 4.0), 'theta': (4.0, 8.0), 'sigma': (11.0, 16.0), 'beta': (13.0, 30.0)}   # Neuro-Buddy analysis.sleep
TOTAL_BAND = (0.5, 30.0)
ART_MAX_UV, ART_FLAT_SD_UV = 500.0, 0.3                                                         # Neuro-Buddy microstructure rule
PROTOCOLS = ('psg_manual', 'psg_auto_yasa')

M = MetricConfig
METRICS = [
    M('psg.tst_min', 'Total sleep time (TST)', 'min'),
    M('psg.spt_min', 'Sleep period time (first to last sleep epoch)', 'min'),
    M('psg.sme_pct', 'Sleep maintenance efficiency (TST / sleep period)', '%', pct_meaningful=False),
    M('psg.efficiency_pct', 'Sleep efficiency (TST / lights-off to lights-on)', '%', pct_meaningful=False),
    M('psg.sol_min', 'Sleep-onset latency (from lights off)', 'min'),
    M('psg.waso_min', 'Wake after sleep onset (WASO)', 'min'),
    M('psg.awakenings', 'Awakenings (wake bouts in the sleep period)', 'count'),
    M('psg.rem_latency_min', 'REM latency (from sleep onset)', 'min'),
    M('psg.n1_pct', 'N1 share of TST', '%', pct_meaningful=False),
    M('psg.n2_pct', 'N2 share of TST', '%', pct_meaningful=False),
    M('psg.n3_pct', 'N3 (slow-wave sleep) share of TST', '%', pct_meaningful=False),
    M('psg.rem_pct', 'REM share of TST', '%', pct_meaningful=False),
    M('psg.n3_min', 'N3 (slow-wave sleep) time', 'min'),
    M('psg.rem_min', 'REM time', 'min'),
    M('psg.stage_shifts_per_h', 'Stage shifts per hour of sleep period', 'per h'),
    M('eeg.delta_nrem_uv2', 'Slow-wave activity: delta 0.5-4 Hz power in NREM (N2+N3)', 'uV²', transform='log'),
    M('eeg.delta_n3_uv2', 'Delta 0.5-4 Hz power in N3', 'uV²', transform='log'),
    M('eeg.rel_delta_nrem_pct', 'Relative delta power in NREM (share of 0.5-30 Hz)', '%', pct_meaningful=False),
    M('eeg.swa_early_late_ratio', 'Delta power, first vs last quarter of the sleep period (NREM)', 'ratio', transform='log'),
    M('eeg.sigma_n2_uv2', 'Sigma 11-16 Hz (spindle band) power in N2', 'uV²', transform='log'),
    M('eeg.beta_nrem_uv2', 'Beta 13-30 Hz power in NREM', 'uV²', transform='log'),
    M('eeg.theta_rem_uv2', 'Theta 4-8 Hz power in REM', 'uV²', transform='log'),
    M('eeg.spindle_density_n2', 'Spindle density in N2 (YASA)', 'per min'),
    M('eeg.spindle_amplitude_uv', 'Spindle mean amplitude (YASA)', 'uV'),
    M('eeg.sw_density_n3', 'Slow-wave density in N3 (YASA)', 'per min'),
    M('eeg.sw_amplitude_uv', 'Slow-wave mean peak-to-peak amplitude (YASA)', 'uV'),
]
KIND_BY_METRIC.update({m.metric_id: 'measured-derived' for m in METRICS})

# What each value is associated with, as reported in the literature (associations, never a diagnosis).
ASSOCIATIONS = [
    ('Total sleep time', 'psg.tst_min',
     'Less sleep goes with poorer performance, mood and recovery; athletes are advised to protect sleep quantity. '
     'Overreached triathletes slept 5.4 % less (PSG) than at baseline.',
     'Fullagar et al., Sports Med 2015;45:161-186; Walsh et al., Br J Sports Med 2021;55:356-368; '
     'Hausswirth et al., Med Sci Sports Exerc 2014;46:1036-1045'),
    ('Sleep efficiency, WASO, awakenings', 'psg.sme_pct',
     'More wake inside the night is the most consistent objective sleep change with endurance overreaching '
     '(pooled sleep efficiency -2.0 %, 3 studies, actigraphy).',
     'Hausswirth et al. 2014; Murphy et al., PLoS One 2024;19:e0303748; Lastella et al., Front Physiol 2018;9:436'),
    ('N3 (slow-wave sleep) time and share', 'psg.n3_pct',
     'Slow-wave sleep rises after heavy exercise and during heavy training blocks: a sign of recovery demand, not of '
     'poor sleep. A fall with otherwise short or broken sleep is the concern.',
     'Shapiro et al., Science 1981;214:1253-1254; Taylor et al., Med Sci Sports Exerc 1997;29:688-693'),
    ('Slow-wave activity (delta power) and early/late ratio', 'eeg.delta_nrem_uv2',
     'Delta power tracks homeostatic sleep pressure and dissipates across the night (two-process model). Vigorous '
     'exercise raised N3 delta power and made slow waves more stable early in the night.',
     'Borbély, Hum Neurobiol 1982;1:195-204; Park et al., Sci Rep 2021 (doi:10.1038/s41598-021-83817-6)'),
    ('Spindles and sigma power in N2', 'eeg.spindle_density_n2',
     'Spindle density is associated with overnight consolidation of motor skills (learning, not muscle repair).',
     'Nishida & Walker, PLoS One 2007;2:e341'),
    ('Beta power in NREM', 'eeg.beta_nrem_uv2',
     'Higher beta in NREM is a marker of cortical hyperarousal, seen in insomnia; a rise suggests lighter, more '
     'aroused sleep (stress, late screens, caffeine), not a disorder by itself.',
     'Perlis et al., Sleep 2001;24:110-117'),
    ('REM share and REM latency', 'psg.rem_pct',
     'No consistent link with athlete recovery in the reviewed studies; shown for completeness. Alcohol and some '
     'medicines suppress REM.',
     'Lastella et al. 2018 (REM not reported in overreaching studies)'),
]

READINESS = ('Associations from published studies, mostly small groups and not athletes in every case. A value outside '
             'this athlete\'s own range is a reason to look at training, travel, illness, alcohol and stress, not a '
             'diagnosis of a sleep disorder or of overtraining (no single marker diagnoses overtraining: Meeusen et al., '
             'Med Sci Sports Exerc 2013;45:186-205).')


# ------------------------------------------------------------------ hypnogram
def epochs_from_annotations(ann: list[tuple[float, float | None, str]]) -> list[str]:
    """Expand EDF+ stage annotations into 30 s epochs. Gaps are '?' (unscored); overlaps are refused."""
    stages = [(o, d, EDF_STAGE[t]) for o, d, t in ann if t in EDF_STAGE]
    if not stages:
        raise AdapterInputError('The hypnogram has no sleep-stage annotations (Sleep stage W/1/2/3/4/R/?, Movement time).')
    epochs: list[str] = []
    for onset, dur, stage in sorted(stages):
        if dur is None or dur <= 0:
            raise AdapterInputError(f'Stage annotation at {onset:g} s has no duration.')
        if abs(onset / EPOCH_S - round(onset / EPOCH_S)) > 1e-6 or abs(dur / EPOCH_S - round(dur / EPOCH_S)) > 1e-6:
            raise AdapterInputError(f'Stage annotation at {onset:g} s is not aligned to 30 s epochs.')
        start = int(round(onset / EPOCH_S))
        if start < len(epochs):
            raise AdapterInputError(f'Stage annotations overlap at {onset:g} s.')
        epochs.extend(['?'] * (start - len(epochs)))
        epochs.extend([stage] * int(round(dur / EPOCH_S)))
    return epochs


def epochs_from_text(text: str) -> list[str]:
    """One stage per 30 s epoch, one per line (the last field of a CSV row). Header lines and '#' lines are skipped."""
    out, bad = [], 0
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith('#'):
            continue
        tok = re.split(r'[,;\t ]+', s)[-1].strip().upper()
        if tok in TEXT_STAGE:
            out.append(TEXT_STAGE[tok])
        elif not out:
            continue          # header row
        else:
            bad += 1
            if bad > 3:
                raise AdapterInputError(f'Hypnogram line "{s[:30]}" has no sleep stage (use W, N1, N2, N3, REM, or R&K 1-4, R).')
    if not out:
        raise AdapterInputError('The hypnogram text has no stages.')
    return out


def night_metrics(epochs: list[str], start: datetime, lights_off: str = '', lights_on: str = '') -> dict:
    """Sleep architecture from 30 s stage epochs that begin at ``start`` (pure function)."""
    vals = {m.metric_id: None for m in METRICS if m.metric_id.startswith('psg.')}
    sleep_idx = [i for i, s in enumerate(epochs) if s in SLEEP]
    if not sleep_idx:
        raise AdapterInputError('The hypnogram has no sleep epochs (N1, N2, N3 or REM).')
    onset, last = sleep_idx[0], sleep_idx[-1]
    period = epochs[onset:last + 1]
    counts = {s: period.count(s) for s in ('W', 'N1', 'N2', 'N3', 'REM', 'MT', '?')}
    tst = sum(counts[s] for s in SLEEP) * EPOCH_S / 60
    spt = len(period) * EPOCH_S / 60
    vals['psg.tst_min'], vals['psg.spt_min'] = tst, spt
    vals['psg.sme_pct'] = 100.0 * tst / spt
    vals['psg.waso_min'] = counts['W'] * EPOCH_S / 60
    bouts, prev = 0, None
    for s in period:
        if s == 'W' and prev != 'W':
            bouts += 1
        prev = s
    vals['psg.awakenings'] = float(bouts)
    rem = next((i for i in range(onset, last + 1) if epochs[i] == 'REM'), None)
    vals['psg.rem_latency_min'] = (rem - onset) * EPOCH_S / 60 if rem is not None else None
    for st, key in (('N1', 'n1'), ('N2', 'n2'), ('N3', 'n3'), ('REM', 'rem')):
        vals[f'psg.{key}_pct'] = 100.0 * counts[st] * EPOCH_S / 60 / tst if tst else None
    vals['psg.n3_min'] = counts['N3'] * EPOCH_S / 60
    vals['psg.rem_min'] = counts['REM'] * EPOCH_S / 60
    scored = [s for s in period if s in STAGES]
    vals['psg.stage_shifts_per_h'] = sum(a != b for a, b in zip(scored, scored[1:])) / (spt / 60) if spt else None
    window = (onset, last + 1)
    if lights_off or lights_on:
        if not (lights_off and lights_on):
            raise AdapterInputError('Give both lights-off and lights-on, or neither.')
        off = _clock_at(start, lights_off, 'Lights off', inclusive=True)
        on = _clock_at(off, lights_on, 'Lights on')
        a = math.ceil((off - start).total_seconds() / EPOCH_S - 1e-9)
        b = math.floor((on - start).total_seconds() / EPOCH_S + 1e-9)
        if a < 0 or b > len(epochs) or b <= a or not (a <= onset and last < b):
            raise AdapterInputError('Lights-off/lights-on must contain the whole sleep period of the hypnogram.')
        vals['psg.efficiency_pct'] = 100.0 * tst / ((b - a) * EPOCH_S / 60)
        vals['psg.sol_min'] = (onset - a) * EPOCH_S / 60
    bad = counts['MT'] + counts['?']
    issues = [f'{bad} unscored or movement-time epochs ({100 * bad / len(period):.1f} % of the sleep period)'] \
        if bad / len(period) > 0.05 else []
    return {'values': vals, 'counts': counts, 'window': window, 'issues': issues, 'onset_epoch': onset,
            'last_sleep_epoch': last}


def _clock_at(after: datetime, hhmm: str, label: str, inclusive: bool = False) -> datetime:
    m = re.fullmatch(r'(\d{1,2}):(\d{2})', (hhmm or '').strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise AdapterInputError(f'{label} must be a clock time HH:MM.')
    t = after.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    return t if (t >= after if inclusive else t > after) else t + timedelta(days=1)


# ------------------------------------------------------------------ EEG (Neuro-Buddy logic)
def _nb():
    """Neuro-Buddy modules (P02 engine). Imported lazily: they load MNE and matplotlib."""
    from neurobuddy_v2 import legacy_combined, sleep_advanced
    return legacy_combined, sleep_advanced


def pick_eeg(raw) -> list[str]:
    _, sa = _nb()
    return [c for c in sa._eeg_candidates(raw) if not re.search(r'(?i)TEMP|EVENT|MARK|SAO2|SPO2|PLETH|POS|LIGHT', c)]


def eeg_features(raw, ref: str, epochs: list[str], window: tuple[int, int], mains_hz: float) -> dict:
    legacy, _ = _nb()
    sf = float(raw.info['sfreq'])
    n_ep = int(EPOCH_S * sf)
    a, b = window
    per_stage = {s: [] for s in STAGES}
    nrem_by_pos = []
    rejected = {s: 0 for s in STAGES}
    block_epochs = 120                      # read one hour at a time: bounded memory on long PSG files
    for blk in range(a, b, block_epochs):
        stop = min(b, blk + block_epochs)
        lo, hi = blk * n_ep, min(raw.n_times, stop * n_ep)
        if hi <= lo:
            break
        data = raw.get_data(picks=[ref], start=lo, stop=hi)[0] * 1e6
        for k in range(blk, stop):
            st = epochs[k] if k < len(epochs) else '?'
            if st not in STAGES:
                continue
            x = data[(k - blk) * n_ep:(k - blk + 1) * n_ep]
            if len(x) < n_ep:
                continue
            if not np.isfinite(x).all() or np.max(np.abs(x)) > ART_MAX_UV or np.std(x) < ART_FLAT_SD_UV:
                rejected[st] += 1
                continue
            f, psd = signal.welch(x, fs=sf, nperseg=min(len(x), int(4 * sf)))
            bands = {k2: legacy.band_power(f, psd, lo2, hi2) for k2, (lo2, hi2) in BANDS.items()}
            bands['total'] = legacy.band_power(f, psd, *TOTAL_BAND)
            per_stage[st].append(bands)
            if st in ('N2', 'N3'):
                nrem_by_pos.append(((k - a) / max(1, b - a), bands['delta']))
    mean = lambda rows, band: float(np.mean([r[band] for r in rows])) if rows else None
    nrem = per_stage['N2'] + per_stage['N3']
    stage_table = {s: {band: mean(rows, band) for band in (*BANDS, 'total')} | {'epochs': len(rows), 'rejected': rejected[s]}
                   for s, rows in per_stage.items()}
    early = [d for pos, d in nrem_by_pos if pos < 0.25]
    late = [d for pos, d in nrem_by_pos if pos >= 0.75]
    vals = {'eeg.delta_nrem_uv2': mean(nrem, 'delta'), 'eeg.delta_n3_uv2': mean(per_stage['N3'], 'delta'),
            'eeg.rel_delta_nrem_pct': 100.0 * float(np.mean([r['delta'] / r['total'] for r in nrem if r['total'] > 0])) if nrem else None,
            'eeg.swa_early_late_ratio': (float(np.mean(early)) / float(np.mean(late))) if early and late and np.mean(late) > 0 else None,
            'eeg.sigma_n2_uv2': mean(per_stage['N2'], 'sigma'), 'eeg.beta_nrem_uv2': mean(nrem, 'beta'),
            'eeg.theta_rem_uv2': mean(per_stage['REM'], 'theta')}
    # mains audit on one minute of the reference channel inside the sleep period (Neuro-Buddy line_noise_audit)
    s0 = a * n_ep
    sample = raw.get_data(picks=[ref], start=s0, stop=min(raw.n_times, s0 + int(60 * sf)))[0]
    mains = legacy.line_noise_audit(sample, sf, legacy.Settings(mains_frequency_hz=mains_hz))
    total_ep = sum(len(v) for v in per_stage.values()) + sum(rejected.values())
    return {'values': vals, 'by_stage': stage_table, 'rejected_epochs': sum(rejected.values()), 'analysed_epochs': total_ep,
            'mains': mains, 'channel': ref, 'sfreq': sf}


def micro_features(raw, channels: list[str], epochs: list[str], window: tuple[int, int]) -> dict:
    import logging
    lg = logging.getLogger('yasa')
    # Neuro-Buddy calls YASA with verbose=False, which resets the level to WARNING on every call, so a filter is
    # used: "no spindles found in this block" is expected for short N2/N3 blocks and is reported in the table instead.
    if not any(getattr(f, '_atlas_quiet', False) for f in lg.filters):
        class _Quiet(logging.Filter):
            _atlas_quiet = True
            def filter(self, rec):
                return rec.levelno >= logging.ERROR
        lg.addFilter(_Quiet())
    _, sa = _nb()
    intervals = []
    a, b = window
    k = a
    while k < b:
        st = epochs[k]
        j = k
        while j + 1 < b and epochs[j + 1] == st:
            j += 1
        if st in STAGES:
            intervals.append((k * EPOCH_S, (j + 1) * EPOCH_S, st))
        k = j + 1
    sub = raw.copy().pick(channels[:2])
    res = sa.microstructure(sub, intervals, chunk_seconds=120)
    if not res.get('available'):
        return {'available': False, 'reason': res.get('reason')}
    ref = channels[0]
    n2_min = sum(1 for s in epochs[a:b] if s == 'N2') * EPOCH_S / 60
    n3_min = sum(1 for s in epochs[a:b] if s == 'N3') * EPOCH_S / 60
    sp = [e for e in res['spindle']['events'] if e['channel'] == ref]
    sw = [e for e in res['slow_wave']['events'] if e['channel'] == ref]
    amp = lambda rows, key: float(np.mean([r[key] for r in rows if r.get(key) is not None])) if any(r.get(key) is not None for r in rows) else None
    return {'available': True, 'channel': ref, 'yasa_version': res['yasa_version'],
            'skipped_windows': len(res['skipped_windows']),
            'values': {'eeg.spindle_density_n2': sum(1 for e in sp if e['stage'] == 'N2') / n2_min if n2_min else None,
                       'eeg.spindle_amplitude_uv': amp(sp, 'amplitude_uv'),
                       'eeg.sw_density_n3': sum(1 for e in sw if e['stage'] == 'N3') / n3_min if n3_min else None,
                       'eeg.sw_amplitude_uv': amp(sw, 'peak_to_peak_uv')},
            'counts': {'spindles': len(sp), 'slow_waves': len(sw)}}


# ------------------------------------------------------------------ adapter
class SleepStudyAdapter(Adapter):
    pipeline_id, module_id, name = 'P05', 'sleep_study', 'Sleep study (PSG / EDF)'
    engine_version = ENGINE_VERSION
    metrics = METRICS
    suffixes = ('.edf', '.csv', '.txt')
    one_test_per_protocol = True
    cross_reference = True
    intake_note = ('One night per shelf: the PSG signal EDF plus its scored hypnogram (EDF+ annotations as in '
                   'PhysioNet Sleep-EDF, or a CSV/TXT with one stage per 30 s epoch).')
    settings = [
        {'id': 'protocol', 'label': 'Staging (compatibility key)', 'type': 'select', 'default': 'psg_manual',
         'options': [{'value': 'psg_manual', 'label': 'PSG with a scored hypnogram'},
                     {'value': 'psg_auto_yasa', 'label': 'PSG staged by YASA (estimate, no hypnogram)'}],
         'help': 'Manually scored and automatically staged nights are never compared with each other.'},
        {'id': 'mains_hz', 'label': 'Mains frequency', 'type': 'select', 'default': 50,
         'options': [{'value': 50, 'label': '50 Hz'}, {'value': 60, 'label': '60 Hz'}],
         'help': 'For the line-noise audit (Neuro-Buddy). Band powers stop at 30 Hz.'},
        {'id': 'lights_off', 'label': 'Lights off (HH:MM, optional)', 'type': 'text', 'default': '',
         'help': 'Needed for sleep efficiency and sleep-onset latency.'},
        {'id': 'lights_on', 'label': 'Lights on (HH:MM, optional)', 'type': 'text', 'default': ''},
    ]
    default_params = {'protocol': 'psg_manual', 'mains_hz': 50, 'lights_off': '', 'lights_on': ''}
    limitations = [
        'Stages come from the hypnogram\'s scorer (manual) or, only for psg_auto_yasa shelves, from YASA, which must be '
        'reviewed against manual scoring. Sleep-EDF was scored with Rechtschaffen & Kales (1968); stages 3 + 4 = N3.',
        'Band power is absolute (uV²) on one EEG derivation, so it depends on montage, electrodes and amplifier: compare '
        'only nights recorded the same way (same device and derivation). Relative delta and ratios are less sensitive.',
        'Spindles and slow waves are YASA candidate detections (algorithmic), counted on the reference channel.',
        'Sleep-EDF PSG files have no lights-off time inside the EDF; sleep maintenance efficiency (TST / sleep period) '
        'is shown instead of sleep efficiency unless lights-off and lights-on are typed in the settings.',
        'Associations with recovery are from published studies and are not a diagnosis of a sleep disorder or of '
        'overtraining. Persistent sleep problems belong with a sleep physician.',
    ]
    method_html = ('<p class="note">' + esc(__doc__.split('Owner request')[1].split('Inputs (one night')[0].strip())
                   .replace('\n', ' ') + '</p><p class="note">Architecture: ' + esc(__doc__.split('Architecture (30 s epochs;')[1]
                   .split('"""')[0].strip()).replace('\n', ' ') + '</p>')

    def trend_metrics(self, metrics):
        return [m.metric_id for m in metrics]

    def title_tag(self, params):
        return 'scored' if params.get('protocol') == 'psg_manual' else 'YASA-staged'

    @staticmethod
    def _split(names):
        edf = [n for n in names if n.lower().endswith('.edf')]
        hyp = [n for n in names if 'hypno' in n.lower() or n.lower().endswith(('.csv', '.txt'))]
        psg = [n for n in edf if n not in hyp]
        return psg, hyp

    def describe_inputs(self, names):
        psg, hyp = self._split(names)
        if len(psg) > 1 or len(hyp) > 1:
            return {'ready': False, 'missing': ['one PSG EDF and one hypnogram per shelf (one night)']}
        if psg and hyp:
            return {'ready': True, 'missing': []}
        if psg:
            return {'ready': True, 'missing': [], 'note': 'No hypnogram: only a psg_auto_yasa shelf can stage it.'}
        return {'ready': False, 'missing': ['the PSG signal EDF' + (f' for {hyp[0]}' if hyp else ' and its hypnogram')]}

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        psg, hyp = self._split(names)
        if len(psg) != 1 or len(hyp) > 1:
            raise AdapterInputError('Missing input: ' + '; '.join(self.describe_inputs(names)['missing'] or ['one PSG EDF']))
        key = hashlib.sha256(json.dumps([ENGINE_VERSION, sorted(names), {k: params.get(k) for k in self.default_params},
                                         [(folder / n).stat().st_size for n in sorted(names)]]).encode()).hexdigest()[:20]
        cache = folder / '.atlas-cache' / f'{key}.json'
        if cache.is_file():
            return json.loads(cache.read_text())
        res = self._analyze(folder, psg[0], hyp[0] if hyp else None, params)
        cache.parent.mkdir(exist_ok=True)
        cache.write_text(json.dumps(res, default=str))
        return res

    def _analyze(self, folder, psg_name, hyp_name, params):
        import mne
        protocol = params.get('protocol', 'psg_manual')
        try:
            ph = edf_io.parse_header((folder / psg_name).read_bytes()[:256 * 513])
        except edf_io.EDFError as exc:
            raise AdapterInputError(f'{psg_name}: {exc}') from exc
        size = (folder / psg_name).stat().st_size
        if ph['n_records'] > 0 and size < ph['expected_bytes']:
            raise AdapterInputError(f'{psg_name} is truncated ({size} of {ph["expected_bytes"]} bytes).')
        raw = mne.io.read_raw_edf(folder / psg_name, preload=False, verbose='ERROR')
        chans = pick_eeg(raw)
        if not chans:
            raise AdapterInputError(f'{psg_name} has no EEG channel (labels such as "EEG Fpz-Cz", C3, C4).')
        synthetic = 'SYNTHETIC' in (ph['patient'] + ' ' + ph['recording']).upper()
        notes, staged = [], 'manual'
        if hyp_name:
            if protocol != 'psg_manual':
                raise AdapterInputError('This shelf has a scored hypnogram, so its staging must be "psg_manual".')
            if hyp_name.lower().endswith('.edf'):
                hraw = (folder / hyp_name).read_bytes()
                try:
                    hh = edf_io.parse_header(hraw)
                    ann = edf_io.read_annotations(hraw)
                except edf_io.EDFError as exc:
                    raise AdapterInputError(f'{hyp_name}: {exc}') from exc
                if abs((hh['start'] - ph['start']).total_seconds()) > 1:
                    raise AdapterInputError(f'{hyp_name} starts at {hh["start"]} but {psg_name} at {ph["start"]}: not the same night.')
                epochs = epochs_from_annotations(ann)
                synthetic = synthetic or 'SYNTHETIC' in (hh['patient'] + ' ' + hh['recording']).upper()
            else:
                text = (folder / hyp_name).read_text(encoding='utf-8', errors='replace')
                synthetic = synthetic or bool(re.search(r'(?im)^#\s*synthetic\s*:\s*true', text))
                epochs = epochs_from_text(text)
        else:
            if protocol != 'psg_auto_yasa':
                raise AdapterInputError('No hypnogram on this shelf. Add the scored hypnogram, or set staging to '
                                        '"psg_auto_yasa" to let YASA estimate the stages (kept apart from scored nights).')
            _, sa = _nb()
            staged_model = sa.auto_stage(raw)
            if not staged_model.get('available'):
                raise AdapterInputError(staged_model.get('reason') or 'Automatic staging is not available.')
            epochs = []
            for a, b, st in staged_model['intervals']:
                i0 = int(round(a / EPOCH_S))
                epochs.extend(['?'] * (i0 - len(epochs)) + [st] * int(round((b - a) / EPOCH_S)))
            staged = 'YASA estimate (unreviewed)'
            notes.append('Stages estimated by YASA, not scored by a person.')
        rec_epochs = int(raw.n_times / raw.info['sfreq'] // EPOCH_S)
        if len(epochs) > rec_epochs + 1:
            if any(s != '?' for s in epochs[rec_epochs + 1:]) and not set(epochs[rec_epochs + 1:]) <= {'W', '?'}:
                raise AdapterInputError('The hypnogram scores sleep after the PSG recording ends.')
        epochs = epochs[:rec_epochs]
        arch = night_metrics(epochs, ph['start'], params.get('lights_off', ''), params.get('lights_on', ''))
        values = dict(arch['values'])
        eeg = eeg_features(raw, chans[0], epochs, arch['window'], float(params.get('mains_hz', 50)))
        values.update(eeg['values'])
        try:
            micro = micro_features(raw, chans, epochs, arch['window'])
        except Exception as exc:                       # detector failure never blocks the architecture or band power
            micro = {'available': False, 'reason': f'Spindle and slow-wave detection failed: {str(exc)[:200]}'}
        if micro.get('available'):
            values.update(micro['values'])
        else:
            notes.append(f'Spindles and slow waves not computed: {micro.get("reason")}')
        issues = list(arch['issues'])
        if eeg['analysed_epochs'] and eeg['rejected_epochs'] / eeg['analysed_epochs'] > 0.2:
            issues.append(f'{eeg["rejected_epochs"]} of {eeg["analysed_epochs"]} EEG epochs rejected as artifact (> 20 %)')
        if eeg['mains'].get('detected'):
            notes.append(f'Mains noise at {eeg["mains"]["mains_frequency_hz"]:g} Hz detected (prominence '
                         f'{eeg["mains"]["prominence_ratio"]:.1f}); band powers stop at 30 Hz and are not affected directly.')
        quality = 'limited' if issues else 'valid'
        start = ph['start'] + timedelta(seconds=arch['window'][0] * EPOCH_S)
        night = (start - timedelta(hours=12)).date().isoformat()
        hyp_list = epochs[arch['window'][0]:arch['window'][1]]
        session = {'session_id': Path(psg_name).stem, 'date': night, 'quality': quality, 'values': values,
                   'detail': {'counts': arch['counts'], 'issues': issues}}
        source = {'form': 'PSG + hypnogram' if hyp_name else 'PSG, YASA staging', 'psg_file': psg_name,
                  'hypnogram_file': hyp_name or 'none (YASA)', 'staging': staged, 'start': ph['start'].isoformat(),
                  'psg_duration_h': round(raw.n_times / raw.info['sfreq'] / 3600, 2), 'eeg_channels': chans,
                  'reference_channel': chans[0], 'sfreq_hz': float(raw.info['sfreq']),
                  'signals': [f'{s["label"]} ({num(s["fs_hz"])} Hz)' for s in ph['signals']],
                  'scored_epochs': len(epochs), 'synthetic': synthetic}
        return {'engine_version': ENGINE_VERSION, 'params': params, 'source': source, 'sessions': [session],
                'detail': {'quality': quality, 'hypnogram': hyp_list, 'sleep_onset': start.isoformat(),
                           'eeg_by_stage': eeg['by_stage'], 'mains': eeg['mains'], 'eeg_rejected': eeg['rejected_epochs'],
                           'eeg_analysed': eeg['analysed_epochs'], 'micro': {k: v for k, v in micro.items() if k != 'values'},
                           'counts': arch['counts'], 'issues': issues},
                'notes': notes + [f'Quality issue: {i}.' for i in issues]}

    def report_settings(self, analysis):
        return [s for s in self.settings if s['id'] != 'lights_on' or (analysis.get('params') or {}).get('lights_on')]

    def qc_rows(self, a):
        s, d = a['source'], a['detail']
        c = d.get('counts') or {}
        m = d.get('mains') or {}
        mi = d.get('micro') or {}
        return [('Input form', s['form']), ('PSG file', s['psg_file']), ('Hypnogram', s['hypnogram_file']),
                ('Staging', s['staging']), ('Recording start', s['start']), ('PSG length', f'{s["psg_duration_h"]} h'),
                ('Signals', ', '.join(s['signals'])), ('EEG reference channel (band power, detectors)', s['reference_channel']),
                ('Sleep period epochs W / N1 / N2 / N3 / REM / MT / ?',
                 ' / '.join(str(c.get(k, 0)) for k in ('W', 'N1', 'N2', 'N3', 'REM', 'MT', '?'))),
                ('EEG epochs analysed / rejected as artifact', f'{d.get("eeg_analysed")} / {d.get("eeg_rejected")}'),
                ('Mains audit (Neuro-Buddy)', ('not assessable: ' + str(m.get('reason'))) if not m.get('assessable')
                 else f'{"detected" if m.get("detected") else "not detected"} at {num(m.get("mains_frequency_hz"))} Hz '
                      f'(prominence {num(m.get("prominence_ratio"))})'),
                ('Spindle / slow-wave detector', f'YASA {mi.get("yasa_version")} on {mi.get("channel")}, '
                 f'{mi.get("counts", {}).get("spindles")} spindles, {mi.get("counts", {}).get("slow_waves")} slow waves, '
                 f'{mi.get("skipped_windows")} windows skipped' if mi.get('available') else f'not run: {mi.get("reason")}'),
                ('Synthetic', 'yes' if s.get('synthetic') else 'no'), ('Quality issues', '; '.join(d.get('issues') or []) or 'none')]

    def values_html(self, a):
        sess = a['sessions'][0]
        v = sess['values']
        out = [hypnogram_svg(a['detail'].get('hypnogram') or [], a['detail'].get('sleep_onset'))]
        rows = [[esc(m.label), f'{num(v.get(m.metric_id))} {esc(m.unit)}'] for m in METRICS
                if m.metric_id.startswith('psg.') and v.get(m.metric_id) is not None]
        out.append('<h3>Sleep architecture</h3>' + render.table(['Value', 'Result'], rows))
        bs = a['detail'].get('eeg_by_stage') or {}
        out.append('<h3>EEG band power by stage (Neuro-Buddy method, uV²)</h3>' + render.table(
            ['Stage', 'Epochs (rejected)', 'Delta 0.5-4', 'Theta 4-8', 'Sigma 11-16', 'Beta 13-30', 'Total 0.5-30'],
            [[s, f'{bs[s]["epochs"]} ({bs[s]["rejected"]})'] + [num(bs[s][b]) for b in ('delta', 'theta', 'sigma', 'beta', 'total')]
             for s in STAGES if s in bs]))
        rows = [[esc(m.label), f'{num(v.get(m.metric_id))} {esc(m.unit)}'] for m in METRICS
                if m.metric_id.startswith('eeg.') and v.get(m.metric_id) is not None]
        out.append('<h3>Sleep-EEG summary values</h3>' + render.table(['Value', 'Result'], rows))
        out.append('<h3>What these values are associated with</h3>' + render.table(
            ['Measure', 'Association (not a diagnosis)', 'Evidence'],
            [[esc(n), esc(t), esc(ref)] for n, _, t, ref in ASSOCIATIONS]))
        out.append('<div class="card"><strong>Recovery reading.</strong> ' + esc(READINESS) + '</div>')
        return ''.join(out)


def hypnogram_svg(stages: list[str], onset_iso: str | None) -> str:
    if not stages:
        return ''
    y = {'W': 0, 'REM': 1, 'N1': 2, 'N2': 3, 'N3': 4}
    w, h, pad = 900, 200, 46
    n = len(stages)
    sx = lambda i: pad + i / n * (w - 2 * pad)
    sy = lambda st: 20 + y[st] * 32
    parts = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Hypnogram"><title>Hypnogram</title>']
    for st, yy in y.items():
        parts.append(f'<text x="4" y="{sy(st) + 4}" fill="#8b95b5" font-size="11">{st}</text>')
    pts, prev = [], None
    for i, st in enumerate(stages):
        if st not in y:
            prev = None
            continue
        if prev is not None and prev != st:
            pts.append(f'{sx(i):.1f},{sy(prev):.1f}')
        pts.append(f'{sx(i):.1f},{sy(st):.1f}')
        prev = st
    parts.append(f'<polyline fill="none" stroke="#7fb2ff" stroke-width="1.2" points="{" ".join(pts)}"/>')
    for i, st in enumerate(stages):
        if st == 'REM':
            parts.append(f'<rect x="{sx(i):.1f}" y="{sy("REM") - 3}" width="{max(1, (w - 2 * pad) / n):.1f}" height="6" fill="#ff8a9a"/>')
    parts.append(f'<text x="{pad}" y="{h - 8}" fill="#8b95b5" font-size="12">Sleep period from {esc(onset_iso or "")}: '
                 f'{n * EPOCH_S / 3600:.1f} h, 30 s epochs (REM in red)</text></svg>')
    return '<h3>Hypnogram (sleep period)</h3>' + ''.join(parts)


ADAPTER = SleepStudyAdapter()
