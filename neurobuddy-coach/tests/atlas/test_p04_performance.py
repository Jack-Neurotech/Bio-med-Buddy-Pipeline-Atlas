"""P04 Endurance and performance (owner request 2026-12-05): strength, sprints, endurance.

Known answers: Epley / Brzycki by hand; the Samozino sprint model recovers vmax and tau from split times generated
with known values, and without air drag F0 = vmax / tau, V0 = vmax, Pmax = F0 V0 / 4 exactly; oxygen cost and
Riegel by hand. End to end: the labelled SYNTHETIC athletes (atlas-synthetic-p04) build baselines and flag the
designed test changes.
"""
import json

import pytest

from backend.atlas import datasets, endurance, sprint, strength, synthetic_p04
from backend.atlas.adapter_base import AdapterInputError

from test_atlas_api import cli, wait  # noqa: F401

SYN = datasets.DATASETS['atlas-synthetic-p04']


# ------------------------------------------------------------------ strength
def test_e1rm_known_answers():
    assert strength.epley(100, 5) == pytest.approx(116.6667, abs=1e-3)
    assert strength.brzycki(100, 5) == pytest.approx(112.5)
    assert strength.epley(140, 1) == 140 and strength.brzycki(140, 1) == 140      # a single is the 1RM
    s = strength.session_from({'exercise': 'back_squat', 'bodyweight_kg': 80,
                               'sets': [{'load_kg': 100, 'reps': 5}, {'load_kg': 110, 'reps': 3, 'rpe': 9}]})
    v = s['values']
    # set 2: 3 reps + 1 in reserve (RPE 9) = 4 possible -> Epley 110 x (1 + 4/30), Brzycki 110 x 36 / 33
    assert v['strength.e1rm_epley_kg'] == pytest.approx(124.667, abs=1e-3)
    assert v['strength.e1rm_brzycki_kg'] == pytest.approx(120.0)
    assert v['strength.e1rm_rel_bm'] == pytest.approx(124.667 / 80, abs=1e-4)
    assert v['strength.top_set_kg'] == 110 and v['strength.volume_load_kg'] == 830 and v['strength.total_reps'] == 8


def test_strength_rules():
    high = strength.session_from({'exercise': 'bench_press', 'sets': [{'load_kg': 50, 'reps': 15}]})
    assert high['values']['strength.e1rm_epley_kg'] is None and high['values']['strength.top_set_kg'] == 50   # weight still compared
    oly = strength.session_from({'exercise': 'power_clean', 'sets': [{'load_kg': 80, 'reps': 3}]})
    assert oly['values']['strength.e1rm_epley_kg'] is None and oly['values']['strength.top_set_kg'] == 80
    pu = strength.session_from({'exercise': 'pull_up', 'bodyweight_kg': 75, 'sets': [{'load_kg': 20, 'reps': 4, 'rpe': 10}]})
    assert pu['values']['strength.top_set_kg'] == 20   # weight lifted = the added weight entered
    assert pu['values']['strength.e1rm_epley_kg'] == pytest.approx(95 * (1 + 4 / 30))
    dip = strength.session_from({'exercise': 'dip', 'sets': [{'load_kg': 10, 'reps': 5}]})   # no body mass: added load only
    assert dip['values']['strength.top_set_kg'] == 10 and dip['values']['strength.e1rm_epley_kg'] is None
    with pytest.raises(AdapterInputError, match='Unknown exercise'):
        strength.session_from({'exercise': 'curl of doom', 'sets': [{'load_kg': 10, 'reps': 5}]})
    with pytest.raises(AdapterInputError, match='RPE'):
        strength.session_from({'exercise': 'deadlift', 'sets': [{'load_kg': 100, 'reps': 5, 'rpe': 4}]})


