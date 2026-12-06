"""Import real public-dataset records into P01 through the app's own connectors and run every part.

Usage: python scripts/run_p01_public_datasets.py --base-url http://127.0.0.1:8765 [--research-only]

Everything goes through the HTTP API a person uses (directory, dataset connector, validation, jobs), so the
result is the same as clicking through the UI. Research-only datasets (the Malaga treadmill CPET tests) are
skipped unless --research-only is given: their licence forbids sharing, so never run them on a public server.
Prints one JSON line per run with the computed values from each report's evidence file.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import httpx

PLAN = {
    # repeated sessions of one person: earlier sessions -> Baseline shelves, latest -> Testing (athlete mode)
    'hrv': {'dataset': 'zenodo-21490601', 'runs': [{'athlete': 'Meditation study participant S04', 'participant': 'S04'},
                                                    {'athlete': 'Meditation study participant S09', 'participant': 'S09'}],
            'params': {'window_start_s': 0, 'window_s': 240}},
    # anonymous single tests (no person can be linked across tests): single mode
    'lactate': {'dataset': 'zenodo-10841412', 'runs': [{'athlete': 'Trinity test A537 (cycling)', 'test': 'A537'},
                                                        {'athlete': 'Trinity test A45 (running)', 'test': 'A45'},
                                                        {'athlete': 'Trinity test A1042 (running)', 'test': 'A1042'}],
                'protocol': 'cycle_3min_50w'},
    'biomarkers': {'dataset': 'physionet-mimic-iv-demo', 'runs': [{'athlete': 'MIMIC-IV demo patient 10015860', 'participant': '10015860'},
                                                                  {'athlete': 'MIMIC-IV demo patient 10014354', 'participant': '10014354'}]},
    # labelled SYNTHETIC athletes with repeated tests (no open data repeats these parts for one person)
    'lactate_synthetic': {'part': 'lactate', 'dataset': 'atlas-synthetic-p01',
                          'runs': [{'athlete': 'SYNTHETIC athlete SL01 (cycling)', 'participant': 'SL01'},
                                   {'athlete': 'SYNTHETIC athlete SL02 (running)', 'participant': 'SL02'},
                                   {'athlete': 'SYNTHETIC athlete SL03 (cycling)', 'participant': 'SL03'}]},
    'biomarkers_synthetic': {'part': 'biomarkers', 'dataset': 'atlas-synthetic-p01',
                             'runs': [{'athlete': 'SYNTHETIC athlete SB01', 'participant': 'SB01'},
                                      {'athlete': 'SYNTHETIC athlete SB02', 'participant': 'SB02'},
                                      {'athlete': 'SYNTHETIC athlete SB03', 'participant': 'SB03'}]},
    'vo2max': {'dataset': 'physionet-treadmill-cpet', 'research_only': True,
               'runs': [{'athlete': 'Treadmill CPET participant 506', 'participant': '506'},
                        {'athlete': 'Treadmill CPET participant 492', 'participant': '492'}]},
    'cardio_response': {'dataset': 'physionet-treadmill-cpet', 'research_only': True,
                        'runs': [{'athlete': 'Treadmill CPET participant 506', 'participant': '506'},
                                 {'athlete': 'Treadmill CPET participant 492', 'participant': '492'}]},
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base-url', default='http://127.0.0.1:8765')
    ap.add_argument('--research-only', action='store_true')
    ap.add_argument('--parts', default='hrv,lactate,biomarkers,lactate_synthetic,biomarkers_synthetic,vo2max,cardio_response')
    ap.add_argument('--team', default='Public datasets (real data)')
    ap.add_argument('--max-baselines', type=int, default=None,
                    help='keep only the N most recent earlier sessions as baselines (default: all of them)')
    args = ap.parse_args()
    c = httpx.Client(base_url=args.base_url.rstrip('/') + '/api/v3', timeout=600)

    def ok(r, code=(200, 201, 202)):
        if r.status_code not in code:
            raise SystemExit(f'{r.request.method} {r.request.url} -> {r.status_code} {r.text[:400]}')
        return r.json()

    teams = ok(c.get('/directory', params={'pipeline_id': 'P01'}))['teams']
    team = next((t for t in teams if t['name'] == args.team), None) or ok(c.post('/teams', json={'name': args.team}))
    athletes = {a['name']: a['id'] for t in teams if t['id'] == team['id'] for a in t['athletes']}

    def athlete(name):
        if name not in athletes:
            athletes[name] = ok(c.post('/athletes', json={'team_id': team['id'], 'name': name}))['id']
        return athletes[name]

    def wait(url, done):
        for _ in range(1200):
            b = ok(c.get(url))
            if b['status'] in done:
                return b
            time.sleep(0.5)
        raise SystemExit(f'timeout {url}')

    def load(aid, part, role, label, ds, record, protocol, ack):
        sid = ok(c.post('/shelves', json={'athlete_id': aid, 'pipeline_id': 'P01', 'module_id': part, 'role': role,
                                          'protocol': protocol, 'label': label}))['id']
        imp = ok(c.post('/imports', json={'shelf_id': sid, 'provider': 'dataset', 'dataset': ds, 'record': record,
                                          'acknowledge_license': ack}))
        res = wait(f'/imports/{imp["id"]}', ('ready', 'failed'))
        if res['status'] != 'ready':
            raise SystemExit(f'import {ds} {record} failed: {res["error"]}')
        return sid

    for key in [p for p in args.parts.split(',') if p]:
        spec = PLAN[key]
        part = spec.get('part', key)
        if spec.get('research_only') and not args.research_only:
            print(json.dumps({'part': part, 'skipped': 'research-only licence; run with --research-only on a private server'}))
            continue
        ds = spec['dataset']
        ack = bool(spec.get('research_only'))
        recs = ok(c.get(f'/datasets/{ds}/records', params={'module_id': part, 'acknowledge_license': ack}))
        rec_ids = [r['id'] for r in recs['records']]
        protocol = recs['dataset']['protocols'].get(part) or spec.get('protocol') or 'resting'
        for run in spec['runs']:
            aid = athlete(run['athlete'])
            if 'participant' in run:
                res = ok(c.post(f'/datasets/{ds}/series', json={'athlete_id': aid, 'module_id': part, 'participant': run['participant'],
                                                               'acknowledge_license': ack,
                                                               **({'max_baselines': args.max_baselines} if args.max_baselines else {})}))
                for sh in res['shelves']:
                    got = wait(f'/imports/{sh["import_id"]}', ('ready', 'failed'))
                    if got['status'] != 'ready':
                        raise SystemExit(f'import {ds} {sh["record"]} failed: {got["error"]}')
                test = res['shelves'][-1]['shelf_id']
                mode, target = 'athlete', aid
            else:
                record = run['test']
                if record not in rec_ids:
                    raise SystemExit(f'{record} is not in the {ds} manifest')
                test = load(aid, part, 'testing', f'Record {record}', ds, record, protocol, ack)
                mode, target = 'single', test
            params = {**spec.get('params', {}), 'protocol': protocol}
            v = ok(c.post('/jobs/validate', json={'mode': mode, 'target_id': target, 'pipeline_id': 'P01', 'module_id': part,
                                                  'test_shelf_id': test, 'params': params}))
            if not v['eligible']:
                raise SystemExit(f'{part} {run} not eligible: {v["reasons"]} {v.get("blocked")}')
            job = ok(c.post('/jobs', json={'mode': mode, 'target_id': target, 'pipeline_id': 'P01', 'module_id': part,
                                           'test_shelf_id': test, 'params': params}))
            j = wait(f'/jobs/{job["id"]}', ('completed', 'failed', 'interrupted'))
            if j['status'] != 'completed':
                raise SystemExit(f'{part} job failed: {j.get("error")} {j.get("result")}')
            for rid in j['report_ids']:
                ev = ok(c.get(f'/reports/{rid}/evidence'))
                rows = [{k: e.get(k) for k in ('metric_id', 'value', 'unit', 'baseline', 'z', 'flag')} for e in ev['evidence']]
                print(json.dumps({'part': part, 'dataset': ds, 'athlete': run['athlete'], 'mode': mode, 'report_id': rid,
                                  'baselines': len(res['shelves']) - 1 if mode == 'athlete' else 0,
                                  'quality': ev.get('quality'), 'evidence': rows}, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main())
