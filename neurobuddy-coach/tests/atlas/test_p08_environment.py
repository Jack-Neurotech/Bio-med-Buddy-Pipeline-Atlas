"""P08 weather, heat and travel (owner 2026-12-06 00:35Z): place + today's weather (MET Norway) or typed values, and
the last flight for time zones crossed and jet lag."""
import io
import json
from datetime import datetime, timezone

import pytest

from backend.atlas import environment as env, places, registry, synthetic_p08
from backend.atlas.adapter_base import AdapterInputError

from test_atlas_api import cli, wait  # noqa: F401

AD = env.ADAPTER
NYC, LON, TYO, DEN = '5128581', '2643743', '1850147', '5419384'


def test_heat_formulas_known_answers():
    # NWS heat index table: 96 F / 50 % -> about 108 F; 35 C / 50 % -> 105 F = 40.6 C
    assert env.heat_index_c(35, 50) == pytest.approx(40.7, abs=0.2)
    assert env.heat_index_category(env.heat_index_c(35, 50)) == 'NWS danger (103-124 F)'
    assert env.heat_index_c(15, 50) < 15.5                       # cool air: the simple formula, about the air temperature
    assert env.dew_point_c(25, 50) == pytest.approx(13.9, abs=0.1)  # Magnus, Alduchov & Eskridge
    e = 0.60 * 6.105 * 2.718281828 ** (17.27 * 30 / (237.7 + 30))
    assert env.wbgt_estimate_c(30, 60) == pytest.approx(0.567 * 30 + 0.393 * e + 3.94)


def test_flight_time_zones_and_adjustment():
    f = env.flight_summary({'from_id': NYC, 'to_id': LON, 'depart_local': '2026-12-01T19:00', 'arrive_local': '2026-12-02T07:00'}, '2026-12-04')
    assert (f['flight_h'], f['shift_h'], f['direction'], f['days_since'], f['days_left']) == (7.0, 5.0, 'eastward', 2, 3.0)
    # summer time: London is UTC+1 in July, New York UTC-4 -> still 5 h; Tokyo from London in October (BST) is 8 h
    f = env.flight_summary({'from_id': LON, 'to_id': TYO, 'depart_local': '2026-10-01T19:00', 'arrive_local': '2026-10-02T16:00'}, '2026-10-02')
    assert f['shift_h'] == 8.0 and f['flight_h'] == 13.0
    f = env.flight_summary({'from_id': LON, 'to_id': TYO, 'depart_local': '2026-11-01T19:00', 'arrive_local': '2026-11-02T16:00'}, '2026-11-02')
    assert f['shift_h'] == 9.0 and f['flight_h'] == 12.0    # after the clocks change in Europe
    w = env.flight_summary({'from_id': LON, 'to_id': NYC, 'depart_local': '2026-12-01T10:00', 'arrive_local': '2026-12-01T13:00'}, '2026-12-01')
    assert w['direction'] == 'westward' and w['shift_h'] == -5.0 and w['days_left'] == 5.0
    short = env.flight_summary({'from_id': NYC, 'to_id': DEN, 'depart_local': '2026-12-01T08:00', 'arrive_local': '2026-12-01T10:30'}, '2026-12-03')
    assert short['zones'] == 2.0 and short['est_days'] == 0
    with pytest.raises(AdapterInputError, match='Flight time'):
        env.flight_summary({'from_id': NYC, 'to_id': LON, 'depart_local': '2026-12-02T19:00', 'arrive_local': '2026-12-01T07:00'}, None)