def test_strength_form_is_exercise_plus_weight():
    """Owner (2026-12-05 18:48Z): strength = exercise dropdown + weight; no CSV, no extra form."""
    w = strength.session_from({'exercise': 'back_squat', 'weight_kg': 120})
    assert w['values']['strength.top_set_kg'] == 120 and w['values']['strength.e1rm_epley_kg'] is None
    assert w['quality'] == 'valid' and any('Only the weight was entered' in n for n in w['notes'])
    r = strength.session_from({'exercise': 'back_squat', 'weight_kg': 100, 'reps': 5})   # optional reps -> e1RM
    assert r['values']['strength.e1rm_epley_kg'] == pytest.approx(116.6667, abs=1e-3)
    with pytest.raises(AdapterInputError, match='Weight'):
        strength.session_from({'exercise': 'back_squat', 'weight_kg': None})


def test_p04_takes_no_csv_data_files(tmp_path):
    (tmp_path / 'log.csv').write_text('date,exercise,set,load_kg,reps\n2026-11-01,back_squat,1,100,5\n')
    with pytest.raises(AdapterInputError, match='no CSV data files'):
        strength.ADAPTER.analyze(tmp_path, ['log.csv'], strength.ADAPTER.clean_params({}))


def test_sprint_and_endurance_need_the_video(tmp_path):
    (tmp_path / 'e.json').write_text(json.dumps({'atlas_entry': 'p04.endurance/1', 'distance_m': 5000, 'duration_s': 1500}))
    assert endurance.ADAPTER.describe_inputs(['e.json'])['ready'] is False
    with pytest.raises(AdapterInputError, match='has no video'):
        endurance.ADAPTER.analyze(tmp_path, ['e.json'], endurance.ADAPTER.clean_params({}))
    (tmp_path / 's.json').write_text(json.dumps({'atlas_entry': 'p04.sprint/1', 'distance_m': 30, 'time_s': 4.5}))
    assert 'the video of the athlete running (side view)' in sprint.ADAPTER.describe_inputs(['s.json'])['missing']
    with pytest.raises(AdapterInputError, match='has no video'):
        sprint.ADAPTER.analyze(tmp_path, ['s.json'], sprint.ADAPTER.clean_params({}))


# ------------------------------------------------------------------ sprint
def _pts(vmax, tau, dists=(5, 10, 20, 30)):
    from scipy.optimize import brentq
    return [(d, brentq(lambda t: float(sprint.position(t, vmax, tau)) - d, 1e-6, 30)) for d in dists]


def test_sprint_model_recovers_known_profile():
    m = sprint.fit_profile(_pts(9.0, 1.2))
    assert m['vmax'] == pytest.approx(9.0, abs=1e-4) and m['tau'] == pytest.approx(1.2, abs=1e-4)
    assert m['f0'] == pytest.approx(7.5, abs=1e-4)                   # no drag: FH/m = a, linear in v, F0 = vmax / tau
    assert m['v0'] == pytest.approx(9.0, abs=1e-4)
    assert m['pmax'] == pytest.approx(7.5 * 9.0 / 4, abs=1e-3)
    a = 7.5 * pytest.importorskip('numpy').exp(-0.4 / 1.2)          # first modelled instant after 0.3 s
    assert m['rfmax'] == pytest.approx(100 * a / (a ** 2 + 9.81 ** 2) ** 0.5, abs=1e-6)
    assert m['drf'] < 0
    d = sprint.fit_profile(_pts(9.0, 1.2), mass=75, height=1.8)
    assert d['drag'] and d['v0'] > 9.0 and d['pmax'] > m['pmax']     # drag adds force at speed
    # air drag constant: rho 1.293 x 273/293 at 20 C, Af = 0.266 x 0.2025 x 1.8^0.725 x 75^0.425, Cd 0.9
    k = 0.5 * 1.293 * 273 / 293 * 0.266 * 0.2025 * 1.8 ** 0.725 * 75 ** 0.425 * 0.9
    assert sprint.air_k(75, 1.8) == pytest.approx(k)


