"""P01 VO2 max: known-answer calculations on the labelled synthetic CPET fixtures, units, the plateau label,
the shared runner, and routing of the same observation to P04 without recalculation (spec section 13)."""
from pathlib import Path

import pytest

from backend.atlas import vo2
from backend.atlas.adapter_base import AdapterInputError

from test_atlas_api import cli, wait  # noqa: F401  (fixtures)

FIX = Path(vo2.__file__).with_name('fixtures') / 'vo2'
A = vo2.ADAPTER


def run(name, **params):
    return A.analyze(FIX, [name], A.clean_params(params))['sessions'][0]


def test_trailing_mean_is_time_based_and_half_open():
    pts = [(t, float(t)) for t in range(0, 61, 10)]
    out = vo2.trailing_means(pts, 30, 0)
    # first full window ends at t=30 and holds (0, 30] = 10, 20, 30
    assert out[0] == (30, 20.0, 3)
    assert out[-1] == (60, 50.0, 3)


@pytest.mark.parametrize('name,rel,absl', [('cpet_fixture_A.csv', 59.0, 4.13), ('cpet_fixture_B.csv', 60.0, 4.2),
                                           ('cpet_fixture_C.csv', 61.0, 4.27), ('cpet_fixture_D.csv', 53.0, 3.71)])
def test_known_vo2_values(name, rel, absl):
    s = run(name)
    assert s['values']['vo2.peak_ml_kg_min'] == pytest.approx(rel)
    assert s['values']['vo2.peak_l_min'] == pytest.approx(absl)
    # HR rises 0.15 bpm/s; the last 30 s window holds t = 575..600 -> mean 100 + 0.15 * 587.5
    assert s['values']['hr.peak_bpm'] == pytest.approx(188.125)
    assert s['values']['power.peak_w'] == pytest.approx(350.0)
    # HR falls 0.5 bpm/s after exercise: 190 -> 160 at +60 s
    assert s['values']['hr.recovery_60s_bpm'] == pytest.approx(30.0 - 0.75 / 2)   # end HR = mean of the last 10 s
    assert s['detail']['label'] == 'VO2max' and s['detail']['plateau']['delta'] == pytest.approx(0.0)
    assert s['detail']['rer_peak'] == pytest.approx(0.8 + 0.4 * 587.5 / 600)
    assert s['quality'] == 'valid'


def test_no_plateau_is_labelled_vo2peak():
    s = run('cpet_fixture_E_no_plateau.csv')
    # last window mean 1200 + 6 * 587.5 = 4725 mL/min; previous 4545 -> rise 180 >= 150
    assert s['values']['vo2.peak_l_min'] == pytest.approx(4.725)
    assert s['detail']['plateau']['delta'] == pytest.approx(180.0)
    assert s['detail']['label'] == 'VO2peak'


def test_averaging_window_changes_peak_only_where_it_should():
    s10 = run('cpet_fixture_E_no_plateau.csv', averaging_s=10)
    # (590, 600] holds 595, 600 -> 1200 + 6 * 597.5
    assert s10['values']['vo2.peak_l_min'] == pytest.approx((1200 + 6 * 597.5) / 1000)


def test_units_are_declared_and_checked(tmp_path):
    base = (FIX / 'cpet_fixture_B.csv').read_text()
    (tmp_path / 'l.csv').write_text(base.replace('vo2_ml_min', 'vo2_l_min'))
    with pytest.raises(AdapterInputError, match='not plausible for L/min'):
        A.analyze(tmp_path, ['l.csv'], A.clean_params({}))
    (tmp_path / 'plain.csv').write_text(base.replace('vo2_ml_min', 'vo2'))
    with pytest.raises(AdapterInputError, match='declared unit'):
        A.analyze(tmp_path, ['plain.csv'], A.clean_params({}))
    s = A.analyze(tmp_path, ['plain.csv'], A.clean_params({'vo2_unit': 'mL/min'}))['sessions'][0]
    assert s['values']['vo2.peak_ml_kg_min'] == pytest.approx(60.0)
    with pytest.raises(AdapterInputError, match='declares mL/min'):
        A.analyze(FIX, ['cpet_fixture_B.csv'], A.clean_params({'vo2_unit': 'L/min'}))
    (tmp_path / 'nomass.csv').write_text(base.replace('# body_mass_kg: 70.0\n', ''))
    s = A.analyze(tmp_path, ['nomass.csv'], A.clean_params({}))['sessions'][0]
    assert s['values']['vo2.peak_ml_kg_min'] is None and s['quality'] == 'limited'


