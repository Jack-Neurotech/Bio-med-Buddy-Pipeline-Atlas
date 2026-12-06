"""End-to-end Pipeline Atlas flow (spec section 19 acceptance), offline.

PhysioNet is replaced by a local manifest (RECORDS, ANNOTATORS, SHA256SUMS.txt) and synthetic
beat annotation files, so the connector's real manifest, allowlist and checksum code paths run.
"""
import hashlib
import importlib
import random
import sys
import time

import pytest
from fastapi.testclient import TestClient

from backend.atlas import physionet, wfdb_io

FS = 128


def annotation_file(seed, alternation_ms, n=420):
    rnd = random.Random(seed)
    samples, t = [], 0.0
    for i in range(n):
        rr = 800 + (alternation_ms if i % 2 else -alternation_ms) + rnd.gauss(0, 2)
        t += rr * FS / 1000
        samples.append(round(t))
    return wfdb_io.write_annotations([(s, 1) for s in samples]), samples[-1]


@pytest.fixture()
def fake_physionet(monkeypatch):
    files = {}
    for i, alt in enumerate([20, 23, 21, 22, 8], start=1):   # nsr001-004 normal variability, nsr005 much lower
        data, last = annotation_file(i, alt)
        files[f'nsr00{i}.ecg'] = data
        files[f'nsr00{i}.hea'] = f'nsr00{i} 2 {FS} {last + 50}\n# Age: 40  Sex: F\n'.encode()
    files['RECORDS'] = '\n'.join(f'nsr00{i}' for i in range(1, 6)).encode() + b'\n'
    files['ANNOTATORS'] = b'ecg\tbeat annotations\n'
    sums = {k: hashlib.sha256(v).hexdigest() for k, v in files.items() if k.endswith(('.ecg', '.hea'))}
    files['SHA256SUMS.txt'] = ''.join(f'{v} {k}\n' for k, v in sums.items()).encode()
    calls = []

    def fetch(url):
        calls.append(url)
        assert url.startswith('https://physionet.org/files/nsr2db/1.0.0/')
        name = url.rsplit('/', 1)[1]
        if name not in files:
            raise physionet.ConnectorError('PhysioNet has no such file in this dataset version.', 404)
        return files[name]
    monkeypatch.setattr(physionet, 'fetch', fetch)
    return files, calls


@pytest.fixture()
def cli(tmp_path, monkeypatch):
    monkeypatch.setenv('NEUROBUDDY_DATA_DIR', str(tmp_path / 'db'))
    monkeypatch.delenv('NEUROBUDDY_AI_API_URL', raising=False)
    monkeypatch.delenv('NEUROBUDDY_AI_PROVIDER', raising=False)
    sys.modules.pop('backend.app', None)
    app_module = importlib.import_module('backend.app')
    return TestClient(app_module.app)


def wait(cli, url, done=('ready', 'failed', 'completed', 'interrupted'), timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        body = cli.get(url).json()
        if body['status'] in done:
            return body
        time.sleep(0.05)
    raise AssertionError(f'timeout waiting for {url}: {body}')


def shelf(cli, athlete_id, role, label):
    r = cli.post('/api/v3/shelves', json={'athlete_id': athlete_id, 'pipeline_id': 'P01', 'module_id': 'hrv',
                                          'role': role, 'protocol': 'resting', 'label': label})
    assert r.status_code == 201, r.text
    return r.json()


def import_record(cli, shelf_id, record):
    r = cli.post('/api/v3/imports', json={'shelf_id': shelf_id, 'provider': 'physionet_nsr2db', 'dataset': 'nsr2db', 'record': record})
    assert r.status_code == 202, r.text
    return wait(cli, f'/api/v3/imports/{r.json()["id"]}')


def test_atlas_catalogue_lists_eleven_pipelines_and_eeg(cli):
    data = cli.get('/api/v3/pipelines').json()
    assert [p['id'] for p in data['pipelines']] == [f'P{i:02d}' for i in range(1, 12)]
    p02 = data['pipelines'][1]
    assert p02['modules'][0]['id'] == 'eeg' and p02['modules'][0]['status'] == 'existing'
    hrv = data['pipelines'][0]['modules'][0]
    assert hrv['status'] == 'implemented' and {'physionet_nsr2db', 'downloads_rr'} <= {p['id'] for p in hrv['providers']}
    assert cli.get('/api/v2/health').status_code == 200   # Neuro-Buddy v2 routes still served


def test_shared_identity_between_atlas_and_eeg_workspace(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Endurance'}).json()
    a1 = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'Alex'}).json()
    a2 = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'Alex'}).json()   # same name, different person
    assert a1['id'] != a2['id']
    eeg = cli.get('/api/v2/shelf-library').json()
    ids = {a['id'] for t in eeg['teams'] for a in t['athletes']}
    assert {a1['id'], a2['id']} <= ids
    v2 = cli.post(f'/api/v2/shelf-teams/{team["id"]}/athletes', json={'name': 'Bo'}).json()
    directory = cli.get('/api/v3/directory', params={'pipeline_id': 'P01', 'module_id': 'hrv'}).json()
    assert v2['id'] in {a['id'] for t in directory['teams'] for a in t['athletes']}


