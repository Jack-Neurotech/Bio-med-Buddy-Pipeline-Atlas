"""P07 Nutrition and metabolic: body weight, body fat % and the day's food intake (owner request 2026-12-06 00:07Z).

Each baseline or testing session is one day: body weight, optionally body fat % with its measuring method, and the
foods eaten with their grams. Atlas looks every food up in USDA FoodData Central SR Legacy (foods.py, U.S. public
domain) and adds up energy, carbohydrate, protein, fat, fibre, vitamins and minerals. Typed inputs only, at least 2
baseline days (unlimited), 1 testing day per round; saving a testing day starts the comparison.

Rules that keep the numbers honest:
- A nutrient the food table does not report for a food is unknown, never zero. When foods without a value make up
  more than 10 % of the day's grams, that nutrient is not computed for the day (a lower bound would look like a drop).
- Body fat % from different methods (DXA, air displacement, skinfolds, bioimpedance) is not interchangeable (Ackland
  et al., Sports Med 2012;42:227-249), so each method is its own value and only compared with the same method.
- Sport-nutrition ranges (Thomas, Erdman & Burke, Med Sci Sports Exerc 2016;48:543-568, the ACSM / Academy of
  Nutrition and Dietetics / Dietitians of Canada position; Jager et al., J Int Soc Sports Nutr 2017;14:20, ISSN) and
  the Dietary Reference Intakes (NASEM; NIH Office of Dietary Supplements summary tables) are shown as context only.
  One day of eating is not a person's usual intake, so nothing here diagnoses a deficiency or an eating problem.

Entry JSON: {"atlas_entry": "p07.intake/1", "date", "body_mass_kg", "body_fat_pct", "body_fat_method", "sex",
"day_type", "foods": [{"fdc_id", "name", "grams"}], "synthetic"}.
"""
from __future__ import annotations

from pathlib import Path

from . import foods, render
from .adapter_base import AdapterInputError, KIND_BY_METRIC
from .baseline import MetricConfig
from .perf_common import date as _date, num as _num, read_entry, split_files, truthy
from .recovery import _TypedAdapter
from .render import esc, num

FAMILY = 'p07'
MAX_FOODS = 80
MISSING_SHARE = 0.10
BF_METHODS = {   # id: label
    'dxa': 'DXA scan', 'adp': 'Air displacement (Bod Pod)', 'skinfold': 'Skinfold equation',
    'bia_lab': 'Bioimpedance, multi-frequency (lab)', 'bia_scale': 'Bioimpedance scale (home)', 'other': 'Other method',
}
DAY_TYPES = ('training', 'rest', 'competition')
MACROS = [('energy_kcal', 'Energy', 'kcal'), ('carb_g', 'Carbohydrate', 'g'), ('protein_g', 'Protein', 'g'),
          ('fat_g', 'Fat', 'g')]
OTHER = [k for k in foods.KEYS if k not in {m for m, *_ in MACROS} and k != 'water_g']
LABEL = {k: (lab, unit) for k, _, lab, unit in foods.NUTRIENTS}

METRICS = (
    [MetricConfig('body.mass_kg', 'Body weight', 'kg')]
    + [MetricConfig(f'body.fat_pct_{m}', f'Body fat % ({lab})', '%') for m, lab in BF_METHODS.items()]
    + [MetricConfig('diet.energy_kcal', 'Energy intake', 'kcal'),
       MetricConfig('diet.energy_kcal_per_kg', 'Energy intake per kg body weight', 'kcal/kg'),
       MetricConfig('diet.carb_g', 'Carbohydrate', 'g'), MetricConfig('diet.carb_g_per_kg', 'Carbohydrate per kg body weight', 'g/kg'),
       MetricConfig('diet.protein_g', 'Protein', 'g'), MetricConfig('diet.protein_g_per_kg', 'Protein per kg body weight', 'g/kg'),
       MetricConfig('diet.fat_g', 'Fat', 'g'), MetricConfig('diet.fat_pct_energy', 'Fat, share of energy', '%')]
    + [MetricConfig(f'diet.{k}', LABEL[k][0], LABEL[k][1]) for k in OTHER]
)
KIND_BY_METRIC.update({m.metric_id: 'self-reported' for m in METRICS})
KIND_BY_METRIC.update({'body.mass_kg': 'measured'})
KIND_BY_METRIC.update({f'body.fat_pct_{m}': 'measured' for m in BF_METHODS})