def test_device_estimates_are_a_separate_metric():
    sess = A.analyze(FIX, ['device_vo2_estimates_fixture.csv'], A.clean_params({}))['sessions']
    assert [x['values']['vo2.device_estimate_ml_kg_min'] for x in sess] == [55, 56, 55, 57]
    assert all(x['values']['vo2.peak_ml_kg_min'] is None for x in sess)


def _setup(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Endurance'}).json()
    ath = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'Athlete 014'}).json()
    shelves = {}
    for role, fx in (('baseline', 'cpet_A'), ('baseline', 'cpet_B'), ('baseline', 'cpet_C'), ('testing', 'cpet_D')):
        s = cli.post('/api/v3/shelves', json={'athlete_id': ath['id'], 'pipeline_id': 'P01', 'module_id': 'vo2max',
                                              'role': role, 'protocol': 'ramp_cycle', 'label': fx}).json()
        r = cli.post(f'/api/v3/shelves/{s["id"]}/fixture', json={'fixture_id': fx})
        assert r.status_code == 201, r.text
        assert r.json()['shelf']['status'] == 'Ready' and r.json()['shelf']['provenance']['synthetic'] is True
        shelves[fx] = s
    return team, ath, shelves


def test_vo2_end_to_end_comparison_reference_and_ai(cli):
    team, ath, shelves = _setup(cli)
    cat = cli.get('/api/v3/pipelines').json()['pipelines']
    mod = next(m for m in cat[0]['modules'] if m['id'] == 'vo2max')
    assert mod['status'] == 'implemented' and not mod['adapter']['synthetic_only'] and len(mod['adapter']['fixtures']) == 6

    check = cli.post('/api/v3/jobs/validate', json={'mode': 'athlete', 'target_id': ath['id'], 'pipeline_id': 'P01',
                                                    'module_id': 'vo2max', 'params': {'protocol': 'ramp_cycle'}}).json()
    assert check['eligible'], check
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath['id'], 'pipeline_id': 'P01',
                                         'module_id': 'vo2max', 'params': {'averaging_s': '30'}}).json()
    done = wait(cli, f'/api/v3/jobs/{job["id"]}')
    assert done['status'] == 'completed', done
    rid = done['report_ids'][0]
    ev = cli.get(f'/api/v3/reports/{rid}/evidence').json()
    assert ev['synthetic'] is True and ev['pipeline_id'] == 'P01' and ev['module_id'] == 'vo2max'
    rel = next(r for r in ev['evidence'] if r['metric_id'] == 'vo2.peak_ml_kg_min')
    # baseline 59, 60, 61 -> mean 60, sample SD 1; test 53
    assert rel['baseline'] == pytest.approx(60.0) and rel['baseline_n'] == 3
    assert rel['delta'] == pytest.approx(-7.0) and rel['delta_pct'] == pytest.approx(-700 / 60)
    assert rel['z'] == pytest.approx(-7.0) and rel['flag'] == 'below_personal_range'
    assert rel['baseline_low'] == pytest.approx(57.0) and rel['baseline_high'] == pytest.approx(63.0)
    assert rel['synthetic'] is True and rel['date'] == '2026-12-01'
    absl = next(r for r in ev['evidence'] if r['metric_id'] == 'vo2.peak_l_min')
    assert absl['z'] == pytest.approx(-7.0)
    hr = next(r for r in ev['evidence'] if r['metric_id'] == 'hr.peak_bpm')
    assert hr['flag'] == 'no_variance' and hr['z'] is None   # identical baselines: no division by zero
    assert not any(r['metric_id'] == 'vo2.device_estimate_ml_kg_min' for r in ev['evidence'])
    html = cli.get(f'/api/v3/reports/{rid}/html').text
    for section in range(1, 9):
        assert f'<h2>{section}.' in html
    assert 'SYNTHETIC FIXTURE' in html and 'VO2max' in html

    # P04 shows the same observation without recalculating it
    index = cli.get('/api/v3/reports', params={'athlete_id': ath['id']}).json()['reports']
    p04 = [r for r in index if r['pipeline_id'] == 'P04']
    assert len(p04) == 1 and p04[0]['report_id'] == rid and p04[0]['reference_of'] == {'pipeline_id': 'P01', 'module_id': 'vo2max'}
    refs = cli.get('/api/v3/references', params={'pipeline_id': 'P04', 'module_id': 'vo2max_ref'}).json()
    assert refs['reports'][0]['report_id'] == rid
    assert any(o['metric_id'] == 'vo2.peak_ml_kg_min' and o['value'] == pytest.approx(53.0) for o in refs['reports'][0]['observations'])
    # AI: athlete scope counts the VO2 deviation once (P01), P04 only references it
    pre = cli.post('/api/v3/ai/preview', json={'items': [{'kind': 'athlete', 'id': ath['id']}]}).json()
    pkg = pre['packages'][0]
    assert pkg['reports'] == [rid]
    sec = {s['pipeline_id']: s for s in pkg['sections']}
    assert any(r['metric_id'] == 'vo2.peak_ml_kg_min' for r in sec['P01']['deviations'])
    assert not sec['P04']['deviations'] and sec['P04']['references'][0]['report_id'] == rid
    # dragging the P04 branch resolves to the same P01 report, not a second copy
    pre2 = cli.post('/api/v3/ai/preview', json={'items': [{'kind': 'branch', 'id': ath['id'], 'pipeline_id': 'P04',
                                                           'module_id': 'vo2max_ref'}]}).json()
    assert pre2['packages'][0]['reports'] == [rid]


