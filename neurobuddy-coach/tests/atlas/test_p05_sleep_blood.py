"""P05 expansion (owner request 2026-12-05 20:07Z): sleep files with Neuro-Buddy sleep-EEG logic, recovery blood
markers with P01 standardisation, and P01 resting HRV / RHR shown in P05 reports.

Known answers by hand; end to end on the labelled SYNTHETIC athletes (atlas-synthetic-p05)."""
import json
import math
from datetime import datetime

import numpy as np
import pytest

from backend.atlas import datasets, edf_io, recovery, sleep_study
from backend.atlas.adapter_base import AdapterInputError

from test_atlas_api import cli, wait  # noqa: F401
from test_p05_recovery import _series


# ------------------------------------------------------------------ hypnogram + architecture
def test_night_metrics_known_answers():
    ep = ['W'] * 4 + ['N1'] * 2 + ['N2'] * 10 + ['W'] * 2 + ['N2'] * 4 + ['N3'] * 6 + ['REM'] * 4 + ['W'] * 3
    a = sleep_study.night_metrics(ep, datetime(2026, 1, 1, 22, 0))
    v = a['values']
    assert v['psg.tst_min'] == 13.0            # 26 sleep epochs x 0.5 min
    assert v['psg.spt_min'] == 14.0            # epochs 4..31 = 28 epochs
    assert v['psg.waso_min'] == 1.0 and v['psg.awakenings'] == 1
    assert v['psg.sme_pct'] == pytest.approx(100 * 13 / 14)
    assert v['psg.rem_latency_min'] == pytest.approx(12.0)     # REM at epoch 28, onset 4 -> 24 epochs
    assert v['psg.n3_pct'] == pytest.approx(100 * 3 / 13) and v['psg.n3_min'] == 3.0
    assert v['psg.efficiency_pct'] is None and v['psg.sol_min'] is None     # no lights-off: not computed
    b = sleep_study.night_metrics(ep, datetime(2026, 1, 1, 22, 0), '22:00', '22:17')
    assert b['values']['psg.sol_min'] == 2.0 and b['values']['psg.efficiency_pct'] == pytest.approx(100 * 13 / 17)
    with pytest.raises(AdapterInputError, match='no sleep epochs'):
        sleep_study.night_metrics(['W'] * 10, datetime(2026, 1, 1))


def test_hypnogram_readers():
    assert sleep_study.epochs_from_text('epoch,stage\n1,W\n2,N1\n3,2\n4,4\n5,R\n') == ['W', 'N1', 'N2', 'N3', 'REM']
    ann = [(0, 60, 'Sleep stage W'), (60, 30, 'Sleep stage 1'), (120, 30, 'Sleep stage 4')]
    assert sleep_study.epochs_from_annotations(ann) == ['W', 'W', 'N1', '?', 'N3']       # gap -> unscored
    with pytest.raises(AdapterInputError, match='overlap'):
        sleep_study.epochs_from_annotations([(0, 60, 'Sleep stage W'), (30, 30, 'Sleep stage 2')])
    edf = edf_io.write_annotation_edf(datetime(2026, 1, 1, 23, 0), ann)
    assert sleep_study.epochs_from_annotations(edf_io.read_annotations(edf)) == ['W', 'W', 'N1', '?', 'N3']


def _night(tmp_path, stages, wave, name='KNOWN'):
    fs, n = 100, len(stages) * 3000
    t = np.arange(n) / fs
    x = wave(t)
    psg = edf_io.write_signal_edf_data(datetime(2026, 1, 1, 23, 0), 30, [('EEG C4-M1', fs, x)], patient='SYNTHETIC test', phys=1000)
    (tmp_path / f'{name}-PSG.edf').write_bytes(psg)
    (tmp_path / f'{name}-hypnogram.txt').write_text('\n'.join(stages))
    return [f'{name}-PSG.edf', f'{name}-hypnogram.txt']


def test_band_power_known_answer_and_artifact_rejection(tmp_path):
    """A 2 Hz sine of 50 uV amplitude has power A^2/2 = 1250 uV^2, all of it in the delta band (Neuro-Buddy Welch)."""
    stages = ['W'] * 2 + ['N3'] * 20 + ['N2'] * 2
    def wave(t):
        x = 50 * np.sin(2 * np.pi * 2 * t)
        x[3000 * 10 + 500] = 800            # one spike beyond +-500 uV in the 9th N3 epoch -> epoch rejected
        return x
    names = _night(tmp_path, stages, wave)
    a = sleep_study.ADAPTER.analyze(tmp_path, names, sleep_study.ADAPTER.clean_params({}))
    v = a['sessions'][0]['values']
    assert v['eeg.delta_n3_uv2'] == pytest.approx(1250, rel=0.03)
    assert v['eeg.rel_delta_nrem_pct'] > 99
    assert a['detail']['eeg_by_stage']['N3']['rejected'] == 1 and a['detail']['eeg_by_stage']['N3']['epochs'] == 19
    assert a['source']['synthetic'] is True and a['source']['reference_channel'] == 'EEG C4-M1'
    assert v['psg.tst_min'] == 11.0
    # cached second run gives the same answer without recomputing
    assert sleep_study.ADAPTER.analyze(tmp_path, names, sleep_study.ADAPTER.clean_params({}))['sessions'][0]['values'] == v


