"""Report folders (owner request 2026-12-05): Team -> Athlete -> pipeline type -> longitudinal report, with one
report per baseline file and one for the testing file filed below it; delete buttons for reports and teams."""
import json
import sqlite3
from uuid import uuid4

from backend.atlas import datasets

from test_atlas_api import cli, wait  # noqa: F401

DS = datasets.DATASETS['atlas-synthetic-p01']


def _series(cli, team, pid='SL02', part='lactate'):
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': f'Folder athlete {pid}'}).json()['id']
    res = cli.post('/api/v3/datasets/atlas-synthetic-p01/series', json={'athlete_id': ath, 'module_id': part, 'participant': pid}).json()
    for sh in res['shelves']:
        assert wait(cli, f'/api/v3/imports/{sh["import_id"]}')['status'] == 'ready'
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P01', 'module_id': part,
                                         'params': {'protocol': DS.protocols[part]}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}')
    assert j['status'] == 'completed', j
    return ath, j, res


def test_longitudinal_report_has_one_report_per_baseline_and_testing_file(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Folders'}).json()['id']
    ath, job, res = _series(cli, team)
    parent = job['report_ids'][0]
    child = job['result']['children'][0]
    assert child['file_report_errors'] == []
    n_base = res['baselines']
    assert len(child['file_report_ids']) == n_base + 1

    plain = cli.get('/api/v3/reports', params={'athlete_id': ath}).json()['reports']
    assert {r['report_id'] for r in plain if not r.get('reference')} == {parent}      # AI and references see one report
    full = cli.get('/api/v3/reports', params={'athlete_id': ath, 'include_files': True}).json()['reports']
    top = next(r for r in full if r['report_id'] == parent)
    assert top['group_role'] == 'longitudinal' and top['role'] == 'comparison' and top['parent_id'] is None
    files = [r for r in full if r['parent_id'] == parent]
    assert sorted(r['group_role'] for r in files) == ['baseline'] * n_base + ['testing']
    assert all(r['role'] == 'descriptive' for r in files)
    assert {r['title'].split(':')[0] for r in files} == {f'Baseline {i} of {n_base}' for i in range(1, n_base + 1)} | {'Testing file'}
    assert all(r['title'].endswith('(synthetic)') for r in files)
    for r in files:
        page = cli.get(r['html_url'])
        assert page.status_code == 200 and 'SYNTHETIC DATA' in page.text

    # re-running the comparison retires the old folder with the old longitudinal report
    again = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P01', 'module_id': 'lactate',
                                           'params': {'protocol': DS.protocols['lactate'], 'threshold_sd': 2.5}}).json()
    j2 = wait(cli, f'/api/v3/jobs/{again["id"]}')
    full = cli.get('/api/v3/reports', params={'athlete_id': ath, 'include_files': True}).json()['reports']
    assert {r['parent_id'] for r in full if r['parent_id']} == {j2['report_ids'][0]}
    assert len([r for r in full if r['parent_id']]) == n_base + 1


def test_delete_file_report_then_longitudinal_then_team(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Delete me'}).json()['id']
    ath, job, _ = _series(cli, team, 'SL03')
    parent = job['report_ids'][0]
    kids = job['result']['children'][0]['file_report_ids']

    out = cli.delete(f'/api/v3/reports/{kids[0]}').json()
    assert out['removed'] == [kids[0]]
    assert cli.get(f'/api/v3/reports/{kids[0]}').status_code == 404
    assert cli.get(f'/api/v3/reports/{parent}').status_code == 200          # the longitudinal report stays

    out = cli.delete(f'/api/v3/reports/{parent}').json()
    assert set(out['removed']) == {parent, *kids[1:]}
    assert cli.get('/api/v3/reports', params={'athlete_id': ath, 'include_files': True}).json()['reports'] == []
    shelves = cli.get('/api/v3/shelves', params={'athlete_id': ath}).json()['shelves']
    assert shelves                                                           # uploaded files are kept

    # the same comparison can be run again after its report was deleted
    rerun = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P01', 'module_id': 'lactate',
                                           'params': {'protocol': DS.protocols['lactate']}})
    assert rerun.json()['reused'] is False
    assert wait(cli, f'/api/v3/jobs/{rerun.json()["id"]}')['status'] == 'completed'

    out = cli.delete(f'/api/v3/teams/{team}').json()
    assert out['deleted'] and out['athletes'] == 1 and out['atlas_shelves'] == len(shelves)
    listing = cli.get('/api/v3/reports', params={'include_files': True}).json()
    assert team not in {t['id'] for t in listing['teams']} and ath not in {a['id'] for a in listing['athletes']}
    assert not [r for r in listing['reports'] if r['athlete_id'] == ath]
    assert cli.get('/api/v3/shelves', params={'athlete_id': ath}).json()['shelves'] == []
    assert cli.delete(f'/api/v3/teams/{team}').status_code == 404


def test_eeg_longitudinal_lists_its_file_reports_and_can_hide_one(cli):
    from backend import app as base
    team = cli.post('/api/v3/teams', json={'name': 'EEG folders'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'EEG athlete'}).json()['id']
    job_id = str(uuid4())
    result = {'mode': 'athlete', 'athlete_id': ath, 'team_id': team, 'task_type': 'oddball', 'entrypoint': 'athlete_report.html',
              'individual': [{'classification': 'baseline', 'result': {}, 'entrypoint': 'baseline/b1/report.html'},
                             {'classification': 'baseline', 'result': {}, 'entrypoint': 'baseline/b2/report.html'},
                             {'classification': 'testing', 'result': {}, 'entrypoint': 'test/report.html'}]}
    with base.LOCK, base.database() as db:
        db.execute('INSERT INTO jobs(id,mode,target_id,test_recording_id,created_at,updated_at,status,error,result,result_dir,team_id,athlete_id) '
                   'VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', (job_id, 'athlete', ath, None, base.now(), base.now(), 'completed', None,
                                                     json.dumps(result), job_id, team, ath))
    full = cli.get('/api/v3/reports', params={'athlete_id': ath, 'include_files': True}).json()['reports']
    parent = f'eeg-{job_id}'
    kids = [r for r in full if r['parent_id'] == parent]
    assert [r['report_id'] for r in kids] == [f'{parent}~b1', f'{parent}~b2', f'{parent}~t']
    assert kids[0]['html_url'] == f'/api/v2/artifacts/{job_id}/baseline/b1/report.html'
    assert [r['group_role'] for r in kids] == ['baseline', 'baseline', 'testing']
    assert cli.get(f'/api/v3/reports/{parent}~t').json()['title'].startswith('Testing file')
    assert not [r for r in cli.get('/api/v3/reports', params={'athlete_id': ath}).json()['reports'] if r['parent_id']]

    assert cli.delete(f'/api/v3/reports/{parent}~b2').json()['deleted']
    full = cli.get('/api/v3/reports', params={'athlete_id': ath, 'include_files': True}).json()['reports']
    assert [r['report_id'] for r in full if r['parent_id'] == parent] == [f'{parent}~b1', f'{parent}~t']

    assert cli.delete(f'/api/v3/reports/{parent}').json()['deleted']
    assert cli.get('/api/v3/reports', params={'athlete_id': ath, 'include_files': True}).json()['reports'] == []
