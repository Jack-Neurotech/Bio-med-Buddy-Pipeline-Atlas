"""Pipeline Atlas API (/api/v3). Additive: every /api/v2 Neuro-Buddy route keeps working.

Shared directory: the existing `teams` and `athletes` tables ARE the Atlas directory, so a team
or athlete created in any pipeline (including the EEG workspace) is the same UUID everywhere.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import dataclasses
import csv
import hashlib
import json
import re
import shutil
import threading
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from . import adapter_base, adapters, baseline, checkin, checkin_page, datasets, environment, foods, places, evidence, hrv, hrv_report, inputs, labpdf, physionet, registry

UUID = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')
EEG_REPORT_ID = re.compile(r'^eeg-([0-9a-fA-F-]{36})(?:-([0-9a-fA-F-]{36}))?(?:~(b\d{1,4}|t))?$')
REPORT_COLS = ('id,job_id,team_id,athlete_id,pipeline_id,module_id,title,role,subject_key,revision,active,'
               'measurement_date,created_at,engine_version,quality,source,inputs,kind')
ROLES = ('baseline', 'testing', 'reference')   # reference = footage of a reference runner (P03)
HRV_SUFFIXES = ('.hea',) + hrv.ANNOTATION_SUFFIXES + hrv.RR_TABLE_SUFFIXES
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
REPORT_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
EEG_Z = 3.0


class NameBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class BulkShelfDelete(BaseModel):
    team_id: str | None = None
    athlete_id: str | None = None
    pipeline_id: str | None = None
    module_id: str | None = None
    role: str | None = None


class AthleteBody(BaseModel):
    team_id: str = Field(min_length=36, max_length=36)
    name: str = Field(min_length=1, max_length=120)


class ShelfBody(BaseModel):
    athlete_id: str = Field(min_length=36, max_length=36)
    pipeline_id: str = Field(pattern=r'^P\d{2}$')
    module_id: str = Field(min_length=1, max_length=40)
    role: str = 'baseline'
    protocol: str = Field(default='resting', max_length=40)
    label: str | None = Field(default=None, max_length=120)
    measurement_date: str | None = Field(default=None, max_length=40)


class ImportBody(BaseModel):
    shelf_id: str = Field(min_length=36, max_length=36)
    provider: str
    dataset: str = Field(max_length=40)
    record: str = Field(max_length=64)
    link: str | None = Field(default=None, max_length=300)
    acknowledge_license: bool = False


class SeriesBody(BaseModel):
    athlete_id: str = Field(min_length=36, max_length=36)
    module_id: str = Field(min_length=1, max_length=40)
    participant: str = Field(min_length=1, max_length=40)
    link: str | None = Field(default=None, max_length=300)
    acknowledge_license: bool = False
    max_baselines: int | None = Field(default=None, ge=1, le=200)


class ResolveBody(BaseModel):
    link: str = Field(default='', max_length=300)
    dataset_id: str | None = Field(default=None, max_length=40)
    module_id: str | None = Field(default=None, max_length=40)


class FixtureBody(BaseModel):
    fixture_id: str = Field(min_length=1, max_length=40)


class CheckinBody(BaseModel):
    athlete_id: str = Field(min_length=36, max_length=36)
    role: str = Field(pattern='^(baseline|testing)$')
    email: str = Field(min_length=3, max_length=254)
    days_valid: int = Field(default=7, ge=1, le=30)


class JobBody(BaseModel):
    mode: str = Field(pattern='^(single|athlete|team)$')
    target_id: str = Field(min_length=36, max_length=36)
    pipeline_id: str = Field(pattern=r'^P\d{2}$')
    module_id: str = Field(min_length=1, max_length=40)
    test_shelf_id: str | None = None
    params: dict = Field(default_factory=dict)


class AIItem(BaseModel):
    kind: str = Field(pattern='^(report|athlete|team|branch)$')
    id: str = Field(min_length=1, max_length=120)
    pipeline_id: str | None = None
    module_id: str | None = None


class AIBody(BaseModel):
    items: list[AIItem] = Field(min_length=1, max_length=200)
    date_range_days: int | None = Field(default=None, ge=1, le=3650)
    include_ai_reports: bool = False


def install(app, base):
    router = APIRouter(prefix='/api/v3')
    database, LOCK = base.database, base.LOCK
    ROOT = (base.STORAGE / 'atlas').resolve()
    SHELVES, REPORTS = ROOT / 'shelves', ROOT / 'reports'
    for folder in (ROOT, SHELVES, REPORTS):
        folder.mkdir(parents=True, exist_ok=True)
    datasets.CACHE_ROOT = ROOT / 'datasets'   # original public-dataset files, fetched on request only
    from . import gait
    gait.MODEL_DIR = ROOT / 'models'           # pose model files, downloaded once and checked by SHA-256
    foods.CACHE_DIR = ROOT / 'datasets' / 'usda-fdc-sr-legacy'   # P07 food table, downloaded once (public domain)
    places.CACHE_DIR = ROOT / 'datasets' / 'geonames'           # P08 places + time zones (CC BY 4.0)
    workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix='atlas-jobs')
    importers = ThreadPoolExecutor(max_workers=2, thread_name_prefix='atlas-imports')
    ai_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix='atlas-ai')
    app.state.atlas_executors = (workers, importers, ai_workers)

    with LOCK, database() as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS atlas_shelves (
          id TEXT PRIMARY KEY, athlete_id TEXT NOT NULL REFERENCES athletes(id), pipeline_id TEXT NOT NULL,
          module_id TEXT NOT NULL, role TEXT NOT NULL, protocol TEXT NOT NULL, label TEXT NOT NULL,
          measurement_date TEXT, source_id TEXT NOT NULL DEFAULT 'downloads', provenance TEXT,
          created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS ix_atlas_shelves ON atlas_shelves(athlete_id, pipeline_id, module_id);
        CREATE TABLE IF NOT EXISTS atlas_files (
          id TEXT PRIMARY KEY, shelf_id TEXT NOT NULL REFERENCES atlas_shelves(id), name TEXT NOT NULL,
          sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS atlas_imports (
          id TEXT PRIMARY KEY, shelf_id TEXT NOT NULL, provider TEXT NOT NULL, dataset TEXT NOT NULL,
          record TEXT NOT NULL, status TEXT NOT NULL, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS atlas_jobs (
          id TEXT PRIMARY KEY, mode TEXT NOT NULL, target_id TEXT NOT NULL, pipeline_id TEXT NOT NULL,
          module_id TEXT NOT NULL, test_shelf_id TEXT, params TEXT NOT NULL, status TEXT NOT NULL,
          stage TEXT, error TEXT, idempotency_key TEXT NOT NULL, result TEXT, team_id TEXT, athlete_id TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS atlas_reports (
          id TEXT PRIMARY KEY, job_id TEXT, team_id TEXT NOT NULL, athlete_id TEXT NOT NULL,
          pipeline_id TEXT NOT NULL, module_id TEXT NOT NULL, title TEXT NOT NULL, role TEXT NOT NULL,
          subject_key TEXT NOT NULL, revision INTEGER NOT NULL, active INTEGER NOT NULL,
          measurement_date TEXT, created_at TEXT NOT NULL, engine_version TEXT NOT NULL,
          quality TEXT, source TEXT, inputs TEXT, kind TEXT NOT NULL DEFAULT 'pipeline');
        CREATE INDEX IF NOT EXISTS ix_atlas_reports ON atlas_reports(athlete_id, pipeline_id, module_id);
        CREATE TABLE IF NOT EXISTS atlas_baselines (
          id TEXT PRIMARY KEY, athlete_id TEXT NOT NULL, pipeline_id TEXT NOT NULL, module_id TEXT NOT NULL,
          metric_id TEXT NOT NULL, version TEXT NOT NULL, snapshot TEXT NOT NULL, created_at TEXT NOT NULL,
          UNIQUE(athlete_id, metric_id, version));
        CREATE TABLE IF NOT EXISTS atlas_checkin_requests (
          id TEXT PRIMARY KEY, token TEXT NOT NULL UNIQUE, athlete_id TEXT NOT NULL, pipeline_id TEXT NOT NULL,
          module_id TEXT NOT NULL, role TEXT NOT NULL, protocol TEXT NOT NULL, email TEXT NOT NULL,
          created_at TEXT NOT NULL, expires_at TEXT NOT NULL, status TEXT NOT NULL, delivery TEXT,
          answered_at TEXT, shelf_id TEXT, note TEXT);
        CREATE INDEX IF NOT EXISTS ix_atlas_checkins ON atlas_checkin_requests(athlete_id, module_id);
        CREATE TABLE IF NOT EXISTS atlas_ai_runs (
          id TEXT PRIMARY KEY, scope TEXT NOT NULL, status TEXT NOT NULL, error TEXT, result TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        UPDATE atlas_jobs SET status='interrupted', error='Server stopped before the job finished. Retry it.'
          WHERE status IN ('queued','running','generating_report');
        UPDATE atlas_imports SET status='failed', error='Server stopped during import. Import again.'
          WHERE status='importing';
        UPDATE atlas_ai_runs SET status='failed', error='Server stopped during AI processing.'
          WHERE status IN ('queued','running');
        ''')
        cols = {r['name'] for r in db.execute('PRAGMA table_info(atlas_reports)')}
        for col in ('parent_id', 'group_role'):   # report folders: longitudinal report -> its baseline/testing reports
            if col not in cols:
                db.execute(f'ALTER TABLE atlas_reports ADD COLUMN {col} TEXT')
        db.execute('CREATE INDEX IF NOT EXISTS ix_atlas_reports_parent ON atlas_reports(parent_id)')
        if 'job_id' not in {r['name'] for r in db.execute('PRAGMA table_info(atlas_checkin_requests)')}:
            db.execute('ALTER TABLE atlas_checkin_requests ADD COLUMN job_id TEXT')   # the auto-run of an answered testing check-in

    # ------------------------------------------------------------------ helpers
    def must(db, table, key, what):
        row = db.execute(f'SELECT * FROM {table} WHERE id=?', (key,)).fetchone()
        if row is None:
            raise HTTPException(404, f'{what} not found.')
        return dict(row)

    def runnable(pipeline_id, module_id):
        return module_id == 'hrv' and pipeline_id == 'P01' or adapters.get(pipeline_id, module_id) is not None

    def check_module(pipeline_id, module_id):
        mod = registry.module(pipeline_id, module_id)
        if mod is None:
            raise HTTPException(404, 'Unknown pipeline or sub-pipeline.')
        return mod

    def shelf_dir(shelf_id):
        p = (SHELVES / shelf_id).resolve()
        if not UUID.fullmatch(shelf_id) or not p.is_relative_to(SHELVES):
            raise HTTPException(422, 'Unknown shelf.')
        return p

    def report_dir(report_id):
        p = (REPORTS / report_id).resolve()
        if not UUID.fullmatch(report_id) or not p.is_relative_to(REPORTS):
            raise HTTPException(404, 'Report not found.')
        return p

    def shelf_files(db, shelf_id):
        return [dict(r) for r in db.execute('SELECT id,name,sha256,size_bytes FROM atlas_files WHERE shelf_id=? ORDER BY name', (shelf_id,))]

    def shelf_status(db, shelf):
        imp = db.execute('SELECT status,error FROM atlas_imports WHERE shelf_id=? ORDER BY created_at DESC LIMIT 1', (shelf['id'],)).fetchone()
        files = shelf_files(db, shelf['id'])
        busy = db.execute("SELECT 1 FROM atlas_jobs WHERE status IN ('queued','running','generating_report') AND "
                          "(test_shelf_id=? OR target_id=? OR (mode='athlete' AND target_id=?)) LIMIT 1",
                          (shelf['id'], shelf['id'], shelf['athlete_id'])).fetchone()
        if imp and imp['status'] == 'importing':
            return 'Importing', [], files
        if busy:
            return 'Processing', [], files
        if not files:
            if imp and imp['status'] == 'failed':
                return 'Failed', [imp['error'] or 'Import failed.'], files
            return 'No data', [], files
        if shelf['module_id'] == 'hrv':
            info = hrv.describe_inputs([f['name'] for f in files])
        else:
            ad = adapters.get(shelf['pipeline_id'], shelf['module_id'])
            info = ad.describe_inputs([f['name'] for f in files]) if ad else {'ready': False, 'missing': ['sub-pipeline has no adapter']}
        if not info['ready']:
            return 'Needs files', info['missing'], files
        done = db.execute("SELECT 1 FROM atlas_reports WHERE active=1 AND inputs LIKE ? LIMIT 1",
                          (f'%"test_shelf_id": "{shelf["id"]}"%',)).fetchone()   # a report was made FROM this shelf
        return ('Report ready' if done else 'Ready'), [], files

    def shelf_out(db, shelf):
        status, missing, files = shelf_status(db, shelf)
        out = {k: shelf[k] for k in ('id', 'athlete_id', 'pipeline_id', 'module_id', 'role', 'protocol', 'label',
                                     'measurement_date', 'source_id', 'created_at')}
        out.update(status=status, missing=missing, files=files,
                   provenance=json.loads(shelf['provenance']) if shelf.get('provenance') else None)
        return out

    def ready_shelves(db, athlete_id, module_id, role=None, protocol=None):
        rows = [dict(r) for r in db.execute('SELECT * FROM atlas_shelves WHERE athlete_id=? AND module_id=? ORDER BY created_at',
                                            (athlete_id, module_id))]
        out = []
        for r in rows:
            if role and r['role'] != role:
                continue
            if protocol and r['protocol'] != protocol:
                continue
            status, _, _ = shelf_status(db, r)
            if status in ('Ready', 'Report ready'):
                out.append(r)
        return out

    # ------------------------------------------------------------------ catalogue
    @router.get('/pipelines')
    def pipelines():
        with database() as db:
            shelf_counts = {(r['pipeline_id'], r['module_id']): r['n'] for r in db.execute(
                'SELECT pipeline_id,module_id,COUNT(*) n FROM atlas_shelves GROUP BY pipeline_id,module_id')}
            report_counts = {(r['pipeline_id'], r['module_id']): r['n'] for r in db.execute(
                'SELECT pipeline_id,module_id,COUNT(*) n FROM atlas_reports WHERE active=1 GROUP BY pipeline_id,module_id')}
            eeg_recordings = db.execute('SELECT COUNT(*) FROM recordings').fetchone()[0]
            eeg_reports = db.execute("SELECT COUNT(*) FROM jobs WHERE status='completed'").fetchone()[0]
        out = []
        for p in registry.PIPELINES:
            mods = []
            for m in p['modules']:
                key = (p['id'], m['id'])
                datasets, reports = shelf_counts.get(key, 0), report_counts.get(key, 0)
                if m['id'] == 'eeg':
                    datasets, reports = eeg_recordings, eeg_reports
                ad = adapters.get(p['id'], m['id'])
                extra = {'adapter': ad.catalogue()} if ad else {}
                if m['id'] == 'hrv':
                    extra = {'adapter': {'engine': hrv.ENGINE_VERSION, 'accept': ','.join(HRV_SUFFIXES), 'fixtures': [],
                                         'min_baseline_shelves': hrv.METRICS[0].min_sessions, 'synthetic_only': False}}
                extra['inputs'] = inputs.for_module(p['id'], m['id'])
                mods.append({**m, **extra, 'datasets': datasets, 'reports': reports,
                             'providers': [{'id': x['id'], 'name': x['name'], 'status': x['status'], 'kind': x['kind']}
                                           for x in registry.providers_for(p['id'], m['id'])]})
            out.append({**p, 'modules': mods, 'datasets': sum(m['datasets'] for m in mods),
                        'reports': sum(m['reports'] for m in mods)})
        return {'pipelines': out, 'status_labels': list(registry.STATUS_LABELS)}

    @router.get('/providers')
    def providers(pipeline_id: str | None = None, module_id: str | None = None):
        items = list(registry.PROVIDERS.values())
        if pipeline_id and module_id:
            items = registry.providers_for(pipeline_id, module_id)
        return {'providers': items}

    @router.get('/templates/{name}')
    def template(name: str):
        path = inputs.template_path(name)
        if path is None:
            raise HTTPException(404, 'Unknown template.')
        return FileResponse(path, media_type='text/csv', filename=name)

    # ------------------------------------------------------------------ directory
    @router.get('/directory')
    def directory(pipeline_id: str | None = None, module_id: str | None = None):
        with database() as db:
            teams = [dict(r) for r in db.execute('SELECT id,name,created_at FROM teams ORDER BY name COLLATE NOCASE, created_at')]
            athletes = [dict(r) for r in db.execute('SELECT id,team_id,name,created_at FROM athletes ORDER BY name COLLATE NOCASE, created_at')]
            q, args = 'SELECT * FROM atlas_shelves', []
            if pipeline_id and module_id:
                q, args = q + ' WHERE pipeline_id=? AND module_id=?', [pipeline_id, module_id]
            elif pipeline_id:   # the whole pipeline: every sub-pipeline's shelves under each athlete
                q, args = q + ' WHERE pipeline_id=?', [pipeline_id]
            shelves = [shelf_out(db, dict(r)) for r in db.execute(q + ' ORDER BY created_at', args)]
        by_athlete = {}
        for s in shelves:
            by_athlete.setdefault(s['athlete_id'], []).append(s)
        for t in teams:
            t['athletes'] = [{**a, 'shelves': by_athlete.get(a['id'], [])} for a in athletes if a['team_id'] == t['id']]
        return {'teams': teams}

    @router.post('/teams', status_code=201)
    def add_team(body: NameBody):
        key, name = str(uuid4()), body.name.strip()
        if not name:
            raise HTTPException(422, 'Team name is required.')
        with LOCK, database() as db:
            db.execute('INSERT INTO teams VALUES(?,?,?)', (key, name, base.now()))
        return {'id': key, 'name': name}

    @router.post('/athletes', status_code=201)
    def add_athlete(body: AthleteBody):
        key, name = str(uuid4()), body.name.strip()
        if not name:
            raise HTTPException(422, 'Athlete name is required.')
        with LOCK, database() as db:
            must(db, 'teams', body.team_id, 'Team')
            db.execute('INSERT INTO athletes VALUES(?,?,?,?)', (key, body.team_id, name, base.now()))
        return {'id': key, 'team_id': body.team_id, 'name': name}

    # ------------------------------------------------------------------ shelves
    @router.post('/shelves', status_code=201)
    def add_shelf(body: ShelfBody):
        mod = check_module(body.pipeline_id, body.module_id)
        if not runnable(body.pipeline_id, body.module_id):
            raise HTTPException(422, f'{mod["name"]} has no Atlas input shelves ({mod["status"]}).')
        if body.role not in ROLES:
            raise HTTPException(422, 'Role must be baseline, testing or reference.')
        if body.role == 'reference' and not getattr(adapters.get(body.pipeline_id, body.module_id), 'reference_footage', False):
            raise HTTPException(422, f'{mod["name"]} has no reference footage; use baseline or testing.')
        key = str(uuid4())
        with LOCK, database() as db:
            must(db, 'athletes', body.athlete_id, 'Athlete')
            n = db.execute('SELECT COUNT(*) FROM atlas_shelves WHERE athlete_id=? AND module_id=? AND role=?',
                           (body.athlete_id, body.module_id, body.role)).fetchone()[0]
            label = (body.label or '').strip() or f'{body.role.title()} {n + 1}'
            db.execute('INSERT INTO atlas_shelves(id,athlete_id,pipeline_id,module_id,role,protocol,label,measurement_date,created_at) '
                       'VALUES(?,?,?,?,?,?,?,?,?)', (key, body.athlete_id, body.pipeline_id, body.module_id, body.role,
                                                    body.protocol.strip() or 'resting', label, body.measurement_date, base.now()))
            shelf_dir(key).mkdir(parents=True, exist_ok=True)
            return shelf_out(db, must(db, 'atlas_shelves', key, 'Shelf'))

    @router.get('/shelves')
    def list_shelves(pipeline_id: str | None = None, module_id: str | None = None, athlete_id: str | None = None):
        q, args = 'SELECT * FROM atlas_shelves WHERE 1=1', []
        for col, val in (('pipeline_id', pipeline_id), ('module_id', module_id), ('athlete_id', athlete_id)):
            if val:
                q += f' AND {col}=?'
                args.append(val)
        with database() as db:
            return {'shelves': [shelf_out(db, dict(r)) for r in db.execute(q + ' ORDER BY created_at', args)]}

    def _drop_shelves(db, ids):
        """Delete shelves (rows + stored files). Reports made from them are kept. Caller holds LOCK."""
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            m = ','.join('?' * len(chunk))
            db.execute(f'DELETE FROM atlas_files WHERE shelf_id IN ({m})', chunk)
            db.execute(f'DELETE FROM atlas_imports WHERE shelf_id IN ({m})', chunk)
            db.execute(f'DELETE FROM atlas_shelves WHERE id IN ({m})', chunk)

    @router.delete('/shelves/{shelf_id}')
    def delete_shelf(shelf_id: str):
        with LOCK, database() as db:
            shelf = must(db, 'atlas_shelves', shelf_id, 'Shelf')
            status, _, _ = shelf_status(db, shelf)
            if status in ('Processing', 'Importing'):
                raise HTTPException(409, 'This shelf is in use. Try again when the job or import finishes.')
            _drop_shelves(db, [shelf_id])
        shutil.rmtree(shelf_dir(shelf_id), ignore_errors=True)
        return {'deleted': True, 'id': shelf_id, 'reports_kept': True}

    @router.post('/shelves/delete')
    def delete_shelves(body: BulkShelfDelete):
        """Delete every shelf of a team or an athlete, optionally only in one pipeline / part / role.
        Teams, athletes and reports are kept. Refused while any of those shelves is importing or being processed."""
        if not (body.team_id or body.athlete_id):
            raise HTTPException(400, 'Say whose shelves to delete: a team or an athlete.')
        if body.role and body.role not in ('baseline', 'testing', 'reference'):
            raise HTTPException(400, 'Role must be baseline, testing or reference.')
        if body.module_id and not body.pipeline_id:
            raise HTTPException(400, 'A part needs its pipeline.')
        with LOCK, database() as db:
            if body.athlete_id:
                a = must(db, 'athletes', body.athlete_id, 'Athlete')
                if body.team_id and a['team_id'] != body.team_id:
                    raise HTTPException(400, 'That athlete is not in that team.')
                aids = [body.athlete_id]
            else:
                must(db, 'teams', body.team_id, 'Team')
                aids = [r['id'] for r in db.execute('SELECT id FROM athletes WHERE team_id=?', (body.team_id,))]
            if not aids:
                return {'deleted': True, 'shelves': 0, 'reports_kept': True}
            q = f'SELECT * FROM atlas_shelves WHERE athlete_id IN ({",".join("?" * len(aids))})'
            args = list(aids)
            for col in ('pipeline_id', 'module_id', 'role'):
                val = getattr(body, col)
                if val:
                    q += f' AND {col}=?'
                    args.append(val)
            shelves = [dict(r) for r in db.execute(q, args)]
            busy = [s['label'] for s in shelves if shelf_status(db, s)[0] in ('Processing', 'Importing')]
            if busy:
                raise HTTPException(409, f'{len(busy)} of these shelves are in use (import or analysis running). '
                                         'Try again when it finishes. Nothing was deleted.')
            ids = [s['id'] for s in shelves]
            _drop_shelves(db, ids)
        for sid in ids:
            shutil.rmtree(shelf_dir(sid), ignore_errors=True)
        return {'deleted': True, 'shelves': len(ids), 'reports_kept': True}

    def _safe_name(name, shelf=None):
        name = Path(name or '').name
        ad = adapters.get(shelf['pipeline_id'], shelf['module_id']) if shelf else None
        suffixes = ad.suffixes if ad else HRV_SUFFIXES
        if (not name or name.startswith('.') or len(name) > 200 or not re.fullmatch(r'[A-Za-z0-9 _.()+-]+', name)
                or not name.lower().endswith(suffixes)):
            if ad:
                raise HTTPException(400, f'Unsupported file for {ad.name}: {name[:80]!r}. Expected: {ad.intake_note}')
            raise HTTPException(400, f'Unsupported file for HRV: {name[:80]!r}. Use RR CSV/TXT, or a WFDB .hea with its beat annotation file.')
        return name

    def _store_files(db, shelf_id, files):
        """files: [(name, bytes)]. Replaces same-named files atomically."""
        folder = shelf_dir(shelf_id)
        folder.mkdir(parents=True, exist_ok=True)
        stored = []
        for name, data in files:
            tmp = folder / f'.{uuid4().hex}.part'
            tmp.write_bytes(data)
            tmp.replace(folder / name)
            digest = hashlib.sha256(data).hexdigest()
            db.execute('DELETE FROM atlas_files WHERE shelf_id=? AND name=?', (shelf_id, name))
            db.execute('INSERT INTO atlas_files VALUES(?,?,?,?,?,?)', (str(uuid4()), shelf_id, name, digest, len(data), base.now()))
            stored.append({'name': name, 'sha256': digest, 'size_bytes': len(data)})
        return stored

    @router.post('/labpdf/extract')
    async def labpdf_extract(upload: UploadFile = File(...)):
        """Read a lab report PDF for the review form. Nothing is stored: the coach checks the values, then the PDF is
        saved with the session together with the confirmed values."""
        data = await upload.read(labpdf.MAX_BYTES + 1)
        try:
            return labpdf.read_lab_pdf(data, _safe_upload_name(upload.filename))
        except labpdf.LabPdfError as exc:
            raise HTTPException(422, str(exc)) from exc

    def _safe_upload_name(name):
        return re.sub(r'[^A-Za-z0-9._ -]+', '_', (name or 'lab.pdf'))[:120]

    @router.post('/shelves/{shelf_id}/files', status_code=201)
    async def upload_files(shelf_id: str, uploads: list[UploadFile] = File(...)):
        if not uploads or len(uploads) > 10:
            raise HTTPException(400, 'Choose 1 to 10 files.')
        with database() as db:
            shelf = must(db, 'atlas_shelves', shelf_id, 'Shelf')
        if not runnable(shelf['pipeline_id'], shelf['module_id']):
            raise HTTPException(422, 'This sub-pipeline does not accept file uploads yet.')
        payload = []
        for up in uploads:
            name = _safe_name(up.filename, shelf)
            ad_up = adapters.get(shelf['pipeline_id'], shelf['module_id'])
            limit_mb = getattr(ad_up, 'max_upload_mb', None) or MAX_UPLOAD_BYTES // (1024 * 1024)
            data = await up.read(limit_mb * 1024 * 1024 + 1)
            if len(data) > limit_mb * 1024 * 1024:
                raise HTTPException(413, f'{name} is larger than {limit_mb} MB.')
            if not data:
                raise HTTPException(400, f'{name} is empty.')
            payload.append((name, data))
        return _accept_files(shelf, payload, 'downloads', None)

    def _accept_files(shelf, payload, source_id, provenance, replace=False):
        """Store files, then validate the content with the adapter. Invalid content is rolled back, so a
        failed intake never leaves a false Ready status."""
        shelf_id = shelf['id']
        ad = adapters.get(shelf['pipeline_id'], shelf['module_id'])
        folder = shelf_dir(shelf_id)
        with LOCK, database() as db:
            before = {f['name']: f for f in shelf_files(db, shelf_id)}
            backup = {n: (folder / n).read_bytes() for n in before if (folder / n).is_file()}
            if replace:
                for n in before:
                    (folder / n).unlink(missing_ok=True)
                db.execute('DELETE FROM atlas_files WHERE shelf_id=?', (shelf_id,))
            stored = _store_files(db, shelf_id, payload)
            names = [f['name'] for f in shelf_files(db, shelf_id)]
            error = None
            if ad and ad.describe_inputs(names)['ready']:
                try:
                    ad.inspect(folder, names)
                except (adapter_base.AdapterInputError, ValueError, UnicodeDecodeError) as exc:
                    error = str(exc)
            elif ad is None and shelf['module_id'] == 'hrv' and hrv.describe_inputs(names)['ready']:
                try:
                    hrv.load_beats(folder, names, hrv.clean_params({}))   # same validation as a run, before Ready
                except (ValueError, UnicodeDecodeError) as exc:
                    error = str(exc)
            if error:
                for f in stored:
                    (folder / f['name']).unlink(missing_ok=True)
                db.execute('DELETE FROM atlas_files WHERE shelf_id=?', (shelf_id,))
                for n, data in backup.items():
                    (folder / n).write_bytes(data)
                    f = before[n]
                    db.execute('INSERT INTO atlas_files VALUES(?,?,?,?,?,?)', (f['id'], shelf_id, n, f['sha256'], f['size_bytes'], base.now()))
                raise HTTPException(422, f'Validation failed, nothing was added: {error}')
            if provenance is not None:
                db.execute('UPDATE atlas_shelves SET source_id=?, provenance=? WHERE id=?', (source_id, json.dumps(provenance), shelf_id))
            else:
                db.execute("UPDATE atlas_shelves SET source_id=? WHERE id=?", (source_id, shelf_id))
            return {'stored': stored, 'shelf': shelf_out(db, must(db, 'atlas_shelves', shelf_id, 'Shelf'))}

    @router.post('/shelves/{shelf_id}/fixture', status_code=201)
    def load_fixture(shelf_id: str, body: FixtureBody):
        """Fill a shelf with a labelled synthetic fixture (spec: VO2 CPET, nutrition, context have no real source)."""
        with database() as db:
            shelf = must(db, 'atlas_shelves', shelf_id, 'Shelf')
        ad = adapters.get(shelf['pipeline_id'], shelf['module_id'])
        if ad is None or not ad.fixtures:
            raise HTTPException(422, 'This sub-pipeline has no synthetic fixtures.')
        try:
            files = adapter_base.fixture_files(ad, body.fixture_id)
        except adapter_base.AdapterInputError as exc:
            raise HTTPException(404, str(exc)) from exc
        fx = next(f for f in ad.fixtures if f['id'] == body.fixture_id)
        prov = {'provider': 'synthetic_fixture', 'provider_name': 'Synthetic fixture (labelled, not real data)',
                'fixture_id': body.fixture_id, 'record': fx['label'], 'synthetic': True,
                'files': [{'name': n, 'sha256': hashlib.sha256(d).hexdigest()} for n, d in files]}
        return _accept_files(shelf, files, 'synthetic_fixture', prov, replace=True)

    # ------------------------------------------------------------------ PhysioNet connector
    def _connector(fn, *args):
        try:
            return fn(*args)
        except physionet.ConnectorError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @router.get('/providers/physionet/{dataset}/records')
    def physionet_records(dataset: str):
        return _connector(physionet.records, dataset)

    @router.get('/providers/physionet/{dataset}/records/{record}')
    def physionet_record(dataset: str, record: str):
        return _connector(physionet.preview, dataset, record)

    def _run_import(import_id, shelf_id, dataset, record):
        try:
            got = physionet.download_record(dataset, record)
            with LOCK, database() as db:
                for f in shelf_files(db, shelf_id):
                    (shelf_dir(shelf_id) / f['name']).unlink(missing_ok=True)
                db.execute('DELETE FROM atlas_files WHERE shelf_id=?', (shelf_id,))
                _store_files(db, shelf_id, [(f['name'], f['data']) for f in got['files']])
                db.execute('UPDATE atlas_shelves SET source_id=?, provenance=?, measurement_date=COALESCE(measurement_date, ?) WHERE id=?',
                           (got['provenance']['provider'], json.dumps(got['provenance']), got['header'].get('base_date'), shelf_id))
                db.execute("UPDATE atlas_imports SET status='ready', error=NULL, updated_at=? WHERE id=?", (base.now(), import_id))
        except Exception as exc:
            msg = str(exc) if isinstance(exc, (physionet.ConnectorError, ValueError)) else f'{type(exc).__name__}: {exc}'
            with LOCK, database() as db:
                db.execute("UPDATE atlas_imports SET status='failed', error=?, updated_at=? WHERE id=?", (msg[:500], base.now(), import_id))

    # ------------------------------------------------------------------ public-dataset connectors (link + dataset ID)
    def _ds(fn, *args):
        try:
            return fn(*args)
        except (datasets.DatasetError, physionet.ConnectorError) as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @router.get('/datasets')
    def list_datasets(module_id: str):
        return {'datasets': datasets.for_part(module_id)}

    @router.post('/datasets/resolve')
    def resolve_dataset(body: ResolveBody):
        ds = _ds(datasets.resolve, body.link, body.dataset_id)
        if body.module_id and body.module_id not in ds.parts:
            raise HTTPException(422, f'{ds.title} does not feed this part. It feeds: {", ".join(ds.parts)}.')
        return ds.describe()

    @router.get('/datasets/{dataset_id}/records')
    def dataset_records(dataset_id: str, module_id: str, acknowledge_license: bool = False):
        ds = _ds(datasets.resolve, '', dataset_id)
        if module_id not in ds.parts:
            raise HTTPException(422, 'This dataset does not feed that part.')
        if ds.research_only and not acknowledge_license:
            raise HTTPException(403, f'{ds.license}: acknowledge the licence before the files are fetched. {ds.terms}')
        return {'dataset': ds.describe(), 'records': _ds(ds.records, module_id)}

    def _ds_for(dataset_id, module_id, ack, link=''):
        ds = _ds(datasets.resolve, link or '', dataset_id)
        if module_id not in ds.parts:
            raise HTTPException(422, 'This dataset does not feed that part.')
        if ds.research_only and not ack:
            raise HTTPException(403, f'{ds.license}: acknowledge the licence before the files are fetched. {ds.terms}')
        return ds

    @router.get('/datasets/{dataset_id}/participants')
    def dataset_participants(dataset_id: str, module_id: str, acknowledge_license: bool = False):
        """People with repeated sessions in this dataset (empty when the source has none)."""
        ds = _ds_for(dataset_id, module_id, acknowledge_license)
        return {'dataset': ds.describe(), 'participants': _ds(ds.participants, module_id)}

    @router.post('/datasets/{dataset_id}/series', status_code=202)
    def import_series(dataset_id: str, body: SeriesBody):
        """Import every session of one person into one athlete: earlier sessions on Baseline shelves (oldest first),
        the latest on a Testing shelf. One shelf per session, so each stays one independent observation."""
        ds = _ds_for(dataset_id, body.module_id, body.acknowledge_license, body.link)
        recs = _ds(ds.series, body.module_id, body.participant)
        bases, test = recs[:-1], recs[-1]
        if body.max_baselines:
            bases = bases[-body.max_baselines:]     # keep the most recent ones before the test
        protocol = ds.protocols.get(body.module_id) or test.get('protocol') or 'resting'   # P11: protocol per athlete's event
        pipeline_id = registry.pipeline_of(body.module_id) or 'P01'
        made = []
        with LOCK, database() as db:
            must(db, 'athletes', body.athlete_id, 'Athlete')
            for role, r in [('baseline', x) for x in bases] + [('testing', test)]:
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', r['id']):
                    raise HTTPException(422, 'Invalid record ID.')
                sid, iid = str(uuid4()), str(uuid4())
                label = f'{r["id"]} ({"session" if ds.id != "physionet-mimic-iv-demo" else "draw"} {r["order"]})'[:120]
                db.execute('INSERT INTO atlas_shelves(id,athlete_id,pipeline_id,module_id,role,protocol,label,measurement_date,created_at) '
                           'VALUES(?,?,?,?,?,?,?,?,?)', (sid, body.athlete_id, pipeline_id, body.module_id, role,
                                                        r.get('protocol') or protocol, label, None, base.now()))
                shelf_dir(sid).mkdir(parents=True, exist_ok=True)
                db.execute('INSERT INTO atlas_imports VALUES(?,?,?,?,?,?,?,?,?)',
                           (iid, sid, 'dataset', ds.id, r['id'], 'importing', None, base.now(), base.now()))
                made.append({'shelf_id': sid, 'import_id': iid, 'role': role, 'record': r['id']})
        for m in made:
            importers.submit(_run_dataset_import, m['import_id'], m['shelf_id'], ds.id, m['record'])
        ad = adapters.get(pipeline_id, body.module_id)
        need_shelves = ad.min_baseline_shelves if ad else hrv.METRICS[0].min_sessions
        need_stats = ad.min_baseline_sessions if ad else hrv.METRICS[0].min_sessions
        protocol = test.get('protocol') or protocol   # a record can carry its own key (P04 strength: the exercise)
        return {'dataset': ds.id, 'participant': body.participant, 'protocol': protocol, 'shelves': made,
                'baselines': len(bases), 'testing_record': test['id'], 'series_note': ds.series_note,
                'min_baseline_shelves_to_run': need_shelves, 'min_baseline_sessions_for_deviation': need_stats}

    def _run_dataset_import(import_id, shelf_id, ds_id, record):
        try:
            with database() as db:
                shelf = must(db, 'atlas_shelves', shelf_id, 'Shelf')
            got = datasets.DATASETS[ds_id].convert(shelf['module_id'], record)
            _accept_files(shelf, got['files'], got['provenance']['provider'], got['provenance'], replace=True)
            with LOCK, database() as db:
                if got.get('measurement_date'):
                    db.execute('UPDATE atlas_shelves SET measurement_date=COALESCE(measurement_date, ?) WHERE id=?',
                               (got['measurement_date'], shelf_id))
                db.execute("UPDATE atlas_imports SET status='ready', error=NULL, updated_at=? WHERE id=?", (base.now(), import_id))
        except Exception as exc:
            if isinstance(exc, HTTPException):
                msg = str(exc.detail)
            elif isinstance(exc, (datasets.DatasetError, physionet.ConnectorError, ValueError)):
                msg = str(exc)
            else:
                msg = f'{type(exc).__name__}: {exc}'
            with LOCK, database() as db:
                db.execute("UPDATE atlas_imports SET status='failed', error=?, updated_at=? WHERE id=?", (msg[:500], base.now(), import_id))

    @router.post('/imports', status_code=202)
    def start_import(body: ImportBody):
        if body.provider == 'dataset':
            ds = _ds(datasets.resolve, body.link or '', body.dataset)
            if ds.research_only and not body.acknowledge_license:
                raise HTTPException(403, f'{ds.license}: acknowledge the licence before importing. {ds.terms}')
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', body.record):
                raise HTTPException(422, 'Invalid record ID.')
            key = str(uuid4())
            with LOCK, database() as db:
                shelf = must(db, 'atlas_shelves', body.shelf_id, 'Shelf')
                if shelf['module_id'] not in ds.parts or registry.pipeline_of(shelf['module_id']) != shelf['pipeline_id']:
                    raise HTTPException(422, f'{ds.title} does not feed this part.')
                busy = db.execute("SELECT 1 FROM atlas_imports WHERE shelf_id=? AND status='importing'", (body.shelf_id,)).fetchone()
                if busy:
                    raise HTTPException(409, 'An import is already running for this shelf.')
                db.execute('INSERT INTO atlas_imports VALUES(?,?,?,?,?,?,?,?,?)',
                           (key, body.shelf_id, 'dataset', ds.id, body.record, 'importing', None, base.now(), base.now()))
            importers.submit(_run_dataset_import, key, body.shelf_id, ds.id, body.record)
            return {'id': key, 'status': 'importing'}
        if body.provider != 'physionet_nsr2db' or body.dataset not in physionet.DATASETS:
            raise HTTPException(422, 'This provider is not available yet for this pipeline.')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', body.record):
            raise HTTPException(422, 'Invalid record name.')
        key = str(uuid4())
        with LOCK, database() as db:
            shelf = must(db, 'atlas_shelves', body.shelf_id, 'Shelf')
            ds = physionet.DATASETS[body.dataset]
            if (shelf['pipeline_id'], shelf['module_id']) != (ds['pipeline_id'], ds['module_id']):
                raise HTTPException(422, 'This dataset does not belong to the selected sub-pipeline.')
            busy = db.execute("SELECT 1 FROM atlas_imports WHERE shelf_id=? AND status='importing'", (body.shelf_id,)).fetchone()
            if busy:
                raise HTTPException(409, 'An import is already running for this shelf.')
            db.execute('INSERT INTO atlas_imports VALUES(?,?,?,?,?,?,?,?,?)',
                       (key, body.shelf_id, body.provider, body.dataset, body.record, 'importing', None, base.now(), base.now()))
        importers.submit(_run_import, key, body.shelf_id, body.dataset, body.record)
        return {'id': key, 'status': 'importing'}

    @router.get('/imports/{import_id}')
    def get_import(import_id: str):
        with database() as db:
            return must(db, 'atlas_imports', import_id, 'Import')

    # ------------------------------------------------------------------ jobs
    def _plan_athlete(db, athlete, module_id, test_shelf_id, mode):
        """Eligibility for one athlete. Returns (plan, reasons)."""
        reasons = []
        if mode == 'single':
            shelf = must(db, 'atlas_shelves', test_shelf_id, 'Shelf')
            status, missing, _ = shelf_status(db, shelf)
            if status not in ('Ready', 'Report ready'):
                reasons.append(f'Shelf "{shelf["label"]}" is {status.lower()}' + (f': {"; ".join(missing)}' if missing else '.'))
            return {'athlete_id': athlete['id'], 'athlete_name': athlete['name'], 'test_shelf_id': shelf['id'],
                    'test_label': shelf['label'], 'baseline_shelf_ids': [], 'protocol': shelf['protocol']}, reasons
        tests = ready_shelves(db, athlete['id'], module_id, role='testing')
        test = next((s for s in tests if s['id'] == test_shelf_id), None) if test_shelf_id else (tests[-1] if tests else None)
        if test is None:
            reasons.append('No ready testing shelf.')
            return {'athlete_id': athlete['id'], 'athlete_name': athlete['name'], 'test_shelf_id': None,
                    'baseline_shelf_ids': []}, reasons
        bases = ready_shelves(db, athlete['id'], module_id, role='baseline', protocol=test['protocol'])
        other = [s for s in ready_shelves(db, athlete['id'], module_id, role='baseline') if s['protocol'] != test['protocol']]
        # the same file on two shelves is one observation, not two (spec section 12: no false independence)
        fingerprint = lambda s: tuple(sorted(f['sha256'] for f in shelf_files(db, s['id'])))
        seen, unique, duplicates = {fingerprint(test): test['label']}, [], []
        for s in bases:
            fp = fingerprint(s)
            if fp in seen:
                duplicates.append({'shelf_id': s['id'], 'label': s['label'],
                                   'reason': f'same input files as "{seen[fp]}"; not an independent observation'})
            else:
                seen[fp] = s['label']
                unique.append(s)
        bases = unique
        ad = adapters.get(test['pipeline_id'], module_id)
        need = ad.min_baseline_shelves if ad else hrv.METRICS[0].min_sessions
        if len(bases) < need:
            reasons.append(f'Needs at least {need} ready baseline shel{"f" if need == 1 else "ves"} with protocol "{test["protocol"]}"; has {len(bases)}.')
        return {'athlete_id': athlete['id'], 'athlete_name': athlete['name'], 'test_shelf_id': test['id'],
                'test_label': test['label'], 'protocol': test['protocol'], 'baseline_shelf_ids': [s['id'] for s in bases],
                'excluded': [{'shelf_id': s['id'], 'label': s['label'], 'reason': f'protocol {s["protocol"]} differs'} for s in other]
                            + duplicates}, reasons

    def _plans_for(db, athlete, module_id, test_shelf_id):
        """Athlete-level plans. Most parts compare the latest testing shelf. Parts whose compatibility key is a
        different exercise or event (P04: back squat vs bench press, 30 m vs 60 m) get one comparison per key:
        the latest testing shelf of each protocol, each against its own baselines."""
        ad = adapters.get(registry.pipeline_of(module_id) or '', module_id)
        if test_shelf_id or not getattr(ad, 'one_test_per_protocol', False):
            plan, reasons = _plan_athlete(db, athlete, module_id, test_shelf_id, 'athlete')
            return [plan] if not reasons else [], reasons, [plan]
        latest = {}
        for t in ready_shelves(db, athlete['id'], module_id, role='testing'):
            latest[t['protocol']] = t                       # ordered by creation: the last one wins
        if not latest:
            plan, reasons = _plan_athlete(db, athlete, module_id, None, 'athlete')
            return [], reasons, [plan]
        ok, reasons, every = [], [], []
        for proto, t in latest.items():
            plan, why = _plan_athlete(db, athlete, module_id, t['id'], 'athlete')
            plan['excluded'] = [x for x in plan.get('excluded', []) if 'protocol' not in x['reason']]
            every.append(plan)
            (ok.append(plan) if not why else reasons.extend(f'{proto}: {w}' for w in why))
        return ok, ([] if ok else reasons), every

    def _validate(db, body: JobBody):
        mod = check_module(body.pipeline_id, body.module_id)
        if mod['id'] == 'eeg':
            return {'eligible': False, 'reasons': ['EEG runs in the Neuro-Buddy EEG workspace of P02.'], 'plans': []}
        if not runnable(body.pipeline_id, body.module_id):
            return {'eligible': False, 'reasons': [f'{mod["name"]} is {mod["status"]}; it has no processing of its own.'], 'plans': []}
        ad = adapters.get(body.pipeline_id, body.module_id)
        try:
            params = ad.clean_params(body.params) if ad else hrv.clean_params(body.params)
        except (hrv.HRVInputError, adapter_base.AdapterInputError) as exc:
            return {'eligible': False, 'reasons': [str(exc)], 'plans': []}
        if body.mode == 'single':
            shelf = must(db, 'atlas_shelves', body.target_id, 'Shelf')
            if shelf['module_id'] != body.module_id:
                return {'eligible': False, 'reasons': ['Wrong sub-pipeline: this shelf belongs to ' + shelf['module_id'] + '.'], 'plans': []}
            athlete = must(db, 'athletes', shelf['athlete_id'], 'Athlete')
            plan, reasons = _plan_athlete(db, athlete, body.module_id, shelf['id'], 'single')
            return {'eligible': not reasons, 'reasons': reasons, 'plans': [plan], 'params': params,
                    'team_id': athlete['team_id'], 'athlete_id': athlete['id']}
        if body.mode == 'athlete':
            athlete = must(db, 'athletes', body.target_id, 'Athlete')
            plans, reasons, every = _plans_for(db, athlete, body.module_id, body.test_shelf_id)
            return {'eligible': bool(plans) and not reasons, 'reasons': reasons, 'plans': plans or every, 'params': params,
                    'team_id': athlete['team_id'], 'athlete_id': athlete['id']}
        team = must(db, 'teams', body.target_id, 'Team')
        members = [dict(r) for r in db.execute('SELECT * FROM athletes WHERE team_id=? ORDER BY name', (team['id'],))]
        plans, blocked = [], []
        for a in members:
            ok, reasons, _ = _plans_for(db, a, body.module_id, None)
            (blocked.append({'athlete_id': a['id'], 'athlete_name': a['name'], 'reasons': reasons}) if not ok else plans.extend(ok))
        reasons = [] if plans else ['No athlete in this team is eligible.']
        return {'eligible': bool(plans), 'reasons': reasons, 'plans': plans, 'blocked': blocked, 'params': params,
                'team_id': team['id'], 'athlete_id': None}

    @router.post('/jobs/validate')
    def validate(body: JobBody):
        with database() as db:
            return _validate(db, body)

    def _idempotency(db, body, check):
        ids = []
        for plan in check['plans']:
            for sid in [plan['test_shelf_id']] + plan['baseline_shelf_ids']:
                ids.append([sid, sorted(f['sha256'] for f in shelf_files(db, sid))])
        ad = adapters.get(body.pipeline_id, body.module_id)
        cross = []
        if getattr(ad, 'cross_reference', False):
            # The report also shows P01 HRV/RHR: a new or deleted P01 report must give a new job, not reuse the old one.
            for aid in sorted({plan.get('athlete_id') for plan in check['plans'] if plan.get('athlete_id')}):
                cross.append([aid, sorted(f"{r['report_id']}:{r.get('revision')}" for r in all_reports(
                    db, athlete_id=aid, pipeline_id='P01', include_references=False, include_children=True)
                    if r['module_id'] == 'hrv')])
        raw = json.dumps([body.mode, body.target_id, body.module_id, ids, check['params'],
                          ad.engine_version if ad else hrv.ENGINE_VERSION] + ([cross] if cross else []), sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()

    @router.post('/jobs', status_code=202)
    def create_job(body: JobBody, response: Response):
        with LOCK, database() as db:
            check = _validate(db, body)
            if not check['eligible']:
                raise HTTPException(422, {'message': 'Not eligible for processing.', **check})
            key = _idempotency(db, body, check)
            existing = db.execute("SELECT * FROM atlas_jobs WHERE idempotency_key=? AND status IN ('queued','running','generating_report','completed') "
                                  'ORDER BY created_at DESC LIMIT 1', (key,)).fetchone()
            if existing:
                result = json.loads(existing['result']) if existing['result'] else {}
                ids = [c.get('report_id') for c in result.get('children', []) if c.get('report_id')]
                alive = all(db.execute('SELECT 1 FROM atlas_reports WHERE id=? AND active=1', (i,)).fetchone() for i in ids)
                if existing['status'] != 'completed' or alive:
                    response.status_code = 200
                    return {'id': existing['id'], 'status': existing['status'], 'reused': True}
            job_id = str(uuid4())
            db.execute('INSERT INTO atlas_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (job_id, body.mode, body.target_id, body.pipeline_id, body.module_id, body.test_shelf_id,
                        json.dumps({'params': check['params'], 'plans': check['plans'], 'blocked': check.get('blocked', [])}),
                        'queued', 'queued', None, key, None, check['team_id'], check['athlete_id'], base.now(), base.now()))
        workers.submit(_run_job, job_id)
        return {'id': job_id, 'status': 'queued', 'reused': False}

    def _set_job(job_id, **cols):
        cols['updated_at'] = base.now()
        with LOCK, database() as db:
            db.execute(f'UPDATE atlas_jobs SET {", ".join(k + "=?" for k in cols)} WHERE id=?', (*cols.values(), job_id))

    def _analyze_shelf(db, shelf_id, params):
        shelf = must(db, 'atlas_shelves', shelf_id, 'Shelf')
        files = shelf_files(db, shelf_id)
        res = hrv.analyze(shelf_dir(shelf_id), [f['name'] for f in files], params)
        return shelf, files, res

    def _run_hrv(job, plan, params, link=None):
        mode = 'single' if job['mode'] == 'single' else 'comparison'
        with database() as db:
            athlete = must(db, 'athletes', plan['athlete_id'], 'Athlete')
            team = must(db, 'teams', athlete['team_id'], 'Team')
            test_shelf, test_files, test = _analyze_shelf(db, plan['test_shelf_id'], params)
            history = []
            for sid in plan['baseline_shelf_ids']:
                if sid == test_shelf['id']:
                    continue
                s, _, r = _analyze_shelf(db, sid, params)
                history.append((s, r))
        _set_job(job['id'], stage='generating_report', status='generating_report')
        q = test['features']['quality']
        comparisons, snapshots = [], []
        for cfg in hrv.METRICS:
            cfg = dataclasses.replace(cfg, threshold_sd=params['threshold_sd'])
            value = test['features']['values'].get(cfg.metric_id)
            if mode == 'single':
                snap = baseline.fit(cfg, [])
                row = baseline.compare(cfg, value, q, snap)
                row['flag'] = 'descriptive'
            else:
                snap = baseline.fit(cfg, [(s['id'], r['features']['values'].get(cfg.metric_id), r['features']['quality'])
                                          for s, r in history], exclude_ids={test_shelf['id']})
                row = baseline.compare(cfg, value, q, snap)
                snapshots.append(snap)
            comparisons.append(row)
        report_id = str(uuid4())
        meta = {'protocol': params['protocol'], 'measurement_date': test_shelf.get('measurement_date'),
                'source_label': test_shelf.get('source_id')}
        ev = hrv_report.evidence_rows(report_id, comparisons, meta)
        subject_key = link['subject_key'] if link else f'{athlete["id"]}|hrv|{mode}|{test_shelf["id"]}'
        with database() as db:
            prev = db.execute('SELECT MAX(revision) FROM atlas_reports WHERE subject_key=?', (subject_key,)).fetchone()[0] or 0
        title = f'HRV {"comparison" if mode == "comparison" else "single"}: {test_shelf["label"]}'
        if link:
            title = f'{link["title_prefix"]}: {test_shelf["label"]}'
        prov = json.loads(test_shelf['provenance']) if test_shelf.get('provenance') else {}
        ctx = {'report_id': report_id, 'title': title, 'team': team['name'], 'athlete': athlete['name'],
               'athlete_id': athlete['id'], 'role': mode, 'revision': prev + 1, 'generated_at': base.now(),
               'measurement_date': test_shelf.get('measurement_date'),
               'shelf': {'label': test_shelf['label'], 'role': test_shelf['role'], 'files': test_files,
                         'protocol': test_shelf['protocol']},
               'provenance': prov, 'analysis': test, 'comparisons': comparisons, 'evidence': ev, 'mode': mode,
               'excluded': plan.get('excluded') or [],
               'baseline_histories': {m.metric_id: [(s.get('measurement_date') or s['label'], r['features']['values'].get(m.metric_id))
                                                    for s, r in history] for m in hrv.METRICS}}
        html = hrv_report.render_report(ctx)
        evidence_doc = {'schema_version': 'atlas.report-evidence/1', 'report_id': report_id, 'pipeline_id': 'P01',
                        'module_id': 'hrv', 'role': 'descriptive' if mode == 'single' else 'comparison',
                        'athlete_id': athlete['id'], 'team_id': team['id'], 'engine_version': hrv.ENGINE_VERSION,
                        'params': params, 'quality': q, 'features': test['features'], 'source': test['source'],
                        'provenance': prov, 'baselines': [s.as_dict() for s in snapshots], 'evidence': ev}
        folder = report_dir(report_id)
        tmp = REPORTS / f'.{report_id}.part'
        tmp.mkdir()
        (tmp / 'report.html').write_text(html, encoding='utf-8')
        (tmp / 'evidence.json').write_text(json.dumps(evidence_doc, indent=1, default=str), encoding='utf-8')
        tmp.replace(folder)
        inputs = {'test_shelf_id': test_shelf['id'], 'baseline_shelf_ids': [s['id'] for s, _ in history],
                  'file_sha256': [f['sha256'] for f in test_files]}
        with LOCK, database() as db:
            for snap in snapshots:
                db.execute('INSERT OR IGNORE INTO atlas_baselines VALUES(?,?,?,?,?,?,?,?)',
                           (str(uuid4()), athlete['id'], 'P01', 'hrv', snap.metric_id, snap.version, json.dumps(snap.as_dict()), base.now()))
            db.execute('UPDATE atlas_reports SET active=0 WHERE subject_key=?', (subject_key,))
            db.execute(f'INSERT INTO atlas_reports({REPORT_COLS}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (report_id, job['id'], team['id'], athlete['id'], 'P01', 'hrv', title,
                        'descriptive' if mode == 'single' else 'comparison', subject_key, prev + 1, 1,
                        test_shelf.get('measurement_date'), base.now(), hrv.ENGINE_VERSION, q,
                        test_shelf.get('source_id'), json.dumps(inputs), 'pipeline'))
            _link_report(db, report_id, subject_key, mode, link)
        return report_id

    def _analyze_generic(db, ad, shelf_id, params):
        shelf = must(db, 'atlas_shelves', shelf_id, 'Shelf')
        files = shelf_files(db, shelf_id)
        res = ad.analyze(shelf_dir(shelf_id), [f['name'] for f in files], params)
        for sess in res['sessions']:
            sess['date'] = sess.get('date') or shelf.get('measurement_date')
        return shelf, files, res

    def _reference_sessions(db, ad, params, exclude=None):
        """Every ready reference shelf of this part (any team): footage the coach marked as reference form."""
        rows = [dict(r) for r in db.execute(
            'SELECT s.*, a.name AS athlete_name FROM atlas_shelves s JOIN athletes a ON a.id=s.athlete_id '
            "WHERE s.pipeline_id=? AND s.module_id=? AND s.role='reference' ORDER BY s.created_at", (ad.pipeline_id, ad.module_id))]
        out = []
        for r in rows:
            if r['id'] == exclude or shelf_status(db, r)[0] not in ('Ready', 'Report ready'):
                continue
            prov = json.loads(r['provenance']) if r.get('provenance') else {}
            item = {'shelf_id': r['id'], 'label': f'{r["athlete_name"]}: {r["label"]}', 'protocol': r['protocol'],
                    'synthetic': bool(prov.get('synthetic')), 'values': {}, 'detail': {}, 'method': None, 'error': None}
            try:
                # the reference clip's own defaults (not the test's start/length), same pose model as the test
                rp = ad.clean_params({'protocol': r['protocol'], 'pose_model': params.get('pose_model', 'full')})
                _, _, res = _analyze_generic(db, ad, r['id'], rp)
                sess = res['sessions'][0]
                item.update(values=sess['values'], detail=sess.get('detail') or {}, method=res['source'].get('method'),
                            synthetic=item['synthetic'] or bool(res['source'].get('synthetic')), quality=sess['quality'])
            except (adapter_base.AdapterInputError, ValueError, OSError) as e:
                item['error'] = str(e)[:300]
            out.append(item)
        return out

    P01_CROSS = ('hrv.rmssd_ms', 'hr.resting_bpm', 'hrv.sdnn_ms')

    def _p01_cross(db, athlete_id):
        """Resting HRV and RHR of this athlete as P01 Physiological / HRV already reported them (owner 2026-12-05:
        take them from P01, do not enter them twice). Read from the P01 reports' evidence, never recalculated."""
        rows = {}
        for r in all_reports(db, athlete_id=athlete_id, pipeline_id='P01', include_references=False, include_children=True):
            if r['module_id'] != 'hrv':
                continue
            for e in report_evidence_rows(db, r):
                if e.get('metric_id') not in P01_CROSS or e.get('value') is None:
                    continue
                key = (e.get('session_id') or e.get('date') or r['report_id'], e['metric_id'])
                old = rows.get(key)
                if old is None or (old.get('z') is None and e.get('z') is not None):
                    rows[key] = {**e, 'report_title': r['title'], 'report_url': r['html_url'], 'synthetic': e.get('synthetic')}
        return sorted(rows.values(), key=lambda e: (e.get('date') or '', e['metric_id']))

    def publish_report(report_id, html, evidence_doc, extra_files=None):
        folder = report_dir(report_id)
        tmp = REPORTS / f'.{report_id}.part'
        tmp.mkdir()
        (tmp / 'report.html').write_text(html, encoding='utf-8')
        (tmp / 'evidence.json').write_text(json.dumps(evidence_doc, indent=1, default=str), encoding='utf-8')
        for name, text in (extra_files or {}).items():
            (tmp / name).write_text(text, encoding='utf-8')
        tmp.replace(folder)

    def _run_generic(ad, job, plan, params, link=None):
        """Shared runner for every adapter: sessions -> per-metric baseline -> comparison -> HTML + evidence."""
        mode = 'single' if job['mode'] == 'single' else 'comparison'
        if getattr(ad, 'one_test_per_protocol', False) and plan.get('protocol'):
            params = {**params, 'protocol': plan['protocol']}   # the key that was compared, not the panel default
        with database() as db:
            athlete = must(db, 'athletes', plan['athlete_id'], 'Athlete')
            team = must(db, 'teams', athlete['team_id'], 'Team')
            test_shelf, test_files, test = _analyze_generic(db, ad, plan['test_shelf_id'], params)
            history = []
            for sid in plan['baseline_shelf_ids']:
                if sid == test_shelf['id']:
                    continue
                s, _, r = _analyze_generic(db, ad, sid, params)
                history.append((s, r))
            references = _reference_sessions(db, ad, params, exclude=test_shelf['id']) if getattr(ad, 'reference_footage', False) else []
        _set_job(job['id'], stage='generating_report', status='generating_report')
        test_ids = {sess['session_id'] for sess in test['sessions']}
        hist_sessions = sorted(((s, sess) for s, r in history for sess in r['sessions']),
                               key=lambda x: (x[1].get('date') or '', x[0]['created_at']))
        comparisons, snapshots = [], []
        metrics = [dataclasses.replace(m, threshold_sd=params['threshold_sd']) for m in ad.metrics_for([test] + [r for _, r in history])]
        for cfg in metrics:
            snap = None
            if mode == 'comparison':
                snap = baseline.fit(cfg, [(f'{s["id"]}:{sess["session_id"]}', sess['values'].get(cfg.metric_id), sess['quality'])
                                          for s, sess in hist_sessions if sess['session_id'] not in test_ids])
            for sess in test['sessions']:
                value = sess['values'].get(cfg.metric_id)
                if value is None and (snap is None or snap.n == 0):
                    continue   # metric not part of this input form (for example device estimate vs CPET)
                if mode == 'single':
                    row = baseline.compare(cfg, value, sess['quality'], baseline.fit(cfg, []))
                    row['flag'] = 'descriptive' if value is not None else 'not_available'
                else:
                    row = baseline.compare(cfg, value, sess['quality'], snap)
                row.update(date=sess.get('date'), session_id=sess['session_id'], extra=ad.row_extra(sess, cfg))
                comparisons.append(row)
            if snap is not None and snap.n:
                snapshots.append(snap)
        quality = adapter_base.worst_quality([sess['quality'] for sess in test['sessions']])
        prov = json.loads(test_shelf['provenance']) if test_shelf.get('provenance') else {}
        synthetic = bool(prov.get('synthetic') or test['source'].get('synthetic'))
        report_id = str(uuid4())
        dates = sorted(d for d in (sess.get('date') for sess in test['sessions']) if d)
        mdate = dates[-1] if dates else test_shelf.get('measurement_date')
        meta = {'protocol': test_shelf['protocol'], 'measurement_date': mdate,
                'source_label': test_shelf.get('source_id'), 'synthetic': synthetic}
        ev = adapter_base.evidence_rows(ad, report_id, comparisons, meta)
        subject_key = link['subject_key'] if link else f'{athlete["id"]}|{ad.pipeline_id}/{ad.module_id}|{mode}|{test_shelf["id"]}'
        with database() as db:
            prev = db.execute('SELECT MAX(revision) FROM atlas_reports WHERE subject_key=?', (subject_key,)).fetchone()[0] or 0
        tag = f' · {ad.title_tag(params)}' if hasattr(ad, 'title_tag') else ''
        title = f'{ad.name}{tag} {"comparison" if mode == "comparison" else "single"}: {test_shelf["label"]}' + (' (synthetic)' if synthetic else '')
        if link:
            title = f'{link["title_prefix"]}: {test_shelf["label"]}' + (' (synthetic)' if synthetic else '')
        with_data = [m for m in metrics if any(sess['values'].get(m.metric_id) is not None for _, sess in hist_sessions)]
        hm = with_data[0].metric_id if with_data else None
        trends = []
        if mode == 'comparison':
            wanted = set(ad.trend_metrics(with_data))
            for cfg in with_data:
                if cfg.metric_id not in wanted:
                    continue
                rows = [c for c in comparisons if c['metric_id'] == cfg.metric_id]
                band = (rows[0]['baseline_low'], rows[0]['baseline_high']) if rows and rows[0].get('baseline_low') is not None else None
                trends.append({'metric_id': cfg.metric_id, 'label': cfg.label, 'unit': cfg.unit, 'band': band,
                               'history': [(sess.get('date') or s['label'], sess['values'].get(cfg.metric_id)) for s, sess in hist_sessions],
                               'tests': [(c.get('date'), c['value']) for c in rows],
                               'z': [c.get('z') for c in rows], 'flags': [c.get('flag') for c in rows],
                               'caption': ad.trend_caption(cfg, test) if hasattr(ad, 'trend_caption') else ''})
        ctx = {'report_id': report_id, 'title': title, 'team': team['name'], 'athlete': athlete['name'],
               'athlete_id': athlete['id'], 'revision': prev + 1, 'generated_at': base.now(), 'measurement_date': mdate,
               'shelf': {'label': test_shelf['label'], 'role': test_shelf['role'], 'files': test_files,
                         'protocol': test_shelf['protocol']},
               'provenance': prov, 'analysis': test, 'comparisons': comparisons, 'evidence': ev, 'mode': mode,
               'quality': quality, 'synthetic': synthetic, 'history_metric': hm, 'metrics': metrics, 'trends': trends,
               'excluded': plan.get('excluded') or [], 'history_sessions': [sess for _, sess in hist_sessions],
               'baseline_history': [(sess.get('date') or s['label'], sess['values'].get(hm)) for s, sess in hist_sessions] if hm else [],
               'reference_sessions': references}
        if getattr(ad, 'cross_reference', False):
            with database() as db:
                ctx['cross_refs'] = _p01_cross(db, athlete['id'])
        html = ad.render(ctx) if hasattr(ad, 'render') else adapter_base.render_generic(ad, ctx)
        evidence_doc = {'schema_version': 'atlas.report-evidence/1', 'report_id': report_id, 'pipeline_id': ad.pipeline_id,
                        'module_id': ad.module_id, 'role': 'descriptive' if mode == 'single' else 'comparison',
                        'athlete_id': athlete['id'], 'team_id': team['id'], 'engine_version': ad.engine_version,
                        'params': params, 'quality': quality, 'synthetic': synthetic, 'source': test['source'],
                        'sessions': [{k: v for k, v in sess.items()} for sess in test['sessions']],
                        'provenance': prov, 'baselines': [x.as_dict() for x in snapshots], 'evidence': ev,
                        'reference_footage': [{k: r[k] for k in ('shelf_id', 'label', 'protocol', 'synthetic', 'values', 'error')}
                                              for r in references]}
        publish_report(report_id, html, evidence_doc)
        inputs = {'test_shelf_id': test_shelf['id'], 'baseline_shelf_ids': [s['id'] for s, _ in history],
                  'file_sha256': [f['sha256'] for f in test_files], 'synthetic': synthetic,
                  'reference_shelf_ids': [r['shelf_id'] for r in references if not r['error']]}
        with LOCK, database() as db:
            for snap in snapshots:
                db.execute('INSERT OR IGNORE INTO atlas_baselines VALUES(?,?,?,?,?,?,?,?)',
                           (str(uuid4()), athlete['id'], ad.pipeline_id, ad.module_id, snap.metric_id, snap.version,
                            json.dumps(snap.as_dict()), base.now()))
            db.execute('UPDATE atlas_reports SET active=0 WHERE subject_key=?', (subject_key,))
            db.execute(f'INSERT INTO atlas_reports({REPORT_COLS}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (report_id, job['id'], team['id'], athlete['id'], ad.pipeline_id, ad.module_id, title,
                        'descriptive' if mode == 'single' else 'comparison', subject_key, prev + 1, 1,
                        mdate, base.now(), ad.engine_version, quality,
                        'synthetic_fixture' if synthetic else test_shelf.get('source_id'), json.dumps(inputs), 'pipeline'))
            _link_report(db, report_id, subject_key, mode, link)
        return report_id

    def _link_report(db, report_id, subject_key, mode, link):
        """Folder structure: a comparison is the longitudinal report; every baseline file and the testing file
        get their own single report filed under it. A new longitudinal revision retires the old one's files."""
        if link:
            db.execute('UPDATE atlas_reports SET parent_id=?, group_role=? WHERE id=?',
                       (link['parent_id'], link['group_role'], report_id))
        elif mode == 'comparison':
            db.execute('UPDATE atlas_reports SET active=0 WHERE parent_id IN '
                       '(SELECT id FROM atlas_reports WHERE subject_key=? AND id<>?)', (subject_key, report_id))
            db.execute("UPDATE atlas_reports SET group_role='longitudinal' WHERE id=?", (report_id,))

    def _run_children(ad, job, plan, params, parent_id):
        """One single (descriptive) report per baseline file, oldest first, then one for the testing file."""
        with database() as db:
            shelves = [must(db, 'atlas_shelves', sid, 'Shelf') for sid in plan['baseline_shelf_ids'] if sid != plan['test_shelf_id']]
        shelves.sort(key=lambda s: (s.get('measurement_date') or '', s['created_at']))
        todo = [(s['id'], 'baseline', f'Baseline {i} of {len(shelves)}') for i, s in enumerate(shelves, 1)]
        todo.append((plan['test_shelf_id'], 'testing', 'Testing file'))
        single_job = {**dict(job), 'mode': 'single'}
        made, failed = [], []
        for sid, role, prefix in todo:
            sub = {'athlete_id': plan['athlete_id'], 'athlete_name': plan.get('athlete_name'),
                   'test_shelf_id': sid, 'baseline_shelf_ids': [], 'excluded': []}
            link = {'parent_id': parent_id, 'group_role': role, 'title_prefix': prefix,
                    'subject_key': f'{parent_id}|{role}|{sid}'}
            try:
                made.append(_run_generic(ad, single_job, sub, params, link) if ad else _run_hrv(single_job, sub, params, link))
            except Exception as exc:
                failed.append({'shelf_id': sid, 'error': f'{type(exc).__name__}: {str(exc)[:300]}'})
        return made, failed

    def _run_job(job_id):
        with database() as db:
            job = must(db, 'atlas_jobs', job_id, 'Job')
        spec = json.loads(job['params'])
        _set_job(job_id, status='running', stage='running', error=None)
        children = []
        for plan in spec['plans']:
            try:
                ad = adapters.get(job['pipeline_id'], job['module_id'])
                rid = _run_generic(ad, job, plan, spec['params']) if ad else _run_hrv(job, plan, spec['params'])
                child = {'athlete_id': plan['athlete_id'], 'athlete_name': plan.get('athlete_name'),
                         'status': 'completed', 'report_id': rid}
                if job['mode'] != 'single':
                    child['file_report_ids'], child['file_report_errors'] = _run_children(ad, job, plan, spec['params'], rid)
                children.append(child)
            except Exception as exc:
                children.append({'athlete_id': plan['athlete_id'], 'athlete_name': plan.get('athlete_name'),
                                 'status': 'failed', 'error': f'{type(exc).__name__}: {str(exc)[:500]}'})
        ok = [c for c in children if c['status'] == 'completed']
        result = {'children': children, 'blocked': spec.get('blocked', []), 'report_ids': [c['report_id'] for c in ok]}
        if ok:
            _set_job(job_id, status='completed', stage='completed', result=json.dumps(result),
                     error=None if len(ok) == len(children) else f'{len(children) - len(ok)} athlete(s) failed.')
        else:
            _set_job(job_id, status='failed', stage='failed', result=json.dumps(result),
                     error='; '.join(c.get('error', '') for c in children)[:2000] or 'No input processed.')

    def job_out(row, full=False):
        out = {k: row[k] for k in ('id', 'mode', 'target_id', 'pipeline_id', 'module_id', 'test_shelf_id', 'status',
                                   'stage', 'error', 'team_id', 'athlete_id', 'created_at', 'updated_at')}
        result = json.loads(row['result']) if row['result'] else {}
        out['report_ids'] = result.get('report_ids', [])
        if full:
            out['result'] = result
            out['plan'] = json.loads(row['params'])
        return out

    @router.get('/jobs')
    def list_jobs(limit: int = Query(30, ge=1, le=200)):
        with database() as db:
            return {'jobs': [job_out(r) for r in db.execute('SELECT * FROM atlas_jobs ORDER BY created_at DESC LIMIT ?', (limit,))]}

    @router.get('/jobs/{job_id}')
    def get_job(job_id: str):
        with database() as db:
            return job_out(must(db, 'atlas_jobs', job_id, 'Job'), full=True)

    @router.post('/jobs/{job_id}/retry', status_code=202)
    def retry_job(job_id: str, response: Response):
        with database() as db:
            job = must(db, 'atlas_jobs', job_id, 'Job')
        if job['status'] not in ('failed', 'interrupted'):
            raise HTTPException(409, 'Only failed or interrupted jobs can be retried.')
        params = json.loads(job['params'])['params']
        return create_job(JobBody(mode=job['mode'], target_id=job['target_id'], pipeline_id=job['pipeline_id'],
                                  module_id=job['module_id'], test_shelf_id=job['test_shelf_id'], params=params), response)

    @router.get('/references')
    def references(pipeline_id: str, module_id: str):
        """Observations a reference module shows from its source pipeline, read from the source reports'
        evidence. Nothing is recalculated and nothing is stored twice."""
        mod = check_module(pipeline_id, module_id)
        if not mod.get('references'):
            raise HTTPException(422, 'This sub-pipeline is not a reference view.')
        sp, sm = mod['references'].split('/')
        with database() as db:
            reps = all_reports(db, pipeline_id=sp, include_references=False)
            reps = [r for r in reps if r['module_id'] == sm]
            names = {r['id']: dict(r) for r in db.execute('SELECT id,name,team_id FROM athletes')}
            out = []
            for r in reps:
                rows = report_evidence_rows(db, r)
                out.append({'report_id': r['report_id'], 'title': r['title'], 'athlete_id': r['athlete_id'],
                            'athlete_name': names.get(r['athlete_id'], {}).get('name'), 'role': r['role'],
                            'created_at': r['created_at'], 'measurement_date': r['measurement_date'],
                            'quality': r['quality'], 'source': r['source'], 'html_url': r['html_url'],
                            'observations': [{k: x.get(k) for k in ('evidence_id', 'metric_id', 'label', 'value', 'unit', 'flag', 'date', 'kind')}
                                             for x in rows if x.get('value') is not None]})
        return {'pipeline_id': pipeline_id, 'module_id': module_id, 'source': {'pipeline_id': sp, 'module_id': sm},
                'note': f'Shown from {sp} {sm}; not recalculated and counted once (under {sp}) in AI evidence.', 'reports': out}

    # ------------------------------------------------------------------ reports (one shared index)
    def _eeg_children(result, folder, parent_rid):
        """The per-file EEG reports (each baseline + the testing recording) of one longitudinal EEG run."""
        hidden = set(result.get('hidden_file_reports') or [])
        items = result.get('individual') or []
        bases = [x for x in items if x.get('classification') == 'baseline']
        out, nb = [], 0
        for x in items:
            if not x.get('entrypoint'):
                continue
            if x.get('classification') == 'baseline':
                nb += 1
                suffix, role, prefix = f'b{nb}', 'baseline', f'Baseline {nb} of {len(bases)}'
            else:
                suffix, role, prefix = 't', 'testing', 'Testing file'
            rid = f'{parent_rid}~{suffix}'
            if rid in hidden:
                continue
            out.append((rid, role, prefix, (folder + '/' if folder else '') + x['entrypoint']))
        return out

    def _eeg_reports(db, athlete_id=None, team_id=None, include_children=False):
        """Neuro-Buddy EEG analyses, mirrored into the Atlas index under P02 (read-only, never copied)."""
        names = {r['id']: dict(r) for r in db.execute('SELECT id,team_id,name FROM athletes')}
        out = []
        for j in db.execute("SELECT id,mode,athlete_id,team_id,created_at,result FROM jobs WHERE status='completed' ORDER BY created_at DESC"):
            result = json.loads(j['result']) if j['result'] else {}
            entries = []
            if j['mode'] == 'team':
                for m in result.get('members') or []:
                    if m.get('athlete_id') and (m.get('status') in (None, 'completed')):
                        entries.append((m['athlete_id'], f'athletes/{m["athlete_id"]}/athlete_report.html', 'comparison',
                                        f'athletes/{m["athlete_id"]}', f'eeg-{j["id"]}-{m["athlete_id"]}', result.get('task_type'),
                                        m.get('result') or {}))
            elif j['athlete_id']:
                path = result.get('entrypoint') or ('report.html' if j['mode'] == 'single' else 'athlete_report.html')
                task = result.get('task_type') or (result.get('comparison') or {}).get('task_type')
                entries.append((j['athlete_id'], path, 'descriptive' if j['mode'] == 'single' else 'comparison', '',
                                f'eeg-{j["id"]}', task, result))
            for aid, path, role, folder, rid, task, res in entries:
                a = names.get(aid)
                if not a or (athlete_id and aid != athlete_id) or (team_id and a['team_id'] != team_id):
                    continue
                if include_children and role == 'comparison':
                    hidden = set(result.get('hidden_file_reports') or [])
                    for cid, crole, prefix, cpath in _eeg_children({**res, 'hidden_file_reports': hidden}, folder, rid):
                        out.append({'report_id': cid, 'job_id': j['id'], 'team_id': a['team_id'], 'athlete_id': aid,
                                    'pipeline_id': 'P02', 'module_id': 'eeg', 'submodule': task or None,
                                    'title': f'{prefix}: EEG recording' + (f' ({task})' if task else ''),
                                    'role': 'descriptive', 'revision': 1, 'active': True, 'measurement_date': None,
                                    'created_at': j['created_at'], 'engine_version': 'neurobuddy ' + base.PIPELINE_VERSION,
                                    'quality': None, 'source': 'neurobuddy', 'kind': 'pipeline',
                                    'parent_id': rid, 'group_role': crole,
                                    'html_url': f'/api/v2/artifacts/{j["id"]}/{cpath}', 'evidence_url': f'/api/v3/reports/{cid}/evidence',
                                    '_folder': folder})
                out.append({'report_id': rid, 'job_id': j['id'], 'team_id': a['team_id'], 'athlete_id': aid,
                            'parent_id': None, 'group_role': 'longitudinal' if role == 'comparison' else None,
                            'pipeline_id': 'P02', 'module_id': 'eeg', 'submodule': task or None,
                            'title': f'EEG {"longitudinal comparison" if role == "comparison" else "single recording"}'
                                     + (f' ({task})' if task else ''),
                            'role': role, 'revision': 1, 'active': True, 'measurement_date': None,
                            'created_at': j['created_at'], 'engine_version': 'neurobuddy ' + base.PIPELINE_VERSION,
                            'quality': None, 'source': 'neurobuddy', 'kind': 'pipeline',
                            'html_url': f'/api/v2/artifacts/{j["id"]}/{path}', 'evidence_url': f'/api/v3/reports/{rid}/evidence',
                            '_folder': folder})
        return out

    def _report_out(row):
        r = dict(row)
        return {'report_id': r['id'], 'job_id': r['job_id'], 'team_id': r['team_id'], 'athlete_id': r['athlete_id'],
                'pipeline_id': r['pipeline_id'], 'module_id': r['module_id'], 'submodule': None, 'title': r['title'],
                'role': r['role'], 'revision': r['revision'], 'active': bool(r['active']),
                'measurement_date': r['measurement_date'], 'created_at': r['created_at'],
                'engine_version': r['engine_version'], 'quality': r['quality'], 'source': r['source'], 'kind': r['kind'],
                'parent_id': r.get('parent_id'), 'group_role': r.get('group_role'),
                'html_url': f'/api/v3/reports/{r["id"]}/html', 'evidence_url': f'/api/v3/reports/{r["id"]}/evidence'}

    def all_reports(db, athlete_id=None, team_id=None, pipeline_id=None, include_history=False, include_references=True,
                    include_children=False):
        """Report index. Per-file reports (children of a longitudinal report) are only listed for the report
        folders; AI evidence and reference views use the main reports so nothing is counted twice."""
        q, args = 'SELECT * FROM atlas_reports WHERE 1=1', []
        if not include_children:
            q += ' AND parent_id IS NULL'
        for col, val in (('athlete_id', athlete_id), ('team_id', team_id), ('pipeline_id', pipeline_id)):
            if val:
                q += f' AND {col}=?'
                args.append(val)
        if not include_history:
            q += ' AND active=1'
        items = [_report_out(r) for r in db.execute(q + ' ORDER BY created_at DESC', args)]
        if pipeline_id in (None, 'P02'):
            items += _eeg_reports(db, athlete_id, team_id, include_children)
        if include_references:
            refs = []
            pool = items if pipeline_id is None else all_reports(db, athlete_id, team_id, None, include_history, False)
            for r in pool:
                if r.get('parent_id'):
                    continue
                for rp, rm in registry.referencing_modules(r['pipeline_id'], r['module_id']):
                    if pipeline_id in (None, rp):
                        refs.append({**r, 'pipeline_id': rp, 'module_id': rm, 'reference': True,
                                     'reference_of': {'pipeline_id': r['pipeline_id'], 'module_id': r['module_id']}})
            items += refs
        items.sort(key=lambda r: r['created_at'], reverse=True)
        return items

    @router.get('/reports')
    def list_reports(athlete_id: str | None = None, team_id: str | None = None, pipeline_id: str | None = None,
                     include_history: bool = False, include_files: bool = False):
        with database() as db:
            items = all_reports(db, athlete_id, team_id, pipeline_id, include_history, include_children=include_files)
            teams = [dict(r) for r in db.execute('SELECT id,name FROM teams ORDER BY name COLLATE NOCASE')]
            athletes = [dict(r) for r in db.execute('SELECT id,team_id,name FROM athletes ORDER BY name COLLATE NOCASE')]
            pending = [job_out(r) for r in db.execute("SELECT * FROM atlas_jobs WHERE status IN ('queued','running','generating_report') ORDER BY created_at")]
        for i in items:
            i.pop('_folder', None)
        return {'reports': items, 'teams': teams, 'athletes': athletes, 'pending_jobs': pending,
                'pipelines': [{'id': p['id'], 'name': p['name'], 'modules': [{'id': m['id'], 'name': m['name']} for m in p['modules']]}
                              for p in registry.PIPELINES]}

    def _find_report(db, report_id):
        m = EEG_REPORT_ID.fullmatch(report_id or '')
        if m:
            hit = next((r for r in _eeg_reports(db, include_children=True) if r['report_id'] == report_id), None)
            if not hit:
                raise HTTPException(404, 'Report not found.')
            return hit
        report_dir(report_id)
        return _report_out(must(db, 'atlas_reports', report_id, 'Report'))

    @router.get('/reports/{report_id}')
    def get_report(report_id: str):
        with database() as db:
            r = _find_report(db, report_id)
        r.pop('_folder', None)
        return r

    @router.delete('/reports/{report_id}')
    def delete_report(report_id: str):
        """Delete one report from the report folders. A longitudinal report goes with all its revisions and the
        baseline/testing file reports filed under it. Uploaded files (shelves) are kept."""
        m = EEG_REPORT_ID.fullmatch(report_id or '')
        if m:
            job_id, member, child = m.groups()
            if child:   # one EEG file report inside a longitudinal EEG run: removed from the folder
                with LOCK, database() as db:
                    job = must(db, 'jobs', job_id, 'Report')
                    result = json.loads(job['result']) if job['result'] else {}
                    hidden = set(result.get('hidden_file_reports') or []) | {report_id}
                    result['hidden_file_reports'] = sorted(hidden)
                    db.execute('UPDATE jobs SET result=?, updated_at=? WHERE id=?',
                               (json.dumps(result, allow_nan=False), base.now(), job_id))
                return {'deleted': True, 'report_id': report_id, 'removed': [report_id]}
            out = base.delete_job(job_id, athlete_id=member)
            return {'deleted': True, 'report_id': report_id, 'removed': [report_id], 'eeg': out.get('removed')}
        report_dir(report_id)
        with LOCK, database() as db:
            r = must(db, 'atlas_reports', report_id, 'Report')
            if r.get('parent_id'):
                ids = [report_id]
            else:
                ids = [x['id'] for x in db.execute('SELECT id FROM atlas_reports WHERE subject_key=?', (r['subject_key'],))]
                marks = ','.join('?' * len(ids))
                ids += [x['id'] for x in db.execute(f'SELECT id FROM atlas_reports WHERE parent_id IN ({marks})', ids)]
            db.executemany('DELETE FROM atlas_reports WHERE id=?', [(i,) for i in ids])
        for i in ids:
            shutil.rmtree(report_dir(i), ignore_errors=True)
        return {'deleted': True, 'report_id': report_id, 'removed': ids}

    @router.delete('/teams/{team_id}')
    def delete_team(team_id: str):
        """Delete a team with everything under it: athletes, uploaded files (Atlas and EEG), jobs, reports, baselines."""
        with LOCK, database() as db:
            must(db, 'teams', team_id, 'Team')
            aids = [r['id'] for r in db.execute('SELECT id FROM athletes WHERE team_id=?', (team_id,))]
            am = ','.join('?' * len(aids)) or "''"
            shelves = [r['id'] for r in db.execute(f'SELECT id FROM atlas_shelves WHERE athlete_id IN ({am})', aids)]
            sm = ','.join('?' * len(shelves)) or "''"
            recs = [dict(r) for r in db.execute(f'SELECT * FROM recordings WHERE athlete_id IN ({am})', aids)]
            rm = ','.join('?' * len(recs)) or "''"
            rids = [r['id'] for r in recs]
            busy = db.execute("SELECT COUNT(*) FROM atlas_jobs WHERE status IN ('queued','running','generating_report') "
                              f'AND (team_id=? OR athlete_id IN ({am}))', [team_id, *aids]).fetchone()[0]
            busy += db.execute(f"SELECT COUNT(*) FROM atlas_imports WHERE status='importing' AND shelf_id IN ({sm})", shelves).fetchone()[0]
            v2_where = f'team_id=? OR athlete_id IN ({am}) OR target_id=? OR target_id IN ({am}) OR target_id IN ({rm})'
            v2_args = [team_id, *aids, team_id, *aids, *rids]
            busy += db.execute(f"SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running') AND ({v2_where})", v2_args).fetchone()[0]
            if busy:
                raise HTTPException(409, 'Wait until the analyses and imports for this team finish before deleting it.')
            reports = [r['id'] for r in db.execute(f'SELECT id FROM atlas_reports WHERE team_id=? OR athlete_id IN ({am})', [team_id, *aids])]
            v2_jobs = [r['id'] for r in db.execute(f'SELECT id FROM jobs WHERE {v2_where}', v2_args)]
            _drop_shelves(db, shelves)
            db.execute(f'DELETE FROM atlas_reports WHERE team_id=? OR athlete_id IN ({am})', [team_id, *aids])
            db.execute(f'DELETE FROM atlas_baselines WHERE athlete_id IN ({am})', aids)
            db.execute(f'DELETE FROM atlas_checkin_requests WHERE athlete_id IN ({am})', aids)
            db.execute(f'DELETE FROM atlas_jobs WHERE team_id=? OR athlete_id IN ({am}) OR target_id=?', [team_id, *aids, team_id])
            db.execute(f'DELETE FROM recording_files WHERE recording_id IN ({rm})', rids)
            db.execute(f'DELETE FROM recordings WHERE athlete_id IN ({am})', aids)
            db.execute(f'DELETE FROM jobs WHERE {v2_where}', v2_args)
            db.execute('DELETE FROM athletes WHERE team_id=?', (team_id,))
            db.execute('DELETE FROM teams WHERE id=?', (team_id,))
        for sid in shelves:
            shutil.rmtree(shelf_dir(sid), ignore_errors=True)
        for rid in reports:
            shutil.rmtree(report_dir(rid), ignore_errors=True)
        for rec in recs:
            shutil.rmtree(base.recording_path(rec), ignore_errors=True)
        for jid in v2_jobs:
            if UUID.fullmatch(jid):
                shutil.rmtree(base.REPORTS / jid, ignore_errors=True)
        return {'deleted': True, 'team_id': team_id, 'athletes': len(aids), 'reports': len(reports) + len(v2_jobs),
                'atlas_shelves': len(shelves), 'eeg_recordings': len(recs)}

    @router.get('/reports/{report_id}/html')
    def report_html(report_id: str, download: bool = False):
        with database() as db:
            r = _find_report(db, report_id)
        if r['pipeline_id'] == 'P02' and r['source'] == 'neurobuddy':
            return RedirectResponse(r['html_url'], status_code=307)
        path = report_dir(report_id) / 'report.html'
        if not path.is_file():
            raise HTTPException(404, 'Report file is missing.')
        headers = {'Content-Security-Policy': REPORT_CSP, 'X-Content-Type-Options': 'nosniff'}
        if download:
            headers['Content-Disposition'] = f'attachment; filename="atlas-{report_id[:8]}.html"'
        return FileResponse(path, media_type='text/html; charset=utf-8', headers=headers)

    def _eeg_evidence(r):
        folder = (base.REPORTS / r['job_id'] / r['_folder']).resolve() if r['_folder'] else (base.REPORTS / r['job_id']).resolve()
        if not folder.is_relative_to(base.REPORTS.resolve()):
            return []
        table = folder / 'comparative_analysis.csv'
        rows = []
        if not table.is_file():
            return rows
        to_f = lambda v: float(v) if v not in (None, '', 'nan', 'NaN') else None
        with table.open(newline='', encoding='utf-8') as fh:
            for i, row in enumerate(csv.DictReader(fh), start=1):
                z, mean, test = to_f(row.get('z_score')), to_f(row.get('baseline_mean')), to_f(row.get('test_value'))
                flag = ('above_personal_range' if z is not None and z >= EEG_Z else 'below_personal_range' if z is not None and z <= -EEG_Z
                        else 'within_range_higher' if z and z > 0 else 'within_range_lower' if z and z < 0 else 'within_range' if z == 0 else 'not_available')
                rows.append({'evidence_id': f'{r["job_id"][:8]}-eeg{i:04d}', 'report_id': r['report_id'], 'pipeline_id': 'P02',
                             'module_id': 'eeg', 'metric_id': 'eeg.' + (row.get('metric') or ''), 'label': row.get('metric'),
                             'value': test, 'unit': row.get('unit') or '', 'baseline': mean, 'baseline_sd': to_f(row.get('baseline_sd')),
                             'baseline_n': to_f(row.get('baseline_n')), 'baseline_version': f'neurobuddy-{r["job_id"][:8]}',
                             'delta': (test - mean) if test is not None and mean is not None else None,
                             'delta_pct': None, 'z': z, 'flag': flag, 'threshold_sd': EEG_Z, 'quality': 'valid',
                             'kind': 'measured-derived', 'date': r['created_at'][:10], 'source': 'neurobuddy'})
        return rows

    def report_evidence_rows(db, r):
        if r['source'] == 'neurobuddy' and r['pipeline_id'] == 'P02':
            return _eeg_evidence(r) if r['role'] == 'comparison' else []
        path = report_dir(r['report_id']) / 'evidence.json'
        return json.loads(path.read_text(encoding='utf-8')).get('evidence', []) if path.is_file() else []

    @router.get('/reports/{report_id}/evidence')
    def report_evidence(report_id: str):
        with database() as db:
            r = _find_report(db, report_id)
            if r['source'] == 'neurobuddy':
                rows = report_evidence_rows(db, r)
                return {'schema_version': 'atlas.report-evidence/1', 'report_id': report_id, 'pipeline_id': 'P02',
                        'module_id': 'eeg', 'role': r['role'], 'evidence': rows,
                        'note': None if rows else 'Single EEG recordings have no baseline comparison; open the HTML report.'}
        path = report_dir(report_id) / 'evidence.json'
        if not path.is_file():
            raise HTTPException(404, 'Evidence file is missing.')
        return json.loads(path.read_text(encoding='utf-8'))

    # ------------------------------------------------------------------ AI analysis
    from backend import ai_analysis

    @router.get('/ai/status')
    def ai_status():
        return ai_analysis.status()

    def _resolve_scope(db, body: AIBody):
        """Selected items -> {athlete_id: [reports]} plus exclusions. Athlete/team scope = latest per sub-pipeline."""
        from datetime import datetime, timedelta, timezone
        everything = all_reports(db, include_references=False)   # references are counted once, at their source
        cutoff = None
        if body.date_range_days:
            cutoff = (datetime.now(timezone.utc) - timedelta(days=body.date_range_days)).isoformat()
        excluded, chosen = [], {}

        def eligible(r):
            if r['pipeline_id'] == 'P10' and not body.include_ai_reports:
                excluded.append({'report_id': r['report_id'], 'reason': 'AI report (excluded from recursive AI input by default)'})
                return False
            if cutoff and r['created_at'] < cutoff:
                excluded.append({'report_id': r['report_id'], 'reason': 'outside date range'})
                return False
            return True

        def protocol_of(r):
            # Parts that keep one test per protocol (P04 exercises, P05 parts, P11 sports) have one current report
            # per protocol: the protocol is part of the key, so a squat report never hides a bench press one.
            if r.get('source') == 'neurobuddy' or r.get('reference'):
                return None
            row = db.execute('SELECT s.protocol FROM atlas_reports a JOIN atlas_shelves s '
                             "ON s.id = json_extract(a.inputs, '$.test_shelf_id') WHERE a.id=?", (r['report_id'],)).fetchone()
            return row[0] if row else None

        def latest_per_module(reports):
            best = {}
            for r in sorted(reports, key=lambda x: x['created_at'], reverse=True):
                k = (r['pipeline_id'], r['module_id'], r.get('submodule'), r['role'], protocol_of(r))
                if k in best:
                    excluded.append({'report_id': r['report_id'], 'reason': 'older report of the same sub-pipeline'})
                else:
                    best[k] = r
            return list(best.values())

        for item in body.items:
            if item.kind == 'report':
                r = next((x for x in everything if x['report_id'] == item.id), None)
                if r is None:
                    raise HTTPException(404, f'Report {item.id} not found.')
                if eligible(r):
                    chosen.setdefault(r['athlete_id'], {})[r['report_id']] = r
                continue
            if item.kind == 'athlete':
                pool = [x for x in everything if x['athlete_id'] == item.id]
            elif item.kind == 'team':
                must(db, 'teams', item.id, 'Team')
                pool = [x for x in everything if x['team_id'] == item.id]
            else:
                pid, mid = item.pipeline_id, item.module_id
                ref = (registry.module(pid, mid) or {}).get('references') if pid and mid else None
                if ref:
                    pid, mid = ref.split('/')
                pool = [x for x in everything if x['athlete_id'] == item.id and x['pipeline_id'] == pid
                        and (not mid or x['module_id'] == mid)]
            by_athlete = {}
            for r in pool:
                if eligible(r):
                    by_athlete.setdefault(r['athlete_id'], []).append(r)
            for aid, reps in by_athlete.items():
                for r in latest_per_module(reps):
                    chosen.setdefault(aid, {})[r['report_id']] = r
        return chosen, excluded

    def _packages(db, body: AIBody):
        chosen, excluded = _resolve_scope(db, body)
        packages = []
        scope = {'items': [i.model_dump() for i in body.items], 'date_range_days': body.date_range_days}
        for aid, reps in chosen.items():
            athlete = must(db, 'athletes', aid, 'Athlete')
            team = must(db, 'teams', athlete['team_id'], 'Team')
            reports = []
            for r in reps.values():
                reports.append({**r, 'evidence': report_evidence_rows(db, r)})
            mine = [e for e in excluded if any(e['report_id'] == x['report_id'] for x in all_reports(db, athlete_id=aid, include_references=False))]
            packages.append(evidence.build_athlete_package(athlete, team, reports, mine, scope=scope))
        return packages, excluded

    @router.post('/ai/preview')
    def ai_preview(body: AIBody):
        with database() as db:
            packages, excluded = _packages(db, body)
        if not packages:
            raise HTTPException(422, {'message': 'No eligible reports in this selection.', 'excluded': excluded})
        return {'packages': packages, 'excluded': excluded, 'ai': ai_analysis.status()}

    def _ai_one(run_id, package):
        try:
            payload = evidence.ai_request(package, ai_analysis.settings()['model'])
            ai = ai_analysis.call_api(payload)
            warnings = evidence.unmatched_numbers(ai['analysis_markdown'], package)
            report_id = str(uuid4())
            html = evidence.render_ai_report(report_id, package, ai, warnings)
            folder = report_dir(report_id)
            tmp = REPORTS / f'.{report_id}.part'
            tmp.mkdir()
            (tmp / 'report.html').write_text(html, encoding='utf-8')
            (tmp / 'analysis.md').write_text(ai['analysis_markdown'], encoding='utf-8')
            (tmp / 'evidence.json').write_text(json.dumps({'schema_version': 'atlas.report-evidence/1', 'report_id': report_id,
                                                           'pipeline_id': 'P10', 'module_id': 'ai_analysis', 'role': 'ai',
                                                           'package': package, 'ai': ai, 'numeric_warnings': warnings,
                                                           'evidence': []}, indent=1, default=str), encoding='utf-8')
            tmp.replace(folder)
            a, t = package['athlete'], package['team']
            with LOCK, database() as db:
                key = f'{a["id"]}|ai|{package["evidence_hash"]}'
                prev = db.execute('SELECT MAX(revision) FROM atlas_reports WHERE subject_key=?', (key,)).fetchone()[0] or 0
                db.execute('UPDATE atlas_reports SET active=0 WHERE subject_key=?', (key,))
                db.execute(f'INSERT INTO atlas_reports({REPORT_COLS}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           (report_id, run_id, t['id'], a['id'], 'P10', 'ai_analysis', f'AI analysis: {a["name"]}', 'ai', key,
                            prev + 1, 1, None, base.now(), evidence.PROMPT_VERSION, 'warnings' if warnings else 'checked',
                            ai.get('model'), json.dumps({'reports': package['reports'], 'evidence_hash': package['evidence_hash']}), 'ai'))
            return {'athlete_id': a['id'], 'athlete_name': a['name'], 'status': 'completed', 'report_id': report_id,
                    'numeric_warnings': warnings, 'model': ai.get('model')}
        except Exception as exc:
            msg = str(exc) if isinstance(exc, (ai_analysis.AIRequestFailed, ai_analysis.AINotConfigured)) else f'{type(exc).__name__}: {exc}'
            return {'athlete_id': package['athlete']['id'], 'athlete_name': package['athlete']['name'],
                    'status': 'failed', 'error': msg[:500]}

    def _run_ai(run_id, packages):
        with LOCK, database() as db:
            db.execute("UPDATE atlas_ai_runs SET status='running', updated_at=? WHERE id=?", (base.now(), run_id))
        futures = [ai_workers.submit(_ai_one, run_id, p) for p in packages]   # athletes independently, never pooled
        children = [f.result() for f in futures]
        ok = any(c['status'] == 'completed' for c in children)
        with LOCK, database() as db:
            db.execute('UPDATE atlas_ai_runs SET status=?, result=?, error=?, updated_at=? WHERE id=?',
                       ('completed' if ok else 'failed', json.dumps({'children': children}),
                        None if ok else '; '.join(c.get('error', '') for c in children)[:1000], base.now(), run_id))

    @router.post('/ai/jobs', status_code=202)
    def ai_job(body: AIBody):
        if not ai_analysis.is_configured():
            raise HTTPException(503, 'The AI backend is not configured. Set NEUROBUDDY_AI_API_URL (or NEUROBUDDY_AI_PROVIDER=anthropic '
                                     'with NEUROBUDDY_AI_API_KEY). You can still preview and download the evidence package.')
        with database() as db:
            packages, excluded = _packages(db, body)
        if not packages:
            raise HTTPException(422, {'message': 'No eligible reports in this selection.', 'excluded': excluded})
        run_id = str(uuid4())
        with LOCK, database() as db:
            db.execute('INSERT INTO atlas_ai_runs VALUES(?,?,?,?,?,?,?)',
                       (run_id, json.dumps(body.model_dump()), 'queued', None, None, base.now(), base.now()))
        threading.Thread(target=_run_ai, args=(run_id, packages), daemon=True, name='atlas-ai-run').start()
        return {'id': run_id, 'status': 'queued', 'athletes': len(packages)}

    @router.get('/ai/jobs/{run_id}')
    def ai_job_status(run_id: str):
        with database() as db:
            row = must(db, 'atlas_ai_runs', run_id, 'AI run')
        return {'id': row['id'], 'status': row['status'], 'error': row['error'],
                'result': json.loads(row['result']) if row['result'] else None, 'created_at': row['created_at']}

    # ------------------------------------------------------------------ P06 emailed check-in (owner 2026-12-05 23:31Z)
    # The coach sends a one-off link; the athlete answers without an account; the answers are filed as the baseline
    # or testing session the coach chose. Links are random (256 bit), expire, and work once.
    import datetime as _dt
    import secrets
    from . import mailer
    email_re = re.compile(r'^[^@\s<>,;"\']{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}$')
    send_limit_per_hour, open_limit_per_athlete = 30, 10
    page_headers = {'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
                    'Referrer-Policy': 'no-referrer', 'X-Robots-Tag': 'noindex, nofollow', 'Cache-Control': 'no-store',
                    'X-Content-Type-Options': 'nosniff'}

    def _utc():
        return _dt.datetime.now(_dt.timezone.utc)

    def _link(token, request=None):
        root = mailer.config()['base_url'] or (str(request.base_url).rstrip('/') if request is not None else '')
        return f'{root}/checkin/{token}'

    def _checkin_out(r, request=None):
        r = dict(r)
        status = 'expired' if r['status'] == 'sent' and r['expires_at'] < _utc().isoformat() else r['status']
        return {'id': r['id'], 'athlete_id': r['athlete_id'], 'pipeline_id': r['pipeline_id'], 'module_id': r['module_id'],
                'role': r['role'], 'protocol': r['protocol'], 'email': r['email'], 'created_at': r['created_at'],
                'expires_at': r['expires_at'], 'status': status, 'delivery': json.loads(r['delivery'] or '{}'),
                'answered_at': r['answered_at'], 'shelf_id': r['shelf_id'], 'note': r['note'], 'job_id': r.get('job_id'),
                'link': _link(r['token'], request) if status == 'sent' else None}

    def _deliver(row, request):
        with database() as db:
            name = (db.execute('SELECT name FROM athletes WHERE id=?', (row['athlete_id'],)).fetchone() or {'name': ''})['name']
        msg = mailer.compose(row['email'], _link(row['token'], request), row['role'], row['expires_at'][:16].replace('T', ' '), name)
        got = {**mailer.send(msg), 'at': base.now()}
        with LOCK, database() as db:
            db.execute('UPDATE atlas_checkin_requests SET delivery=? WHERE id=?', (json.dumps(got), row['id']))
        return got

    # ------------------------------------------------------------------ P07 food table (USDA FoodData Central)
    @router.get('/foods')
    def food_search(q: str = Query('', max_length=120), limit: int = Query(25, ge=1, le=50)):
        return {'foods': foods.search(q, limit), 'table': foods.status()}

    @router.get('/foods/status')
    def food_status():
        return foods.status()

    @router.get('/foods/{fdc_id}')
    def food_detail(fdc_id: str):
        f = foods.get(fdc_id)
        if f is None:
            raise HTTPException(404, 'Food not found in the table.')
        return f

    # ------------------------------------------------------------------ P08 places and today's weather
    @router.get('/places')
    def place_search(q: str = Query('', max_length=80), limit: int = Query(15, ge=1, le=30)):
        return {'places': places.search(q, limit), 'table': places.status()}

    @router.get('/places/status')
    def place_status():
        return places.status()

    @router.get('/weather/now')
    def weather_now(place_id: str = Query(..., max_length=20)):
        try:
            return environment.weather_now(place_id)
        except adapter_base.AdapterInputError as exc:
            raise HTTPException(502 if 'reached' in str(exc) or 'returned' in str(exc) else 400, str(exc))

    @router.get('/checkins/mail-status')
    def checkin_mail_status():
        return {**mailer.status(), 'questionnaire': checkin.questionnaire()}

    @router.post('/checkins', status_code=201)
    def send_checkin(body: CheckinBody, request: Request):
        email = body.email.strip()
        if not email_re.fullmatch(email):
            raise HTTPException(422, 'Type one valid email address, like name@example.com.')
        now = _utc()
        with LOCK, database() as db:
            must(db, 'athletes', body.athlete_id, 'Athlete')
            hour_ago = (now - _dt.timedelta(hours=1)).isoformat()
            if db.execute('SELECT COUNT(*) FROM atlas_checkin_requests WHERE created_at>?', (hour_ago,)).fetchone()[0] >= send_limit_per_hour:
                raise HTTPException(429, f'At most {send_limit_per_hour} check-ins can be sent per hour. Try again later.')
            n_open = db.execute("SELECT COUNT(*) FROM atlas_checkin_requests WHERE athlete_id=? AND status='sent' AND expires_at>?",
                                (body.athlete_id, now.isoformat())).fetchone()[0]
            if n_open >= open_limit_per_athlete:
                raise HTTPException(429, f'This athlete already has {n_open} unanswered check-ins. Cancel some first.')
            row = {'id': str(uuid4()), 'token': secrets.token_urlsafe(32), 'job_id': None, 'athlete_id': body.athlete_id, 'pipeline_id': 'P06',
                   'module_id': 'checkin', 'role': body.role, 'protocol': checkin.ADAPTER.default_params['protocol'],
                   'email': email, 'created_at': now.isoformat(), 'expires_at': (now + _dt.timedelta(days=body.days_valid)).isoformat(),
                   'status': 'sent', 'delivery': None, 'answered_at': None, 'shelf_id': None, 'note': None}
            db.execute(f'INSERT INTO atlas_checkin_requests({",".join(row)}) VALUES({",".join("?" * len(row))})', tuple(row.values()))
        row['delivery'] = json.dumps(_deliver(row, request))
        return {**_checkin_out(row, request), 'mail': mailer.status()}

    @router.get('/checkins')
    def list_checkins(request: Request, athlete_id: str | None = None, module_id: str = 'checkin'):
        q, args = 'SELECT * FROM atlas_checkin_requests WHERE module_id=?', [module_id]
        if athlete_id:
            q, args = q + ' AND athlete_id=?', args + [athlete_id]
        with database() as db:
            rows = [_checkin_out(r, request) for r in db.execute(q + ' ORDER BY created_at DESC LIMIT 500', args)]
        return {'checkins': rows, 'mail': mailer.status()}

    def _open_request(db, request_id):
        row = must(db, 'atlas_checkin_requests', request_id, 'Check-in')
        if _checkin_out(row)['status'] != 'sent':
            raise HTTPException(409, f'This check-in is {_checkin_out(row)["status"]}.')
        return row

    @router.post('/checkins/{request_id}/resend')
    def resend_checkin(request_id: str, request: Request):
        with database() as db:
            row = _open_request(db, request_id)
        _deliver(row, request)
        with database() as db:
            return _checkin_out(must(db, 'atlas_checkin_requests', request_id, 'Check-in'), request)

    @router.delete('/checkins/{request_id}')
    def cancel_checkin(request_id: str):
        with LOCK, database() as db:
            _open_request(db, request_id)
            db.execute("UPDATE atlas_checkin_requests SET status='cancelled', note='Cancelled by the coach.' WHERE id=?", (request_id,))
        return {'id': request_id, 'status': 'cancelled'}

    @router.get('/checkins/{request_id}/response')
    def checkin_response(request_id: str):
        with database() as db:
            row = must(db, 'atlas_checkin_requests', request_id, 'Check-in')
            if row['status'] != 'answered' or not row['shelf_id'] or not db.execute('SELECT 1 FROM atlas_shelves WHERE id=?', (row['shelf_id'],)).fetchone():
                raise HTTPException(404, 'No answers filed for this check-in (not answered yet, or the shelf was deleted).')
            files = shelf_files(db, row['shelf_id'])
        entry = json.loads((shelf_dir(row['shelf_id']) / files[0]['name']).read_text(encoding='utf-8'))
        return {'request': _checkin_out(row), 'entry': entry, 'scores': checkin.scores(entry['answers']),
                'questionnaire': checkin.questionnaire()}

    def _page(html, code=200):
        return HTMLResponse(html, status_code=code, headers=page_headers)

    def _token_row(token):
        if not re.fullmatch(r'[A-Za-z0-9_-]{20,64}', token or ''):
            return None
        with database() as db:
            row = db.execute('SELECT * FROM atlas_checkin_requests WHERE token=?', (token,)).fetchone()
            if row is None:
                return None
            row = dict(row)
            row['athlete_name'] = (db.execute('SELECT name FROM athletes WHERE id=?', (row['athlete_id'],)).fetchone() or {'name': ''})['name']
        return row

    def _closed_page(row):
        state = 'unknown' if row is None else _checkin_out(row)['status']
        return _page(checkin_page.closed(state), 404 if state == 'unknown' else 410)

    @app.get('/checkin/{token}', include_in_schema=False)
    def checkin_form(token: str):
        row = _token_row(token)
        if row is None or _checkin_out(row)['status'] != 'sent':
            return _closed_page(row)
        return _page(checkin_page.form(row['athlete_name'], row['expires_at']))

    @app.post('/checkin/{token}', include_in_schema=False)
    async def checkin_submit(token: str, request: Request):
        row = _token_row(token)
        if row is None or _checkin_out(row)['status'] != 'sent':
            return _closed_page(row)
        form = await request.form()
        answers = {k: form.get(k) for k in checkin.ALL_SCALED}
        texts = {q: str(form.get(q) or '')[:checkin.OPEN_MAX + 10] for q, _, _ in checkin.OPEN_QUESTIONS}
        try:
            answers, texts = checkin.clean_answers(answers, texts)
        except adapter_base.AdapterInputError as exc:
            kept = {k: form.get(k) for k in checkin.ALL_SCALED}
            return _page(checkin_page.form(row['athlete_name'], row['expires_at'], error=str(exc), kept={**kept, **texts}), 422)
        with LOCK, database() as db:   # claim the link first: a double submit files one session only
            claimed = db.execute("UPDATE atlas_checkin_requests SET status='filing' WHERE id=? AND status='sent'", (row['id'],)).rowcount
        if not claimed:
            return _closed_page(_token_row(token))
        now = _utc()
        day = now.date().isoformat()
        entry = {'atlas_entry': 'p06.checkin/1', 'form': checkin.FORM_VERSION, 'date': day, 'submitted_at': now.isoformat(),
                 'request_id': row['id'], 'answers': answers, 'open': texts, 'synthetic': False}
        sid = None
        try:
            with LOCK, database() as db:
                n = db.execute('SELECT COUNT(*) FROM atlas_shelves WHERE athlete_id=? AND module_id=? AND role=?',
                               (row['athlete_id'], 'checkin', row['role'])).fetchone()[0]
                sid = str(uuid4())
                db.execute('INSERT INTO atlas_shelves(id,athlete_id,pipeline_id,module_id,role,protocol,label,measurement_date,created_at) '
                           'VALUES(?,?,?,?,?,?,?,?,?)', (sid, row['athlete_id'], 'P06', 'checkin', row['role'], row['protocol'],
                                                        f'Check-in {day} ({row["role"]} {n + 1})', day, base.now()))
                shelf_dir(sid).mkdir(parents=True, exist_ok=True)
                shelf = must(db, 'atlas_shelves', sid, 'Shelf')
            _accept_files(shelf, [(f'checkin_{day.replace("-", "")}.json', json.dumps(entry, indent=1).encode())], 'checkin-email', None)
            note = job_id = None
            if row['role'] == 'testing':
                try:
                    job_id = create_job(JobBody(mode='athlete', target_id=row['athlete_id'], pipeline_id='P06', module_id='checkin'), Response())['id']
                    note = 'Compared with the baselines automatically.'
                except HTTPException as exc:
                    note = 'Filed; not compared yet: it needs at least 2 answered baseline check-ins.' if exc.status_code == 422 else f'Filed; comparison did not start ({exc.status_code}).'
            with LOCK, database() as db:
                db.execute("UPDATE atlas_checkin_requests SET status='answered', answered_at=?, shelf_id=?, note=?, job_id=? WHERE id=?",
                           (now.isoformat(), sid, note, job_id, row['id']))
        except Exception:
            with LOCK, database() as db:
                db.execute("UPDATE atlas_checkin_requests SET status='sent' WHERE id=?", (row['id'],))
                if sid:
                    db.execute('DELETE FROM atlas_files WHERE shelf_id=?', (sid,))
                    db.execute('DELETE FROM atlas_shelves WHERE id=?', (sid,))
            shutil.rmtree(shelf_dir(sid), ignore_errors=True) if sid else None
            return _page(checkin_page.closed('error'), 500)
        return _page(checkin_page.thanks())


    app.include_router(router)
    return router
