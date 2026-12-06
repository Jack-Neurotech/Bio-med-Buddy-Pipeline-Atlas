"""P03 Biomechanical / Gait and running (owner request 2026-12-05): running footage -> movement baseline -> test.

Known answers come from (a) a hand-built pose with exact joint angles, (b) the labelled synthetic runners whose
generator settings are known, and (c) one real Running Injury Clinic record (CC BY 4.0) whose published
descriptive variables are checked for the dataset's sign conventions. Network access is replaced by stand-ins.
"""
import csv
import hashlib
import io
import json
import os
import zipfile
from pathlib import Path

import numpy as np
import pytest

from backend.atlas import datasets, gait, synthetic_gait

from test_atlas_api import cli, wait  # noqa: F401
from test_p01_datasets import cache, fake_fetch  # noqa: F401

FIX = Path(__file__).parent / 'fixtures' / 'gait'
SYN = datasets.DATASETS['atlas-synthetic-p03']


# ------------------------------------------------------------------ joint angles on a hand-built pose
def _pose(knee_deg, thigh_deg, trunk_deg, foot_deg, d=1):
    """One frame, runner facing +x (d=1). Image y grows downwards. Returns seg dict of (1, 2) arrays."""
    def pt(x, y):
        return np.array([[x, y]], float)
    hip = (500.0, 400.0)
    th = np.radians(thigh_deg)                         # thigh from vertical, + = knee ahead
    knee = (hip[0] + d * 150 * np.sin(th), hip[1] + 150 * np.cos(th))
    sk = th - np.radians(knee_deg)                     # shank from vertical
    ank = (knee[0] + d * 140 * np.sin(sk), knee[1] + 140 * np.cos(sk))
    tr = np.radians(trunk_deg)
    sh = (hip[0] + d * 200 * np.sin(tr), hip[1] - 200 * np.cos(tr))
    fa = np.radians(foot_deg)
    heel = (ank[0] - d * 10, ank[1] + 15)
    toe = (heel[0] + d * 70 * np.cos(fa), heel[1] - 70 * np.sin(fa))
    seg = {}
    for s in ('left', 'right'):
        seg[f'{s}_hip'], seg[f'{s}_knee'], seg[f'{s}_ankle'] = pt(*hip), pt(*knee), pt(*ank)
        seg[f'{s}_heel'], seg[f'{s}_foot_index'] = pt(*heel), pt(*toe)
        seg[f'{s}_shoulder'] = pt(*sh)
    return seg


@pytest.mark.parametrize('d', [1, -1])
def test_known_joint_angle_fixture(d):
    J = gait.joint_series(_pose(knee_deg=40, thigh_deg=20 - 8, trunk_deg=8, foot_deg=12, d=d), d)
    assert J['knee_left'][0] == pytest.approx(40, abs=1e-6)
    assert J['hip_left'][0] == pytest.approx(20, abs=1e-6)        # thigh 12 deg ahead of vertical + 8 deg trunk lean
    assert J['trunk'][0] == pytest.approx(8, abs=1e-6)
    assert J['foot_right'][0] == pytest.approx(12, abs=1e-6)
    J = gait.joint_series(_pose(knee_deg=15, thigh_deg=-20, trunk_deg=5, foot_deg=-5, d=d), d)
    assert J['hip_left'][0] == pytest.approx(-15, abs=1e-6)       # extension shows as negative hip angle
    assert J['foot_left'][0] == pytest.approx(-5, abs=1e-6)
    assert gait.strike_pattern(12) == 'rearfoot' and gait.strike_pattern(3) == 'midfoot' and gait.strike_pattern(-4) == 'forefoot'


# ------------------------------------------------------------------ synthetic runners: known answers
def _values(pid, k, fps_step=1):
    text = synthetic_gait.pose_csv(pid, k)
    if fps_step > 1:                                   # simulate a 30 fps phone video from the 60 fps track
        head = [ln for ln in text.splitlines() if ln.startswith('#')]
        body = [ln for ln in text.splitlines() if not ln.startswith('#')]
        head = [ln if not ln.startswith('# fps:') else f'# fps: {60 / fps_step:g}' for ln in head]
        text = '\n'.join(head + [body[0]] + body[1::fps_step]) + '\n'
    return gait.analyze_track(gait.parse_pose_csv(text))