def test_single_mode_is_descriptive_and_protocols_do_not_mix(cli):
    team, ath, shelves = _setup(cli)
    job = cli.post('/api/v3/jobs', json={'mode': 'single', 'target_id': shelves['cpet_D']['id'], 'pipeline_id': 'P01',
                                         'module_id': 'vo2max'}).json()
    done = wait(cli, f'/api/v3/jobs/{job["id"]}')
    ev = cli.get(f'/api/v3/reports/{done["report_ids"][0]}/evidence').json()
    assert ev['role'] == 'descriptive' and all(r['flag'] == 'descriptive' for r in ev['evidence'])
    assert all(r['z'] is None and r['baseline'] is None for r in ev['evidence'])
    # a treadmill test is never compared with cycle baselines
    t = cli.post('/api/v3/shelves', json={'athlete_id': ath['id'], 'pipeline_id': 'P01', 'module_id': 'vo2max',
                                          'role': 'testing', 'protocol': 'treadmill', 'label': 'TM'}).json()
    cli.post(f'/api/v3/shelves/{t["id"]}/fixture', json={'fixture_id': 'cpet_E'})
    check = cli.post('/api/v3/jobs/validate', json={'mode': 'athlete', 'target_id': ath['id'], 'pipeline_id': 'P01',
                                                    'module_id': 'vo2max', 'test_shelf_id': t['id']}).json()
    assert not check['eligible'] and 'protocol "treadmill"' in check['reasons'][0]


def test_invalid_upload_is_rolled_back(cli):
    team, ath, shelves = _setup(cli)
    s = cli.post('/api/v3/shelves', json={'athlete_id': ath['id'], 'pipeline_id': 'P01', 'module_id': 'vo2max',
                                          'role': 'testing', 'protocol': 'ramp_cycle'}).json()
    bad = b'time_s,vo2\n0,1\n5,2\n'
    r = cli.post(f'/api/v3/shelves/{s["id"]}/files', files={'uploads': ('bad.csv', bad, 'text/csv')})
    assert r.status_code == 422 and 'declared unit' in r.json()['detail']
    shelf = next(x for x in cli.get('/api/v3/shelves', params={'athlete_id': ath['id']}).json()['shelves'] if x['id'] == s['id'])
    assert shelf['status'] == 'No data' and shelf['files'] == []
    r = cli.post(f'/api/v3/shelves/{s["id"]}/files', files={'uploads': ('x.edf', b'0', 'application/octet-stream')})
    assert r.status_code == 400
    good = (FIX / 'cpet_fixture_B.csv').read_bytes()
    r = cli.post(f'/api/v3/shelves/{s["id"]}/files', files={'uploads': ('real_export.csv', good, 'text/csv')})
    assert r.status_code == 201 and r.json()['shelf']['status'] == 'Ready'


def test_planned_modules_still_refuse_shelves(cli):
    team = cli.post('/api/v3/teams', json={'name': 'T'}).json()
    ath = cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'A'}).json()
    for pid, mid in (('P03', 'emg'), ('P04', 'vo2max_ref'), ('P10', 'ai_analysis')):
        r = cli.post('/api/v3/shelves', json={'athlete_id': ath['id'], 'pipeline_id': pid, 'module_id': mid})
        assert r.status_code == 422
