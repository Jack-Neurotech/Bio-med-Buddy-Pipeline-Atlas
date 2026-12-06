"""P06 emailed mood / motivation / stress check-in (owner 2026-12-05 23:31Z): the coach sends a link by email, the
athlete answers, the answers are filed as the baseline or testing session the coach chose."""
import json
import re

import pytest

from backend.atlas import checkin, mailer, registry, synthetic_p06
from backend.atlas.adapter_base import AdapterInputError

from test_atlas_api import cli, wait  # noqa: F401


def _all(v):
    return {i: v for i in checkin.ALL_SCALED}


def test_known_answers():
    a = {i: 0 for i in checkin.ALL_SCALED}
    for w in ('panicky', 'anxious', 'worried', 'nervous'):
        a[checkin._bid(w)] = 3                     # tension 12
    for w in ('lively', 'energetic', 'active', 'alert'):
        a[checkin._bid(w)] = 2                     # vigour 8
    a['brums_tired'] = 4                           # fatigue 4
    a.update({'dass_1': 3, 'dass_12': 2})          # stress raw 5
    a.update({'who5_1': 5, 'who5_2': 4, 'who5_3': 3})   # raw 12 -> 48 %
    a.update({'mot_drive': 9, 'mot_enjoy': 6, 'mot_purpose': 3, 'load_demand': 8, 'life_pressure': 4})
    v = checkin.scores(a)
    assert v['brums.tension'] == 12 and v['brums.vigour'] == 8 and v['brums.fatigue'] == 4 and v['brums.depression'] == 0
    assert v['brums.tmd'] == 12 + 4 - 8
    assert v['dass.stress_raw'] == 5 and v['who5.pct'] == 48
    assert v['atlas.motivation'] == 6 and v['atlas.demand'] == 6 and v['atlas.mindset'] == 0


def test_catalogue_matches_the_published_scales():
    assert len(checkin.BRUMS_ORDER) == 24 and set(checkin.BRUMS_ORDER) == set(checkin.BRUMS_KEY)
    assert all(len(w) == 4 for _, w in checkin.BRUMS_SUBSCALES.values())
    assert [i for i, _ in checkin.DASS_STRESS] == ['dass_1', 'dass_6', 'dass_8', 'dass_11', 'dass_12', 'dass_14', 'dass_18']
    assert len(checkin.WHO5) == 5 and len(checkin.WHO5_SCALE) == 6 and len(checkin.DASS_SCALE) == 4


def test_answers_are_checked():
    with pytest.raises(AdapterInputError, match='not answered'):
        checkin.clean_answers({}, {'open_workload': 'ok'})
    with pytest.raises(AdapterInputError, match='0 to 3'):
        checkin.clean_answers({**_all(1), 'dass_1': 4}, {'open_workload': 'ok'})
    with pytest.raises(AdapterInputError, match='first written question'):
        checkin.clean_answers(_all(1), {})
    a, t = checkin.clean_answers(_all('2'), {'open_workload': '  fine \r\n thanks ', 'open_coach': None})
    assert a['who5_1'] == 2 and t['open_workload'] == 'fine \n thanks' and t['open_coach'] == ''


def test_registry_and_dev_mode(cli, monkeypatch):
    monkeypatch.delenv('ATLAS_SMTP_HOST', raising=False)
    p = next(x for x in cli.get('/api/v3/pipelines').json()['pipelines'] if x['id'] == 'P06')
    m = {x['id']: x for x in p['modules']}['checkin']
    assert m['status'] == 'implemented' and m['adapter']['entry_form'] == 'checkin' and registry.pipeline_of('checkin') == 'P06'
    st = cli.get('/api/v3/checkins/mail-status').json()
    assert st['mode'] == 'dev' and not st['ready']


def _athlete(cli, name='Check-in athlete'):
    team = cli.post('/api/v3/teams', json={'name': f'P06 {name}'}).json()['id']
    return cli.post('/api/v3/athletes', json={'team_id': team, 'name': name}).json()['id']


def _form(v=1, text='Busy but fine.'):
    return {**{k: str(v) for k in checkin.ALL_SCALED}, 'open_workload': text, 'open_coach': ''}


