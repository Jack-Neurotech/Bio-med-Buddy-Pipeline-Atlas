"""P01 public-dataset connectors, offline.

Manifests are the real captured ones (PhysioNet SHA256SUMS.txt for treadmill-exercise-cardioresp 1.0.1, the
Zenodo record API entry for record 10841412, real column headers); the data bytes are small stand-ins in the
same layout, so the manifest, checksum, conversion and validation code paths run without the network.
The lactate stages of Trinity test A537 (CC BY 4.0, doi:10.5281/zenodo.10841412) are copied as a known answer.
"""
import hashlib
import io
import json
import math
import zipfile

import httpx
import openpyxl
import pandas as pd
import pytest

from backend.atlas import datasets, lactate, physionet

from test_atlas_api import cli, wait  # noqa: F401

# ---- captured manifests (fetched 2026-12-04)
TREADMILL_SHA256SUMS = ('92905d58fa4b1d55f2ad00ece3a8282073565d228ce888a18274ca6e556e7361 LICENSE.txt\n'
                        'e9ca5ba20eb1272df56c11d3e584ec3997d5484454812bd94966e58082415f16 subject-info.csv\n'
                        '3b5ed5586dc7412ccdfb26f804e29c06482a2a1df2060399c2731ebc68d4613d test_measure.csv\n')
ZENODO_FILE = {'key': 'data_v2.zip', 'size': 6736548, 'checksum': 'md5:f64cb1bf4d66129daed6c1954ea6ca9f',
               'links': {'self': 'https://zenodo.org/api/records/10841412/files/data_v2.zip/content'}}
SUBJECT_HEADER = 'Age,Weight,Height,Humidity,Temperature,Sex,ID,ID_test'
MEASURE_HEADER = 'time,Speed,HR,VO2,VCO2,RR,VE,ID_test,ID'
A537 = [(0, 80, 6.6, 0.7), (120, 128, 30.4, 0.8), (160, 146, 37.4, 0.6), (200, 160, 44, 1.6), (240, 179, 50.7, 2.5),
        (280, 190, 58.9, 4.7), (320, 201, 65.6, 8)]


@pytest.fixture()
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(datasets, 'CACHE_ROOT', tmp_path / 'cache')
    return tmp_path / 'cache'


def treadmill_files():
    subj = SUBJECT_HEADER + '\r\n' + '\r\n'.join([
        '30.1,70.0,175,40,21.0,0,7,7_1', '31.0,71.0,175,40,21.0,0,7,7_2', '25.0,60.0,165,40,21.0,1,9,9_1'])
    rows = []
    for tid, pid in (('7_1', 7), ('7_2', 7), ('9_1', 9)):
        t = 0
        for k in range(60):                    # 0-58 s rest at speed 0 (only test 7_2), then walking warm-up
            pass
        seq = ([(0.0, 70)] * 4 if tid == '7_2' else []) + [(5.0, 90)] * 6 + [(6.0 + i, 100 + 5 * i) for i in range(10)] \
            + [(15.0, 170)] * 3 + [(5.0, 160 - 4 * i) for i in range(12)]
        for i, (sp, hr) in enumerate(seq):
            vo2 = '' if tid == '9_1' else str(1000 + 150 * i if sp > 5 else 900)
            hr_s = '' if i == 1 else str(hr)    # an empty HR cell, as in the real file
            rows.append(f'{t},{sp},{hr_s},{vo2},{vo2},30,40,{tid},{pid}')
            t += 10
            if i == 2:
                rows.append(f'{t - 10},{sp},{hr},{vo2},{vo2},30,40,{tid},{pid}')   # repeated time stamp
    measure = MEASURE_HEADER + '\r\n' + '\r\n'.join(rows)
    return subj.encode(), measure.encode()


def fake_fetch(files):
    def fetch(url):
        if url not in files:
            raise datasets.DatasetError('The dataset host has no such file.', 404)
        return files[url]
    return fetch


def treadmill_env(monkeypatch, real_manifest=False):
    subj, meas = treadmill_files()
    base = 'https://physionet.org/files/treadmill-exercise-cardioresp/1.0.1/'
    sums = TREADMILL_SHA256SUMS if real_manifest else (
        f'{hashlib.sha256(subj).hexdigest()} subject-info.csv\n{hashlib.sha256(meas).hexdigest()} test_measure.csv\n')
    monkeypatch.setattr(datasets, 'fetch', fake_fetch({base + 'SHA256SUMS.txt': sums.encode(),
                                                      base + 'subject-info.csv': subj, base + 'test_measure.csv': meas}))


