"""P01 lactate, cardiovascular response / HR recovery and biomarkers: known answers on labelled synthetic
fixtures, method separation and the shared runner (spec section 13)."""
from pathlib import Path

import numpy as np
import pytest

from backend.atlas import biomarkers, cardio, lactate
from backend.atlas.adapter_base import AdapterInputError

from test_atlas_api import cli, wait  # noqa: F401

FIX = Path(lactate.__file__).with_name('fixtures')


def one(adapter, folder, name, **params):
    return adapter.analyze(FIX / folder, [name], adapter.clean_params(params))


def lin(x0, y0, x1, y1, level):
    return x0 + (x1 - x0) * (level - y0) / (y1 - y0)


# ------------------------------------------------------------------ lactate
def test_lactate_fixed_and_baseline_thresholds():
    v = one(lactate.ADAPTER, 'lactate', 'lactate_cycle_A.csv')['sessions'][0]['values']
    # stages 100..350 W, lactate 0.9 1.1 1.5 2.5 4.5 8.0
    assert v['lactate.at_2mmol_w'] == pytest.approx(lin(200, 1.5, 250, 2.5, 2.0)) == pytest.approx(225.0)
    assert v['lactate.at_4mmol_w'] == pytest.approx(287.5)
    assert v['lactate.at_baseline_plus1_w'] == pytest.approx(lin(200, 1.5, 250, 2.5, 1.9))   # baseline 0.9 + 1.0
    assert v['lactate.peak_mmol_l'] == 8.0
    assert v['lactate.hr_at_4mmol_bpm'] == pytest.approx(165 + 13 * 0.75)
    assert v['lactate.at_2mmol_kmh'] is None


def test_lactate_dmax_matches_an_independent_calculation():
    xs, ys = [100, 150, 200, 250, 300, 350], [0.9, 1.1, 1.5, 2.5, 4.5, 8.0]
    c = np.polyfit(xs, ys, 3)
    grid = np.linspace(100, 350, 200001)
    chord = 0.9 + (8.0 - 0.9) * (grid - 100) / 250
    expected = grid[np.argmax(chord - np.polyval(c, grid))]   # same line, vertical distance is proportional
    v = one(lactate.ADAPTER, 'lactate', 'lactate_cycle_A.csv')['sessions'][0]['values']
    assert v['lactate.dmax_w'] == pytest.approx(expected, abs=0.2)
    assert 250 < v['lactate.dmax_w'] < 300 or 240 < v['lactate.dmax_w'] < 260


def test_lactate_speed_unit_is_a_separate_metric_and_bad_input_refused(tmp_path):
    v = one(lactate.ADAPTER, 'lactate', 'lactate_treadmill.csv')['sessions'][0]['values']
    assert v['lactate.at_2mmol_kmh'] == pytest.approx(12.0) and v['lactate.at_4mmol_kmh'] == pytest.approx(14.4)
    assert v['lactate.at_4mmol_w'] is None
    (tmp_path / 'x.csv').write_text('workload_w,lactate_mmol_l\n100,1\n150,40\n200,2\n')
    with pytest.raises(AdapterInputError, match='plausible'):
        lactate.ADAPTER.analyze(tmp_path, ['x.csv'], lactate.ADAPTER.clean_params({}))
    (tmp_path / 'y.csv').write_text('workload_w,speed_kmh,lactate_mmol_l\n100,8,1\n')
    with pytest.raises(AdapterInputError, match='exactly one intensity'):
        lactate.ADAPTER.analyze(tmp_path, ['y.csv'], lactate.ADAPTER.clean_params({}))
    (tmp_path / 'z.csv').write_text('workload_w,lactate_mmol_l\n100,1\n150,1.2\n200,1.5\n')
    r = lactate.ADAPTER.analyze(tmp_path, ['z.csv'], lactate.ADAPTER.clean_params({}))
    assert r['sessions'][0]['values']['lactate.at_4mmol_w'] is None and any('never reached' in n for n in r['notes'])
    assert r['sessions'][0]['values']['lactate.dmax_w'] is None   # 3 stages: Dmax refused


# ------------------------------------------------------------------ HR response
# End-exercise HR is the mean of the last 10 s of exercise: with HR rising 80 bpm over 600 s in 5 s samples, the
# two samples in (t_end - 10, t_end] average 80 * 2.5 / 600 bpm below the last sample.
END_SHIFT = 80 * 2.5 / 600


