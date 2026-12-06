"""The eleven Atlas pipelines, their sub-pipelines (modules) and data sources.

Status values are honest labels shown in the UI:
  implemented  real parser + calculations in this repository, tested
  fixture      real parser + calculations, but the only data source is a labelled synthetic fixture
               (the spec says no verified real dataset exists yet); real exports in the same format work
  reference    shows another pipeline's observations without recalculating them (no double counting)
  existing     Neuro-Buddy's existing engine, reached through its own workspace
  planned      listed so the atlas is complete; no processing yet
  deferred     intentionally postponed by the specification
"""
from __future__ import annotations

IMPLEMENTED, EXISTING, PLANNED, DEFERRED = 'implemented', 'existing', 'planned', 'deferred'
FIXTURE, REFERENCE = 'fixture', 'reference'


def _m(module_id, name, status=PLANNED, **extra):
    return {'id': module_id, 'name': name, 'status': status, **extra}


PIPELINES = [
    {'id': 'P01', 'slug': 'physiological', 'name': 'Physiological',
     'scope': 'Heart-rate variability, resting heart rate, cardiovascular response, VO2 max, lactate and biomarkers.',
     'modules': [_m('hrv', 'HRV / resting heart rate', IMPLEMENTED, engine='atlas.hrv'),
                 _m('cardio_response', 'Cardiovascular response / HR recovery', IMPLEMENTED, engine='atlas.cardio'),
                 _m('vo2max', 'VO2 max', IMPLEMENTED, engine='atlas.vo2'),
                 _m('lactate', 'Lactate', IMPLEMENTED, engine='atlas.lactate'),
                 _m('biomarkers', 'Biomarkers', IMPLEMENTED, engine='atlas.biomarkers')]},
    {'id': 'P02', 'slug': 'neural', 'name': 'Neural & cognitive',
     'scope': 'EEG (Neuro-Buddy): oddball, motor imagery, sleep and unspecified; reaction time; neurofeedback later.',
     'modules': [_m('eeg', 'EEG (Neuro-Buddy)', EXISTING, engine='neurobuddy_v2',
                    tasks=['oddball', 'motor', 'sleep', 'unspecified']),
                 _m('reaction_time', 'Reaction time'),
                 _m('neurofeedback', 'Neurofeedback', DEFERRED)]},
    {'id': 'P03', 'slug': 'biomechanical', 'name': 'Biomechanical',
     'scope': 'Gait, running, joint kinematics, force, EMG and symmetry.',
     'modules': [_m('gait', 'Gait / running', IMPLEMENTED, engine='atlas.gait'), _m('kinematics', 'Joint kinematics'), _m('force', 'Force'),
                 _m('emg', 'EMG'), _m('symmetry', 'Symmetry')]},
    {'id': 'P04', 'slug': 'performance', 'name': 'Endurance and performance',
     'scope': 'Strength (exercise + weight per session), sprints (distance, time and a video of the athlete sprinting) and '
              'endurance (distance, time and a running video; running economy only with oxygen uptake, otherwise labelled proxies).',
     'modules': [_m('strength', 'Strength', IMPLEMENTED, engine='atlas.strength'),
                 _m('sprint', 'Sprints', IMPLEMENTED, engine='atlas.sprint'),
                 _m('endurance', 'Endurance', IMPLEMENTED, engine='atlas.endurance'),
                 _m('workload', 'Workload'), _m('agility', 'Agility'),
                 _m('vo2max_ref', 'VO2 max (from P01, not recomputed)', REFERENCE, references='P01/vo2max')]},
    {'id': 'P05', 'slug': 'recovery', 'name': 'Recovery and readiness',
     'scope': 'Typed morning check-ins (sleep, a five-item wellness questionnaire, muscle soreness, perceived recovery, '
              'resting heart rate with HRV), overnight sleep studies (PSG EDF + hypnogram, sleep EEG with the Neuro-Buddy '
              'method) and recovery blood markers, each against the athlete\'s own baseline; P01 resting HRV and RHR shown '
              'alongside. No composite readiness score (none is validated).',
     'modules': [_m('sleep', 'Sleep', IMPLEMENTED, engine='atlas.recovery'),
                 _m('wellness', 'Wellness', IMPLEMENTED, engine='atlas.recovery'),
                 _m('soreness', 'Muscle soreness', IMPLEMENTED, engine='atlas.recovery'),
                 _m('perceived_recovery', 'Perceived recovery', IMPLEMENTED, engine='atlas.recovery'),
                 _m('morning_hr', 'Morning heart rate and HRV', IMPLEMENTED, engine='atlas.recovery'),
                 _m('sleep_study', 'Sleep study (PSG / EDF, sleep EEG)', IMPLEMENTED, engine='atlas.sleep_study'),
                 _m('recovery_blood', 'Recovery blood markers', IMPLEMENTED, engine='atlas.recovery'),
                 _m('hrv_trend', 'HRV / RHR trends (from P01)', REFERENCE, references='P01/hrv'),
                 _m('readiness', 'Recovery / readiness')]},
    {'id': 'P06', 'slug': 'psychological', 'name': 'Psychological & behavioral',
     'scope': 'Emailed mood / motivation / stress check-in (BRUMS, DASS-21 stress items, WHO-5, Atlas motivation, mindset '
              'and workload items, open questions) against the athlete\'s own baseline; RPE and consistency planned. '
              'Monitoring only, never a diagnosis.',
     'modules': [_m('checkin', 'Mood / motivation / stress check-in', IMPLEMENTED, engine='atlas.checkin'), _m('rpe', 'RPE'),
                 _m('consistency', 'Consistency')]},
    {'id': 'P07', 'slug': 'nutrition', 'name': 'Nutrition & metabolic',
     'scope': 'Body weight, body fat % (per method) and the day\'s food intake: coach types foods and grams, Atlas computes '
              'energy, carbohydrate, protein, fat, fibre, vitamins and minerals from USDA FoodData Central, against the '
              'athlete\'s own baseline days. Hydration, energy balance and metabolic markers planned.',
     'modules': [_m('intake', 'Body composition and daily food intake', IMPLEMENTED, engine='atlas.nutrition'), _m('hydration', 'Hydration'), _m('energy', 'Energy balance'),
                 _m('metabolic', 'Metabolic markers')]},
    {'id': 'P08', 'slug': 'environment', 'name': 'Environment & context',
     'scope': 'Weather where the athlete trains (temperature, humidity, heat index, estimated WBGT, wind, altitude) sourced '
              'from MET Norway or typed, and the last flight (start and end city, local times) for time zones crossed and '
              'jet lag, against the athlete\'s own baseline days. Surface and routine planned.',
     'modules': [_m('conditions', 'Weather, heat and travel', IMPLEMENTED, engine='atlas.environment'),
                 _m('surface', 'Surface / routine')]},
    {'id': 'P09', 'slug': 'injury', 'name': 'Injury prevention',
     'scope': 'Blood markers linked to injury risk (25-OH vitamin D, ferritin, haemoglobin, CK, CRP, testosterone) from the '
              'lab report PDF, resting EEG against the athlete\'s own baseline, and screening tests with published links to '
              'injury (Nordic hamstring force, hip adduction : abduction, single-leg hop symmetry, Y-balance, reaction '
              'time). Changes from baseline and associations only: no injury-risk score (Bahr 2016).',
     'modules': [_m('injury_blood', 'Blood markers linked to injury risk', IMPLEMENTED, engine='atlas.injury'),
                 _m('injury_eeg', 'Resting EEG vs own baseline', IMPLEMENTED, engine='atlas.injury'),
                 _m('injury_screen', 'Injury screening tests', IMPLEMENTED, engine='atlas.injury'),
                 _m('load', 'Acute / chronic load'), _m('return', 'Return to performance')]},
    # Owner 2026-12-06: P10 is no longer a pipeline card; the AI Analysis section does this job. The id stays so AI
    # reports already filed under P10 keep loading.
    {'id': 'P10', 'slug': 'intelligence', 'name': 'AI analysis', 'hidden': True,
     'scope': 'AI analysis of selected reports (AI Analysis section). Uses reports, not raw data.',
     'modules': [_m('ai_analysis', 'AI evidence analysis', IMPLEMENTED, engine='atlas.ai')]},
    {'id': 'P11', 'slug': 'competition', 'name': 'Competition',
     'scope': 'Athletic comparison per sport and event: time over a distance (running, cycling, swimming, rowing) or weight '
              'lifted, with an optional side-view video of the movement (running, cycling and lifting analysed with the '
              'P03 pose engine), against the athlete\'s own baselines of the same event.',
     'modules': [_m('event', 'Sport and event performance', IMPLEMENTED, engine='atlas.competition'),
                 _m('history', 'Historical comparison')]},
]

