"""P01 folder tree: every part of the Physiological pipeline under each athlete, the data types each part
accepts, downloadable templates, and validation messages for templates that were not filled in."""
import math

import pytest

from backend.atlas import inputs

from test_atlas_api import cli, wait  # noqa: F401

PARTS = ['hrv', 'cardio_response', 'vo2max', 'lactate', 'biomarkers']

# Rows appended to each template to show it works once filled in; placeholders replaced by real values.
FILLED = {
    'hrv_rr_intervals_template.csv': ({}, '\n'.join(str(1000 + (25 if i % 2 else -25)) for i in range(320))),
    'hrv_raw_ecg_template.csv': None,   # covered by test_hrv_ecg (needs a synthetic ECG waveform)
    'vo2_cpet_template.csv': ({'YYYY-MM-DD': '2026-12-01', 'YOUR_MASS_KG': '70'},
                              '\n'.join(f'{t},exercise,{1200 + 5 * t},{1000 + 5 * t},{100 + t / 10},{100 + t / 3}'
                                        for t in range(0, 600, 5))),
    'vo2_device_estimates_template.csv': ({}, '2026-11-01,55.0,watch\n2026-11-08,55.5,watch'),
    'lactate_stages_template.csv': ({'YYYY-MM-DD': '2026-12-01'},
                                    '0,0,0.8,62\n1,100,0.9,120\n2,150,1.1,135\n3,200,1.5,150\n4,250,2.5,165\n5,300,4.5,178'),
    'hr_recovery_template.csv': ({'YYYY-MM-DD': '2026-12-01'},
                                 '\n'.join([f'{t},60,rest,0' for t in range(0, 120, 5)]
                                           + [f'{t},{60 + (t - 120) / 4},exercise,150' for t in range(120, 600, 5)]
                                           + [f'{t},{180 - (t - 600) * 0.4},recovery,0' for t in range(600, 780, 5)])),
    'biomarkers_lab_results_template.csv': ({}, '2026-12-01,Ferritin,80,ng/mL,immunoassay,30,400,Lab A,yes'),
}
MODULE_OF = {'hrv_rr': 'hrv', 'hrv_raw': 'hrv', 'vo2': 'vo2max', 'lactate': 'lactate', 'hr_recovery': 'cardio_response',
             'biomarkers': 'biomarkers'}


def module_for(name):
    return next(m for k, m in MODULE_OF.items() if name.startswith(k))


def setup_athlete(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Team'}).json()['id']
    return cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'Athlete'}).json()['id']


def new_shelf(cli, athlete, module, role='baseline', label=None):
    r = cli.post('/api/v3/shelves', json={'athlete_id': athlete, 'pipeline_id': 'P01', 'module_id': module,
                                          'role': role, 'protocol': 'p', 'label': label})
    assert r.status_code == 201, r.text
    return r.json()['id']


def test_every_p01_part_lists_its_data_types_and_templates(cli):
    mods = {m['id']: m for m in cli.get('/api/v3/pipelines').json()['pipelines'][0]['modules']}
    for part in PARTS:
        items = mods[part]['inputs']
        assert any(i['status'] == 'supported' for i in items), part
        for i in items:
            assert i['label'] and i['formats'] and i['columns'] and i['status'] in ('supported', 'planned')
            if i.get('template_url'):
                r = cli.get(i['template_url'])
                assert r.status_code == 200 and r.text.startswith('# TEMPLATE')
                assert len([ln for ln in r.text.splitlines() if not ln.startswith('#')]) == 1   # header only, no data
    assert cli.get('/api/v3/templates/../api.py').status_code == 404
    assert cli.get('/api/v3/templates/hr_test_A.csv').status_code == 404   # fixtures are not templates


def test_directory_for_the_pipeline_holds_every_part_under_one_athlete(cli):
    athlete = setup_athlete(cli)
    for part in PARTS:
        new_shelf(cli, athlete, part)
    a = cli.get('/api/v3/directory?pipeline_id=P01').json()['teams'][0]['athletes'][0]
    assert sorted(s['module_id'] for s in a['shelves']) == sorted(PARTS)
    one = cli.get('/api/v3/directory?pipeline_id=P01&module_id=lactate').json()['teams'][0]['athletes'][0]
    assert [s['module_id'] for s in one['shelves']] == ['lactate']


@pytest.mark.parametrize('name', [n for n, v in FILLED.items() if v])
def test_unedited_template_is_refused_and_filled_template_is_ready(cli, name):
    athlete = setup_athlete(cli)
    module = module_for(name)
    text = cli.get(f'/api/v3/templates/{name}').text
    sid = new_shelf(cli, athlete, module)
    r = cli.post(f'/api/v3/shelves/{sid}/files', files={'uploads': (name, text.encode(), 'text/csv')})
    assert r.status_code == 422 and 'nothing was added' in r.json()['detail'], r.text
    s = next(x for x in cli.get('/api/v3/directory?pipeline_id=P01').json()['teams'][0]['athletes'][0]['shelves'] if x['id'] == sid)
    assert s['files'] == [] and s['status'] != 'Ready'
    subs, rows = FILLED[name]
    for k, v in subs.items():
        text = text.replace(k, v)
    r = cli.post(f'/api/v3/shelves/{sid}/files', files={'uploads': (name, (text + rows + '\n').encode(), 'text/csv')})
    assert r.status_code == 201, r.text
    assert r.json()['shelf']['status'] == 'Ready'


def test_placeholder_date_left_in_a_filled_template_is_named_in_the_error(cli):
    athlete = setup_athlete(cli)
    text = cli.get('/api/v3/templates/lactate_stages_template.csv').text
    sid = new_shelf(cli, athlete, 'lactate')
    body = text + '1,100,0.9,120\n2,150,1.1,135\n3,200,1.5,150\n'
    r = cli.post(f'/api/v3/shelves/{sid}/files', files={'uploads': ('l.csv', body.encode(), 'text/csv')})
    assert r.status_code == 422 and 'test_date must be a date' in r.json()['detail']


def test_filled_lactate_template_gives_the_known_thresholds(cli, tmp_path):
    from backend.atlas import lactate
    subs, rows = FILLED['lactate_stages_template.csv']
    text = (inputs.TEMPLATE_DIR / 'lactate_stages_template.csv').read_text().replace('YYYY-MM-DD', '2026-12-01') + rows
    (tmp_path / 'l.csv').write_text(text)
    v = lactate.ADAPTER.analyze(tmp_path, ['l.csv'], lactate.ADAPTER.clean_params({}))['sessions'][0]['values']
    assert v['lactate.at_2mmol_w'] == pytest.approx(225.0)
    assert v['lactate.at_4mmol_w'] == pytest.approx(250 + 50 * (4.0 - 2.5) / (4.5 - 2.5))
    assert not math.isnan(v['lactate.peak_mmol_l'])