def test_links_and_ids_resolve_to_connected_datasets():
    assert datasets.resolve('https://physionet.org/content/treadmill-exercise-cardioresp/1.0.1/').id == 'physionet-treadmill-cpet'
    assert datasets.resolve('https://doi.org/10.5281/zenodo.10841412').id == 'zenodo-10841412'
    assert datasets.resolve('https://zenodo.org/records/10841412').id == 'zenodo-10841412'
    assert datasets.resolve('https://wwwn.cdc.gov/nchs/nhanes/continuousnhanes/default.aspx?BeginYear=2017').id == 'cdc-nhanes-2017-2018'
    assert datasets.resolve('', 'physionet-nsr2db').id == 'physionet-nsr2db'
    with pytest.raises(datasets.DatasetError, match='No connector'):
        datasets.resolve('https://example.org/some-dataset')
    with pytest.raises(datasets.DatasetError, match='does not point'):
        datasets.resolve('https://zenodo.org/records/10841412', 'physionet-nsr2db')
    parts = {p: [d['id'] for d in datasets.for_part(p)] for p in ('hrv', 'vo2max', 'lactate', 'cardio_response', 'biomarkers')}
    # datasets with repeated sessions of one person come first (they can fill Baseline shelves)
    # atlas-synthetic-p05 also feeds P01 HRV: RR mornings of the SYNTHETIC recovery athletes (2026-12-05)
    assert parts == {'hrv': ['zenodo-21490601', 'physionet-nsr2db', 'atlas-synthetic-p05'], 'vo2max': ['physionet-treadmill-cpet'],
                     'lactate': ['zenodo-10841412', 'atlas-synthetic-p01'], 'cardio_response': ['physionet-treadmill-cpet'],
                     'biomarkers': ['physionet-mimic-iv-demo', 'cdc-nhanes-2017-2018', 'atlas-synthetic-p01']}


def test_fetch_refuses_hosts_outside_the_allowlist():
    with pytest.raises(datasets.DatasetError, match='allowlist'):
        datasets._fetch('https://example.org/data.zip')
    with pytest.raises(datasets.DatasetError, match='allowlist'):
        datasets._fetch('http://physionet.org/files/x')   # plain http


def test_physionet_follows_its_s3_redirect_and_nothing_else(monkeypatch):
    """Regression: open PhysioNet files answer 302 -> physionet-open.s3.amazonaws.com; the old connector read
    the empty 302 body as the file."""
    def handler(request):
        if request.url.host == 'physionet.org' and request.url.path.endswith('/RECORDS'):
            return httpx.Response(302, headers={'location': 'https://physionet-open.s3.amazonaws.com/nsr2db/1.0.0/RECORDS'})
        if request.url.host == 'physionet-open.s3.amazonaws.com':
            return httpx.Response(200, content=b'nsr001\n')
        if request.url.path.endswith('/evil'):
            return httpx.Response(302, headers={'location': 'https://example.org/evil'})
        return httpx.Response(404)
    real = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert physionet._fetch('https://physionet.org/files/nsr2db/1.0.0/RECORDS') == b'nsr001\n'
    with pytest.raises(physionet.ConnectorError, match='outside'):
        physionet._fetch('https://physionet.org/files/nsr2db/1.0.0/evil')


def test_treadmill_checksum_from_the_real_manifest_refuses_other_bytes(cache, monkeypatch):
    treadmill_env(monkeypatch, real_manifest=True)
    with pytest.raises(datasets.DatasetError, match='SHA256'):
        datasets.DATASETS['physionet-treadmill-cpet'].records('vo2max')
    assert not any(p.suffix == '.csv' for p in cache.rglob('*'))   # nothing unverified is kept