def test_hr_recovery_known_values():
    v = one(cardio.ADAPTER, 'cardio', 'hr_test_A.csv')['sessions'][0]['values']
    assert v['hr.rest_pre_exercise_bpm'] == pytest.approx(60.0)
    assert v['hr.end_exercise_bpm'] == pytest.approx(170.0 - END_SHIFT)
    assert v['hr.exercise_peak_bpm'] == pytest.approx(90 + 80 * 597.5 / 600)
    assert (v['hr.hrr30_bpm'], v['hr.hrr60_bpm'], v['hr.hrr120_bpm']) == pytest.approx((18.0 - END_SHIFT, 36.0 - END_SHIFT, 48.0 - END_SHIFT))
    assert v['hr.rise_bpm'] == pytest.approx(v['hr.exercise_peak_bpm'] - 60)


def test_hr_short_recovery_and_phase_order(tmp_path):
    text = (FIX / 'cardio' / 'hr_test_A.csv').read_text().splitlines()
    keep = [ln for ln in text if not ln[:1].isdigit() or int(ln.split(',')[0]) <= 950]
    (tmp_path / 's.csv').write_text('\n'.join(keep) + '\n')
    r = cardio.ADAPTER.analyze(tmp_path, ['s.csv'], cardio.ADAPTER.clean_params({}))
    v = r['sessions'][0]['values']
    assert v['hr.hrr30_bpm'] == pytest.approx(18.0 - END_SHIFT) and v['hr.hrr60_bpm'] is None and r['sessions'][0]['quality'] == 'limited'
    (tmp_path / 'o.csv').write_text('time_s,hr_bpm,phase\n0,100,exercise\n5,80,rest\n')
    with pytest.raises(AdapterInputError, match='rest -> warmup -> exercise -> recovery'):
        cardio.ADAPTER.analyze(tmp_path, ['o.csv'], cardio.ADAPTER.clean_params({}))


# ------------------------------------------------------------------ biomarkers
def test_biomarker_units_are_standardised_but_methods_stay_apart():
    r = one(biomarkers.ADAPTER, 'biomarkers', 'lab_panel_test_fixture.csv')
    ids = {m['metric_id'] for m in r['detail']['metric_defs']}
    # 31 ng/mL (immunoassay) -> 77.376 nmol/L, still a different metric from LC-MS/MS
    assert 'bio.25_oh_vitamin_d.nmol_l.lc_ms_ms' in ids and 'bio.25_oh_vitamin_d.nmol_l.immunoassay' in ids
    s = r['sessions'][0]
    assert s['values']['bio.25_oh_vitamin_d.nmol_l.immunoassay'] == pytest.approx(31 * 2.496)
    row = next(x for x in r['detail']['rows'] if x['method'] == 'immunoassay' and x['marker'] == '25-OH vitamin D')
    assert row['original'] == '31 ng/mL' and row['ref_low'] == pytest.approx(20 * 2.496) and row['ref_source'] == 'lab'
    assert s['values']['bio.c_reactive_protein.mg_l.immunoturbidimetric'] is None   # "<1" is censored, never 0 or 1


def test_biomarker_standard_units_and_ranges():
    text = ('# sex: female\n# age: 30\ndate,marker,value,unit,method\n2026-01-01,Hemoglobin,128,g/L,photometric\n'
            '2026-01-01,CK,250,IU/L,enzymatic\n2026-01-01,Ferritin,40,ug/L,immunoassay\n2026-01-01,CRP,<0.1,mg/dL,turbidimetric\n'
            '2026-01-01,Cortisol,400,nmol/L,immunoassay\n')
    _, rows = biomarkers.parse(text)
    by = {r['marker']: r for r in rows}
    hb, ck, fer, crp = by['Haemoglobin'], by['Creatine kinase'], by['Ferritin'], by['C-reactive protein']
    assert hb['value'] == pytest.approx(12.8) and hb['unit'] == 'g/dL' and (hb['ref_low'], hb['ref_high']) == (11.6, 15.0)
    assert hb['ref_source'].startswith('Standard adult range') and 'mayocliniclabs' in hb['ref_source']
    assert ck['unit'] == 'U/L' and ck['metric_id'] == 'bio.creatine_kinase.u_l.enzymatic' and ck['ref_high'] == 192
    assert fer['unit'] == 'ng/mL' and (fer['ref_low'], fer['ref_high']) == (6, 175)
    assert crp['censored'] == '<1' and crp['value'] is None and crp['ref_high'] == 5.0
    assert by['Cortisol']['unit'] == 'nmol/L' and by['Cortisol']['ref_source'] == '' and not by['Cortisol']['standardised']
    _, rows = biomarkers.parse('date,marker,value,unit\n2026-01-01,Ferritin,40,ng/mL\n')
    assert rows[0]['ref_low'] is None            # sex-specific range is not applied when sex is not given
    with pytest.raises(biomarkers.AdapterInputError):
        biomarkers.parse('date,marker,value,unit\n2026-01-01,Hb,150,g/L\n2026-01-01,Haemoglobin,15,g/dL\n')
    assert biomarkers.lab_range_flag(900, 39, 308) == 'above_lab_range'
    assert biomarkers.lab_range_flag(None, 39, 308) == 'not_available'


