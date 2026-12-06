"""P05 Recovery and readiness (owner request 2026-12-05): typed sleep, wellness and morning heart check.

Known answers by hand; end to end the labelled SYNTHETIC athletes (atlas-synthetic-p05) build 6-morning baselines
and flag the designed test mornings (RC01 worse, RC02 stable, RC03 better)."""
import json
import math

import pytest

from backend.atlas import datasets, recovery, registry
from backend.atlas.adapter_base import AdapterInputError

from test_atlas_api import cli, wait  # noqa: F401


def test_sleep_known_answers():
    a = recovery.SLEEP
    e = a.clean({'bedtime': '23:00', 'wake_time': '07:00', 'sleep_h': 7.2, 'latency_min': 15, 'awakenings': 1, 'quality': 4})
    v, notes, q = a.values_for(e)
    assert v['sleep.time_in_bed_h'] == 8.0 and v['sleep.total_sleep_h'] == 7.2
    assert v['sleep.efficiency_pct'] == pytest.approx(90.0)                       # 7.2 / 8 x 100
    assert v['sleep.midpoint_h'] == pytest.approx(3.0)                            # 23:00 + 4 h = 03:00
    early = a.values_for(a.clean({'bedtime': '21:00', 'wake_time': '02:00'}))[0]
    assert early['sleep.midpoint_h'] == pytest.approx(-0.5) and early['sleep.efficiency_pct'] is None
    with pytest.raises(AdapterInputError, match='more than the time in bed'):
        a.clean({'bedtime': '23:00', 'wake_time': '06:00', 'sleep_h': 8})
    with pytest.raises(AdapterInputError, match='clock time'):
        a.clean({'bedtime': '25:00', 'wake_time': '06:00'})
    with pytest.raises(AdapterInputError, match='1-16 h'):
        a.clean({'bedtime': '23:00', 'wake_time': '23:30'})


def test_wellness_and_heart_known_answers():
    v, notes, _ = recovery.WELLNESS.values_for(recovery.WELLNESS.clean(
        {'fatigue': 4, 'sleep_quality': 3, 'soreness': 2, 'stress': 5, 'mood': 4}))
    assert v['wellness.total'] == 18 and v['wellness.soreness'] == 2 and 'muscle soreness' in notes[0]
    with pytest.raises(AdapterInputError, match='Mood'):
        recovery.WELLNESS.clean({'fatigue': 4, 'sleep_quality': 3, 'soreness': 2, 'stress': 5, 'mood': 6})
    h, notes, _ = recovery.MORNING_HEART.values_for(recovery.MORNING_HEART.clean({'resting_hr_bpm': 50, 'rmssd_ms': 90}))
    assert h['heart.ln_rmssd'] == pytest.approx(math.log(90)) and h['heart.resting_hr_bpm'] == 50
    only = recovery.MORNING_HEART.values_for(recovery.MORNING_HEART.clean({'resting_hr_bpm': 50}))
    assert only[0]['heart.ln_rmssd'] is None and 'No RMSSD' in only[1][0]


def test_p05_registry(cli):
    p = next(x for x in cli.get('/api/v3/pipelines').json()['pipelines'] if x['id'] == 'P05')
    mods = {m['id']: m for m in p['modules']}
    assert p['name'] == 'Recovery and readiness'
    assert all(mods[k]['status'] == 'implemented' and mods[k]['adapter']['entry_form'] == k
               for k in ('sleep', 'wellness', 'soreness', 'perceived_recovery', 'morning_hr'))
    assert mods['readiness']['status'] == 'planned' and registry.pipeline_of('morning_hr') == 'P05'


