"""P01 connectors for open datasets with REPEATED sessions of one person, and the series import that puts earlier
sessions on Baseline shelves and the latest on Testing. Offline: small stand-ins in the real layouts.

- zenodo-21490601 (CC BY 4.0): JSON per participant, sessions with RR events and the "Start of the meditation" marker;
- physionet-mimic-iv-demo 2.2 (ODbL): hosp/labevents.csv.gz + hosp/d_labitems.csv.gz with the real column headers.
"""
import gzip
import hashlib
import io
import json
import zipfile

import pytest

from backend.atlas import biomarkers, datasets

from test_atlas_api import cli, wait  # noqa: F401
from test_p01_datasets import cache, fake_fetch  # noqa: F401

ZEN = 'https://zenodo.org/api/records/21490601'
CONTENT = ZEN + '/files/Measurement_data.zip/content'
MIMIC = 'https://physionet.org/files/mimic-iv-demo/2.2/'
LAB_HEADER = ('labevent_id,subject_id,hadm_id,specimen_id,itemid,order_provider_id,charttime,storetime,value,valuenum,'
              'valueuom,ref_range_lower,ref_range_upper,flag,priority,comments')


def session(mid, ts, pre_s, rr_ms=1000, seconds=600, marker=True, jitter=0):
    t0 = 5901206510
    data = [{'type': 'GSR', 'time': str(t0), 'value': '100'}]
    for k in range(1, seconds * 1000 // rr_ms):
        v = rr_ms + (jitter if k % 2 else -jitter)
        data.append({'type': 'RR', 'time': str(t0 + k * rr_ms), 'value': str(v)})
    q = [{'time': str(ts + 40), 'question': 'Was sufficient sleep obtained?', 'answer': 'Yes'}]
    if marker:
        q += [{'time': str(ts + pre_s * 1000), 'question': '', 'answer': 'Start of the meditation'},
              {'time': str(ts + (pre_s + 300) * 1000), 'question': '', 'answer': 'End of the meditation'}]
    return {'time': str(ts), 'id': str(mid), 'questionnaires': q, 'data': data, 'room': 'Bedroom',
            'temperature': 21.0, 'humidity': 30, 'co2': 500}


def meditation_zip():
    day = 86_400_000
    s1 = {'proband': 1, 'measurements': [
        session(12, 7547000000000 + 2 * day, 300, rr_ms=950, jitter=20),    # listed out of order on purpose
        session(10, 7547000000000, 300, rr_ms=1000, jitter=30),
        session(11, 7547000000000 + day, 300, rr_ms=980, jitter=25),
        session(13, 7547000000000 + 3 * day, 300, rr_ms=900, jitter=10),
        session(14, 7547000000000 + 4 * day, 100),                          # pre-meditation part too short
        session(15, 7547000000000 + 5 * day, 300, marker=False),            # no marker
        {'time': '7547000000001', 'id': '9', 'data': []}]}                  # empty record, no questionnaires
    s2 = {'proband': 2, 'measurements': [session(20, 7548000000000, 400)]}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('Measurement_data/', '')
        zf.writestr('Measurement_data/subject_01_measurements.json', json.dumps(s1))
        zf.writestr('Measurement_data/subject_02_measurements.json', json.dumps(s2))
    return buf.getvalue()


def meditation_env(monkeypatch):
    data = meditation_zip()
    rec = {'files': [{'key': 'Measurement_data.zip', 'size': len(data), 'checksum': 'md5:' + hashlib.md5(data).hexdigest(),
                      'links': {'self': CONTENT}}]}
    monkeypatch.setattr(datasets, 'fetch', fake_fetch({ZEN: json.dumps(rec).encode(), CONTENT: data}))


def test_meditation_keeps_only_the_last_240_s_before_the_marker_and_orders_sessions(cache, monkeypatch):
    meditation_env(monkeypatch)
    ds = datasets.resolve('https://doi.org/10.5281/zenodo.21490601')
    assert ds.id == 'zenodo-21490601' and not ds.research_only
    recs = ds.records('hrv')
    assert [r['id'] for r in recs] == ['S01-10', 'S01-11', 'S01-12', 'S01-13', 'S02-20']   # 14 short, 15 no marker
    assert [r['order'] for r in recs[:4]] == [1, 2, 3, 4]
    assert 'day 2' in recs[2]['label']
    assert ds.participants('hrv') == [{'participant': 'S01', 'sessions': 4, 'label': 'S01 · 4 sessions'}]
    assert [r['id'] for r in ds.series('hrv', 'S01')] == ['S01-10', 'S01-11', 'S01-12', 'S01-13']
    with pytest.raises(datasets.DatasetError):
        ds.series('hrv', 'S02')                       # one session is not a series
    got = ds.convert('hrv', 'S01-10')
    text = got['files'][0][1].decode()
    rr = [float(x) for x in text.split('rr_ms\n')[1].split()]
    assert 240 <= sum(rr) / 1000 < 241.1             # exactly the last 240 s (whole beats)
    assert '# session_order: 1 of 4' in text and 'pre-meditation' in text
    # beats after the marker (t >= 300 s) never leak in: 300 s before the marker = beats 1..299 at 1000 ms
    assert len(rr) == 240
    with pytest.raises(datasets.DatasetError):
        ds.convert('hrv', 'S01-14')
    with pytest.raises(datasets.DatasetError):
        ds.convert('hrv', '../x')


def mimic_env(monkeypatch, tamper=False):
    items = 'itemid,label,fluid,category\n50889,C-Reactive Protein,Blood,Chemistry\n50924,Ferritin,Blood,Chemistry\n' \
            '50910,Creatine Kinase (CK),Blood,Chemistry\n50853,25-OH Vitamin D,Blood,Chemistry\n51222,Hemoglobin,Blood,Hematology\n'
    rows = []
    n = 0

    def add(subject, when, item, value, unit, lo='', hi=''):
        nonlocal n
        n += 1
        rows.append(f'{n},{subject},1,{n},{item},,{when},{when},{value},{value if value[0].isdigit() else ""},{unit},{lo},{hi},,ROUTINE,')
    for d, crp, hb in (('2150-01-01', '12.5', '10.1'), ('2150-01-03', '30.2', '9.8'), ('2150-01-08', '8.0', '10.6'),
                       ('2150-01-15', '55.0', '9.1')):
        add('10000001', f'{d} 06:00:00', '50889', crp, 'mg/L', '0', '5')
        add('10000001', f'{d} 06:00:00', '51222', hb, 'g/dL', '11.2', '15.7')
    add('10000001', '2150-01-03 18:00:00', '50889', '99.0', 'mg/L', '0', '5')     # later same-day repeat: dropped
    add('10000001', '2150-01-05 06:00:00', '51222', '9.9', 'g/dL', '11.2', '15.7') # Hb only: not a record
    add('10000002', '2151-02-01 06:00:00', '50924', '<5', 'ng/mL', '13', '150')    # censored text, single draw
    lab = gzip.compress((LAB_HEADER + '\n' + '\n'.join(rows) + '\n').encode())
    itm = gzip.compress(items.encode())
    sums = f'{hashlib.sha256(lab).hexdigest()} hosp/labevents.csv.gz\n{hashlib.sha256(itm).hexdigest()} hosp/d_labitems.csv.gz\n'
    if tamper:
        lab = lab + b'x'
    monkeypatch.setattr(datasets, 'fetch', fake_fetch({MIMIC + 'SHA256SUMS.txt': sums.encode(),
                                                      MIMIC + 'hosp/labevents.csv.gz': lab, MIMIC + 'hosp/d_labitems.csv.gz': itm}))


def test_mimic_draws_become_dated_lab_panels_in_order(cache, monkeypatch):
    mimic_env(monkeypatch)
    ds = datasets.resolve('https://physionet.org/content/mimic-iv-demo/2.2/')
    recs = ds.records('biomarkers')
    assert [r['id'] for r in recs] == ['10000001_2150-01-01', '10000001_2150-01-03', '10000001_2150-01-08',
                                       '10000001_2150-01-15', '10000002_2151-02-01']
    assert ds.participants('biomarkers')[0] == {'participant': '10000001', 'sessions': 4, 'label': '10000001 · 4 sessions'}
    got = ds.convert('biomarkers', '10000001_2150-01-03')
    text = got['files'][0][1].decode()
    assert got['measurement_date'] == '2150-01-03'
    assert '2150-01-03,C-reactive protein,30.2,mg/L' in text and ',99' not in text   # first result of the day
    assert '# same_day_repeats_dropped: 1' in text and 'not athletes' in text
    meta, rows = biomarkers.parse(text)
    assert {r['marker'] for r in rows} == {'C-reactive protein', 'Haemoglobin'}
    assert next(r for r in rows if r['marker'] == 'Haemoglobin')['ref_low'] == 11.2
    cens = biomarkers.parse(ds.convert('biomarkers', '10000002_2151-02-01')['files'][0][1].decode())[1]
    assert cens[0]['censored'] == '<5' and cens[0]['value'] is None


def test_mimic_refuses_files_that_fail_the_published_sha256(cache, monkeypatch):
    mimic_env(monkeypatch, tamper=True)
    with pytest.raises(datasets.DatasetError) as e:
        datasets.DATASETS['physionet-mimic-iv-demo'].records('biomarkers')
    assert 'SHA256' in str(e.value)


def test_series_import_puts_earlier_sessions_on_baseline_and_the_latest_on_testing(cli, monkeypatch):
    meditation_env(monkeypatch)
    team = cli.post('/api/v3/teams', json={'name': 'Repeat data'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'Meditation S01'}).json()['id']
    parts = cli.get('/api/v3/datasets/zenodo-21490601/participants', params={'module_id': 'hrv'}).json()
    assert parts['participants'][0]['participant'] == 'S01' and parts['dataset']['series_note']
    r = cli.post('/api/v3/datasets/zenodo-21490601/series', json={'athlete_id': ath, 'module_id': 'hrv', 'participant': 'S01'})
    assert r.status_code == 202, r.text
    res = r.json()
    assert [s['role'] for s in res['shelves']] == ['baseline', 'baseline', 'baseline', 'testing']
    assert [s['record'] for s in res['shelves']] == ['S01-10', 'S01-11', 'S01-12', 'S01-13']
    assert res['min_baseline_sessions_for_deviation'] == 2 and res['protocol'] == 'seated_rest_pre_meditation'
    for s in res['shelves']:
        assert wait(cli, f'/api/v3/imports/{s["import_id"]}')['status'] == 'ready'
    test = res['shelves'][-1]['shelf_id']
    params = {'protocol': 'seated_rest_pre_meditation', 'window_start_s': 0, 'window_s': 240}
    body = {'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P01', 'module_id': 'hrv', 'test_shelf_id': test, 'params': params}
    v = cli.post('/api/v3/jobs/validate', json=body).json()
    assert v['eligible'], v
    j = wait(cli, f'/api/v3/jobs/{cli.post("/api/v3/jobs", json=body).json()["id"]}')
    assert j['status'] == 'completed', j
    ev = cli.get(f'/api/v3/reports/{j["report_ids"][0]}/evidence').json()
    mean_hr = next(e for e in ev['evidence'] if e['metric_id'] == 'hr.resting_bpm')
    assert mean_hr['z'] is not None            # 3 baseline sessions: the deviation is computed
    # max_baselines keeps the most recent ones; one session is refused
    ath2 = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'S01 short'}).json()['id']
    res2 = cli.post('/api/v3/datasets/zenodo-21490601/series', json={'athlete_id': ath2, 'module_id': 'hrv', 'participant': 'S01',
                                                                     'max_baselines': 2}).json()
    assert [s['record'] for s in res2['shelves']] == ['S01-11', 'S01-12', 'S01-13']
    for s in res2['shelves']:
        assert wait(cli, f'/api/v3/imports/{s["import_id"]}')['status'] == 'ready'
    # owner rule (2026-12-05): 2 earlier sessions are enough for a deviation; 1 is not
    body2 = {**body, 'target_id': ath2, 'test_shelf_id': res2['shelves'][-1]['shelf_id']}
    j2 = wait(cli, f'/api/v3/jobs/{cli.post("/api/v3/jobs", json=body2).json()["id"]}')
    assert j2['status'] == 'completed', j2
    ev2 = cli.get(f'/api/v3/reports/{j2["report_ids"][0]}/evidence').json()
    assert next(e for e in ev2['evidence'] if e['metric_id'] == 'hr.resting_bpm')['z'] is not None
    ath3 = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'S01 one baseline'}).json()['id']
    res3 = cli.post('/api/v3/datasets/zenodo-21490601/series', json={'athlete_id': ath3, 'module_id': 'hrv', 'participant': 'S01',
                                                                     'max_baselines': 1}).json()
    for s in res3['shelves']:
        wait(cli, f'/api/v3/imports/{s["import_id"]}')
    v3 = cli.post('/api/v3/jobs/validate', json={**body, 'target_id': ath3, 'test_shelf_id': res3['shelves'][-1]['shelf_id']}).json()
    assert not v3['eligible'] and 'at least 2' in ' '.join(v3['reasons'])
    assert cli.post('/api/v3/datasets/zenodo-21490601/series',
                    json={'athlete_id': ath2, 'module_id': 'hrv', 'participant': 'S02'}).status_code == 422
    assert cli.post('/api/v3/datasets/zenodo-21490601/series',
                    json={'athlete_id': ath2, 'module_id': 'lactate', 'participant': 'S01'}).status_code == 422