def _athlete(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Endurance'}).json()
    return cli.post('/api/v3/athletes', json={'team_id': team['id'], 'name': 'Athlete 014'}).json()


def _shelf(cli, ath, module, role, fixture, protocol):
    s = cli.post('/api/v3/shelves', json={'athlete_id': ath['id'], 'pipeline_id': 'P01', 'module_id': module,
                                          'role': role, 'protocol': protocol, 'label': fixture}).json()
    r = cli.post(f'/api/v3/shelves/{s["id"]}/fixture', json={'fixture_id': fixture})
    assert r.status_code == 201 and r.json()['shelf']['status'] == 'Ready', r.text
    return s


def _run_athlete(cli, ath, module, params=None):
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath['id'], 'pipeline_id': 'P01',
                                         'module_id': module, 'params': params or {}}).json()
    done = wait(cli, f'/api/v3/jobs/{job["id"]}')
    assert done['status'] == 'completed', done
    rid = done['report_ids'][0]
    return rid, cli.get(f'/api/v3/reports/{rid}/evidence').json()


def test_biomarkers_end_to_end_personal_and_lab_flags(cli):
    ath = _athlete(cli)
    _shelf(cli, ath, 'biomarkers', 'baseline', 'panel_baseline', 'morning_fasted')
    _shelf(cli, ath, 'biomarkers', 'testing', 'panel_test', 'morning_fasted')
    rid, ev = _run_athlete(cli, ath, 'biomarkers')
    by = {r['metric_id']: r for r in ev['evidence']}
    fer = by['bio.ferritin.ng_ml.immunoassay']
    # baseline 80, 85, 90 -> mean 85, SD 5; test 40 -> z = -9, still inside the lab range 30-400
    assert fer['baseline'] == pytest.approx(85) and fer['z'] == pytest.approx(-9) and fer['flag'] == 'below_personal_range'
    assert fer['lab_range_flag'] == 'within_lab_range' and fer['reference_low'] == 30 and fer['method'] == 'immunoassay'
    ck = by['bio.creatine_kinase.u_l.enzymatic']
    assert ck['z'] == pytest.approx((900 - 200) / 20) and ck['lab_range_flag'] == 'above_lab_range'
    hb = by['bio.haemoglobin.g_dl.photometric']
    assert hb['flag'] == 'within_range_lower' and hb['z'] == pytest.approx((14.9 - 15.0) / 0.2)  # mean 15.0, SD 0.2
    vd_other = by['bio.25_oh_vitamin_d.nmol_l.immunoassay']
    assert vd_other['flag'] == 'not_established' and vd_other['baseline_n'] == 0     # other method: no pooling
    crp = by['bio.c_reactive_protein.mg_l.immunoturbidimetric']
    assert crp['value'] is None and crp['censored'] == '<1' and crp['flag'] in ('not_established', 'not_available')
    html = cli.get(f'/api/v3/reports/{rid}/html').text
    assert 'Above reference range' in html and 'SYNTHETIC FIXTURE' in html and '&lt;1 mg/L' in html and 'diagnos' in html