def test_hrv_end_to_end_reports_and_ai(cli, fake_physionet, monkeypatch):
    files, calls = fake_physionet
    listing = cli.get('/api/v3/providers/physionet/nsr2db/records').json()
    assert listing['records'][:2] == ['nsr001', 'nsr002'] and 'Attribution' in listing['license']
    assert cli.get('/api/v3/providers/physionet/nsr2db/records/nsr001').json()['header']['fs'] == FS
    assert cli.get('/api/v3/providers/physionet/notallowed/records').status_code == 404

    team = cli.post('/api/v3/teams', json={'name': 'Endurance Team'}).json()
    ath = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'Athlete 014'}).json()
    bases = [shelf(cli, ath['id'], 'baseline', f'Morning RR 0{i}') for i in (1, 2, 3, 4)]
    test = shelf(cli, ath['id'], 'testing', 'Morning RR 05')
    assert test['status'] == 'No data'

    # comparison is blocked before baselines exist
    check = cli.post('/api/v3/jobs/validate', json={'mode': 'athlete', 'target_id': ath['id'], 'pipeline_id': 'P01', 'module_id': 'hrv'}).json()
    assert not check['eligible'] and check['reasons']

    for s, rec in zip(bases + [test], ['nsr001', 'nsr002', 'nsr003', 'nsr004', 'nsr005']):
        imp = import_record(cli, s['id'], rec)
        assert imp['status'] == 'ready', imp
    shelves = cli.get('/api/v3/shelves', params={'athlete_id': ath['id']}).json()['shelves']
    assert all(s['status'] == 'Ready' for s in shelves)
    t = next(s for s in shelves if s['id'] == test['id'])
    assert t['provenance']['record'] == 'nsr005' and len(t['files']) == 2
    assert t['files'][0]['sha256'] == hashlib.sha256(files[t['files'][0]['name']]).hexdigest()

    # wrong drop target is explained, not converted
    wrong = cli.post('/api/v3/jobs/validate', json={'mode': 'single', 'target_id': test['id'], 'pipeline_id': 'P01', 'module_id': 'vo2max'}).json()
    assert not wrong['eligible']

    params = {'window_s': 0}
    single = cli.post('/api/v3/jobs', json={'mode': 'single', 'target_id': test['id'], 'pipeline_id': 'P01', 'module_id': 'hrv', 'params': params})
    assert single.status_code == 202, single.text
    job = wait(cli, f'/api/v3/jobs/{single.json()["id"]}')
    assert job['status'] == 'completed', job
    single_id = job['report_ids'][0]
    ev = cli.get(f'/api/v3/reports/{single_id}/evidence').json()
    assert ev['role'] == 'descriptive' and {r['flag'] for r in ev['evidence']} == {'descriptive'}
    page = cli.get(f'/api/v3/reports/{single_id}/html')
    assert page.status_code == 200 and 'sandbox' in page.headers['content-security-policy']
    for n in range(1, 9):
        assert f'<h2>{n}. ' in page.text
    assert 'Not established' in page.text

    comp = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath['id'], 'pipeline_id': 'P01', 'module_id': 'hrv', 'params': params})
    job = wait(cli, f'/api/v3/jobs/{comp.json()["id"]}')
    assert job['status'] == 'completed', job
    comp_id = job['report_ids'][0]
    ev = cli.get(f'/api/v3/reports/{comp_id}/evidence').json()
    rmssd = next(r for r in ev['evidence'] if r['metric_id'] == 'hrv.rmssd_ms')
    assert rmssd['baseline_n'] == 4 and rmssd['flag'] == 'below_personal_range' and rmssd['delta'] < 0
    assert ev['baselines'][0]['input_ids'] and test['id'] not in ev['baselines'][0]['input_ids']

    again = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath['id'], 'pipeline_id': 'P01', 'module_id': 'hrv', 'params': params})
    assert again.status_code == 200 and again.json()['reused'] is True

    index = cli.get('/api/v3/reports', params={'athlete_id': ath['id']}).json()['reports']
    assert {r['report_id'] for r in index} == {single_id, comp_id}
    own = [r for r in index if not r.get('reference')]
    assert len(own) == 2 and all((r['pipeline_id'], r['module_id']) == ('P01', 'hrv') for r in own)
    # P05 "HRV / RHR trends" shows the same P01 reports as references (same IDs, not recomputed)
    refs = [r for r in index if r.get('reference')]
    assert {(r['pipeline_id'], r['module_id']) for r in refs} == {('P05', 'hrv_trend')}
    assert {r['report_id'] for r in refs} == {single_id, comp_id}

    # AI preview: every pipeline section is present, the deviation is enumerated deterministically
    prev = cli.post('/api/v3/ai/preview', json={'items': [{'kind': 'athlete', 'id': ath['id']}]}).json()
    pkg = prev['packages'][0]
    assert [s['pipeline_id'] for s in pkg['sections']] == ['P01', 'P02', 'P03', 'P04', 'P05', 'P06', 'P07', 'P08', 'P09', 'P11', 'P10']
    p01 = pkg['sections'][0]
    assert any(r['metric_id'] == 'hrv.rmssd_ms' for r in p01['deviations'])
    assert 'P02' in pkg['missing_pipelines'] and pkg['evidence_hash']
    assert cli.post('/api/v3/ai/jobs', json={'items': [{'kind': 'athlete', 'id': ath['id']}]}).status_code == 503

    from backend import ai_analysis
    seen = {}

    def fake_call(payload):
        seen['payload'] = payload
        return {'analysis_markdown': f'## P01 Physiological\n- RMSSD is {rmssd["value"]:.1f} ms [{rmssd["evidence_id"]}]; also 999.9 ms.',
                'model': 'test-model', 'truncated': False}
    monkeypatch.setattr(ai_analysis, 'is_configured', lambda: True)
    monkeypatch.setattr(ai_analysis, 'call_api', fake_call)
    run = cli.post('/api/v3/ai/jobs', json={'items': [{'kind': 'athlete', 'id': ath['id']}]})
    assert run.status_code == 202, run.text
    done = wait(cli, f'/api/v3/ai/jobs/{run.json()["id"]}')
    child = done['result']['children'][0]
    assert done['status'] == 'completed' and child['numeric_warnings'] == ['999.9']
    assert 'evidence_package' in seen['payload'] and 'html' not in str(seen['payload'].keys())
    ai_report = cli.get(f'/api/v3/reports/{child["report_id"]}').json()
    assert ai_report['pipeline_id'] == 'P10'
    ai_html = cli.get(f'/api/v3/reports/{child["report_id"]}/html').text
    assert 'P03 Biomechanical' in ai_html and 'No reports in scope.' in ai_html and '999.9' in ai_html
    # the AI report is not fed back into AI input by default
    prev2 = cli.post('/api/v3/ai/preview', json={'items': [{'kind': 'athlete', 'id': ath['id']}]}).json()
    assert any(e['report_id'] == child['report_id'] for e in prev2['excluded'])


