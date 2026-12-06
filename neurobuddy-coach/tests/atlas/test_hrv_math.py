"""Known-answer tests for the Atlas HRV engine, baseline service and WFDB reader."""
import json
import math
from pathlib import Path

import pytest

from backend.atlas import baseline, hrv, wfdb_io

FIX = Path(__file__).parent / 'fixtures'
P = hrv.clean_params({'window_s': 0})


def series(rr, normal=None):
    t, out = 0.0, []
    for i, v in enumerate(rr):
        t += v / 1000
        out.append((t, v, True if normal is None else normal[i]))
    return out


def test_alternating_rr_known_values():
    n = 200
    rr = [800.0 if i % 2 == 0 else 860.0 for i in range(n)]
    f = hrv.features(series(rr), P)
    v = f['values']
    assert f['n_nn'] == n and f['excluded'] == 0 and f['quality'] == 'valid'
    assert v['hrv.mean_nn_ms'] == pytest.approx(830.0)
    assert v['hrv.rmssd_ms'] == pytest.approx(60.0)
    assert v['hrv.pnn50_pct'] == pytest.approx(100.0)
    assert v['hrv.sdnn_ms'] == pytest.approx(30.0 * math.sqrt(n / (n - 1)))   # sample SD, ddof = 1
    assert v['hr.resting_bpm'] == pytest.approx(60000 / 830)


def test_pnn50_is_strictly_greater_than_50ms():
    rr = [800.0 if i % 2 == 0 else 850.0 for i in range(100)]
    assert hrv.features(series(rr), P)['values']['hrv.pnn50_pct'] == 0.0


def test_exclusions_are_counted_and_never_bridged():
    rr = [800.0] * 50 + [2500.0] + [800.0] * 10 + [1100.0] + [820.0] * 50
    normal = [True] * len(rr)
    normal[20] = False
    f = hrv.features(series(rr, normal), P)
    r = f['exclusion_reasons']
    assert r == {'non_normal_beat': 1, 'out_of_range': 1, 'sudden_change': 1}
    assert f['n_nn'] == len(rr) - 3
    # successive differences only between adjacent kept intervals: 3 gaps break 3 pairs
    assert f['n_successive_diffs'] == f['n_nn'] - 1 - 3
    # 800 -> 820 is separated by the excluded 1100 ms interval, so it is never used as a difference
    assert f['values']['hrv.rmssd_ms'] == 0.0


def test_too_few_beats_is_insufficient_and_has_no_values():
    f = hrv.features(series([800.0] * 10), P)
    assert f['quality'] == 'insufficient' and all(v is None for v in f['values'].values())


def test_rr_table_units(tmp_path):
    (tmp_path / 'rr.csv').write_text('rr_s\n' + '\n'.join(['0.8', '0.86'] * 60))
    out = hrv.analyze(tmp_path, ['rr.csv'], P)
    assert out['source']['rr_unit'] == 's'
    assert out['features']['values']['hrv.rmssd_ms'] == pytest.approx(60.0)
    (tmp_path / 'rr.csv').write_text('\n'.join(['800', '860'] * 60))
    assert hrv.analyze(tmp_path, ['rr.csv'], P)['source']['rr_unit'] == 'ms'
    (tmp_path / 'rr.csv').write_text('rr\n800\nabc\n')
    with pytest.raises(hrv.HRVInputError):
        hrv.analyze(tmp_path, ['rr.csv'], P)


def test_wfdb_reader_matches_wfdb_library_fixture():
    expected = json.loads((FIX / 'wfdb_written_expected.json').read_text())
    got = [(s, c) for s, c in wfdb_io.read_annotations((FIX / 'wfdb_written.ecg').read_bytes())
           if not (s == 0 and c == 22)]   # wfdb's own "time resolution" NOTE, which rdann hides
    assert [s for s, _ in got] == expected['samples']
    assert [c for _, c in got] == expected['codes']


