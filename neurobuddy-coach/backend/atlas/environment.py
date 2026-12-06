"""P08 Environment and context: weather, heat and travel / jet lag (owner request 2026-12-06 00:35Z).

Each baseline or testing session is one day for one athlete. The coach picks where the athlete trains, presses
"Source today's weather" (or types the values for another day) and can add a flight with its start and end city and
local departure and arrival times. Atlas keeps temperature, humidity, wind and the heat measures for the report and
works out the time zones crossed and how far the athlete is likely to be through adjusting to them.

Sources and formulas (all deterministic, nothing guessed):
- Weather: MET Norway Locationforecast 2.0 "compact" (api.met.no, data CC BY 4.0 / NLOD 2.0, "Data from MET Norway").
  The value used is the forecast hour nearest to the time of the request; that is a model forecast for the place,
  not a measurement at the training ground. Coordinates are sent with 4 decimals and responses are cached, as the
  MET terms of service require.
- Places and time zones: GeoNames cities15000 (CC BY 4.0) with the IANA time zone database (Python zoneinfo).
- Dew point: Magnus formula with Alduchov & Eskridge (1996) constants (a = 17.625, b = 243.04 C).
- Heat index: US National Weather Service algorithm (Rothfusz 1990 regression with the NWS adjustments; the simple
  Steadman form below 80 F). Categories from the NWS: caution 80-90 F, extreme caution 90-103 F, danger 103-124 F,
  extreme danger 125 F or more.
- Estimated WBGT: Australian Bureau of Meteorology approximation WBGT = 0.567 T + 0.393 e + 3.94 (e = water vapour
  pressure, hPa). It assumes moderately strong sun and light wind, so it is an estimate, not a measured WBGT.
- Jet lag: expected for flights across 3 or more time zones (Roach & Sargent, Front Physiol 2019;10:927); symptoms
  usually last about 1 day per time zone crossed, longer after eastward flights (Lee & Galvez, Sports Health
  2012;4:211-216). Atlas reports this as an estimate, together with the athlete's own 0-10 rating if given.

Entry JSON: {"atlas_entry": "p08.conditions/1", "date", "setting", "place_id", "place", "weather": {"temp_c",
"rh_pct", "wind_ms", "precip_mm", "cloud_pct", "source", "forecast_time", "fetched_at"}, "flight": {"from_id",
"to_id", "from", "to", "depart_local", "arrive_local"}, "jet_lag_rating", "synthetic"}.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import places, render
from .adapter_base import AdapterInputError, KIND_BY_METRIC
from .baseline import MetricConfig
from .perf_common import date as _date, num as _num, read_entry, split_files, truthy
from .recovery import _TypedAdapter
from .render import esc, num

FAMILY = 'p08'
SETTINGS = ('outdoor', 'indoor')
MET_URL = 'https://api.met.no/weatherapi/locationforecast/2.0/compact'
MET_CREDIT = 'Data from MET Norway (api.met.no), CC BY 4.0'
JETLAG_MIN_ZONES = 3

METRICS = [
    MetricConfig('env.temp_c', 'Air temperature', 'C', pct_meaningful=False),
    MetricConfig('env.rh_pct', 'Relative humidity', '%'),
    MetricConfig('env.dew_point_c', 'Dew point', 'C', pct_meaningful=False),
    MetricConfig('env.heat_index_c', 'Heat index (feels-like)', 'C', pct_meaningful=False),
    MetricConfig('env.wbgt_est_c', 'Estimated WBGT (sun, light wind)', 'C', pct_meaningful=False),
    MetricConfig('env.wind_ms', 'Wind speed', 'm/s'),
    MetricConfig('env.altitude_m', 'Altitude of the place', 'm', pct_meaningful=False),
    MetricConfig('travel.zones_crossed', 'Time zones crossed (last flight)', 'h', pct_meaningful=False),
    MetricConfig('travel.flight_h', 'Flight time (last flight)', 'h'),
    MetricConfig('travel.days_since_arrival', 'Days since arrival', 'days', pct_meaningful=False),
    MetricConfig('travel.adjust_days_left', 'Estimated days of adjustment left', 'days', pct_meaningful=False),
    MetricConfig('travel.jet_lag_rating', 'Jet lag rating (0 none - 10 severe, athlete)', 'points', pct_meaningful=False),
]
KIND_BY_METRIC.update({m.metric_id: 'measured-derived' for m in METRICS})
KIND_BY_METRIC.update({'env.temp_c': 'forecast', 'env.rh_pct': 'forecast', 'env.wind_ms': 'forecast',
                       'travel.jet_lag_rating': 'self-reported'})


# ------------------------------------------------------------------ formulas
def vapour_pressure_hpa(t_c: float, rh: float) -> float:
    return rh / 100 * 6.105 * math.exp(17.27 * t_c / (237.7 + t_c))


def dew_point_c(t_c: float, rh: float) -> float:
    a, b = 17.625, 243.04
    g = math.log(max(rh, 0.1) / 100) + a * t_c / (b + t_c)
    return b * g / (a - g)


def heat_index_c(t_c: float, rh: float) -> float:
    """NWS heat index (https://www.wpc.ncep.noaa.gov/html/heatindex_equation.shtml)."""
    t = t_c * 9 / 5 + 32
    hi = 0.5 * (t + 61.0 + (t - 68.0) * 1.2 + rh * 0.094)
    if (hi + t) / 2 >= 80:
        hi = (-42.379 + 2.04901523 * t + 10.14333127 * rh - 0.22475541 * t * rh - 0.00683783 * t * t
              - 0.05481717 * rh * rh + 0.00122874 * t * t * rh + 0.00085282 * t * rh * rh - 0.00000199 * t * t * rh * rh)
        if rh < 13 and 80 <= t <= 112:
            hi -= (13 - rh) / 4 * math.sqrt((17 - abs(t - 95)) / 17)
        elif rh > 85 and 80 <= t <= 87:
            hi += (rh - 85) / 10 * (87 - t) / 5
    return (hi - 32) * 5 / 9


def heat_index_category(hi_c: float) -> str:
    f = hi_c * 9 / 5 + 32
    if f >= 125:
        return 'NWS extreme danger (125 F or more)'
    if f >= 103:
        return 'NWS danger (103-124 F)'
    if f >= 90:
        return 'NWS extreme caution (90-103 F)'
    if f >= 80:
        return 'NWS caution (80-90 F)'
    return 'below the NWS caution level (80 F)'


def wbgt_estimate_c(t_c: float, rh: float) -> float:
    return 0.567 * t_c + 0.393 * vapour_pressure_hpa(t_c, rh) + 3.94


def _local(dt_text: str, tz: str, label: str) -> datetime:
    try:
        d = datetime.fromisoformat(str(dt_text).strip())
    except ValueError:
        raise AdapterInputError(f'{label}: use date and time like 2026-12-01T21:30.') from None
    return d.replace(tzinfo=ZoneInfo(tz))


def flight_summary(f: dict, session_date: str | None) -> dict:
    a, b = places.get(f['from_id']), places.get(f['to_id'])
    if a is None or b is None:
        raise AdapterInputError('Flight: pick the start and end city from the list.')
    dep = _local(f['depart_local'], a['timezone'], 'Departure (local time)')
    arr = _local(f['arrive_local'], b['timezone'], 'Arrival (local time)')
    hours = (arr - dep).total_seconds() / 3600
    if not 0.3 <= hours <= 30:
        raise AdapterInputError(f'Flight time works out at {hours:.1f} h from the local times: check the dates and times '
                                '(each is in the local time of its own city).')
    shift = (arr.utcoffset() - dep.utcoffset()).total_seconds() / 3600
    if shift > 12:
        shift -= 24
    elif shift < -12:
        shift += 24
    zones = abs(shift)
    direction = 'eastward' if shift > 0 else 'westward' if shift < 0 else 'same time zone'
    days_since = None
    if session_date:
        days_since = (date.fromisoformat(session_date) - arr.date()).days
    est = zones if zones >= JETLAG_MIN_ZONES else 0.0
    left = None if days_since is None else max(0.0, est - days_since)
    return {'from': places.label(a), 'to': places.label(b), 'from_tz': a['timezone'], 'to_tz': b['timezone'],
            'depart': dep.isoformat(timespec='minutes'), 'arrive': arr.isoformat(timespec='minutes'),
            'flight_h': hours, 'shift_h': shift, 'zones': zones, 'direction': direction, 'days_since': days_since,
            'est_days': est, 'days_left': left}


# ------------------------------------------------------------------ MET Norway (today's weather)
_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()


def _user_agent() -> str:
    contact = os.environ.get('ATLAS_WEATHER_CONTACT', '').strip()
    return 'AtlasWeatherClient/1.0' + (f' {contact}' if contact else '')


def fetch_met(lat: float, lon: float, opener=None) -> dict:
    """Raw MET compact JSON, cached until its Expires time (at least 10 minutes)."""
    key = (round(lat, 4), round(lon, 4))
    now = time.time()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and hit[0] > now:
            return hit[1]
    url = f'{MET_URL}?lat={key[0]:.4f}&lon={key[1]:.4f}'
    req = urllib.request.Request(url, headers={'User-Agent': _user_agent(), 'Accept-Encoding': 'identity'})
    with (opener or urllib.request.urlopen)(req, timeout=20) as r:
        doc = json.loads(r.read())
    with _CACHE_LOCK:
        _CACHE[key] = (now + 600, doc)
    return doc


def weather_now(place_id, opener=None, now: datetime | None = None) -> dict:
    p = places.get(place_id)
    if p is None:
        raise AdapterInputError('Pick the place from the list first.')
    try:
        doc = fetch_met(p['lat'], p['lon'], opener)
    except AdapterInputError:
        raise
    except Exception as exc:
        raise AdapterInputError(f'The weather service could not be reached ({type(exc).__name__}). Type the values instead.') from None
    series = (doc.get('properties') or {}).get('timeseries') or []
    if not series:
        raise AdapterInputError('The weather service returned no forecast for this place. Type the values instead.')
    now = now or datetime.now(timezone.utc)
    best = min(series, key=lambda s: abs((datetime.fromisoformat(s['time'].replace('Z', '+00:00')) - now).total_seconds()))
    inst = best['data']['instant']['details']
    nxt = (best['data'].get('next_1_hours') or {}).get('details') or {}
    tz = ZoneInfo(p['timezone'])
    today = now.astimezone(tz).date()
    temps = [s['data']['instant']['details'].get('air_temperature') for s in series
             if datetime.fromisoformat(s['time'].replace('Z', '+00:00')).astimezone(tz).date() == today]
    temps = [t for t in temps if t is not None]
    return {'place_id': str(p['geonameid']), 'place': places.label(p), 'temp_c': inst.get('air_temperature'),
            'rh_pct': inst.get('relative_humidity'), 'wind_ms': inst.get('wind_speed'),
            'cloud_pct': inst.get('cloud_area_fraction'), 'precip_mm': nxt.get('precipitation_amount'),
            'today_max_c': max(temps) if temps else None, 'today_min_c': min(temps) if temps else None,
            'forecast_time': best['time'], 'fetched_at': now.isoformat(timespec='seconds'),
            'local_date': today.isoformat(), 'source': 'met_norway', 'credit': MET_CREDIT,
            'model_updated': ((doc.get('properties') or {}).get('meta') or {}).get('updated_at')}


# ------------------------------------------------------------------ adapter
class EnvironmentAdapter(_TypedAdapter):
    pipeline_id = 'P08'
    module_id, name, part, noun = 'conditions', 'Weather, heat and travel', 'conditions', 'day'
    engine_version = 'atlas-environment/1.0.0'
    metrics = METRICS
    entry_form = 'conditions'
    entry_options = {'settings': list(SETTINGS)}
    intake_note = ('Use "+ Enter baseline day" or "+ Enter testing day": pick the place, press "Source today\'s weather" '
                   '(or type the values), and add the last flight if the athlete travelled.')
    settings = [{'id': 'protocol', 'label': 'Setting (compatibility key)', 'type': 'text', 'default': 'conditions_outdoor',
                 'help': 'Outdoor days are compared with outdoor days, indoor days with indoor days.'}]
    default_params = {'protocol': 'conditions_outdoor'}
    limitations = [
        '"Source today\'s weather" gives the MET Norway model forecast for the nearest hour at the city\'s coordinates. '
        'A stadium, track or gym can be hotter (sun, artificial turf, crowds) or cooler; a measured WBGT at the venue '
        'is better when heat matters.',
        'The WBGT here is the Bureau of Meteorology estimate from temperature and humidity, assuming strong sun and light '
        'wind. It is not a measured wet-bulb globe temperature and should not replace one for heat-policy decisions.',
        'Heat risk depends on acclimatisation, clothing, intensity and the athlete; heat policies (for example the ACSM '
        'consensus, Roberts et al., Curr Sports Med Rep 2021;20:470-484) use measured WBGT with local thresholds.',
        'Days of adjustment after a flight are a rule of thumb (about 1 day per time zone, longer eastward; Lee & Galvez '
        '2012). People differ, and light exposure, sleep and timing of the flight change it. The athlete\'s own jet-lag '
        'rating is the better signal.',
        'Comparing weather with the athlete\'s own baseline days says how unusual today\'s conditions are for this athlete; '
        'it is context for the other pipelines, not a judgement of the athlete.',
    ]
    method_html = ('<p class="note">Weather values are the MET Norway Locationforecast 2.0 forecast for the hour nearest the '
                   'request (or typed by the coach). Dew point: Magnus formula (Alduchov &amp; Eskridge 1996). Heat index: '
                   'NWS algorithm (Rothfusz regression with NWS adjustments). Estimated WBGT = 0.567 T + 0.393 e + 3.94 '
                   '(Australian Bureau of Meteorology). Time zones crossed = difference of the two cities\' UTC offsets at '
                   'the departure and arrival times (IANA time zones, daylight saving included). Jet lag is expected from 3 '
                   'time zones (Roach &amp; Sargent 2019); estimated adjustment = 1 day per time zone (Lee &amp; Galvez 2012) '
                   'minus the days since arrival. Each day is compared with the athlete\'s own baseline days of the same '
                   'setting. Places: GeoNames (CC BY 4.0). ' + esc(MET_CREDIT) + '.</p>')

    def describe_inputs(self, names):
        ok = [n for n in names if n.lower().endswith('.json')]
        return {'ready': bool(ok), 'missing': [] if ok else ['the day (typed in the form)']}

    def clean(self, e):
        out = {'date': _date(e.get('date')), 'setting': str(e.get('setting') or 'outdoor').strip().lower(),
               'place_id': str(e.get('place_id') or '').strip() or None, 'place': str(e.get('place') or '')[:120],
               'jet_lag_rating': _num(e.get('jet_lag_rating'), 'Jet lag rating', 0, 10)}
        if out['setting'] not in SETTINGS:
            raise AdapterInputError('Setting must be outdoor or indoor.')
        if out['place_id']:
            p = places.get(out['place_id'])
            if p is None:
                raise AdapterInputError('The place is not in the place list; pick it again.')
            out['place'] = places.label(p)
            out['altitude_m'] = p.get('elevation_m')
            out['timezone'] = p['timezone']
        w = e.get('weather') or {}
        if not isinstance(w, dict):
            raise AdapterInputError('Weather must be an object.')
        out['weather'] = {
            'temp_c': _num(w.get('temp_c'), 'Air temperature (C)', -50, 60),
            'rh_pct': _num(w.get('rh_pct'), 'Relative humidity (%)', 0, 100),
            'wind_ms': _num(w.get('wind_ms'), 'Wind speed (m/s)', 0, 80),
            'precip_mm': _num(w.get('precip_mm'), 'Rain in the hour (mm)', 0, 300),
            'cloud_pct': _num(w.get('cloud_pct'), 'Cloud cover (%)', 0, 100),
            'source': 'met_norway' if w.get('source') == 'met_norway' else 'typed',
            'forecast_time': str(w.get('forecast_time') or '')[:25], 'fetched_at': str(w.get('fetched_at') or '')[:32]}
        f = e.get('flight')
        out['flight'] = None
        if f:
            if not isinstance(f, dict) or not f.get('from_id') or not f.get('to_id'):
                raise AdapterInputError('Flight: pick both the start and the end city, or remove the flight.')
            if not f.get('depart_local') or not f.get('arrive_local'):
                raise AdapterInputError('Flight: enter the local departure and arrival date and time.')
            out['flight'] = {k: str(f.get(k) or '')[:40] for k in ('from_id', 'to_id', 'depart_local', 'arrive_local')}
        if out['weather']['temp_c'] is None and out['flight'] is None and out['jet_lag_rating'] is None:
            raise AdapterInputError('Enter the weather (or source it), a flight, or a jet lag rating.')
        if out['weather']['temp_c'] is not None and out['weather']['rh_pct'] is None:
            raise AdapterInputError('Relative humidity is needed with the temperature (heat index and WBGT use both).')
        return out

    def values_for(self, e):
        v = {m.metric_id: None for m in METRICS}
        notes = []
        w = e['weather']
        t, rh = w['temp_c'], w['rh_pct']
        if t is not None and rh is not None:
            v['env.temp_c'], v['env.rh_pct'] = t, rh
            v['env.dew_point_c'] = dew_point_c(t, rh)
            v['env.heat_index_c'] = heat_index_c(t, rh)
            v['env.wbgt_est_c'] = wbgt_estimate_c(t, rh)
            cat = heat_index_category(v['env.heat_index_c'])
            if not cat.startswith('below'):
                notes.append(f'Heat index {v["env.heat_index_c"]:.1f} C: {cat}. Check a measured WBGT at the venue and the '
                             'heat policy before hard sessions.')
        v['env.wind_ms'] = w['wind_ms']
        if e.get('altitude_m') is not None:
            v['env.altitude_m'] = float(e['altitude_m'])
            if e['altitude_m'] >= 1500:
                notes.append(f'{e["place"]} is about {e["altitude_m"]} m above sea level: endurance performance and '
                             'recovery can be affected above about 1,500 m.')
        if e['setting'] == 'indoor' and t is not None:
            notes.append('Indoor session: the outdoor weather is kept for context, the room can differ.')
        e['_flight'] = None
        if e['flight']:
            fs = flight_summary(e['flight'], e['date'])
            e['_flight'] = fs
            v['travel.zones_crossed'] = fs['zones']
            v['travel.flight_h'] = fs['flight_h']
            v['travel.days_since_arrival'] = fs['days_since']
            v['travel.adjust_days_left'] = fs['days_left']
            if fs['days_since'] is not None and fs['days_since'] < 0:
                raise AdapterInputError('The flight arrives after this day: check the dates.')
            if fs['zones'] >= JETLAG_MIN_ZONES and fs['days_left']:
                notes.append(f'Likely still adjusting to the new time zone (estimate): {fs["zones"]:g} time zones '
                             f'{fs["direction"]}, {fs["days_since"]} day(s) since arrival, about {fs["days_left"]:g} day(s) '
                             'of adjustment left' + (' (eastward trips usually take longer)' if fs['direction'] == 'eastward' else '') + '.')
            elif fs['zones'] < JETLAG_MIN_ZONES:
                notes.append(f'{fs["zones"]:g} time zone(s) crossed: jet lag is not expected below 3; travel fatigue from '
                             f'a {fs["flight_h"]:.1f} h flight can still matter.')
        else:
            v['travel.zones_crossed'] = 0.0
        v['travel.jet_lag_rating'] = e['jet_lag_rating']
        if e['jet_lag_rating'] is not None and e['jet_lag_rating'] >= 5:
            notes.append(f'The athlete rates jet lag {e["jet_lag_rating"]:g}/10.')
        return v, notes, 'valid'

    def analyze(self, folder: Path, names: list[str], params: dict) -> dict:
        entry, other = split_files(folder, names)
        if other or not entry:
            raise AdapterInputError('A weather and travel shelf holds one day typed in the form.')
        doc, fmeta = read_entry(folder / entry, self.part, family=FAMILY)
        e = self.clean(doc)
        vals, notes, quality = self.values_for(e)
        fl = e.pop('_flight')
        sess = {'session_id': f'{entry}#{e["date"] or 1}', 'date': e['date'], 'quality': quality, 'values': vals,
                'detail': {'entry': e, 'flight': fl}}
        return {'engine_version': self.engine_version, 'params': params, 'sessions': [sess],
                'source': {'form': fmeta['form'], 'file': entry, 'synthetic': fmeta['synthetic'] or truthy(doc.get('synthetic'))},
                'detail': {'quality': quality}, 'notes': notes}

    def qc_rows(self, a):
        e = a['sessions'][0]['detail']['entry']
        w = e['weather']
        src = ('MET Norway forecast for ' + (w['forecast_time'] or 'the nearest hour') + f' (fetched {w["fetched_at"]}); {MET_CREDIT}'
               if w['source'] == 'met_norway' else 'typed by the coach' if w['temp_c'] is not None else 'not entered')
        return super().qc_rows(a) + [('Place', f'{e["place"] or "not given"}' + (f' · {e.get("timezone")}' if e.get('timezone') else '')),
                                     ('Setting', e['setting']), ('Weather values', src),
                                     ('Places', 'GeoNames cities15000 (CC BY 4.0)')]

    def values_html(self, a):
        out = []
        for sess in a['sessions']:
            d, v = sess['detail'], sess['values']
            e = d['entry']
            out.append(f'<h3>{esc(sess.get("date") or "Undated")} · {esc(e["place"] or "place not given")} · {esc(e["setting"])}</h3>')
            rows = []
            hi = v.get('env.heat_index_c')
            ctx = {'env.heat_index_c': heat_index_category(hi) if hi is not None else '',
                   'env.wbgt_est_c': 'Estimate from temperature and humidity (sun, light wind); not a measured WBGT.',
                   'env.altitude_m': 'Effects on endurance usually start above about 1,500 m.' if (v.get('env.altitude_m') or 0) >= 1000 else '',
                   'travel.zones_crossed': 'Jet lag is expected from 3 time zones (Roach & Sargent 2019).',
                   'travel.adjust_days_left': 'Estimate: about 1 day per time zone, longer eastward (Lee & Galvez 2012).'}
            for m in METRICS:
                if v.get(m.metric_id) is None:
                    continue
                rows.append([esc(m.label), f'{num(v[m.metric_id])} {esc(m.unit)}', esc(ctx.get(m.metric_id, ''))])
            out.append(render.table(['Value', 'This day', 'Context (not a judgement)'], rows))
            w = e['weather']
            if w['precip_mm'] is not None or w['cloud_pct'] is not None:
                out.append(f'<p>Rain in the hour: {num(w["precip_mm"])} mm · cloud cover: {num(w["cloud_pct"])} %</p>')
            fl = d.get('flight')
            if fl:
                out.append('<h3>Flight</h3>')
                out.append(render.table(['Item', 'Value'], [
                    ['From', f'{esc(fl["from"])} ({esc(fl["from_tz"])}), departs {esc(fl["depart"])}'],
                    ['To', f'{esc(fl["to"])} ({esc(fl["to_tz"])}), arrives {esc(fl["arrive"])}'],
                    ['Flight time', f'{fl["flight_h"]:.1f} h'],
                    ['Time shift', f'{fl["shift_h"]:+g} h ({esc(fl["direction"])})'],
                    ['Days since arrival', num(fl['days_since'])],
                    ['Estimated days of adjustment left', num(fl['days_left'])]]))
        out.append('<div class="card"><strong>Context, not a diagnosis.</strong> Weather is a forecast for the city and the '
                   'heat measures are estimates; jet-lag days are a rule of thumb. Read them with the athlete\'s sleep, '
                   'wellness and performance results from the other pipelines.</div>')
        return ''.join(out)


ADAPTER = EnvironmentAdapter()