def test_sprint_entry_rules():
    e = sprint.clean_entry({'distance_m': 30, 'time_s': 4.5, 'start': 'flying', 'timing': 'gates',
                            'splits': [{'distance_m': 10, 'time_s': 2.0}, {'distance_m': 20, 'time_s': 3.3}]})
    r = sprint.analyse_entry(e)
    assert r['values']['sprint.vmax_m_s'] is None and any('Flying start' in n for n in r['notes'])
    assert r['values']['sprint.avg_speed_m_s'] == pytest.approx(30 / 4.5)
    with pytest.raises(AdapterInputError, match='increase'):
        sprint.clean_entry({'distance_m': 30, 'time_s': 4.5, 'splits': [{'distance_m': 10, 'time_s': 2.5}, {'distance_m': 20, 'time_s': 2.4}]})
    with pytest.raises(AdapterInputError, match='world record'):
        sprint.clean_entry({'distance_m': 100, 'time_s': 7.0})
    hand = sprint.analyse_entry(sprint.clean_entry({'distance_m': 30, 'time_s': 4.5, 'timing': 'stopwatch'}))
    assert hand['quality'] == 'limited'


# ------------------------------------------------------------------ endurance
def test_endurance_known_answers():
    e = endurance.clean_entry({'distance_m': 4000, 'duration_s': 1200, 'avg_hr_bpm': 150, 'effort': 'steady',
                               'surface': 'treadmill', 'steady_vo2_ml_kg_min': 40.0, 'rer': 0.9})
    v = endurance.analyse_entry(e)['values']
    assert v['endurance.speed_kmh'] == pytest.approx(12.0) and v['endurance.pace_s_km'] == pytest.approx(300.0)
    assert v['endurance.m_per_beat'] == pytest.approx(200 / 150)                # 200 m/min / 150 bpm
    assert v['endurance.o2_cost_ml_kg_km'] == pytest.approx(200.0)              # 40 / 200 m/min x 1000
    assert v['endurance.riegel_10k_s'] is None                                  # not a race effort
    race = endurance.analyse_entry(endurance.clean_entry({'distance_m': 5000, 'duration_s': 1200, 'effort': 'race'}))
    assert race['values']['endurance.riegel_10k_s'] == pytest.approx(1200 * 2 ** 1.06)
    assert race['values']['endurance.m_per_beat'] is None
    hot = endurance.analyse_entry(endurance.clean_entry({'distance_m': 4000, 'duration_s': 1200, 'steady_vo2_ml_kg_min': 40,
                                                         'rer': 1.05}))
    assert hot['values']['endurance.o2_cost_ml_kg_km'] is None                  # RER >= 1: no steady state
    with pytest.raises(AdapterInputError, match='outside 3-30 km/h'):
        endurance.clean_entry({'distance_m': 1000, 'duration_s': 3600})


def test_entry_must_match_its_part(tmp_path):
    (tmp_path / 'e.json').write_text(json.dumps({'atlas_entry': 'p04.sprint/1', 'distance_m': 30, 'time_s': 4.5}))
    with pytest.raises(AdapterInputError, match='not a strength entry'):
        strength.ADAPTER.analyze(tmp_path, ['e.json'], strength.ADAPTER.clean_params({}))