def test_checksum_mismatch_never_marks_ready(cli, fake_physionet):
    files, _ = fake_physionet
    files['nsr001.ecg'] = files['nsr001.ecg'] + b'\x00\x00'
    team = cli.post('/api/v3/teams', json={'name': 'T'}).json()
    ath = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'A'}).json()
    s = shelf(cli, ath['id'], 'baseline', 'B1')
    imp = import_record(cli, s['id'], 'nsr001')
    assert imp['status'] == 'failed' and 'SHA-256' in imp['error']
    got = cli.get('/api/v3/shelves', params={'athlete_id': ath['id']}).json()['shelves'][0]
    assert got['status'] == 'Failed' and got['files'] == []


def test_unlisted_record_and_path_traversal_refused(cli, fake_physionet):
    team = cli.post('/api/v3/teams', json={'name': 'T'}).json()
    ath = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'A'}).json()
    s = shelf(cli, ath['id'], 'baseline', 'B1')
    assert import_record(cli, s['id'], 'nsr999')['status'] == 'failed'
    assert cli.post('/api/v3/imports', json={'shelf_id': s['id'], 'provider': 'physionet_nsr2db', 'dataset': 'nsr2db',
                                             'record': '../../etc'}).status_code == 422
    with pytest.raises(physionet.ConnectorError):
        physionet._url('nsr2db', '../secret')


