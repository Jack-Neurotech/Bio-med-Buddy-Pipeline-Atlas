"""P11 competition (owner 2026-12-06 00:35Z): sport and event results with an optional movement video."""
import numpy as np
import pytest

from backend.atlas import competition as comp, gait, registry
from backend.atlas.adapter_base import AdapterInputError

from test_atlas_api import cli, wait  # noqa: F401

AD = comp.ADAPTER


def test_typed_values():
    e = AD.clean({'date': '2026-05-01', 'sport': 'running', 'event': '5000 m', 'distance_m': 5000, 'time_s': 1080})
    v, _, _ = AD.values_for(e)
    assert v['comp.speed_ms'] == pytest.approx(5000 / 1080) and v['comp.pace_s_per_km'] == pytest.approx(216)
    e = AD.clean({'sport': 'weightlifting', 'event': 'Back squat', 'weight_kg': 120, 'reps': 5})
    v, _, _ = AD.values_for(e)
    assert v['comp.weight_kg'] == 120 and v['comp.e1rm_kg'] == pytest.approx(140) and v['comp.time_s'] is None
    with pytest.raises(AdapterInputError, match='sport'):
        AD.clean({'event': 'x', 'time_s': 10})
    with pytest.raises(AdapterInputError, match='Weight'):
        AD.clean({'sport': 'weightlifting', 'event': 'Bench press'})


def _cyclist(fps=60.0, secs=6.0, flex_min=30.0, flex_max=110.0):
    """Side-view cyclist (left side to camera): thigh swings, knee flexion goes between flex_min and flex_max."""
    t = np.arange(0, secs, 1 / fps)
    n = len(t)
    phase = 2 * np.pi * 1.5 * t
    flex = (flex_min + flex_max) / 2 + (flex_max - flex_min) / 2 * np.cos(phase)
    hip = np.column_stack([np.full(n, 400.0), np.full(n, 300.0)])
    thigh_ang = np.radians(60 + 25 * np.cos(phase))          # thigh from vertical, forward
    knee = hip + 180 * np.column_stack([np.sin(thigh_ang), np.cos(thigh_ang)])
    shank_ang = thigh_ang - np.radians(flex)                    # knee flexion = angle between thigh and shank lines
    ankle = knee + 180 * np.column_stack([np.sin(shank_ang), np.cos(shank_ang)])
    xy, vis = {}, {}
    pts = {'left_hip': hip, 'right_hip': hip + [5, 0], 'left_knee': knee, 'right_knee': knee + [5, 0], 'left_ankle': ankle,
           'right_ankle': ankle + [5, 0], 'left_shoulder': hip + [80, -250], 'right_shoulder': hip + [85, -250],
           'nose': hip + [140, -320], 'left_ear': hip + [110, -320], 'right_ear': hip + [112, -320]}
    for k in gait.LANDMARKS:
        xy[k] = pts.get(k, ankle + [20, 10]).astype(float).copy()
        vis[k] = np.full(n, 0.99 if not k.startswith('right') else 0.6)
    return {'t': t, 'fps': fps, 'xy': xy, 'vis': vis, 'form': 'test'}


def test_cycling_knee_angles_known_answer():
    vals, notes = comp.angles_from_track(_cyclist(), 'cycling')
    assert vals['vid.cyc_knee_bdc_deg'] == pytest.approx(30, abs=2) and vals['vid.cyc_knee_tdc_deg'] == pytest.approx(110, abs=2)
    assert 'left side' in notes[0]


