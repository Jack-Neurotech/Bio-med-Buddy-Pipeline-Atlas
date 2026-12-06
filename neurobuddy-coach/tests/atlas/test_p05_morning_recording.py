"""P05 morning heart rate and HRV from the uploaded recording (owner 2026-12-05 22:48Z): the coach uploads the RR
export or ECG and nothing else; Atlas computes resting HR, RMSSD and ln RMSSD with the P01 HRV engine."""
import math

import pytest

from backend.atlas import hrv, synthetic_p05
from backend.atlas.adapter_base import AdapterInputError
from backend.atlas.recovery import MORNING_HEART as AD


def test_app_layouts_are_read():
    r = hrv.read_rr_export('Phone timestamp,RR-interval [ms]\n2026-11-20T07:01:02.123,850\n2026-11-20T07:01:03.000,860\n', 'p.txt')
    assert r['rr_ms'] == [850, 860] and r['date'] == '2026-11-20' and r['format'].startswith('Polar Sensor Logger')
    r = hrv.read_rr_export('0.850\t850\n1.710\t860\n2.500\t790\n', 'flow.txt')
    assert r['rr_ms'] == [850, 860, 790] and 'elapsed time' in r['format'] and r['date'] is None
    r = hrv.read_rr_export('0.85\n0.86\n', '2015-05-12 07-48-32.txt')
    assert r['rr_ms'] == [850, 860] and r['date'] == '2015-05-12' and r['date_from'] == 'the file name'
    r = hrv.read_rr_export('Kubios HRV Analysis Report\nDate:,01-Apr-2026\nRR Intervals (ms)\n----\n800\n810\nNext section\n', 'k.txt')
    assert r['rr_ms'] == [800, 810] and r['date'] == '2026-04-01'
    r = hrv.read_rr_export('date,rr,since start\n2026-11-02T07:00:00.000,812,812\n2026-11-02T07:00:01.000,820,1632\n', 'h.csv')
    assert r['rr_ms'] == [812, 820] and r['date'] == '2026-11-02'


def test_unreadable_lines_are_listed_and_never_paired_across():
    r = hrv.read_rr_export('850\n860\nartifact\n870\n880\n', 'x.txt')
    assert r['rr_ms'] == [850, 860, 870, 880] and r['after_gap'] == [2] and 'line 3' in r['skipped'][0]


def test_refusals():
    with pytest.raises(hrv.HRVInputError, match='cannot tell'):
        hrv.read_rr_export('850,3\n860,1\n840,2\n', 'two.csv')
    with pytest.raises(hrv.HRVInputError, match='no RR'):
        hrv.read_rr_export('time,power\n1,200\n', 'bike.csv')


@pytest.mark.parametrize('pid', ['RC01', 'RC02', 'RC03'])
def test_synthetic_recordings_give_the_typed_values(tmp_path, pid):
    name, data = synthetic_p05.files('morning_hr', pid, 3)[0]
    (tmp_path / name).write_bytes(data)
    a = AD.analyze(tmp_path, [name], {'protocol': 'supine_waking'})
    s, e = a['sessions'][0], synthetic_p05.entry('morning_hr', pid, 3)
    assert s['date'] == e['date'] and a['source']['synthetic'] is True
    assert abs(s['values']['heart.resting_hr_bpm'] - e['resting_hr_bpm']) < 1.5
    assert abs(s['values']['heart.ln_rmssd'] - math.log(e['rmssd_ms'])) < 0.15       # 4-min synthetic sample
    rows = dict(AD.qc_rows(a))
    assert rows['Recorded / skipped / analysed'].split(' / ')[1] == '60 s'


def test_short_recording_and_gaps_are_reported(tmp_path):
    rr = [1000 + (15 if i % 2 else -15) for i in range(90)]
    rr[40] = 'dropout'
    (tmp_path / 'morning.txt').write_text('\n'.join(map(str, rr)))
    a = AD.analyze(tmp_path, ['morning.txt'], {'protocol': 'supine_waking'})
    s = a['sessions'][0]
    assert s['date'] is None and abs(s['values']['heart.rmssd_ms'] - 30) < 1e-6 and abs(s['values']['heart.resting_hr_bpm'] - 60) < 0.1
    left = dict(AD.qc_rows(a))['Not used from the recording']
    assert 'line 41' in left and 'undated' in left
    assert any('shorter than 2 min' in n for n in a['notes'])


def test_too_few_beats_is_refused(tmp_path):
    (tmp_path / 'm.txt').write_text('\n'.join(['900'] * 10))
    with pytest.raises(AdapterInputError, match='usable beats'):
        AD.analyze(tmp_path, ['m.txt'], {})