def test_series_import_of_a_research_only_dataset_needs_the_acknowledgement(cli, monkeypatch):
    from test_p01_datasets import treadmill_env
    treadmill_env(monkeypatch)
    team = cli.post('/api/v3/teams', json={'name': 'T'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'P7'}).json()['id']
    body = {'athlete_id': ath, 'module_id': 'cardio_response', 'participant': '7'}
    assert cli.post('/api/v3/datasets/physionet-treadmill-cpet/series', json=body).status_code == 403
    res = cli.post('/api/v3/datasets/physionet-treadmill-cpet/series', json={**body, 'acknowledge_license': True}).json()
    assert [(s['role'], s['record']) for s in res['shelves']] == [('baseline', '7_1'), ('testing', '7_2')]


def test_two_earlier_sessions_establish_a_baseline_and_one_does_not():
    from backend.atlas import baseline
    cfg = baseline.MetricConfig('m', 'M', 'ms')
    assert cfg.min_sessions == 2
    one = baseline.fit(cfg, [('a', 50.0, 'valid')])
    two = baseline.fit(cfg, [('a', 50.0, 'valid'), ('b', 54.0, 'valid')])
    assert one.state == 'building' and two.state == 'established'
    assert two.mean == 52.0 and abs(two.sd - 2.8284271247) < 1e-9          # sample SD, ddof = 1