def test_send_answer_file_and_single_use(cli, monkeypatch):
    monkeypatch.delenv('ATLAS_SMTP_HOST', raising=False)
    ath = _athlete(cli, 'Sam Example')
    assert cli.post('/api/v3/checkins', json={'athlete_id': ath, 'role': 'baseline', 'email': 'not an email'}).status_code == 422
    r = cli.post('/api/v3/checkins', json={'athlete_id': ath, 'role': 'baseline', 'email': 'sam@example.com'})
    assert r.status_code == 201, r.text
    c = r.json()
    assert c['status'] == 'sent' and c['delivery']['mode'] == 'dev' and c['delivery']['sent'] is False
    token = c['link'].rsplit('/', 1)[1]
    assert len(token) >= 40
    page = cli.get(f'/checkin/{token}')
    assert page.status_code == 200 and 'Hi Sam.' in page.text and 'panicky' in page.text.lower() and 'I found it hard to wind down' in page.text
    assert page.headers['referrer-policy'] == 'no-referrer' and "default-src 'none'" in page.headers['content-security-policy']
    assert '<script' not in page.text
    bad = cli.post(f'/checkin/{token}', data={**_form(), 'who5_1': ''})
    assert bad.status_code == 422 and 'not answered' in bad.text and 'Busy but fine.' in bad.text   # answers kept
    ok = cli.post(f'/checkin/{token}', data=_form(2, 'Long weeks <b>but</b> OK'))
    assert ok.status_code == 200 and 'Thank you' in ok.text
    assert not re.search(r'\d+ ?%|score', ok.text.split('<main>')[1], re.I)          # the athlete never sees a score
    again = cli.post(f'/checkin/{token}', data=_form())
    assert again.status_code == 410 and 'already been answered' in again.text
    lst = cli.get(f'/api/v3/checkins?athlete_id={ath}').json()['checkins']
    assert lst[0]['status'] == 'answered' and lst[0]['link'] is None and lst[0]['shelf_id']
    shelves = cli.get(f'/api/v3/shelves?athlete_id={ath}&module_id=checkin').json()['shelves']
    assert len(shelves) == 1 and shelves[0]['role'] == 'baseline' and shelves[0]['status'] == 'Ready' and shelves[0]['pipeline_id'] == 'P06'
    resp = cli.get(f'/api/v3/checkins/{c["id"]}/response').json()
    assert resp['entry']['open']['open_workload'] == 'Long weeks <b>but</b> OK' and resp['scores']['who5.pct'] == 40


