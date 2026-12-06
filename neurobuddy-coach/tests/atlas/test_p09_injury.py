"""P09 injury risk (owner 2026-12-06 00:35Z): lab report PDF markers, resting EEG and screening tests vs own baseline."""
import numpy as np
import pytest

from backend.atlas import injury, registry
from backend.atlas.adapter_base import AdapterInputError

from test_atlas_api import cli, wait  # noqa: F401


def test_eeg_features_known_answer():
    fs = 256
    t = np.arange(fs * 120) / fs
    x = (20 * np.sin(2 * np.pi * 10 * t) + 10 * np.sin(2 * np.pi * 6 * t) + 5 * np.sin(2 * np.pi * 20 * t)) * 1e-6
    f = injury.eeg_features(np.stack([x, x]), fs)
    # power of a sine = A^2/2: alpha 200, theta 50, beta 12.5 -> shares of 262.5
    assert f['eeg.alpha_peak_hz'] == 10.0
    assert f['eeg.rel_alpha'] == pytest.approx(200 / 262.5 * 100, abs=0.5)
    assert f['eeg.theta_beta'] == pytest.approx(4.0, rel=0.02)
    with pytest.raises(AdapterInputError, match='at least 60 s'):
        injury.eeg_features(np.stack([x[:fs * 30]]), fs)
    noisy = x.copy(); noisy[::fs] = 1e-3
    with pytest.raises(AdapterInputError, match='clean'):
        injury.eeg_features(np.stack([noisy]), fs)


def test_screen_derived_values():
    ad = injury.SCREEN
    e = ad.clean({'date': '2026-12-01', 'nordic_left_n': 300, 'nordic_right_n': 240, 'hip_add_n': 210, 'hip_abd_n': 300,
                  'hop_left_cm': 170, 'hop_right_cm': 145, 'ybal_ant_left_cm': 70, 'ybal_ant_right_cm': 64.5})
    v, notes, _ = ad.values_for(e)
    assert v['scr.nordic_asym_pct'] == pytest.approx(20.0) and v['scr.add_abd_ratio'] == pytest.approx(70.0)
    assert v['scr.hop_lsi_pct'] == pytest.approx(145 / 170 * 100) and v['scr.ybal_ant_diff_cm'] == pytest.approx(5.5)
    assert len(notes) == 3
    with pytest.raises(AdapterInputError, match='at least one'):
        ad.clean({'date': '2026-12-01'})


def _series(cli, part, pid):
    team = cli.post('/api/v3/teams', json={'name': f'P09 {part} {pid}'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': f'Synthetic {pid}'}).json()['id']
    res = cli.post('/api/v3/datasets/atlas-synthetic-p09/series', json={'athlete_id': ath, 'module_id': part, 'participant': pid})
    assert res.status_code == 202, res.text
    for sh in res.json()['shelves']:
        assert wait(cli, f'/api/v3/imports/{sh["import_id"]}', timeout=120)['status'] == 'ready'
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P09', 'module_id': part, 'params': {}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=240)
    assert j['status'] == 'completed', j
    rid = j['report_ids'][0]
    return ({e['metric_id']: e for e in cli.get(f'/api/v3/reports/{rid}/evidence').json()['evidence']},
            cli.get(f'/api/v3/reports/{rid}/html').text)


def test_blood_pdf_series_flags_falling_vitamin_d(cli):
    assert registry.pipeline_of('injury_blood') == 'P09'
    ev, html = _series(cli, 'injury_blood', 'IJ01')
    assert ev['inj.vitd']['value'] == pytest.approx(36.0) and ev['inj.vitd']['flag'] == 'below_personal_range'
    assert ev['inj.ferritin']['flag'] == 'below_personal_range'
    assert 'SYNTHETIC' in html and 'Ruohola' in html and 'Not a prediction' in html


def test_eeg_series_flags_slower_alpha(cli):
    ev, html = _series(cli, 'injury_eeg', 'IJ03')
    assert ev['eeg.alpha_peak_hz']['value'] == pytest.approx(9.0, abs=0.3)
    assert ev['eeg.alpha_peak_hz']['flag'] == 'below_personal_range'
    assert 'Patricios' in html


def test_screen_series(cli):
    ev, html = _series(cli, 'injury_screen', 'IJ03')
    assert ev['scr.nordic_right_n']['flag'] == 'below_personal_range' and ev['scr.hop_lsi_pct']['value'] < 90
    assert 'Previous injury' in html and 'Bahr' in html