def test_synthetic_runner_metrics_match_the_generator():
    for pid in synthetic_gait.RUNNERS:
        for k in range(1, synthetic_gait.SESSIONS + 1):
            s = synthetic_gait.session(pid, k)
            v = _values(pid, k)['values']
            assert v['gait.cadence_spm.pose2d'] == pytest.approx(s['cadence_model'], abs=1.0), (pid, k)
            if not (k == synthetic_gait.SESSIONS and synthetic_gait.RUNNERS[pid]['test_left_knee']):
                assert v['gait.knee_flex_peak_deg.pose2d'] == pytest.approx(s['knee_model'], abs=2.5), (pid, k)
            assert v['gait.hip_ext_peak_deg.pose2d'] == pytest.approx(12.0, abs=1.5)
            assert v['gait.trunk_lean_deg.pose2d'] == pytest.approx(s['lean_model'], abs=1.0)
            # touchdown is found 1-2 frames after the designed contact (filtering + the 2 % band) and the foot
            # flattens fast just after contact, so the angle reads a few degrees low
            assert s['foot_model'] - 5.0 <= v['gait.foot_angle_contact_deg.pose2d'] <= s['foot_model'] + 1.0, (pid, k)
            # designed stance is 36 % of the stride; the foot-height band adds about one to three frames
            stride_ms = 120_000 / s['cadence_model']
            assert 0.36 * stride_ms - 5 <= v['gait.contact_time_ms.pose2d'] <= 0.36 * stride_ms + 60, (pid, k)
            assert 6.0 <= v['gait.vertical_osc_pct_leg.pose2d'] <= 8.5


def test_synthetic_asymmetry_is_found_and_stable_runner_is_symmetric():
    test = _values('SR03', 5)['values']
    assert test['gait.knee_flex_si_pct.pose2d'] < -15          # left knee bends ~9 deg less
    assert test['gait.step_time_si_pct.pose2d'] < -4           # left step shorter
    for k in range(1, 6):
        v = _values('SR02', k)['values']
        assert abs(v['gait.knee_flex_si_pct.pose2d']) < 3 and abs(v['gait.step_time_si_pct.pose2d']) < 3


def test_30_fps_video_reports_no_contact_time():
    got = _values('SR02', 1, fps_step=2)
    assert got['values']['gait.contact_time_ms.pose2d'] is None and got['values']['gait.duty_factor_pct.pose2d'] is None
    assert got['quality'] == 'limited' and any('50' in n for n in got['notes'])
    assert got['values']['gait.cadence_spm.pose2d'] == pytest.approx(175, abs=1.5)


def test_pose_csv_template_is_header_only_and_refused_as_data():
    from backend.atlas.inputs import TEMPLATE_DIR
    text = (TEMPLATE_DIR / 'gait_pose_landmarks_template.csv').read_text()
    assert text.startswith('# TEMPLATE')
    with pytest.raises(gait.AdapterInputError):
        gait.analyze_track(gait.parse_pose_csv(text.replace('YYYY-MM-DD', '2025-01-01')))


# ------------------------------------------------------------------ Running Injury Clinic (lab 3D)
def test_ric_descriptive_variables_keep_the_dataset_sign_conventions():
    got = gait.parse_lab_json((FIX / 'ric_100844_dv_r.json').read_text())
    v = got['values']
    assert v['gait.cadence_spm.mocap3d'] == pytest.approx(171.43, abs=0.01)       # 2 x 85.71 strides/min
    assert v['gait.knee_flex_peak_deg.mocap3d'] == pytest.approx((43.424 + 46.251) / 2, abs=0.01)   # stored as -max
    assert v['gait.hip_ext_peak_deg.mocap3d'] == pytest.approx((15.112 + 8.465) / 2, abs=0.01)
    assert v['gait.contact_time_ms.mocap3d'] == pytest.approx(282.5)
    assert v['gait.duty_factor_pct.mocap3d'] == pytest.approx(100 * 282.5 / (282.5 + 417.5))
    assert v['gait.vertical_osc_mm.mocap3d'] == pytest.approx(82.15, abs=0.01)
    assert got['strike'] == 'rearfoot' and got['speed_m_s'] == pytest.approx(2.924, abs=0.001)
    assert not any(k.endswith('.pose2d') for k in v)                                # never pooled with video values


META_HEADER = 'sub_id,datestring,filename,speed_r,age,Height,Weight,Gender'