def test_lactate_and_hr_end_to_end(cli):
    ath = _athlete(cli)
    for k in 'ABC':
        _shelf(cli, ath, 'lactate', 'baseline', f'lac_{k}', 'cycle')
        _shelf(cli, ath, 'cardio_response', 'baseline', f'hr_{k}', 'submax')
    _shelf(cli, ath, 'lactate', 'testing', 'lac_D', 'cycle')
    _shelf(cli, ath, 'cardio_response', 'testing', 'hr_D', 'submax')
    _, ev = _run_athlete(cli, ath, 'lactate')
    obla = next(r for r in ev['evidence'] if r['metric_id'] == 'lactate.at_4mmol_w')
    base = [287.5, lin(250, 2.3, 300, 4.2, 4.0), 285.0]
    import statistics
    assert obla['baseline'] == pytest.approx(statistics.fmean(base))
    assert obla['value'] == pytest.approx(lin(250, 3.6, 300, 6.0, 4.0))
    assert obla['z'] == pytest.approx((obla['value'] - statistics.fmean(base)) / statistics.stdev(base))
    assert obla['flag'] == 'below_personal_range'
    assert not any(r['metric_id'].endswith('_kmh') for r in ev['evidence'])
    _, ev = _run_athlete(cli, ath, 'cardio_response')
    hrr = next(r for r in ev['evidence'] if r['metric_id'] == 'hr.hrr60_bpm')
    assert hrr['baseline'] == pytest.approx(36 - END_SHIFT) and hrr['z'] == pytest.approx(-6) and hrr['flag'] == 'below_personal_range'
    rest = next(r for r in ev['evidence'] if r['metric_id'] == 'hr.rest_pre_exercise_bpm')
    assert rest['flag'] == 'no_variance'
    cat = cli.get('/api/v3/pipelines').json()['pipelines'][0]
    assert {m['id']: m['status'] for m in cat['modules']} == {'hrv': 'implemented', 'cardio_response': 'implemented',
                                                             'vo2max': 'implemented', 'lactate': 'implemented', 'biomarkers': 'implemented'}


def test_hr_artifacts_are_excluded_before_recovery_is_measured(tmp_path):
    # a strap dropout at the end of exercise (as in a real treadmill file) must not move HRR
    text = (FIX / 'cardio' / 'hr_test_A.csv').read_text().splitlines()
    clean = one(cardio.ADAPTER, 'cardio', 'hr_test_A.csv')['sessions'][0]['values']
    out = []
    for ln in text:
        parts = ln.split(',')
        if ln[:1].isdigit() and int(parts[0]) == 900:
            parts[1] = '125'
        out.append(','.join(parts))
    (tmp_path / 'a.csv').write_text('\n'.join(out) + '\n')
    r = cardio.ADAPTER.analyze(tmp_path, ['a.csv'], cardio.ADAPTER.clean_params({}))
    v = r['sessions'][0]['values']
    assert r['detail']['artifacts'] == 1 and any('artifact' in n for n in r['notes'])
    assert v['hr.end_exercise_bpm'] == pytest.approx(169.3333)          # only the 895 s sample is left in (890, 900]
    assert v['hr.hrr60_bpm'] == pytest.approx(clean['hr.hrr60_bpm'] - (169.6667 - 169.3333), abs=1e-3)   # not 45 bpm lower


def test_sustained_strap_dropout_is_rejected():
    # shape of real treadmill test 506_26 at the end of exercise: HR ~160 falls to 124 for ~12 s, then is back at 170+
    from backend.atlas.vo2 import hr_artifacts
    t = list(range(0, 90, 2))
    hr = [160.0 + 0.2 * i for i in range(len(t))]
    dip = {40: 146, 42: 139, 44: 129, 46: 124, 48: 124, 50: 127, 52: 139}
    pts = [(ti, float(dip.get(ti, h))) for ti, h in zip(t, hr)]
    bad = hr_artifacts(pts)
    # the deep part (more than 25 bpm under the +-30 s median of ~164) goes; 146 and 139 at the edges stay (22-25 bpm)
    assert {t[i] for i in bad} == {44, 46, 48, 50}
    # a smooth real recovery (1 bpm/s fall over 60 s) loses nothing
    assert hr_artifacts([(ti, 180.0 - ti) for ti in range(0, 120, 2)]) == set()