def test_entry_values_and_notes():
    e = AD.clean({'date': '2026-12-04', 'place_id': LON, 'weather': {'temp_c': 34, 'rh_pct': 60},
                  'flight': {'from_id': NYC, 'to_id': LON, 'depart_local': '2026-12-01T19:00', 'arrive_local': '2026-12-02T07:00'},
                  'jet_lag_rating': 6})
    v, notes, _ = AD.values_for(e)
    assert v['travel.zones_crossed'] == 5 and v['travel.adjust_days_left'] == 3 and v['env.altitude_m'] == 25
    assert any('still adjusting' in n for n in notes) and any('Heat index' in n for n in notes)
    with pytest.raises(AdapterInputError, match='humidity'):
        AD.clean({'weather': {'temp_c': 20}})
    with pytest.raises(AdapterInputError, match='Enter the weather'):
        AD.clean({'date': '2026-12-01'})
    e = AD.clean({'date': '2026-12-01', 'place_id': DEN, 'weather': {'temp_c': 10, 'rh_pct': 30}})
    v, notes, _ = AD.values_for(e)
    assert v['env.altitude_m'] == 1609 and v['travel.zones_crossed'] == 0 and any('1,500 m' in n for n in notes)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_weather_now_picks_nearest_hour_and_keeps_credit():
    doc = {'properties': {'meta': {'updated_at': '2026-12-06T00:00:00Z'}, 'timeseries': [
        {'time': '2026-12-06T12:00:00Z', 'data': {'instant': {'details': {'air_temperature': 9.0, 'relative_humidity': 80.0, 'wind_speed': 4.0}},
                                                  'next_1_hours': {'details': {'precipitation_amount': 0.2}}}},
        {'time': '2026-12-06T13:00:00Z', 'data': {'instant': {'details': {'air_temperature': 11.0, 'relative_humidity': 70.0, 'wind_speed': 5.0}}}},
        {'time': '2026-12-06T23:00:00Z', 'data': {'instant': {'details': {'air_temperature': 4.0, 'relative_humidity': 90.0, 'wind_speed': 2.0}}}}]}}
    seen = {}

    def opener(req, timeout):
        seen['url'], seen['ua'] = req.full_url, req.get_header('User-agent')
        return _Resp(json.dumps(doc).encode())
    env._CACHE.clear()
    w = env.weather_now(LON, opener=opener, now=datetime(2026, 12, 6, 12, 20, tzinfo=timezone.utc))
    assert (w['temp_c'], w['rh_pct'], w['precip_mm'], w['today_max_c'], w['today_min_c']) == (9.0, 80.0, 0.2, 11.0, 4.0)
    assert 'lat=51.5085&lon=-0.1257' in seen['url'] and seen['ua'].startswith('AtlasWeatherClient')
    assert 'MET Norway' in w['credit'] and w['source'] == 'met_norway'


def test_places_search():
    assert places.search('denver')[0]['label'] == 'Denver, US (CO)'
    assert places.search('london')[0]['country'] == 'GB'
    assert places.search('') == []


def test_synthetic_series_and_api(cli):
    p = next(x for x in cli.get('/api/v3/pipelines').json()['pipelines'] if x['id'] == 'P08')
    assert {x['id']: x for x in p['modules']}['conditions']['status'] == 'implemented' and registry.pipeline_of('conditions') == 'P08'
    assert next(x for x in cli.get('/api/v3/pipelines').json()['pipelines'] if x['id'] == 'P10')['hidden'] is True
    assert cli.get('/api/v3/places?q=tokyo').json()['places'][0]['timezone'] == 'Asia/Tokyo'
    team = cli.post('/api/v3/teams', json={'name': 'P08 WX03'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'Synthetic WX03'}).json()['id']
    res = cli.post('/api/v3/datasets/atlas-synthetic-p08/series', json={'athlete_id': ath, 'module_id': 'conditions', 'participant': 'WX03'})
    assert res.status_code == 202, res.text
    for sh in res.json()['shelves']:
        assert wait(cli, f'/api/v3/imports/{sh["import_id"]}')['status'] == 'ready'
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P08', 'module_id': 'conditions', 'params': {}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=120)
    assert j['status'] == 'completed', j
    rid = j['report_ids'][0]
    ev = {e['metric_id']: e for e in cli.get(f'/api/v3/reports/{rid}/evidence').json()['evidence']}
    assert ev['travel.adjust_days_left']['value'] == 7.0     # 9 zones east, tested 2 days after landing
    html = cli.get(f'/api/v3/reports/{rid}/html').text
    assert 'SYNTHETIC' in html and 'still adjusting' in html and 'GeoNames' in html
