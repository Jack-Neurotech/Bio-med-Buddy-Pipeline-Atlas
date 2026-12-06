"""Owner request (2026-12-06): delete teams and all shelves on every pipeline.
POST /api/v3/shelves/delete removes every shelf of a team or athlete (optionally one pipeline / part / role);
teams, athletes and reports stay. DELETE /api/v3/teams/{id} still removes everything."""
from test_atlas_api import cli, wait  # noqa: F401


def _setup(cli):
    team = cli.post('/api/v3/teams', json={'name': 'Shelf sweep'}).json()['id']
    a1 = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'A1'}).json()['id']
    a2 = cli.post('/api/v3/athletes', json={'team_id': team, 'name': 'A2'}).json()['id']
    made = []
    for ath in (a1, a2):
        for pipe, mod, proto in (('P01', 'lactate', 'incremental'), ('P04', 'strength', 'back_squat'),
                                 ('P04', 'sprint', 'sprint'), ('P11', 'event', 'running')):
            for role in ('baseline', 'testing'):
                r = cli.post('/api/v3/shelves', json={'athlete_id': ath, 'pipeline_id': pipe, 'module_id': mod,
                                                      'role': role, 'protocol': proto})
                assert r.status_code == 201, r.text
                made.append(r.json()['id'])
    return team, a1, a2, made


def _count(cli, **q):
    return len(cli.get('/api/v3/shelves', params=q).json()['shelves'])


def test_delete_shelves_by_part_athlete_and_team(cli):
    team, a1, a2, _ = _setup(cli)
    assert _count(cli, athlete_id=a1) == 8
    # one part of one athlete, testing only
    r = cli.post('/api/v3/shelves/delete', json={'athlete_id': a1, 'pipeline_id': 'P04', 'module_id': 'strength', 'role': 'testing'}).json()
    assert r == {'deleted': True, 'shelves': 1, 'reports_kept': True}
    # the rest of that part
    assert cli.post('/api/v3/shelves/delete', json={'athlete_id': a1, 'pipeline_id': 'P04', 'module_id': 'strength'}).json()['shelves'] == 1
    # everything of the athlete in one pipeline
    assert cli.post('/api/v3/shelves/delete', json={'athlete_id': a1, 'pipeline_id': 'P04'}).json()['shelves'] == 2
    assert _count(cli, athlete_id=a1) == 4 and _count(cli, athlete_id=a2) == 8
    # the whole team in one pipeline
    assert cli.post('/api/v3/shelves/delete', json={'team_id': team, 'pipeline_id': 'P11'}).json()['shelves'] == 4
    # every shelf of the team in every pipeline; team and athletes stay
    assert cli.post('/api/v3/shelves/delete', json={'team_id': team}).json()['shelves'] == 8
    assert _count(cli, athlete_id=a1) == 0 and _count(cli, athlete_id=a2) == 0
    teams = {t['id']: t for t in cli.get('/api/v3/directory').json()['teams']}
    assert len(teams[team]['athletes']) == 2
    # nothing left: still fine
    assert cli.post('/api/v3/shelves/delete', json={'team_id': team}).json()['shelves'] == 0
    # whole team delete
    assert cli.delete(f'/api/v3/teams/{team}').json()['athletes'] == 2


def test_delete_shelves_refuses_bad_scope(cli):
    team, a1, _, _ = _setup(cli)
    other = cli.post('/api/v3/teams', json={'name': 'Other'}).json()['id']
    assert cli.post('/api/v3/shelves/delete', json={}).status_code == 400
    assert cli.post('/api/v3/shelves/delete', json={'pipeline_id': 'P04'}).status_code == 400
    assert cli.post('/api/v3/shelves/delete', json={'athlete_id': a1, 'module_id': 'strength'}).status_code == 400
    assert cli.post('/api/v3/shelves/delete', json={'athlete_id': a1, 'role': 'x'}).status_code == 400
    assert cli.post('/api/v3/shelves/delete', json={'athlete_id': a1, 'team_id': other}).status_code == 400
    assert cli.post('/api/v3/shelves/delete', json={'team_id': 'nope'}).status_code == 404
    assert _count(cli, athlete_id=a1) == 8