def test_wfdb_roundtrip_and_hrv_from_annotations(tmp_path):
    fs = 128
    samples, t = [], 0
    for i in range(400):
        t += 102 if i % 2 else 110
        samples.append(t)
    codes = [1] * 400
    codes[200] = 5  # one PVC: both intervals touching it are not NN
    (tmp_path / 'r1.hea').write_text(f'r1 2 {fs} {t + 10}\n')
    (tmp_path / 'r1.ecg').write_bytes(wfdb_io.write_annotations(list(zip(samples, codes))))
    out = hrv.analyze(tmp_path, ['r1.ecg', 'r1.hea'], P)
    f = out['features']
    assert out['source']['fs_hz'] == 128 and out['source']['n_beats'] == 400
    assert f['exclusion_reasons']['non_normal_beat'] == 2
    assert f['values']['hrv.rmssd_ms'] == pytest.approx(8 * 1000 / fs)


def test_describe_inputs_reports_missing_companion():
    assert hrv.describe_inputs(['nsr001.hea'])['missing']
    assert hrv.describe_inputs(['nsr001.hea', 'nsr001.ecg'])['ready']
    assert hrv.describe_inputs(['nsr001.ecg'])['missing'] == ['WFDB header (.hea) for the annotation file']


def test_header_parser():
    h = wfdb_io.parse_header('# comment\nnsr001 2 128/1(0) 11059200 08:00:00 01/01/1990\nnsr001.dat 212 200 12 0 0 0 0 ECG1\n')
    assert h['fs'] == 128 and h['n_samples'] == 11059200 and h['base_date'] == '01/01/1990'
    with pytest.raises(wfdb_io.WFDBError):
        wfdb_io.parse_header('../evil 1 128')


CFG = baseline.MetricConfig('m', 'M', 'ms', min_sessions=3, threshold_sd=2.0)


def test_baseline_building_until_enough_sessions():
    snap = baseline.fit(CFG, [('a', 10.0, 'valid'), ('b', 12.0, 'valid'), ('c', 11.0, 'limited')])
    assert snap.state == 'building' and snap.n == 2
    row = baseline.compare(CFG, 20.0, 'valid', snap)
    assert row['flag'] == 'not_established' and row['z'] is None and row['delta'] is None


def test_baseline_mean_sd_z_and_no_leakage():
    hist = [('a', 10.0, 'valid'), ('b', 12.0, 'valid'), ('c', 14.0, 'valid'), ('t', 30.0, 'valid')]
    snap = baseline.fit(CFG, hist, exclude_ids={'t'})
    assert snap.n == 3 and snap.mean == 12.0 and snap.sd == pytest.approx(2.0)
    assert {'input_id': 't', 'reason': 'test session cannot be part of its own reference'} in snap.excluded
    row = baseline.compare(CFG, 17.0, 'valid', snap)
    assert row['z'] == pytest.approx(2.5) and row['flag'] == 'above_personal_range'
    assert row['delta'] == 5.0 and row['delta_pct'] == pytest.approx(100 * 5 / 12)
    assert baseline.compare(CFG, 11.0, 'valid', snap)['flag'] == 'within_range_lower'
    assert baseline.compare(CFG, 7.0, 'valid', snap)['flag'] == 'below_personal_range'


def test_zero_variance_never_divides():
    snap = baseline.fit(CFG, [('a', 5.0, 'valid')] * 3)
    row = baseline.compare(CFG, 6.0, 'valid', snap)
    assert snap.sd == 0 and row['z'] is None and row['flag'] == 'no_variance' and row['delta'] == 1.0


def test_log_transform_reference_is_back_transformed():
    cfg = baseline.MetricConfig('r', 'RMSSD', 'ms', transform='log', threshold_sd=2.0)
    snap = baseline.fit(cfg, [('a', 40.0, 'valid'), ('b', 50.0, 'valid'), ('c', 62.5, 'valid')])
    assert snap.reference_value == pytest.approx(50.0)   # geometric mean
    row = baseline.compare(cfg, 25.0, 'valid', snap)
    assert row['flag'] == 'below_personal_range' and row['delta_pct'] == pytest.approx(-50.0)