def test_treadmill_records_phases_and_conversion(cache, monkeypatch):
    treadmill_env(monkeypatch)
    ds = datasets.DATASETS['physionet-treadmill-cpet']
    recs = ds.records('vo2max')
    assert [r['id'] for r in recs] == ['7_1', '7_2']            # 9_1 has no VO2, participant 7 (2 tests) first
    assert [r['id'] for r in ds.records('cardio_response')] == ['7_1', '7_2', '9_1']
    assert recs[0]['participant'] == '7' and recs[0]['tests_of_participant'] == 2
    rows = [{'speed': s} for s in [0, 0, 5, 5, 6, 7, 15, 15, 5, 5]]
    assert ds.phases(rows) == ['rest', 'rest', 'warmup', 'warmup', 'exercise', 'exercise', 'exercise', 'exercise',
                               'recovery', 'recovery']
    got = ds.convert('vo2max', '7_2')
    text = got['files'][0][1].decode()
    assert '# body_mass_kg: 71' in text and 'rows_dropped_repeated_time: 1' in text and 'research use only' in text
    assert got['provenance']['research_only'] and got['provenance']['files'][1]['name'] == 'test_measure.csv'
    hr = ds.convert('cardio_response', '9_1')['files'][0][1].decode().splitlines()
    assert hr[-1].endswith(',recovery,5') and any(',warmup,' in ln for ln in hr)
    with pytest.raises(datasets.DatasetError):
        ds.convert('vo2max', '9_1')                                # no VO2 samples
    with pytest.raises(datasets.DatasetError):
        ds.convert('vo2max', '../../etc')


def trinity_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append([None, 'file', 'name', 'sport', 'event', 'gender', 'DOB', 'test_date'])
        ws.append([0, 'A537.xlsx', None, 'Cycling', 'Cycling', 'M ', None, None])
        b = io.BytesIO(); wb.save(b); zf.writestr('data/Data_Summary.xlsx', b.getvalue())
        wb = openpyxl.Workbook()
        s1 = wb.active
        for row in (['Name:'], ['Gender:', 'M '], ['Event:', 'Cycling'], ['Test:', 'Cycling'], ['Test Date:', pd.Timestamp('2006-01-11').to_pydatetime()]):
            s1.append(row)
        s2 = wb.create_sheet('Sheet2'); s2.append(['Actual Power', 'HR', 'VO2', 'Bla', 'SR/Cadence'])
        for p, h, v, la in A537:
            s2.append([p, h, v, la])
        s3 = wb.create_sheet('Sheet3')
        for row in (['Load @ Tlac', 232], ['Load @ 2mmol', 222], ['Bla @ Tlac', 2.2]):
            s3.append(row)
        b = io.BytesIO(); wb.save(b); zf.writestr('data/A537.xlsx', b.getvalue())
    return buf.getvalue()


def trinity_env(monkeypatch, real_md5=False):
    z = trinity_zip()
    entry = dict(ZENODO_FILE) if real_md5 else {**ZENODO_FILE, 'checksum': 'md5:' + hashlib.md5(z).hexdigest()}
    monkeypatch.setattr(datasets, 'fetch', fake_fetch({'https://zenodo.org/api/records/10841412': json.dumps({'files': [entry]}).encode(),
                                                      ZENODO_FILE['links']['self']: z}))


def test_trinity_md5_from_the_real_record_refuses_other_bytes(cache, monkeypatch):
    trinity_env(monkeypatch, real_md5=True)
    with pytest.raises(datasets.DatasetError, match='MD5'):
        datasets.DATASETS['zenodo-10841412'].records('lactate')


def test_trinity_test_converts_and_gives_the_known_thresholds(cache, monkeypatch, tmp_path):
    trinity_env(monkeypatch)
    ds = datasets.DATASETS['zenodo-10841412']
    assert [r['id'] for r in ds.records('lactate')] == ['A537']
    got = ds.convert('lactate', 'A537')
    name, data = got['files'][0]
    assert got['measurement_date'] == '2006-01-11' and '# published_load_at_2mmol: 222' in data.decode()
    (tmp_path / name).write_bytes(data)
    v = lactate.ADAPTER.analyze(tmp_path, [name], lactate.ADAPTER.clean_params({}))['sessions'][0]['values']
    assert v['lactate.at_2mmol_w'] == pytest.approx(200 + 40 * (2.0 - 1.6) / (2.5 - 1.6))   # 217.8 W (lab: 222 W, graphical)
    assert v['lactate.at_4mmol_w'] == pytest.approx(240 + 40 * (4.0 - 2.5) / (4.7 - 2.5))
    assert v['lactate.peak_mmol_l'] == 8.0