# Dietary Reference Intakes, adults 19-30 y (NASEM; NIH ODS summary tables). RDA unless marked AI. Context only.
DRI = {   # key: (male, female, kind)
    'fibre_g': (38, 25, 'AI'), 'calcium_mg': (1000, 1000, 'RDA'), 'iron_mg': (8, 18, 'RDA'),
    'magnesium_mg': (400, 310, 'RDA'), 'phosphorus_mg': (700, 700, 'RDA'), 'potassium_mg': (3400, 2600, 'AI'),
    'zinc_mg': (11, 8, 'RDA'), 'copper_mg': (0.9, 0.9, 'RDA'), 'selenium_ug': (55, 55, 'RDA'),
    'vit_a_ug': (900, 700, 'RDA'), 'vit_c_mg': (90, 75, 'RDA'), 'vit_d_ug': (15, 15, 'RDA'), 'vit_e_mg': (15, 15, 'RDA'),
    'vit_k_ug': (120, 90, 'AI'), 'thiamin_mg': (1.2, 1.1, 'RDA'), 'riboflavin_mg': (1.3, 1.1, 'RDA'),
    'niacin_mg': (16, 14, 'RDA'), 'vit_b6_mg': (1.3, 1.3, 'RDA'), 'folate_dfe_ug': (400, 400, 'RDA'),
    'vit_b12_ug': (2.4, 2.4, 'RDA'),
}
DRI_NOTE = {'sodium_mg': 'Chronic-disease risk reduction intake 2,300 mg/day for the general population (NASEM 2019); '
                         'athletes who sweat heavily lose more sodium, so this is not a target for them.',
            'niacin_mg': 'The table gives preformed niacin only; niacin made from tryptophan in protein is not counted.',
            'vit_d_ug': 'Food is a minor source of vitamin D; sun exposure is not counted here.',
            'caffeine_mg': 'Up to about 400 mg/day is not associated with adverse effects in healthy adults (EFSA 2015).'}
SPORT = {   # metric: (low, high, text) from Thomas, Erdman & Burke 2016 and Jager et al. 2017
    'diet.carb_g_per_kg': (3, 12, 'Daily carbohydrate 3-5 g/kg for light, 5-7 moderate, 6-10 high, 8-12 very high training '
                                  'load (Thomas, Erdman & Burke 2016).'),
    'diet.protein_g_per_kg': (1.2, 2.0, 'Daily protein about 1.2-2.0 g/kg for athletes (Thomas et al. 2016); 1.4-2.0 g/kg '
                                        '(ISSN, Jager et al. 2017).'),
    'diet.fat_pct_energy': (20, 35, 'Fat usually 20-35 % of energy; below 20 % is not recommended (Thomas et al. 2016).'),
}