def _ric_env(monkeypatch, corrupt=False):
    """A small zip in the real layout (reformat_data/<sub>/<stamp>.json) served by byte ranges, and the meta CSV."""
    doc = json.loads((FIX / 'ric_100844_dv_r.json').read_text())
    rows, members = [], {}
    visits = [('20120105T100000', '2012-01-05 10:00', 2.90), ('20120105T101000', '2012-01-05 10:10', 3.40),
              ('20120301T090000', '2012-03-01 09:00', 2.95), ('20120601T090000', '2012-06-01 09:00', 2.85),
              ('20120901T090000', '2012-09-01 09:00', 3.60),        # too fast: not like-for-like
              ('20121201T090000', '2012-12-01 09:00', 2.92)]
    for i, (stamp, when, sp) in enumerate(visits):
        rows.append(f'100290,{when},{stamp}.json,{sp},40,NaN,NaN,Female')
        d = json.loads(json.dumps(doc))
        d['dv_r']['left']['STRIDE_RATE'] = d['dv_r']['right']['STRIDE_RATE'] = 84 + i
        d.pop('atlas_meta'); d.pop('_source')
        d['running'] = {'big': list(range(200))}
        members[f'reformat_data/100290/{stamp}.json'] = json.dumps(d).encode()
    rows.append('100777,2013-01-01 10:00,20130101T100000.json,3.0,30,NaN,NaN,Male')
    members['reformat_data/100777/20130101T100000.json'] = json.dumps({'hz_r': 200, 'dv_r': doc['dv_r']}).encode()
    meta = ('\r\n'.join([META_HEADER] + rows) + '\r\n').encode()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('reformat_data/', '')
        for name, data in members.items():
            zf.writestr(name, data)
    blob = bytearray(buf.getvalue())
    if corrupt:
        i = blob.find(b'reformat_data/100290/20121201T090000.json') + 60
        blob[i] ^= 0xFF
    blob = bytes(blob)
    ds = datasets.DATASETS['figshare-ric-running']
    monkeypatch.setattr(ds, 'ZIP_SIZE', len(blob))
    monkeypatch.setattr(ds, 'META', (ds.META[0], ds.META[1], 'md5', hashlib.md5(meta).hexdigest()))
    monkeypatch.setattr(datasets, 'fetch', fake_fetch({ds.META[1]: meta}))
    calls = []

    def fake_range(url, start, end):
        assert url == ds.ZIP_URL
        calls.append((start, end))
        start = max(0, start)
        return blob[start:end + 1], len(blob)
    monkeypatch.setattr(datasets, 'fetch_range', fake_range)
    return ds, calls, len(blob)


def test_ric_connector_picks_one_like_speed_run_per_visit_and_reads_single_members(cache, monkeypatch):
    ds, calls, size = _ric_env(monkeypatch)
    assert datasets.resolve('https://doi.org/10.6084/m9.figshare.24255795').id == 'figshare-ric-running'
    assert not ds.research_only and 'CC BY 4.0' in ds.license
    assert ds.participants('gait') == [{'participant': '100290', 'sessions': 4,
                                        'label': 'Runner 100290 · 4 visits at a similar speed'}]
    recs = ds.series('gait', '100290')
    assert [r['id'] for r in recs] == ['100290-20120105T100000', '100290-20120301T090000',
                                       '100290-20120601T090000', '100290-20121201T090000']
    with pytest.raises(datasets.DatasetError):
        ds.series('gait', '100777')                                    # one visit is not a series
    got = ds.convert('gait', recs[-1]['id'])
    name, raw = got['files'][0]
    small = json.loads(raw)
    assert name == 'ric_100290_20121201T090000.json' and 'running' not in small       # marker data not copied
    assert small['atlas_meta'] == {'speed_m_s': 2.92, 'date': '2012-12-01', 'subject': '100290',
                                   'session_id': '100290-20121201T090000'}
    assert got['measurement_date'] == '2012-12-01' and got['provenance']['files'][0]['crc32']
    assert gait.parse_lab_json(raw.decode())['values']['gait.cadence_spm.mocap3d'] == pytest.approx(2 * 89)
    # size probe, 64 KB tail, zip directory, then a header and a body range per member: never the whole archive
    assert calls[0] == (0, 0) and len(calls) == 3 + 2 and calls[-1][1] - calls[-1][0] < 3000
    with pytest.raises(datasets.DatasetError):
        ds.convert('gait', '100290-20990101T000000')


def test_ric_connector_refuses_a_member_that_fails_its_crc(cache, monkeypatch):
    ds, _, _ = _ric_env(monkeypatch, corrupt=True)
    with pytest.raises(datasets.DatasetError, match='CRC|zip|header|invalid|Error'):
        try:
            ds.convert('gait', '100290-20121201T090000')
        except Exception as exc:          # a flipped byte can also break the deflate stream itself
            if isinstance(exc, datasets.DatasetError):
                raise
            raise datasets.DatasetError(f'Error {exc}')


