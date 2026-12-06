"""P07 body composition and daily food intake (owner 2026-12-06 00:07Z): the coach types body weight, body fat % and
the foods with grams; Atlas computes the nutrients from USDA FoodData Central."""
import json

import pytest

from backend.atlas import foods, nutrition, registry, synthetic_p07
from backend.atlas.adapter_base import AdapterInputError

from test_atlas_api import cli, wait  # noqa: F401

AD = nutrition.ADAPTER


def test_subset_values_are_the_usda_values():
    b = foods.get('173944')       # Bananas, raw: 89 kcal, 1.09 g protein, 22.84 g carb, 0.33 g fat, 358 mg K per 100 g
    assert b['name'] == 'Bananas, raw'
    assert (b['n']['energy_kcal'], b['n']['protein_g'], b['n']['carb_g'], b['n']['fat_g'], b['n']['potassium_mg']) == (89.0, 1.09, 22.84, 0.33, 358.0)


def test_known_answer_day():
    e = AD.clean({'date': '2026-12-01', 'body_mass_kg': 70, 'body_fat_pct': 15, 'body_fat_method': 'dxa',
                  'foods': [{'fdc_id': '173944', 'grams': 200}, {'fdc_id': '171413', 'grams': 10}]})
    v, notes, _ = AD.values_for(e)
    b, oil = foods.get('173944')['n'], foods.get('171413')['n']
    kcal = b['energy_kcal'] * 2 + oil['energy_kcal'] * 0.1
    fat = b['fat_g'] * 2 + oil['fat_g'] * 0.1
    assert v['diet.energy_kcal'] == pytest.approx(kcal) and v['diet.energy_kcal_per_kg'] == pytest.approx(kcal / 70)
    assert v['diet.carb_g_per_kg'] == pytest.approx(b['carb_g'] * 2 / 70)
    assert v['diet.fat_pct_energy'] == pytest.approx(fat * 9 / kcal * 100)
    assert v['body.mass_kg'] == 70 and v['body.fat_pct_dxa'] == 15 and v['body.fat_pct_skinfold'] is None


def test_unknown_nutrient_is_not_zero():
    # olive oil has no vitamin C value in SR Legacy? use a food missing a nutrient: find one in the subset
    sub = foods._subset()['foods']
    fid, f = next((i, x) for i, x in sub.items() if 'vit_d_ug' not in x['n'])
    e = AD.clean({'date': '2026-12-01', 'body_mass_kg': 70, 'foods': [{'fdc_id': fid, 'grams': 100}, {'fdc_id': '173944', 'grams': 10}]})
    v, notes, _ = AD.values_for(e)
    assert v['diet.vit_d_ug'] is None and any('Vitamin D' in n for n in notes)


def test_inputs_are_checked():
    with pytest.raises(AdapterInputError, match='how body fat'):
        AD.clean({'body_mass_kg': 70, 'body_fat_pct': 12, 'foods': [{'fdc_id': '173944', 'grams': 10}]})
    with pytest.raises(AdapterInputError, match='not picked'):
        AD.clean({'body_mass_kg': 70, 'foods': [{'name': 'my sandwich', 'grams': 100}]})
    with pytest.raises(AdapterInputError, match='Body weight'):
        AD.clean({'foods': [{'fdc_id': '173944', 'grams': 10}]})
    e = AD.clean({'body_mass_kg': 70, 'foods': [{'fdc_id': '999999999', 'grams': 10}]})
    with pytest.raises(AdapterInputError, match='not in the food table'):
        AD.values_for(e)


def test_search():
    names = [f['name'] for f in foods.search('banana')]
    assert names and names[0] == 'Bananas, raw'
    assert foods.search('apples raw with skin')[0]['name'].startswith('Apples, raw, with skin')
    assert foods.search('') == []


def test_registry_and_food_api(cli):
    p = next(x for x in cli.get('/api/v3/pipelines').json()['pipelines'] if x['id'] == 'P07')
    m = {x['id']: x for x in p['modules']}['intake']
    assert m['status'] == 'implemented' and m['adapter']['entry_form'] == 'intake' and registry.pipeline_of('intake') == 'P07'
    r = cli.get('/api/v3/foods?q=oats').json()
    assert r['foods'] and r['table']['source']['licence'].startswith('U.S. public domain')
    assert cli.get('/api/v3/foods/173944').json()['n']['energy_kcal'] == 89.0
    assert cli.get('/api/v3/foods/1').status_code == 404


def _series(cli, pid):
    team = cli.post('/api/v3/teams', json={'name': f'P07 {pid}'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': f'Synthetic {pid}'}).json()['id']
    res = cli.post('/api/v3/datasets/atlas-synthetic-p07/series', json={'athlete_id': ath, 'module_id': 'intake', 'participant': pid})
    assert res.status_code == 202, res.text
    for sh in res.json()['shelves']:
        assert wait(cli, f'/api/v3/imports/{sh["import_id"]}')['status'] == 'ready'
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P07', 'module_id': 'intake', 'params': {}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=120)
    assert j['status'] == 'completed', j
    rid = j['report_ids'][0]
    ev = {e['metric_id']: e for e in cli.get(f'/api/v3/reports/{rid}/evidence').json()['evidence']}
    return ev, cli.get(f'/api/v3/reports/{rid}/html').text


def test_synthetic_nu01_under_fuelled_day_is_flagged(cli):
    ev, html = _series(cli, 'NU01')
    assert ev['diet.carb_g_per_kg']['baseline_n'] == 5 and ev['diet.carb_g_per_kg']['flag'] == 'below_personal_range'
    assert ev['diet.energy_kcal']['flag'] == 'below_personal_range'
    assert 'SYNTHETIC DATA.' in html and 'FoodData Central' in html and 'Not a diagnosis.' in html
    assert 'Thomas, Erdman' in html and 'Dietary Reference Intake' in html


def test_synthetic_nu03_more_protein(cli):
    ev, _ = _series(cli, 'NU03')
    assert ev['diet.protein_g_per_kg']['flag'] == 'above_personal_range'
    assert ev['body.fat_pct_bia_scale']['baseline_n'] == 5 and 'body.fat_pct_dxa' not in ev or ev['body.fat_pct_dxa'].get('baseline_n', 0) == 0


def test_synthetic_entries_valid():
    for pid in synthetic_p07.ATHLETES:
        for k in range(1, synthetic_p07.DAYS + 1):
            e = AD.clean(synthetic_p07.entry(pid, k))
            AD.values_for(e)
    assert json.loads(synthetic_p07.files('intake', 'NU02', 1)[0][1])['synthetic'] is True