# ------------------------------------------------------------------ end to end through the API
def _series(cli, part, pid):
    team = cli.post('/api/v3/teams', json={'name': f'P04 {pid}'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': f'Athlete {pid}'}).json()['id']
    res = cli.post('/api/v3/datasets/atlas-synthetic-p04/series', json={'athlete_id': ath, 'module_id': part, 'participant': pid})
    assert res.status_code == 202, res.text
    res = res.json()
    for sh in res['shelves']:
        got = wait(cli, f'/api/v3/imports/{sh["import_id"]}')
        assert got['status'] == 'ready', got
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P04', 'module_id': part,
                                         'params': {'protocol': res['protocol']}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=180)
    assert j['status'] == 'completed', j
    rid = j['report_ids'][0]
    ev = {e['metric_id']: e for e in cli.get(f'/api/v3/reports/{rid}/evidence').json()['evidence']}
    return ath, rid, ev, cli.get(f'/api/v3/reports/{rid}/html').text


def test_p04_registry_and_catalogue(cli):
    p = next(x for x in cli.get('/api/v3/pipelines').json()['pipelines'] if x['id'] == 'P04')
    assert p['name'] == 'Endurance and performance'
    mods = {m['id']: m for m in p['modules']}
    assert [m['id'] for m in p['modules']][:3] == ['strength', 'sprint', 'endurance']
    assert all(mods[k]['status'] == 'implemented' for k in ('strength', 'sprint', 'endurance'))
    assert mods['strength']['adapter']['entry_form'] == 'strength'
    assert any(e['id'] == 'back_squat' for e in mods['strength']['adapter']['entry_options']['exercises'])


def test_synthetic_strength_series_flags_heavier_squat(cli):
    _, rid, ev, html = _series(cli, 'strength', 'ST01')
    w = ev['strength.top_set_kg']
    assert w['value'] == 135 and w['baseline_n'] == 4 and w['flag'] == 'above_personal_range'
    assert 'SYNTHETIC DATA.' in html and 'Weight lifted' in html and 'back_squat (Back squat)' in html


def test_synthetic_sprint_series_with_video(cli):
    _, rid, ev, html = _series(cli, 'sprint', 'SP03')
    assert ev['sprint.vmax_m_s']['baseline_n'] == 4 and ev['sprint.vmax_m_s']['flag'] == 'below_personal_range'
    assert ev['sprint.step_freq_hz']['value'] == pytest.approx(255 / 60, abs=0.15)      # 120 fps pose CSV
    assert ev['sprint.contact_time_ms']['value'] is not None
    assert 'Running economy and sprints' in html and 'SYNTHETIC DATA.' in html


def test_synthetic_endurance_series_economy_and_proxy(cli):
    _, rid, ev, html = _series(cli, 'endurance', 'EN03')                     # treadmill with gas analyser
    o2 = ev['endurance.o2_cost_ml_kg_km']
    assert o2['value'] == pytest.approx(43.4 / 200 * 1000) and o2['flag'] == 'above_personal_range'
    assert ev['endurance.m_per_beat']['kind'] == 'proxy'
    assert 'Running economy.</strong> Measured' in html
    _, rid, ev, html = _series(cli, 'endurance', 'EN01')
    assert ev['endurance.o2_cost_ml_kg_km']['value'] is None if 'endurance.o2_cost_ml_kg_km' in ev else True
    assert ev['endurance.cadence_spm']['value'] == pytest.approx(176, abs=3)
    assert 'Not measured: running economy' in html and 'heart-rate PROXY' in html


def test_strength_record_carries_exercise_as_protocol():
    recs = SYN.records('strength')
    assert {r['protocol'] for r in recs} == {'back_squat', 'bench_press', 'pull_up'}
    got = SYN.convert('sprint', 'SP01-S1')
    names = [n for n, _ in got['files']]
    assert names == ['synthetic_SP01-S1_entry.json', 'synthetic_SP01-S1_pose.csv']
    entry = json.loads(got['files'][0][1])
    assert entry['synthetic'] is True and entry['splits'][0]['distance_m'] == 5
    assert synthetic_p04.NOTE.startswith('Generated by Atlas')


def test_one_comparison_per_exercise_for_one_athlete(cli):
    team = cli.post('/api/v3/teams', json={'name': 'P04 two lifts'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'Two lifts'}).json()['id']
    for pid in ('ST01', 'ST02'):                          # back squat + bench press series in ONE athlete
        res = cli.post('/api/v3/datasets/atlas-synthetic-p04/series',
                       json={'athlete_id': ath, 'module_id': 'strength', 'participant': pid}).json()
        for sh in res['shelves']:
            assert wait(cli, f'/api/v3/imports/{sh["import_id"]}')['status'] == 'ready'
    v = cli.post('/api/v3/jobs/validate', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P04', 'module_id': 'strength',
                                                'params': {}}).json()
    assert v['eligible'] and sorted(p['protocol'] for p in v['plans']) == ['back_squat', 'bench_press']
    assert all(len(p['baseline_shelf_ids']) == 4 for p in v['plans'])
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P04', 'module_id': 'strength',
                                         'params': {}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=120)
    assert j['status'] == 'completed' and len(j['report_ids']) == 2
    titles = sorted(r['title'] for r in cli.get('/api/v3/reports', params={'athlete_id': ath}).json()['reports'])
    assert any('Back squat' in t for t in titles) and any('Bench press' in t for t in titles)
    html = cli.get(f'/api/v3/reports/{j["report_ids"][0]}/html').text
    assert ('bench_press (Bench press)' in html) != ('back_squat (Back squat)' in html)   # each report names its own lift