def test_cancel_expire_and_unknown(cli, monkeypatch):
    monkeypatch.delenv('ATLAS_SMTP_HOST', raising=False)
    ath = _athlete(cli)
    c = cli.post('/api/v3/checkins', json={'athlete_id': ath, 'role': 'testing', 'email': 'a@example.org'}).json()
    token = c['link'].rsplit('/', 1)[1]
    assert cli.delete(f'/api/v3/checkins/{c["id"]}').json()['status'] == 'cancelled'
    assert cli.get(f'/checkin/{token}').status_code == 410
    assert cli.post(f'/checkin/{token}', data=_form()).status_code == 410
    assert cli.get('/checkin/' + 'x' * 43).status_code == 404
    c2 = cli.post('/api/v3/checkins', json={'athlete_id': ath, 'role': 'testing', 'email': 'a@example.org', 'days_valid': 1}).json()
    import sqlite3, sys
    db = sqlite3.connect(sys.modules['backend.app'].DB_PATH)
    db.execute("UPDATE atlas_checkin_requests SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (c2['id'],))
    db.commit()
    assert cli.get(f'/checkin/{c2["link"].rsplit("/", 1)[1]}').status_code == 410
    assert cli.get(f'/api/v3/checkins?athlete_id={ath}').json()['checkins'][0]['status'] == 'expired'


def test_testing_answer_is_compared_automatically(cli, monkeypatch):
    monkeypatch.delenv('ATLAS_SMTP_HOST', raising=False)
    ath = _athlete(cli)
    for k, v in enumerate((1, 1, 2)):
        role = 'testing' if k == 2 else 'baseline'
        c = cli.post('/api/v3/checkins', json={'athlete_id': ath, 'role': role, 'email': 'b@example.org'}).json()
        assert cli.post(f'/checkin/{c["link"].rsplit("/", 1)[1]}', data=_form(v)).status_code == 200
    # two baselines answered the same day carry the same date; still two sessions
    last = cli.get(f'/api/v3/checkins?athlete_id={ath}').json()['checkins'][0]
    assert last['role'] == 'testing' and last['note'] == 'Compared with the baselines automatically.' and last['job_id']
    assert wait(cli, f'/api/v3/jobs/{last["job_id"]}', timeout=120)['status'] == 'completed'
    jobs = cli.get('/api/v3/jobs').json()
    jobs = jobs.get('jobs', jobs) if isinstance(jobs, dict) else jobs
    mine = [j for j in jobs if j.get('athlete_id') == ath or j.get('target_id') == ath]
    assert mine, jobs
    assert wait(cli, f'/api/v3/jobs/{mine[0]["id"]}', timeout=120)['status'] == 'completed'


def test_smtp_failure_is_reported_not_raised(cli, monkeypatch):
    monkeypatch.setenv('ATLAS_SMTP_HOST', '127.0.0.1')
    monkeypatch.setenv('ATLAS_SMTP_PORT', '1')
    monkeypatch.setenv('ATLAS_MAIL_FROM', 'Coach <coach@example.com>')
    monkeypatch.setenv('ATLAS_SMTP_PASSWORD', 'x')
    ath = _athlete(cli)
    c = cli.post('/api/v3/checkins', json={'athlete_id': ath, 'role': 'baseline', 'email': 'c@example.org'}).json()
    assert c['delivery']['mode'] == 'smtp' and c['delivery']['sent'] is False and c['delivery']['error'] and c['link']


def test_email_text():
    msg = mailer.compose('a@example.org', 'https://atlas.example/checkin/abc', 'baseline', '2026-12-12 10:00', 'Sam Example')
    body = msg.get_body(('plain',)).get_content()
    assert 'https://atlas.example/checkin/abc' in body and 'Hi Sam' in body and 'not a medical assessment' in body


def _series(cli, pid):
    ath = _athlete(cli, f'Synthetic {pid}')
    res = cli.post('/api/v3/datasets/atlas-synthetic-p06/series', json={'athlete_id': ath, 'module_id': 'checkin', 'participant': pid})
    assert res.status_code == 202, res.text
    for sh in res.json()['shelves']:
        assert wait(cli, f'/api/v3/imports/{sh["import_id"]}')['status'] == 'ready'
    job = cli.post('/api/v3/jobs', json={'mode': 'athlete', 'target_id': ath, 'pipeline_id': 'P06', 'module_id': 'checkin', 'params': {}}).json()
    j = wait(cli, f'/api/v3/jobs/{job["id"]}', timeout=120)
    assert j['status'] == 'completed', j
    rid = j['report_ids'][0]
    ev = {e['metric_id']: e for e in cli.get(f'/api/v3/reports/{rid}/evidence').json()['evidence']}
    return ev, cli.get(f'/api/v3/reports/{rid}/html').text


def test_synthetic_ps01_strained_test_is_flagged(cli):
    ev, html = _series(cli, 'PS01')
    assert ev['who5.pct']['baseline_n'] == 5 and ev['who5.pct']['flag'] == 'below_personal_range'
    assert ev['brums.tension']['flag'] == 'above_personal_range' and ev['dass.stress_raw']['flag'] == 'above_personal_range'
    assert 'SYNTHETIC DATA.' in html and 'In the athlete&#x27;s own words' in html or "In the athlete's own words" in html
    assert 'Could we move the Thursday session during exam week?' in html
    assert checkin.FOLLOW_UP.split('.')[0] in html and 'not a validated scale' in html
    assert not re.search(r'severe|moderate stress|disorder', html, re.I)


def test_synthetic_ps02_stable(cli):
    ev, _ = _series(cli, 'PS02')
    assert ev['who5.pct']['flag'].startswith('within_range')


def test_synthetic_entries_are_deterministic_and_labelled():
    a, b = synthetic_p06.entry('PS03', 2), synthetic_p06.entry('PS03', 2)
    assert a == b and a['synthetic'] is True and 'SYNTHETIC' not in json.dumps(a['answers'])
    checkin.clean_answers(a['answers'], a['open'])