def _series(cli, part, pid):
    team = cli.post('/api/v3/teams', json={'name': f'P05 {pid} {part}'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': f'Athlete {pid}'}).json()['id']
    res = cli.post('/api/v3/datasets/atlas-synthetic-p05/series', json={'athlete_id': ath, 'module_id': part, 'participant': pid})
    assert res.status_code == 202, res.text
    for sh in res.json()['shelves']:
        assert wait(cli, f'/api/v3/imports/{sh["import_id"]}')['status'] == 'ready'
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P05', 'module_id': part, 'params': {}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=120)
    assert j['status'] == 'completed', j
    rid = j['report_ids'][0]
    ev = {e['metric_id']: e for e in cli.get(f'/api/v3/reports/{rid}/evidence').json()['evidence']}
    return ev, cli.get(f'/api/v3/reports/{rid}/html').text


@pytest.mark.parametrize('part,metric,flag', [('sleep', 'sleep.total_sleep_h', 'below_personal_range'),
                                              ('wellness', 'wellness.total', 'below_personal_range'),
                                              ('soreness', 'soreness.overall', 'above_personal_range'),
                                              ('perceived_recovery', 'recovery.prs', 'below_personal_range'),
                                              ('morning_hr', 'heart.resting_hr_bpm', 'above_personal_range')])
def test_synthetic_rc01_test_morning_is_flagged(cli, part, metric, flag):
    ev, html = _series(cli, part, 'RC01')
    assert ev[metric]['baseline_n'] == 6 and ev[metric]['flag'] == flag
    assert 'SYNTHETIC DATA.' in html and 'Readiness.' in html and 'not a medical assessment' in html
    # owner (2026-12-05): a trend graph with the z score for every stat of the part
    part_metrics = next(a for a in recovery.ADAPTERS if a.module_id == part).metrics
    graphed = [m for m in part_metrics if ev.get(m.metric_id, {}).get('baseline_n', 0) >= 2]
    assert graphed and html.count('baseline sessions and test') >= len(graphed)
    assert f'Test z score: {ev[metric]["z"]:+.2f}' in html


def test_synthetic_rc02_stable(cli):
    ev, _ = _series(cli, 'morning_hr', 'RC02')
    assert ev['heart.resting_hr_bpm']['flag'].startswith('within_range')


def test_p05_entry_form_roundtrip(cli):
    team = cli.post('/api/v3/teams', json={'name': 'P05 form'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'Form user'}).json()['id']
    sh = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P05', 'module_id': 'wellness', 'role': 'baseline',
                                           'protocol': 'mclean_5item'}).json()
    entry = {'atlas_entry': 'p05.wellness/1', 'date': '2026-12-05', 'fatigue': 4, 'sleep_quality': 4, 'soreness': 3, 'stress': 4,
             'mood': 5, 'synthetic': False}
    r = cli.post(f'/api/v3/shelves/{sh["id"]}/files', files=[('uploads', ('wellness_entry.json', json.dumps(entry), 'application/json'))])
    assert r.status_code == 201 and r.json()['shelf']['status'] == 'Ready'
    sh2 = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P05', 'module_id': 'sleep', 'role': 'baseline',
                                            'protocol': 'night_home'}).json()
    r = cli.post(f'/api/v3/shelves/{sh2["id"]}/files', files=[('uploads', ('x.json', json.dumps(entry), 'application/json'))])
    assert r.status_code == 422 and 'not a sleep entry' in r.text


def test_synthetic_dataset_records():
    d = datasets.DATASETS['atlas-synthetic-p05']
    assert len(d.records('wellness')) == 21 and d.records('wellness')[0]['protocol'] == 'mclean_5item'
    got = json.loads(d.convert('sleep', 'RC03-S7')['files'][0][1])
    assert got['synthetic'] is True and got['sleep_h'] == 8.5


def test_soreness_and_recovery_known_answers():
    v, notes, _ = recovery.SORENESS.values_for(recovery.SORENESS.clean({'overall': 6, 'lower_body': 8}))
    assert v == {'soreness.overall': 6.0, 'soreness.lower_body': 8.0, 'soreness.upper_body': None} and not notes
    with pytest.raises(AdapterInputError, match='Overall muscle soreness'):
        recovery.SORENESS.clean({'lower_body': 3})
    with pytest.raises(AdapterInputError, match='between 0 and 10'):
        recovery.SORENESS.clean({'overall': 11})
    with pytest.raises(AdapterInputError, match='whole number'):
        recovery.SORENESS.clean({'overall': 2.5})
    r, notes, _ = recovery.RECOVERY.values_for(recovery.RECOVERY.clean({'prs': 2}))
    assert r == {'recovery.prs': 2.0} and '0-2 band' in notes[0]
    assert not recovery.RECOVERY.values_for(recovery.RECOVERY.clean({'prs': 0 + 7}))[1]
    with pytest.raises(AdapterInputError, match='Perceived recovery'):
        recovery.RECOVERY.clean({})
    assert recovery.RECOVERY.clean({'prs': 0})['prs'] == 0      # zero is a valid answer, not "missing"


def test_rc03_improves_on_soreness_and_recovery(cli):
    ev, _ = _series(cli, 'soreness', 'RC03')
    assert ev['soreness.overall']['flag'] == 'below_personal_range'
    ev, _ = _series(cli, 'perceived_recovery', 'RC03')
    assert ev['recovery.prs']['flag'] == 'above_personal_range'