def test_statistics_rules_in_reports_duplicates_and_configurable_threshold(cli):
    ath = _athlete(cli)
    for k in 'ABC':
        _shelf(cli, ath, 'cardio_response', 'baseline', f'hr_{k}', 'submax')
    dup = _shelf(cli, ath, 'cardio_response', 'baseline', 'hr_A', 'submax')      # same file again: not independent
    _shelf(cli, ath, 'cardio_response', 'testing', 'hr_D', 'submax')
    check = cli.post('/api/v3/jobs/validate', json={'mode': 'athlete', 'target_id': ath['id'], 'pipeline_id': 'P01',
                                                    'module_id': 'cardio_response'}).json()
    plan = check['plans'][0]
    assert dup['id'] not in plan['baseline_shelf_ids'] and len(plan['baseline_shelf_ids']) == 3
    assert any(x['shelf_id'] == dup['id'] and 'not an independent observation' in x['reason'] for x in plan['excluded'])
    rid, ev = _run_athlete(cli, ath, 'cardio_response')
    hrr30 = next(r for r in ev['evidence'] if r['metric_id'] == 'hr.hrr30_bpm')
    assert hrr30['baseline_n'] == 3 and hrr30['threshold_sd'] == 3.0            # 18, 17, 19 -> SD 1; test 12 -> z -6
    html = cli.get(f'/api/v3/reports/{rid}/html').text
    assert 'Statistical method' in html and 'degrees of freedom = n - 1' in html and 'not an independent observation' in html
    assert html.count('Session (baseline, then test)') == 3                         # HRR60, HRR30, resting HR trends
    # a ±2 SD hypothesis is a different, explicit run
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath['id'], 'pipeline_id': 'P01',
                                         'module_id': 'cardio_response', 'params': {'threshold_sd': 2.0}}).json()
    assert job['reused'] is False
    done = wait(cli, f'/api/v3/jobs/{job["id"]}')
    ev2 = cli.get(f'/api/v3/reports/{done["report_ids"][0]}/evidence').json()
    assert {r['threshold_sd'] for r in ev2['evidence']} == {2.0}
    bad = cli.post('/api/v3/jobs/validate', json={'mode': 'athlete', 'target_id': ath['id'], 'pipeline_id': 'P01',
                                                  'module_id': 'cardio_response', 'params': {'threshold_sd': 1.0}}).json()
    assert not bad['eligible'] and 'Flag threshold' in bad['reasons'][0]


def test_end_of_exercise_dropout_refuses_hr_recovery(tmp_path):
    # real test 506_26 pattern: HR falls 158 -> 124 over the last 12 s of the sprint, then reads 180 in recovery.
    # The true end-exercise HR is unknown, so HRR must be refused, not reported as a negative number.
    rows = ['time_s,hr_bpm,phase']
    hr = {}
    for t in range(0, 600, 2):
        hr[t] = (140 + t * 0.13, 'exercise') if t < 300 else (179 - (t - 300) * 0.3, 'recovery')
    for t, v in {290: 139, 292: 129, 294: 124, 296: 124, 298: 127}.items():
        hr[t] = (v, 'exercise')
    rows += [f'{t},{v:.1f},{p}' for t, (v, p) in sorted(hr.items())]
    (tmp_path / 'a.csv').write_text('# test_date: 2025-01-01\n' + '\n'.join(rows) + '\n')
    from backend.atlas import cardio as c
    r = c.ADAPTER.analyze(tmp_path, ['a.csv'], c.ADAPTER.clean_params({}))
    v = r['sessions'][0]['values']
    assert v['hr.end_exercise_bpm'] is None and v['hr.hrr60_bpm'] is None and v['hr.hrr30_bpm'] is None
    assert v['hr.exercise_peak_bpm'] is not None
    assert any('strap dropout' in n for n in r['notes'])
    html = c.ADAPTER.values_html(r)                    # the report renders without an end-exercise marker
    assert 'HR recovery is not measured' in html and 'HRR60 =' not in html


def test_end_dropout_counts_only_sustained_artifacts_near_the_end():
    from backend.atlas.vo2 import end_dropout
    pts = [(float(t), 150.0) for t in range(0, 100, 2)]
    assert end_dropout(pts, {45}, 90.0) == 0                 # one spike at 90 s: removed, HRR still computed
    assert end_dropout(pts, {44, 45, 46}, 90.0) == 3         # 88-92 s: sustained dropout at the end
    assert end_dropout(pts, {10, 11, 12}, 90.0) == 0         # early dropout does not touch the end reading