def nhanes_tables():
    idx = pd.Index([93705.0, 93706.0], name='SEQN')
    return {'FERTIN_J': pd.DataFrame({'LBXFER': [28.7, 284.0]}, index=idx),
            'HSCRP_J': pd.DataFrame({'LBXHSCRP': [0.11 / math.sqrt(2), 0.74], 'LBDHRPLC': [1.0, 0.0]}, index=idx),
            'CBC_J': pd.DataFrame({'LBXHGB': [11.9, 16.3]}, index=idx),
            'VID_J': pd.DataFrame({'LBXVIDMS': [89.9, 53.8], 'LBDVIDLC': [0.0, 0.0]}, index=idx),
            'BIOPRO_J': pd.DataFrame({'LBXSCK': [166.0, float('nan')]}, index=idx)}, []


def test_nhanes_conversion_censors_below_detection_and_runs_undated(cli, monkeypatch):
    monkeypatch.setattr(datasets.Nhanes1718, '_tables', lambda self: nhanes_tables())
    ds = datasets.DATASETS['cdc-nhanes-2017-2018']
    assert [r['id'] for r in ds.records('biomarkers')] == ['93705']       # 93706 lacks CK
    text = ds.convert('biomarkers', '93705')['files'][0][1].decode()
    assert ',hs-CRP,<0.11,mg/L,immunoturbidimetric,' in text and 'date_not_released' in text
    team = cli.post('/api/v3/teams', json={'name': 'T'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'NHANES SEQN 93705'}).json()['id']
    sid = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P01', 'module_id': 'biomarkers',
                                            'role': 'testing', 'protocol': 'p'}).json()['id']
    imp = cli.post('/api/v3/imports', json={'shelf_id': sid, 'provider': 'dataset', 'dataset': 'cdc-nhanes-2017-2018',
                                            'record': '93705'}).json()
    assert wait(cli, f'/api/v3/imports/{imp["id"]}')['status'] == 'ready'
    job = cli.post('/api/v3/jobs', json={'mode': 'single', 'target_id': sid, 'pipeline_id': 'P01', 'module_id': 'biomarkers',
                                         'params': {'protocol': 'p'}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}')
    assert j['status'] == 'completed', j
    ev = cli.get(f'/api/v3/reports/{j["report_ids"][0]}/evidence').json()['evidence']
    vals = {e['metric_id']: e['value'] for e in ev}
    assert vals['bio.ferritin.ng_ml.roche_cobas_e601_sandwich_immunoassay'] == 28.7
    assert vals.get('bio.hs_crp.mg_l.immunoturbidimetric') is None              # censored, never a number
    html = cli.get(f'/api/v3/reports/{j["report_ids"][0]}/html').text
    assert 'Public dataset.' in html and 'Public domain' in html and '&lt;0.11' in html


def test_research_only_dataset_needs_acknowledgement_and_is_marked_in_the_report(cli, monkeypatch, tmp_path):
    treadmill_env(monkeypatch)
    r = cli.get('/api/v3/datasets/physionet-treadmill-cpet/records', params={'module_id': 'vo2max'})
    assert r.status_code == 403 and 'research' in r.json()['detail'].lower()
    team = cli.post('/api/v3/teams', json={'name': 'T'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'Participant 7'}).json()['id']
    sid = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P01', 'module_id': 'vo2max',
                                            'role': 'testing', 'protocol': 'p'}).json()['id']
    body = {'shelf_id': sid, 'provider': 'dataset', 'dataset': 'physionet-treadmill-cpet', 'record': '7_2'}
    assert cli.post('/api/v3/imports', json=body).status_code == 403
    imp = cli.post('/api/v3/imports', json={**body, 'acknowledge_license': True}).json()
    done = wait(cli, f'/api/v3/imports/{imp["id"]}')
    assert done['status'] == 'ready', done
    job = cli.post('/api/v3/jobs', json={'mode': 'single', 'target_id': sid, 'pipeline_id': 'P01', 'module_id': 'vo2max',
                                         'params': {'protocol': 'p'}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}')
    assert j['status'] == 'completed', j
    html = cli.get(f'/api/v3/reports/{j["report_ids"][0]}/html').text
    assert 'RESEARCH USE ONLY' in html
    wrong = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P01', 'module_id': 'lactate',
                                              'role': 'testing', 'protocol': 'p'}).json()['id']
    assert cli.post('/api/v3/imports', json={**body, 'shelf_id': wrong, 'acknowledge_license': True}).status_code == 422