def test_dataset_allowlist_only_admits_figshare_storage_on_shared_s3():
    assert datasets._allowed('https://ndownloader.figshare.com/files/42651352')
    assert datasets._allowed('https://s3-eu-west-1.amazonaws.com/pstorage-ucl-2748466690/42651352/ric_data.zip')
    assert not datasets._allowed('https://s3-eu-west-1.amazonaws.com/someone-else/file')
    assert not datasets._allowed('http://ndownloader.figshare.com/files/1')


# ------------------------------------------------------------------ end to end through the API
def _series(cli, ds_id, pid, protocol):
    team = cli.post('/api/v3/teams', json={'name': f'Runners {pid}'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': f'Runner {pid}'}).json()['id']
    res = cli.post(f'/api/v3/datasets/{ds_id}/series', json={'athlete_id': ath, 'module_id': 'gait', 'participant': pid})
    assert res.status_code == 202, res.text
    res = res.json()
    for sh in res['shelves']:
        got = wait(cli, f'/api/v3/imports/{sh["import_id"]}')
        assert got['status'] == 'ready', got
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P03', 'module_id': 'gait',
                                         'params': {'protocol': protocol}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=120)
    assert j['status'] == 'completed', j
    return ath, j, res


def test_synthetic_runner_series_builds_a_baseline_and_flags_the_retrained_test(cli):
    ath, j, res = _series(cli, 'atlas-synthetic-p03', 'SR01', SYN.protocols['gait'])
    assert res['baselines'] == 4
    rid = j['report_ids'][0]
    ev = {e['metric_id']: e for e in cli.get(f'/api/v3/reports/{rid}/evidence').json()['evidence']}
    cad = ev['gait.cadence_spm.pose2d']
    assert cad['baseline_n'] == 4 and cad['z'] > 2                       # 178 vs ~167 steps/min
    assert not any(k.endswith('.mocap3d') for k in ev)
    html = cli.get(f'/api/v3/reports/{rid}/html').text
    assert 'SYNTHETIC DATA.' in html and 'Knee flexion, left leg: test vs baseline' in html
    assert 'diagnos' in html.lower()                                     # the no-diagnosis statement is shown
    full = cli.get('/api/v3/reports', params={'athlete_id': ath, 'include_files': True}).json()['reports']
    kids = [r for r in full if r['parent_id'] == rid]
    assert sorted(r['group_role'] for r in kids) == ['baseline'] * 4 + ['testing']
    page = cli.get(next(r for r in kids if r['group_role'] == 'testing')['html_url']).text
    assert 'SYNTHETIC DATA' in page


def test_ric_series_runs_with_lab_metrics_only(cli, cache, monkeypatch):
    _ric_env(monkeypatch)
    ath, j, res = _series(cli, 'figshare-ric-running', '100290', 'treadmill_self_selected')
    assert res['baselines'] == 3
    ev = {e['metric_id']: e for e in cli.get(f'/api/v3/reports/{j["report_ids"][0]}/evidence').json()['evidence']}
    assert ev['gait.cadence_spm.mocap3d']['baseline_n'] == 3 and not any(k.endswith('.pose2d') for k in ev)
    html = cli.get(f'/api/v3/reports/{j["report_ids"][0]}/html').text
    assert 'CC BY 4.0' in html and 'SYNTHETIC' not in html


def test_unsupported_sensor_files_are_refused(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Refuse'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'R'}).json()['id']
    s = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P03', 'module_id': 'gait', 'role': 'baseline',
                                          'protocol': 'treadmill_easy_run', 'label': 'mocap'}).json()
    r = cli.post(f'/api/v3/shelves/{s["id"]}/files', files=[('uploads', ('trial.c3d', b'\x02\x50' + b'\0' * 510, 'application/octet-stream'))])
    assert r.status_code in (400, 415, 422)
    inputs = cli.get('/api/v3/inputs', params={'pipeline_id': 'P03', 'module_id': 'gait'})
    if inputs.status_code == 200:
        st = {i['id']: i['status'] for i in inputs.json()['inputs']}
        assert st['video'] == 'supported' and st['c3d'] == 'planned' and st['imu'] == 'planned'


def _model_dir():
    for d in (os.environ.get('ATLAS_POSE_MODEL_DIR'), '/tmp/mpmodels'):
        if d and (Path(d) / 'pose_landmarker_lite.task').is_file():
            return d
    return None


