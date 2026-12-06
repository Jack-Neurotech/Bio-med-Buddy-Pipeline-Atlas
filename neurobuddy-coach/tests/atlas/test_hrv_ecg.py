"""HRV from raw ECG: R peaks detected with NeuroKit2 on a simulated ECG whose beat times are known.
Beat times are whole samples at 250 Hz (RR 952 / 1048 ms), so the expected values are exact."""
from pathlib import Path

import numpy as np
import pytest

from backend.atlas import hrv

from test_atlas_api import cli  # noqa: F401


def write_ecg(folder: Path, fs=250, n_beats=330, header=True):
    rr = [952 if i % 2 else 1048 for i in range(n_beats)]
    t = np.cumsum([0] + rr)[:-1] / 1000 + 1.0
    n = int((t[-1] + 2) * fs)
    x = np.arange(n) / fs
    rng = np.random.default_rng(0)
    sig = 0.02 * rng.standard_normal(n) + 0.1 * np.sin(2 * np.pi * 0.3 * x)       # noise + baseline wander
    for tb in t:
        sig += 1.2 * np.exp(-((x - tb) ** 2) / (2 * 0.012 ** 2))
        sig -= 0.15 * np.exp(-((x - tb - 0.03) ** 2) / (2 * 0.01 ** 2))
        sig += 0.25 * np.exp(-((x - tb - 0.25) ** 2) / (2 * 0.04 ** 2))
    lines = ['# SYNTHETIC: simulated single-lead ECG with known beat times.'] + ([f'# fs_hz: {fs}'] if header else [])
    lines += ['ecg_mv'] + [f'{v:.4f}' for v in sig]
    (folder / 'ecg.csv').write_text('\n'.join(lines) + '\n')
    return rr


def test_detected_beats_reproduce_the_known_rr_series(tmp_path):
    rr = write_ecg(tmp_path)
    beats = hrv.ecg_beats(tmp_path / 'ecg.csv', 'ecg.csv')
    assert beats['source']['n_beats'] == len(rr)
    assert [round(x[1]) for x in beats['series']] == rr[:len(rr) - 1]


def test_ecg_hrv_known_values(tmp_path):
    write_ecg(tmp_path)
    p = hrv.clean_params({'window_s': 300})
    r = hrv.analyze(tmp_path, ['ecg.csv'], p)
    v = r['features']['values']
    assert r['source']['form'] == 'raw ECG (beats detected)' and r['features']['quality'] == 'valid'
    assert v['hrv.rmssd_ms'] == pytest.approx(96.0)          # every successive difference is +-96 ms
    assert v['hrv.pnn50_pct'] == pytest.approx(100.0)
    assert v['hrv.mean_nn_ms'] == pytest.approx(1000.0, abs=2)


def test_ecg_without_sampling_rate_is_refused(tmp_path):
    write_ecg(tmp_path, n_beats=80, header=False)
    with pytest.raises(hrv.HRVInputError, match='fs_hz'):
        hrv.analyze(tmp_path, ['ecg.csv'], hrv.clean_params({}))


def test_rr_table_with_comment_lines_and_bad_upload_rolled_back(cli):
    team = cli.post('/api/v3/teams', json={'name': 'T'}).json()
    ath = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'A'}).json()
    s = cli.post('/api/v3/shelves', json={'athlete_id': ath['id'], 'pipeline_id': 'P01', 'module_id': 'hrv', 'role': 'testing'}).json()
    good = '# exported by a device\nrr_ms\n' + '\n'.join(str(800 + (10 if i % 2 else -10)) for i in range(200)) + '\n'
    r = cli.post(f'/api/v3/shelves/{s["id"]}/files', files={'uploads': ('rr.csv', good.encode(), 'text/csv')})
    assert r.status_code == 201 and r.json()['shelf']['status'] == 'Ready'
    r = cli.post(f'/api/v3/shelves/{s["id"]}/files', files={'uploads': ('bad.csv', b'rr_ms\nabc\n', 'text/csv')})
    assert r.status_code == 422 and 'not a number' in r.json()['detail']
    names = [f['name'] for f in cli.get('/api/v3/shelves', params={'athlete_id': ath['id']}).json()['shelves'][0]['files']]
    assert names == ['rr.csv']