class NutritionAdapter(_TypedAdapter):
    pipeline_id = 'P07'
    module_id, name, part, noun = 'intake', 'Body composition and daily food intake', 'intake', 'day'
    engine_version = 'atlas-nutrition/1.0.0'
    metrics = METRICS
    entry_form = 'intake'
    entry_options = {'bf_methods': [{'id': k, 'label': v} for k, v in BF_METHODS.items()], 'day_types': list(DAY_TYPES)}
    intake_note = ('Use "+ Enter baseline day" or "+ Enter testing day": body weight, optionally body fat % with its '
                   'method, and every food eaten that day with its grams. Atlas computes the nutrients.')
    settings = [{'id': 'protocol', 'label': 'Day kind (compatibility key)', 'type': 'text', 'default': 'day_training',
                 'help': 'Training days are compared with training days, rest days with rest days.'}]
    default_params = {'protocol': 'day_training'}
    limitations = [
        'One day of eating is a snapshot, not usual intake: day-to-day variation is large, especially for vitamins and '
        'minerals, so a single day below a reference intake does not mean a deficiency (NASEM, DRI: Applications in '
        'Dietary Assessment, 2000). Enter several typical days as baselines.',
        'The values depend on what the coach entered: forgotten snacks, drinks, oils and sauces, and guessed portions, '
        'are the biggest error. Weigh food where possible and use the same way of recording every day.',
        'Food values come from USDA FoodData Central SR Legacy (2018): generic foods, mostly as sold in the USA. '
        'Branded, fortified or local products can differ; supplements are not included.',
        'Body fat % differs between methods by several percentage points, so each method is compared only with itself '
        '(Ackland et al. 2012). Weigh at the same time of day, after voiding, before eating, in the same clothing.',
        'Reference ranges are context, not targets or a diagnosis. Concerns about low energy availability, disordered '
        'eating or deficiencies belong with a sports dietitian or doctor.',
    ]
    method_html = ('<p class="note">Each food\'s nutrients per 100 g (USDA FoodData Central SR Legacy, April 2018, public '
                   'domain) are multiplied by the grams eaten and summed for the day. Per-kg values divide by that day\'s '
                   'body weight. Fat share of energy = fat g x 9 / energy kcal x 100. A nutrient missing from the table for '
                   'foods that make up more than 10 % of the day\'s grams is not computed. Body fat % is kept per method. '
                   'Each day is compared with this athlete\'s earlier days of the same kind (training, rest, competition).</p>')

    def describe_inputs(self, names):
        ok = [n for n in names if n.lower().endswith('.json')]
        return {'ready': bool(ok), 'missing': [] if ok else ['the day (typed in the form)']}

    def clean(self, e):
        out = {'date': _date(e.get('date')),
               'body_mass_kg': _num(e.get('body_mass_kg'), 'Body weight (kg)', 25, 250, required=True),
               'body_fat_pct': _num(e.get('body_fat_pct'), 'Body fat %', 2, 60),
               'body_fat_method': str(e.get('body_fat_method') or '').strip().lower() or None,
               'sex': str(e.get('sex') or '').strip().lower() or None,
               'day_type': str(e.get('day_type') or 'training').strip().lower()}
        if out['body_fat_pct'] is not None and out['body_fat_method'] not in BF_METHODS:
            raise AdapterInputError('Say how body fat % was measured (DXA, Bod Pod, skinfolds, bioimpedance or other): '
                                    'methods are not comparable.')
        if out['sex'] not in (None, 'male', 'female'):
            raise AdapterInputError('Sex (for the reference intakes) must be male or female, or left empty.')
        if out['day_type'] not in DAY_TYPES:
            raise AdapterInputError(f'Kind of day must be one of {", ".join(DAY_TYPES)}.')
        items = e.get('foods') or []
        if not isinstance(items, list) or not items:
            raise AdapterInputError('Add at least one food with its grams.')
        if len(items) > MAX_FOODS:
            raise AdapterInputError(f'At most {MAX_FOODS} foods per day.')
        clean_items = []
        for i, it in enumerate(items, 1):
            if not isinstance(it, dict):
                raise AdapterInputError(f'Food {i} is not valid.')
            g = _num(it.get('grams'), f'Grams of food {i}', 0.1, 5000, required=True)
            fid = str(it.get('fdc_id') or '').strip()
            if not fid.isdigit():
                raise AdapterInputError(f'Food {i} ({str(it.get("name") or "")[:40]}) was not picked from the food list.')
            clean_items.append({'fdc_id': fid, 'grams': g, 'name': str(it.get('name') or '')[:200]})
        out['foods'] = clean_items
        return out

    def values_for(self, e):
        try:
            t = foods.totals(e['foods'])
        except KeyError as exc:
            st = foods.status()
            raise AdapterInputError(f'Food {exc.args[0]} is not in the food table on this server (table: {st["table"]}, '
                                    f'{st["foods"]} foods; full table download: {st["download"]}). Try again in a minute.') from None
        e['_totals'] = t
        v = {m.metric_id: None for m in METRICS}
        notes = []
        bm = e['body_mass_kg']
        v['body.mass_kg'] = bm
        if e['body_fat_pct'] is not None:
            v[f'body.fat_pct_{e["body_fat_method"]}'] = e['body_fat_pct']
        grams = t['grams'] or 1.0
        skipped = []

        def ok(key):
            share = t['missing_g'][key] / grams
            if share > MISSING_SHARE:
                skipped.append(LABEL[key][0])
                return None
            return t['total'][key]
        kcal, carb, prot, fat = ok('energy_kcal'), ok('carb_g'), ok('protein_g'), ok('fat_g')
        v['diet.energy_kcal'] = kcal
        v['diet.carb_g'], v['diet.protein_g'], v['diet.fat_g'] = carb, prot, fat
        if kcal is not None:
            v['diet.energy_kcal_per_kg'] = kcal / bm
        if carb is not None:
            v['diet.carb_g_per_kg'] = carb / bm
        if prot is not None:
            v['diet.protein_g_per_kg'] = prot / bm
        if fat is not None and kcal:
            v['diet.fat_pct_energy'] = fat * 9 / kcal * 100
        for k in OTHER:
            v[f'diet.{k}'] = ok(k)
        if skipped:
            notes.append('Not computed for this day because foods without a value in the table make up more than 10 % of the '
                         'grams: ' + ', '.join(skipped) + '.')
        partly = [LABEL[k][0] for k in foods.KEYS if 0 < t['missing_g'][k] / grams <= MISSING_SHARE and k != 'water_g']
        if partly:
            notes.append('Slight underestimate (a few grams of food had no value in the table): ' + ', '.join(partly) + '.')
        return v, notes, 'valid'

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        entry, other = split_files(folder, names)
        if other or not entry:
            raise AdapterInputError('A nutrition shelf holds one day typed in the form.')
        doc, fmeta = read_entry(folder / entry, self.part, family=FAMILY)
        e = self.clean(doc)
        vals, notes, quality = self.values_for(e)
        t = e.pop('_totals')
        st = foods.status()
        sess = {'session_id': f'{entry}#{e["date"] or 1}', 'date': e['date'], 'quality': quality, 'values': vals,
                'detail': {'entry': e, 'foods': t['foods'], 'missing_g': t['missing_g'], 'grams': t['grams']}}
        return {'engine_version': self.engine_version, 'params': params, 'sessions': [sess],
                'source': {'form': fmeta['form'], 'file': entry, 'synthetic': fmeta['synthetic'] or truthy(doc.get('synthetic')),
                           'food_table': f'USDA FoodData Central SR Legacy {foods.SOURCE["version"]} ({st["table"]} table)'},
                'detail': {'quality': quality}, 'notes': notes}

    def qc_rows(self, a):
        s = a['sessions'][0]['detail']
        e = s['entry']
        bf = (f'{e["body_fat_pct"]:g} % ({BF_METHODS[e["body_fat_method"]]})' if e['body_fat_pct'] is not None else 'not entered')
        return super().qc_rows(a) + [('Food table', a['source']['food_table']), ('Kind of day', e['day_type']),
                                     ('Foods / total grams', f'{len(e["foods"])} / {s["grams"]:.0f} g'),
                                     ('Body weight', f'{e["body_mass_kg"]:g} kg'), ('Body fat', bf),
                                     ('Sex for reference intakes', e['sex'] or 'not given (both shown)')]

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            d, v = sess['detail'], sess['values']
            e = d['entry']
            out.append(f'<h3>Day {esc(sess.get("date") or "undated")} ({esc(e["day_type"])} day)</h3>')
            rows = []
            for mid in ('body.mass_kg', *[f'body.fat_pct_{m}' for m in BF_METHODS], 'diet.energy_kcal', 'diet.energy_kcal_per_kg',
                        'diet.carb_g', 'diet.carb_g_per_kg', 'diet.protein_g', 'diet.protein_g_per_kg', 'diet.fat_g', 'diet.fat_pct_energy'):
                if v.get(mid) is None:
                    continue
                m = next(x for x in METRICS if x.metric_id == mid)
                ctx = SPORT.get(mid, (None, None, ''))[2]
                rows.append([esc(m.label), f'{num(v[mid])} {esc(m.unit)}', esc(ctx)])
            out.append(render.table(['Value', 'Result', 'Sport-nutrition context (not a target)'], rows))
            out.append('<h3>Vitamins, minerals and other nutrients</h3>')
            mrows = []
            for k in OTHER:
                val = v.get(f'diet.{k}')
                lab, unit = LABEL[k]
                ref = ''
                if k in DRI:
                    m_, f_, kind = DRI[k]
                    sex = e['sex']
                    if sex:
                        r = m_ if sex == 'male' else f_
                        ref = f'{kind} {r:g} {unit} ({sex})' + (f' · {val / r * 100:.0f} % of it' if val is not None else '')
                    else:
                        ref = f'{kind} {m_:g} (male) / {f_:g} (female) {unit}'
                ref = (ref + ' ' + DRI_NOTE.get(k, '')).strip()
                mrows.append([esc(lab), f'{num(val)} {esc(unit)}' if val is not None else 'not computed', esc(ref)])
            out.append(render.table(['Nutrient', 'This day', 'Dietary Reference Intake, adults 19-30 (context only)'], mrows))
            out.append('<h3>Foods entered</h3>')
            out.append(render.table(['Food (USDA FoodData Central)', 'Grams', 'Energy', 'Carb', 'Protein', 'Fat'],
                                    [[f'{esc(f["name"])} <small>FDC {esc(f["fdc_id"])}</small>', f'{f["grams"]:g}',
                                      f'{num(f["n"].get("energy_kcal"))} kcal', f'{num(f["n"].get("carb_g"))} g',
                                      f'{num(f["n"].get("protein_g"))} g', f'{num(f["n"].get("fat_g"))} g'] for f in d['foods']]))
        out.append('<div class="card"><strong>Not a diagnosis.</strong> One day of eating is not usual intake; reference '
                   'intakes and sport ranges are shown for context. Each value is compared with this athlete\'s own earlier '
                   'days. Questions about energy availability, deficiencies or eating habits belong with a sports dietitian '
                   'or doctor.</div>')
        return ''.join(out)


ADAPTER = NutritionAdapter()