# Data sources per module. Only `implemented` sources can be used; the rest show their requirements.
PROVIDERS = {
    'physionet_nsr2db': {
        'id': 'physionet_nsr2db', 'name': 'PhysioNet: Normal Sinus Rhythm RR Interval Database',
        'kind': 'public_dataset', 'status': IMPLEMENTED, 'modules': ['P01/hrv'],
        'dataset_url': 'https://physionet.org/content/nsr2db/1.0.0/',
        'license': 'Open Data Commons Attribution License v1.0',
        'license_url': 'https://physionet.org/content/nsr2db/view-license/1.0.0/',
        'note': 'Long-term (about 24 h) beat annotations from 54 adults in normal sinus rhythm. '
                'These are not athlete morning recordings: use comparable segments to test the software, '
                'not to judge an athlete.'},
    'downloads_rr': {
        'id': 'downloads_rr', 'name': 'Downloads: RR interval or WFDB files', 'kind': 'local_file',
        'status': IMPLEMENTED, 'modules': ['P01/hrv'],
        'note': 'RR interval CSV/TXT (one interval per row, ms or s), raw single-lead ECG CSV (ecg_mv column and a '
                '"# fs_hz" line; beats detected with NeuroKit2), or a WFDB header (.hea) with its beat annotation file.'},
    'openneuro': {
        'id': 'openneuro', 'name': 'OpenNeuro (Neuro-Buddy EEG connector)', 'kind': 'public_dataset',
        'status': EXISTING, 'modules': ['P02/eeg'], 'dataset_url': 'https://openneuro.org/'},
    'downloads_eeg': {
        'id': 'downloads_eeg', 'name': 'Downloads: EEG files (Neuro-Buddy)', 'kind': 'local_file',
        'status': EXISTING, 'modules': ['P02/eeg']},
    'synthetic_cpet': {
        'id': 'synthetic_cpet', 'name': 'Synthetic CPET fixture (labelled)', 'kind': 'fixture', 'status': FIXTURE,
        'modules': ['P01/vo2max'],
        'note': 'No verified public repeated-athlete CPET dataset exists (spec section 13). Known-answer synthetic tests '
                'verify parsing, units and the VO2 calculations. Reports made from them are marked SYNTHETIC.'},
    'downloads_cpet': {
        'id': 'downloads_cpet', 'name': 'Downloads: CPET export or device estimates (CSV)', 'kind': 'local_file',
        'status': IMPLEMENTED, 'modules': ['P01/vo2max'],
        'note': 'CPET time series with time_s and a VO2 column that declares its unit (vo2_l_min, vo2_ml_min or '
                'vo2_ml_kg_min), optional vco2, hr_bpm, workload_w, phase; or device estimates (date, vo2max_ml_kg_min).'},
    'synthetic_lactate': {'id': 'synthetic_lactate', 'name': 'Synthetic lactate test fixtures (labelled)', 'kind': 'fixture',
                          'status': FIXTURE, 'modules': ['P01/lactate'],
                          'note': 'No verified public repeated-athlete lactate dataset; known-answer fixtures test the threshold methods.'},
    'downloads_lactate': {'id': 'downloads_lactate', 'name': 'Downloads: lactate stage table (CSV)', 'kind': 'local_file',
                          'status': IMPLEMENTED, 'modules': ['P01/lactate'],
                          'note': 'workload_w or speed_kmh, lactate_mmol_l, optional hr_bpm; one row per stage.'},
    'synthetic_hr_response': {'id': 'synthetic_hr_response', 'name': 'Synthetic HR response fixtures (labelled)', 'kind': 'fixture',
                              'status': FIXTURE, 'modules': ['P01/cardio_response'],
                              'note': 'Known-answer HR tests: rest, a standard exercise bout and recovery.'},
    'downloads_hr': {'id': 'downloads_hr', 'name': 'Downloads: HR time series (CSV)', 'kind': 'local_file', 'status': IMPLEMENTED,
                     'modules': ['P01/cardio_response'], 'note': 'time_s, hr_bpm, phase (rest, exercise, recovery).'},
    'synthetic_labs': {'id': 'synthetic_labs', 'name': 'Synthetic lab panels (labelled)', 'kind': 'fixture', 'status': FIXTURE,
                       'modules': ['P01/biomarkers'], 'note': 'Known-answer lab results with units, methods and lab ranges.'},
    'downloads_labs': {'id': 'downloads_labs', 'name': 'Downloads: lab results (CSV)', 'kind': 'local_file', 'status': IMPLEMENTED,
                       'modules': ['P01/biomarkers'],
                       'note': 'date, marker, value, unit, method, reference_low, reference_high, lab. Units are never converted.'},
    'dataset_treadmill_cpet': {
        'id': 'dataset_treadmill_cpet', 'name': 'PhysioNet: treadmill maximal exercise tests (Malaga), research use only',
        'kind': 'public_dataset', 'status': IMPLEMENTED, 'modules': ['P01/vo2max', 'P01/cardio_response'],
        'dataset_url': 'https://physionet.org/content/treadmill-exercise-cardioresp/1.0.1/',
        'license': 'PhysioNet Contributor Review Health Data License 1.5.0',
        'license_url': 'https://physionet.org/content/treadmill-exercise-cardioresp/view-license/1.0.1/',
        'note': '992 breath-by-breath treadmill tests, 857 people, some tested 3-5 times. Research use only, no sharing: '
                'fetched only after you acknowledge the licence, never shipped with the app.'},
    'dataset_trinity_gxt': {
        'id': 'dataset_trinity_gxt', 'name': 'Zenodo: graded incremental tests, Trinity College Dublin (CC BY 4.0)',
        'kind': 'public_dataset', 'status': IMPLEMENTED, 'modules': ['P01/lactate'],
        'dataset_url': 'https://zenodo.org/records/10841412', 'license': 'CC BY 4.0',
        'license_url': 'https://creativecommons.org/licenses/by/4.0/',
        'note': '835 anonymous tests (cycling, running, rowing, kayaking) with stage lactate, HR and VO2.'},
    'dataset_nhanes': {
        'id': 'dataset_nhanes', 'name': 'CDC NHANES 2017-2018 laboratory data (public domain)',
        'kind': 'public_dataset', 'status': IMPLEMENTED, 'modules': ['P01/biomarkers'],
        'dataset_url': 'https://wwwn.cdc.gov/nchs/nhanes/continuousnhanes/default.aspx?BeginYear=2017',
        'license': 'Public domain (U.S. government work)', 'license_url': 'https://www.cdc.gov/nchs/data_access/restrictions.htm',
        'note': 'General population, one blood draw per person, no exam dates or clinical reference ranges released.'},
    'polar': {'id': 'polar', 'name': 'Polar', 'kind': 'app', 'status': PLANNED, 'modules': ['P01/hrv'],
              'requirements': 'Provider terms review and approved credentials; no raw RR assumed until confirmed.'},
    'garmin': {'id': 'garmin', 'name': 'Garmin Health / Activity', 'kind': 'app', 'status': PLANNED,
               'modules': ['P01/hrv', 'P01/vo2max', 'P04/endurance', 'P05/sleep'],
               'requirements': 'Garmin developer program approval, consent flow, push or ping/pull integration.'},
    'whoop': {'id': 'whoop', 'name': 'WHOOP v2', 'kind': 'app', 'status': PLANNED, 'modules': ['P05/sleep', 'P05/readiness'],
              'requirements': 'Registered app, OAuth grants, webhooks with refresh and revocation.'},
    'oura': {'id': 'oura', 'name': 'Oura v2', 'kind': 'app', 'status': PLANNED, 'modules': ['P05/sleep', 'P05/readiness'],
             'requirements': 'Registered app and OAuth with sleep/readiness scopes.'},
    'sleep_edf': {'id': 'sleep_edf', 'name': 'PhysioNet Sleep-EDF Expanded', 'kind': 'public_dataset',
                  'status': IMPLEMENTED, 'modules': ['P05/sleep_study'], 'dataset_url': 'https://physionet.org/content/sleep-edfx/1.0.0/'},
    'soccermon': {'id': 'soccermon', 'name': 'SoccerMon', 'kind': 'public_dataset', 'status': PLANNED,
                  'modules': ['P04/workload', 'P06/checkin', 'P09/load', 'P11/history'],
                  'dataset_url': 'https://datasets.simula.no/soccermon/'},
    'strava': {'id': 'strava', 'name': 'Strava', 'kind': 'app', 'status': PLANNED, 'modules': ['P04/endurance'],
               'requirements': 'Registered app, OAuth, activity scope; verify processing and AI-use permissions.'},
}

STATUS_LABELS = ('No data', 'Importing', 'Needs files', 'Ready', 'Processing', 'Report ready', 'Failed')


def pipeline(pipeline_id: str) -> dict | None:
    return next((p for p in PIPELINES if p['id'] == pipeline_id), None)


def module(pipeline_id: str, module_id: str) -> dict | None:
    p = pipeline(pipeline_id)
    return next((m for m in p['modules'] if m['id'] == module_id), None) if p else None


def providers_for(pipeline_id: str, module_id: str) -> list[dict]:
    key = f'{pipeline_id}/{module_id}'
    return [p for p in PROVIDERS.values() if key in p['modules']]


def referencing_modules(pipeline_id: str, module_id: str) -> list[tuple[str, str]]:
    """Reference modules that show this module's observations (for example P04/vo2max_ref for P01/vo2max)."""
    key = f'{pipeline_id}/{module_id}'
    return [(p['id'], m['id']) for p in PIPELINES for m in p['modules'] if m.get('references') == key]


def pipeline_of(module_id: str) -> str | None:
    """The pipeline that owns a module ID (module IDs are unique across pipelines)."""
    return next((p['id'] for p in PIPELINES for m in p['modules'] if m['id'] == module_id and m.get('status') != REFERENCE), None)