def test_downloads_upload_rr_csv_and_wrong_files(cli):
    team = cli.post('/api/v3/teams', json={'name': 'T'}).json()
    ath = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'A'}).json()
    s = shelf(cli, ath['id'], 'testing', 'T1')
    bad = cli.post(f'/api/v3/shelves/{s["id"]}/files', files=[('uploads', ('x.exe', b'MZ', 'application/octet-stream'))])
    assert bad.status_code == 400
    r = cli.post(f'/api/v3/shelves/{s["id"]}/files', files=[('uploads', ('nsr.hea', b'nsr 2 128 1000\n', 'text/plain'))])
    assert r.json()['shelf']['status'] == 'Needs files'
    csv_bytes = ('rr_ms\n' + '\n'.join(['800', '860'] * 200)).encode()
    s2 = shelf(cli, ath['id'], 'testing', 'T2')
    r = cli.post(f'/api/v3/shelves/{s2["id"]}/files', files=[('uploads', ('rr.csv', csv_bytes, 'text/csv'))])
    assert r.json()['shelf']['status'] == 'Ready'
    job = cli.post('/api/v3/jobs', json={'mode': 'single', 'target_id': s2['id'], 'pipeline_id': 'P01', 'module_id': 'hrv',
                                         'params': {'window_s': 0}}).json()
    done = wait(cli, f'/api/v3/jobs/{job["id"]}')
    ev = cli.get(f'/api/v3/reports/{done["report_ids"][0]}/evidence').json()
    vals = {r['metric_id']: r['value'] for r in ev['evidence']}
    assert vals['hrv.rmssd_ms'] == pytest.approx(60.0) and vals['hr.resting_bpm'] == pytest.approx(60000 / 830)


def test_team_mode_runs_athletes_independently(cli, fake_physionet):
    team = cli.post('/api/v3/teams', json={'name': 'Team'}).json()
    ready = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'Ready'}).json()
    cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'Missing data'})
    for rec, role in (('nsr001', 'baseline'), ('nsr002', 'baseline'), ('nsr003', 'baseline'), ('nsr005', 'testing')):
        s = shelf(cli, ready['id'], role, rec)
        assert import_record(cli, s['id'], rec)['status'] == 'ready'
    check = cli.post('/api/v3/jobs/validate', json={'mode': 'team', 'target_id': team['id'], 'pipeline_id': 'P01', 'module_id': 'hrv'}).json()
    assert check['eligible'] and len(check['plans']) == 1 and check['blocked'][0]['athlete_name'] == 'Missing data'
    job = cli.post('/api/v3/jobs', json={'mode': 'team', 'target_id': team['id'], 'pipeline_id': 'P01', 'module_id': 'hrv',
                                         'params': {'window_s': 0}}).json()
    done = wait(cli, f'/api/v3/jobs/{job["id"]}')
    assert done['status'] == 'completed' and len(done['report_ids']) == 1


def test_neurobuddy_eeg_reports_appear_under_p02(cli, tmp_path):
    """Neuro-Buddy is one pipeline: its EEG reports join the shared index without copying."""
    sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
    from test_coach_api import make_fif
    team = cli.post('/api/v3/teams', json={'name': 'Neural Team'}).json()
    ath = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'EEG Athlete'}).json()
    eeg = tmp_path / 'sub-001_task-rest_run-1_eeg.fif'
    make_fif(eeg)
    with eeg.open('rb') as fh:
        rec = cli.post(f'/api/v2/athletes/{ath["id"]}/recordings', data={'classification': 'testing'},
                       files=[('uploads', (eeg.name, fh, 'application/octet-stream'))]).json()
    job = cli.post('/api/v2/jobs', json={'mode': 'single', 'target_id': rec['id']}).json()['id']
    deadline = time.time() + 100
    while time.time() < deadline and cli.get('/api/v2/jobs/' + job).json()['status'] not in ('completed', 'failed'):
        time.sleep(.3)
    reports = cli.get('/api/v3/reports', params={'athlete_id': ath['id']}).json()['reports']
    assert len(reports) == 1
    r = reports[0]
    assert (r['pipeline_id'], r['module_id'], r['role'], r['report_id']) == ('P02', 'eeg', 'descriptive', f'eeg-{job}')
    page = cli.get(f'/api/v3/reports/{r["report_id"]}/html', follow_redirects=False)
    assert page.status_code == 307 and page.headers['location'] == f'/api/v2/artifacts/{job}/report.html'
    prev = cli.post('/api/v3/ai/preview', json={'items': [{'kind': 'athlete', 'id': ath['id']}]}).json()
    assert prev['packages'][0]['sections'][1]['reports'][0]['report_id'] == f'eeg-{job}'