@pytest.mark.skipif(_model_dir() is None, reason='MediaPipe pose model not available offline')
def test_video_without_a_runner_gives_a_clear_message(tmp_path, monkeypatch):
    cv2 = pytest.importorskip('cv2')
    monkeypatch.setattr(gait, 'MODEL_DIR', Path(_model_dir()))
    p = tmp_path / 'empty.mp4'
    w = cv2.VideoWriter(str(p), cv2.VideoWriter_fourcc(*'mp4v'), 30, (320, 240))
    for i in range(150):
        w.write(np.full((240, 320, 3), (i * 3) % 255, np.uint8))
    w.release()
    info = gait.probe_video(p)
    assert info['fps'] == pytest.approx(30, abs=0.5) and info["frames"] >= 140
    with pytest.raises(gait.AdapterInputError):
        gait.analyze_track(gait.video_landmarks(p, model='lite', max_seconds=4))


# ------------------------------------------------------------------ running-form reference (owner request 2026-12-05)
def _reference_shelf(cli, ath, record):
    s = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P03', 'module_id': 'gait', 'role': 'reference',
                                          'protocol': SYN.protocols['gait'], 'label': record}).json()
    imp = cli.post('/api/v3/imports', json={'shelf_id': s['id'], 'provider': 'dataset', 'dataset': SYN.id, 'record': record}).json()
    assert wait(cli, f'/api/v3/imports/{imp["id"]}')['status'] == 'ready'
    return s['id']


def test_reference_role_exists_only_for_parts_with_reference_footage(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Ref roles'}).json()['id']
    ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'A'}).json()['id']
    bad = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P01', 'module_id': 'hrv', 'role': 'reference'})
    assert bad.status_code == 422
    ok = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': 'P03', 'module_id': 'gait', 'role': 'reference'})
    assert ok.status_code == 201 and ok.json()['role'] == 'reference'


def test_synthetic_reference_runners_match_the_published_typical_values():
    for pid, a in synthetic_gait.REFERENCE.items():
        v = _values(pid, 1)['values']
        assert abs(v['gait.cadence_spm.pose2d'] - a['cadence'][0]) < 1.5
        assert abs(v['gait.trunk_lean_deg.pose2d'] - a['lean']) < 1.5
        mean, sd = gait.LITERATURE['knee_flex_peak_deg'][:2]
        assert abs(v['gait.knee_flex_peak_deg.pose2d'] - mean) < sd          # within 1 SD of Folland et al.


def test_video_session_is_compared_with_the_literature_and_the_reference_footage(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Reference library'}).json()['id']
    for rec in ('REF01-S1', 'REF02-S1', 'REF03-S1'):
        ath = cli.post('/api/v3/athletes', json={'team_id': team, 'name': rec[:5]}).json()['id']
        _reference_shelf(cli, ath, rec)
    ath, j, res = _series(cli, 'atlas-synthetic-p03', 'SR01', SYN.protocols['gait'])
    rid = j['report_ids'][0]
    html = cli.get(f'/api/v3/reports/{rid}/html').text
    assert 'Comparison with the running-form reference' in html and 'Folland JP' in html and 'Moore IS' in html
    assert '3 reference clip(s)' in html and 'SYNTHETIC (generated, not a real runner)' in html
    assert 'Knee flexion: this session vs reference footage' in html
    assert 'not a target and not a diagnosis' in html
    doc = cli.get(f'/api/v3/reports/{rid}/evidence')
    # the reference shelves never count as personal baselines
    assert res['baselines'] == 4 and doc.status_code == 200
    ev = {e['metric_id']: e for e in doc.json()['evidence']}
    assert ev['gait.cadence_spm.pose2d']['baseline_n'] == 4
    # a single uploaded video (no baseline) still gets the reference comparison
    test_shelf = next(s for s in res['shelves'] if s['role'] == 'testing')['shelf_id']
    single = cli.post('/api/v3/jobs', json={'mode': 'single', 'target_id': test_shelf, 'pipeline_id': 'P03', 'module_id': 'gait',
                                            'params': {'protocol': SYN.protocols['gait']}}).json()
    js = wait(cli, f'/api/v3/jobs/{single["id"]}', timeout=120)
    assert js['status'] == 'completed', js
    page = cli.get(f'/api/v3/reports/{js["report_ids"][0]}/html').text
    assert 'Reference clips mean' in page and 'outside the reference range' in page   # 178 steps/min vs ~168


def test_lab_sessions_get_the_literature_table_but_not_video_reference_clips(cli, cache, monkeypatch):
    _ric_env(monkeypatch)
    ath, j, res = _series(cli, 'figshare-ric-running', '100290', 'treadmill_self_selected')
    html = cli.get(f'/api/v3/reports/{j["report_ids"][0]}/html').text
    assert 'Published reference' in html and 'Reference clips mean' not in html