def test_synthetic_series(cli):
    assert registry.pipeline_of('event') == 'P11'
    team = cli.post('/api/v3/teams', json={'name': 'P11 CO01'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'Synthetic CO01'}).json()['id']
    res = cli.post('/api/v3/datasets/atlas-synthetic-p11/series', json={'athlete_id': ath, 'module_id': 'event', 'participant': 'CO01'})
    assert res.status_code == 202, res.text
    for sh in res.json()['shelves']:
        assert wait(cli, f'/api/v3/imports/{sh["import_id"]}')['status'] == 'ready'
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P11', 'module_id': 'event',
                                         'params': {'protocol': 'running_5000_m'}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=120)
    assert j['status'] == 'completed', j
    ev = {e['metric_id']: e for e in cli.get(f'/api/v3/reports/{j["report_ids"][0]}/evidence').json()['evidence']}
    assert ev['comp.time_s']['value'] == 1041.0 and ev['comp.time_s']['flag'] == 'below_personal_range'


def test_swim_stroke_rate_known_answer_and_refusals():
    from backend.atlas import synthetic_p11 as sp
    tr = gait.parse_pose_csv(sp.multi_pose_csv('MS01swim', 5))
    vals, notes, info = comp.swim_stroke(tr)
    assert vals['vid.swim_stroke_rate_cpm'] == pytest.approx(53.5, abs=0.5)
    assert 0.35 <= info['coverage'] < 0.6          # the underwater half of the stroke is not tracked
    assert 'not measured' in notes[1]
    # arm never visible -> refused, never a number
    for k in ('left_wrist', 'right_wrist'):
        tr['vis'][k][:] = 0.1
    with pytest.raises(AdapterInputError, match='arm'):
        comp.swim_stroke(tr)


def test_one_athlete_four_sports_with_video(cli):
    team = cli.post('/api/v3/teams', json={'name': 'P11 MS01'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'Synthetic MS01'}).json()['id']
    expect = {'swimming_100_m_freestyle': ('vid.swim_stroke_rate_cpm', 'above_personal_range'),
              'cycling_20_km_time_trial': ('vid.cyc_knee_bdc_deg', 'below_personal_range'),
              'weightlifting_back_squat': ('vid.lift_knee_max_deg', 'below_personal_range'),
              'running_5000_m': ('comp.time_s', 'below_personal_range')}
    for part in ('MS01run', 'MS01swim', 'MS01cyc', 'MS01lift'):
        res = cli.post('/api/v3/datasets/atlas-synthetic-p11/series', json={'athlete_id': ath, 'module_id': 'event', 'participant': part})
        assert res.status_code == 202, res.text
        for sh in res.json()['shelves']:
            assert wait(cli, f'/api/v3/imports/{sh["import_id"]}')['status'] == 'ready'
    shelves = cli.get('/api/v3/shelves', params={'athlete_id': ath}).json()['shelves']
    assert {s['protocol'] for s in shelves} == set(expect) and len(shelves) == 20
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P11', 'module_id': 'event',
                                         'params': {}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=300)
    assert j['status'] == 'completed', j
    assert len(j['report_ids']) == 4                     # one comparison per sport and event, each with its own baselines
    by_report = [{e['metric_id']: e for e in cli.get(f'/api/v3/reports/{rid}/evidence').json()['evidence']} for rid in j['report_ids']]
    for proto, (metric, flag) in expect.items():
        rows = [ev for ev in by_report if metric in ev and (metric != 'comp.time_s' or 'vid.run_cadence_spm' in ev)]
        assert len(rows) == 1, proto
        assert rows[0][metric]['flag'] == flag, (proto, rows[0][metric])
    swim = next(ev for ev in by_report if 'vid.swim_stroke_rate_cpm' in ev)
    assert swim['comp.time_s']['flag'].startswith('within')   # same time, more strokes: shorter strokes
    # The AI analysis keeps the current report of EVERY sport (one per protocol), not only the newest one.
    pkg = cli.post('/api/v3/ai/preview', json={'items': [{'kind': 'athlete', 'id': ath}]}).json()
    p11 = next(s for s in pkg['packages'][0]['sections'] if s['pipeline_id'] == 'P11')
    assert {r['report_id'] for r in p11['reports']} == set(j['report_ids'])
