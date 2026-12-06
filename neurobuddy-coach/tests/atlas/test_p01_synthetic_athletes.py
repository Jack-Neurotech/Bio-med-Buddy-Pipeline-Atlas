"""Labelled synthetic athletes with repeated tests (lactate, biomarkers), served by the atlas-synthetic-p01 connector.
Owner request 2026-12-05: no open data repeats lactate tests or athlete lab panels of one person."""
import tempfile
from pathlib import Path

import pytest

from backend.atlas import biomarkers, datasets, lactate, synthetic
from backend.atlas.adapter_base import FIXTURE_DIR

from test_atlas_api import cli, wait  # noqa: F401

DS = datasets.DATASETS['atlas-synthetic-p01']


def test_shipped_files_match_the_generator_and_say_synthetic():
    with tempfile.TemporaryDirectory() as tmp:
        made = synthetic.write_all(tmp)
        assert len(made) == 15 + 18
        for p in made:
            shipped = FIXTURE_DIR / 'synthetic_p01' / p.parent.name / p.name
            assert shipped.read_text() == p.read_text(), f'{shipped} is stale: run python -m backend.atlas.synthetic'
            assert p.read_text().startswith('# SYNTHETIC DATA') and '# synthetic: true' in p.read_text()


def test_participants_have_at_least_two_baselines_and_one_test():
    for part, n in (('lactate', 3), ('biomarkers', 3)):
        ps = DS.participants(part)
        assert len(ps) == n and all(p['sessions'] >= 3 for p in ps)
        for p in ps:
            dates = [r['date'] for r in DS.series(part, p['participant'])]
            assert dates == sorted(dates) and len(set(dates)) == len(dates)


def test_synthetic_lactate_thresholds_track_the_generator_setting():
    # every test parses as a lactate curve; OBLA (4 mmol/L) lands near the model setting despite noise
    for pid, a in synthetic.LACTATE.items():
        for t in synthetic.lactate_tests(pid):
            parsed = lactate.parse(synthetic.lactate_csv(pid, t))
            xs, ys = [s['x'] for s in parsed['stages']], [s['lac'] for s in parsed['stages']]
            obla = lactate.crossing(xs, ys, 4.0)
            assert obla == pytest.approx(t['x4_model'], rel=0.06), (pid, t['id'])
            assert max(ys) < 10 and len(xs) >= 4


def test_synthetic_lab_panels_standardise_units_and_get_standard_ranges():
    meta, rows = biomarkers.parse(DS.convert('biomarkers', 'SB01-D3')['files'][0][1].decode())
    by = {r['marker']: r for r in rows}
    assert meta['synthetic'] == 'true' and meta['sex'] == 'male'
    assert by['Haemoglobin']['unit'] == 'g/dL' and by['Haemoglobin']['original'].endswith('g/L')
    assert by['25-OH vitamin D']['unit'] == 'nmol/L' and by['Creatine kinase']['unit'] == 'U/L'
    assert (by['Ferritin']['ref_low'], by['Ferritin']['ref_high']) == (31, 409)        # male standard range
    assert by['C-reactive protein']['censored'] == '<0.6'


def test_synthetic_series_runs_end_to_end_with_banner_and_personal_flags(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Synthetic'}).json()['id']
    out = {}
    for part, pid in (('biomarkers', 'SB01'), ('lactate', 'SL01')):
        ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': f'Synthetic athlete {pid}'}).json()['id']
        res = cli.post(f'/api/v3/datasets/atlas-synthetic-p01/series',
                       json={'athlete_id': ath, 'module_id': part, 'participant': pid})
        assert res.status_code == 202, res.text
        res = res.json()
        assert res['baselines'] == len(DS.series(part, pid)) - 1
        for sh in res['shelves']:
            assert wait(cli, f'/api/v3/imports/{sh["import_id"]}')['status'] == 'ready'
        job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P01', 'module_id': part,
                                             'params': {'protocol': DS.protocols[part]}}).json()
        j = wait(cli, f'/api/v3/jobs/{job["id"]}')
        assert j['status'] == 'completed', j
        rid = j['report_ids'][0]
        out[part] = ({e['metric_id']: e for e in cli.get(f'/api/v3/reports/{rid}/evidence').json()['evidence']},
                     cli.get(f'/api/v3/reports/{rid}/html').text)
    ev, html = out['biomarkers']
    fer = ev['bio.ferritin.ng_ml.immunoassay']
    assert fer['baseline_n'] == 5 and fer['flag'] == 'below_personal_range' and fer['lab_range_flag'] == 'within_lab_range'
    assert ev['bio.25_oh_vitamin_d.nmol_l.lc_ms_ms']['baseline_n'] == 5          # ng/mL and nmol/L draws pooled
    assert 'SYNTHETIC DATA.' in html and 'mayocliniclabs.com' in html and 'Real measurements' not in html
    ev, html = out['lactate']
    obla = ev['lactate.at_4mmol_w']
    assert obla['baseline_n'] == 4 and obla['z'] > 2                              # the test after the threshold block
    assert 'SYNTHETIC DATA.' in html and '(synthetic)' in html