def test_psg_without_hypnogram_needs_yasa_protocol(tmp_path):
    names = _night(tmp_path, ['N2'] * 4, lambda t: 10 * np.sin(2 * np.pi * 12 * t))
    with pytest.raises(AdapterInputError, match='psg_auto_yasa'):
        sleep_study.ADAPTER.analyze(tmp_path, names[:1], sleep_study.ADAPTER.clean_params({}))


# ------------------------------------------------------------------ blood markers
def test_recovery_blood_units_ranges_and_ratio():
    a = recovery.RECOVERY_BLOOD
    e = a.clean({'ck': 850, 'crp': 0.8, 'crp_unit': 'mg/dL', 'urea': 6.5, 'urea_unit': 'mmol/L', 'cortisol': 550,
                 'cortisol_unit': 'nmol/L', 'testosterone': 18, 'testosterone_unit': 'nmol/L', 'sex': 'male'})
    v, notes, _ = a.values_for(e)
    assert v['blood.ck'] == 850 and v['blood.crp'] == pytest.approx(8.0)                  # mg/dL x 10
    assert v['blood.bun'] == pytest.approx(6.5 * 2.801)                                     # urea mmol/L -> BUN mg/dL
    assert v['blood.cortisol'] == pytest.approx(550 / 27.59)
    assert v['blood.testosterone'] == pytest.approx(18 / 0.03467)
    assert v['blood.t_c_ratio'] == pytest.approx(18 / 550 * 1000, rel=1e-3)
    assert any('Creatine kinase' in n and 'above' in n for n in notes)
    with pytest.raises(AdapterInputError, match='not supported'):
        a.clean({'urea': 30, 'urea_unit': 'g/L'})
    with pytest.raises(AdapterInputError, match='at least one'):
        a.clean({'sex': 'male'})


# ------------------------------------------------------------------ end to end with the synthetic athletes
def test_synthetic_sleep_study_rc01(cli):
    ev, html = _series(cli, 'sleep_study', 'RC01')
    assert ev['psg.tst_min']['baseline_n'] == 2 and ev['psg.tst_min']['flag'] == 'below_personal_range'
    assert ev['psg.waso_min']['flag'] == 'above_personal_range'
    assert 'SYNTHETIC DATA.' in html and 'Hypnogram (sleep period)' in html and 'What these values are associated with' in html
    assert 'Hausswirth' in html and 'Test z score' in html
    assert 'From P01 Physiological / HRV' in html and 'No P01 HRV reports for this athlete yet' in html


def test_synthetic_recovery_blood_rc01(cli):
    ev, html = _series(cli, 'recovery_blood', 'RC01')
    assert ev['blood.ck']['baseline_n'] == 3 and ev['blood.ck']['flag'] == 'above_personal_range'
    assert ev['blood.t_c_ratio']['value'] < ev['blood.t_c_ratio']['baseline']
    assert 'Mayo Clinic Laboratories' in html and 'Hecksteden' in html


def test_p01_hrv_shown_in_p05_morning_report(cli):
    team = cli.post('/api/v3/teams', json={'name': 'P05 cross'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'SYNTHETIC RC02'}).json()['id']
    jobs = []
    # morning check first (no P01 yet), then P01 HRV, then the same morning job again: it must not reuse the old report
    for part, pipe, load in (('morning_hr', 'P05', True), ('hrv', 'P01', True), ('morning_hr', 'P05', False)):
        if load:
            res = cli.post('/api/v3/datasets/atlas-synthetic-p05/series', json={'athlete_id': ath, 'module_id': part, 'participant': 'RC02'})
            assert res.status_code == 202, res.text
            for sh in res.json()['shelves']:
                assert wait(cli, f'/api/v3/imports/{sh["import_id"]}')['status'] == 'ready'
        job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': pipe, 'module_id': part, 'params': {}}).json()
        j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=120)
        assert j['status'] == 'completed', j
        jobs.append(job)
    assert jobs[2]['reused'] is False and jobs[2]['id'] != jobs[0]['id']
    assert 'No P01 HRV reports' in cli.get(f'/api/v3/reports/{wait(cli, f"/api/v3/jobs/{jobs[0]['id']}")["report_ids"][0]}/html').text
    html = cli.get(f'/api/v3/reports/{j["report_ids"][0]}/html').text
    assert 'From P01 Physiological / HRV' in html and 'RMSSD' in html and 'Resting heart rate (mean)' in html
    assert 'No P01 HRV reports' not in html


def test_sleep_edfx_records_from_checksums(monkeypatch, tmp_path):
    sums = '\n'.join([f'{"a" * 64} sleep-cassette/SC4001E0-PSG.edf', f'{"b" * 64} sleep-cassette/SC4001EC-Hypnogram.edf',
                      f'{"c" * 64} sleep-cassette/SC4002E0-PSG.edf', f'{"d" * 64} sleep-cassette/SC4002EC-Hypnogram.edf',
                      f'{"e" * 64} sleep-cassette/SC4011E0-PSG.edf', f'{"f" * 64} sleep-telemetry/ST7011J0-PSG.edf'])
    monkeypatch.setattr(datasets, 'CACHE_ROOT', tmp_path)
    monkeypatch.setattr(datasets, 'fetch', lambda url: sums.encode())
    recs = datasets.DATASETS['physionet-sleep-edfx'].records('sleep_study')
    assert [(r['id'], r['participant'], r['order']) for r in recs] == [('SC4001', 'SC400', 1), ('SC4002', 'SC400', 2)]