def test_entry_form_upload_roundtrip(cli):
    """What the UI form does: create a shelf with the exercise as protocol, upload the JSON entry."""
    team = cli.post('/api/v3/teams', json={'name': 'P04 form'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'Form user'}).json()['id']
    shelf = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P04', 'module_id': 'strength', 'role': 'baseline',
                                              'protocol': 'deadlift', 'label': 'Deadlift 2026-12-01', 'measurement_date': '2026-12-01'}).json()
    entry = {'atlas_entry': 'p04.strength/1', 'date': '2026-12-01', 'exercise': 'deadlift', 'weight_kg': 150, 'reps': None,
             'synthetic': False}
    r = cli.post(f'/api/v3/shelves/{shelf["id"]}/files', files=[('uploads', ('strength_entry_20261201.json', json.dumps(entry), 'application/json'))])
    assert r.status_code == 201, r.text
    assert r.json()['shelf']['status'] == 'Ready'
    r = cli.post(f'/api/v3/shelves/{shelf["id"]}/files', files=[('uploads', ('second.json', json.dumps(entry), 'application/json'))])
    assert r.status_code == 422 and 'One session per shelf' in r.text              # one session per shelf
    other = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P04', 'module_id': 'strength', 'role': 'baseline',
                                              'protocol': 'deadlift'}).json()
    bad = {**entry, 'reps': 0}
    r = cli.post(f'/api/v3/shelves/{other["id"]}/files', files=[('uploads', ('strength_entry_x.json', json.dumps(bad), 'application/json'))])
    assert r.status_code == 422 and 'Repetitions' in r.text


def test_low_fps_or_failed_video_keeps_typed_values_comparable():
    """Owner check 2026-12-05 (beach jog at 31 fps): a phone video at 30 fps must not stop distance/time comparison."""
    e = endurance.clean_entry({'distance_m': 10000, 'duration_s': 2900, 'effort': 'steady', 'surface': 'road'})
    r = endurance.analyse_entry(e)
    notes = []
    video = {'ok': True, 'tracking_ok': True, 'quality': 'limited', 'fps': 31.0, 'meta': {}, 'notes': ['Video at 31 frames/s: ...'],
             'values': {'gait.cadence_spm.pose2d': 168.0, 'gait.contact_time_ms.pose2d': None}}
    assert endurance.ADAPTER._video_values(video, e, r, notes) == 'valid'
    assert r['values']['endurance.cadence_spm'] == 168.0 and r['values']['endurance.contact_time_ms'] is None
    bad = {'ok': True, 'tracking_ok': False, 'quality': 'limited', 'fps': 30.0, 'meta': {}, 'notes': ['Implausible values'],
           'values': {'gait.cadence_spm.pose2d': 300.0}}
    r2 = endurance.analyse_entry(e)
    assert endurance.ADAPTER._video_values(bad, e, r2, notes) == 'valid' and r2['values']['endurance.cadence_spm'] is None
    s = sprint.clean_entry({'distance_m': 30, 'time_s': 4.3})
    rs = sprint.analyse_entry(s)
    assert sprint.ADAPTER._video_values({'ok': True, 'tracking_ok': True, 'fps': 31.0, 'values': {}, 'notes': []}, s, rs) == 'valid'
    assert rs['values']['sprint.step_freq_hz'] is None
