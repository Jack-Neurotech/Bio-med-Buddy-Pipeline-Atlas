"""Data types each sub-pipeline accepts, shown in the athlete folder and the import dialog.

`status` is honest: `supported` means a parser and tests exist in this build; `planned` lists the
format and what it still needs, and uploads of it are refused. Templates hold the header and
documentation only (no data rows), so an unedited template can never be analysed as a measurement.
"""
from __future__ import annotations

from pathlib import Path

TEMPLATE_DIR = Path(__file__).with_name('templates')

INPUTS: dict[tuple[str, str], list[dict]] = {
    ('P01', 'hrv'): [
        {'id': 'rr', 'label': 'RR intervals', 'formats': 'CSV / TXT', 'status': 'supported',
         'columns': 'rr_ms (or rr_s, ibi_ms); one row per beat interval', 'template': 'hrv_rr_intervals_template.csv'},
        {'id': 'ecg', 'label': 'Raw single-lead ECG', 'formats': 'CSV with "# fs_hz:" line', 'status': 'supported',
         'columns': 'ecg_mv or ecg_uv; sampling rate 100-2000 Hz; at least 60 s', 'template': 'hrv_raw_ecg_template.csv'},
        {'id': 'wfdb', 'label': 'WFDB beat annotations', 'formats': '.hea + .ecg/.atr/.qrs', 'status': 'supported',
         'columns': 'header and its beat annotation file, uploaded together'},
        {'id': 'physionet', 'label': 'PhysioNet nsr2db record', 'formats': 'connector', 'status': 'supported',
         'columns': 'pick a record in the import dialog; checked against the published SHA-256'},
        {'id': 'edf_ecg', 'label': 'ECG in EDF / EDF+', 'formats': '.edf', 'status': 'planned',
         'columns': 'needs an EDF reader and channel selection; export the ECG lead as CSV for now'},
        {'id': 'provider', 'label': 'Watch / ring HRV summaries (Garmin, WHOOP, Oura, Polar)', 'formats': 'app connector',
         'status': 'planned', 'columns': 'needs provider approval and credentials'},
    ],
    ('P01', 'vo2max'): [
        {'id': 'cpet', 'label': 'CPET lab export', 'formats': 'CSV / TXT', 'status': 'supported',
         'columns': 'time_s, phase, vo2_l_min | vo2_ml_min | vo2_ml_kg_min, optional vco2_ml_min, hr_bpm, workload_w; '
                    '"# body_mass_kg:" for relative VO2', 'template': 'vo2_cpet_template.csv'},
        {'id': 'device', 'label': 'Device VO2 max estimates', 'formats': 'CSV', 'status': 'supported',
         'columns': 'date, vo2max_ml_kg_min, optional device; kept apart from lab values',
         'template': 'vo2_device_estimates_template.csv'},
        {'id': 'metabolic_cart', 'label': 'Native metabolic-cart files (e.g. Cosmed, Cortex .xlsx)', 'formats': 'vendor',
         'status': 'planned', 'columns': 'needs vendor samples to map columns; export as CSV for now'},
    ],
    ('P01', 'lactate'): [
        {'id': 'stages', 'label': 'Lactate step test', 'formats': 'CSV / TXT', 'status': 'supported',
         'columns': 'stage, workload_w or speed_kmh, lactate_mmol_l, optional hr_bpm; at least 3 exercise stages',
         'template': 'lactate_stages_template.csv'},
    ],
    ('P01', 'cardio_response'): [
        {'id': 'hr_series', 'label': 'Heart-rate time series', 'formats': 'CSV / TXT', 'status': 'supported',
         'columns': 'time_s, hr_bpm, phase (rest, exercise, recovery), optional workload_w',
         'template': 'hr_recovery_template.csv'},
        {'id': 'fit', 'label': 'Garmin / Polar activity file', 'formats': '.fit', 'status': 'planned',
         'columns': 'needs a FIT reader and a way to mark the rest and recovery phases; export HR as CSV for now'},
    ],
    ('P01', 'biomarkers'): [
        {'id': 'lab', 'label': 'Lab results', 'formats': 'CSV / TXT', 'status': 'supported',
         'columns': 'date, marker, value, unit, method, reference_low, reference_high, lab, fasting',
         'template': 'biomarkers_lab_results_template.csv'},
        {'id': 'lab_pdf', 'label': 'Lab report PDF (with a text layer)', 'formats': '.pdf, through "+ Upload baseline/testing lab report"',
         'status': 'supported',
         'columns': 'read automatically on upload (marker, value, unit, lab range, draw date); results not read for sure are left '
                    'out of the statistics and listed in the report; the PDF is kept. Scans and photos are not read (no OCR)'},
    ],
    ('P03', 'gait'): [
        {'id': 'video', 'label': 'Side-view running video', 'formats': 'MP4 / MOV / AVI / M4V / WEBM (up to 200 MB)',
         'status': 'supported',
         'columns': 'one runner, whole body in frame, camera still at hip height, 6-20 s of steady running; '
                    '60 fps or more for contact time. Pose found by MediaPipe Pose Landmarker (2D, uncalibrated)'},
        {'id': 'pose_csv', 'label': 'Pose landmark CSV', 'formats': 'CSV', 'status': 'supported',
         'columns': 'time_s, <landmark>_x, _y, _v for hips, knees, ankles, heels, toes, shoulders, ears, nose; '
                    '"# fps:" and "# coords: px|normalized" lines', 'template': 'gait_pose_landmarks_template.csv'},
        {'id': 'lab_json', 'label': 'Lab gait JSON (Running Injury Clinic format)', 'formats': 'JSON', 'status': 'supported',
         'columns': 'dv_r with left/right descriptive variables (STRIDE_RATE, STANCE_TIME, KNEE_FLEX_PEAK_ANGLE, ...); '
                    '3D lab values, kept apart from video values'},
        {'id': 'ric', 'label': 'Running Injury Clinic runner visits', 'formats': 'connector', 'status': 'supported',
         'columns': 'pick a runner with repeat visits in the import dialog; each file checked against the archive CRC-32'},
        {'id': 'c3d', 'label': 'Motion-capture C3D / TRC', 'formats': '.c3d / .trc', 'status': 'planned',
         'columns': 'needs a marker-set mapping and the lab\'s gait event code; export descriptive variables as JSON for now'},
        {'id': 'imu', 'label': 'Foot / pelvis IMU (Stryd, RunScribe, Garmin running dynamics)', 'formats': 'CSV / FIT',
         'status': 'planned', 'columns': 'needs device samples and validation against video or lab values; never pooled with video'},
        {'id': 'force', 'label': 'Instrumented treadmill / force plate', 'formats': 'CSV', 'status': 'planned',
         'columns': 'needs a force threshold method for contact; would replace video contact time when present'},
    ],
    ('P04', 'strength'): [
        {'id': 'form', 'label': 'Entry form (exercise dropdown + weight)', 'formats': 'typed in the app', 'status': 'supported',
         'columns': 'exercise, date, weight (kg), optional reps; one session per entry, no files'},
        {'id': 'vbt', 'label': 'Velocity-based training device (bar speed)', 'formats': 'CSV', 'status': 'planned',
         'columns': 'needs device samples (GymAware, Vitruve, ...) and a load-velocity method'},
    ],
    ('P04', 'sprint'): [
        {'id': 'form', 'label': 'Entry form (distance and time, optional split times)', 'formats': 'typed in the app', 'status': 'supported',
         'columns': 'distance, time, optional splits, start, timing, body mass, height; one sprint per entry'},
        {'id': 'video', 'label': 'Side-view sprint video', 'formats': 'MP4 / MOV / AVI / M4V / WEBM (up to 200 MB)',
         'status': 'supported', 'columns': 'one athlete, camera still and side-on; 60 frames/s or more (120-240 better); '
                                           'required with every sprint entry'},
        {'id': 'radar', 'label': 'Radar / laser speed trace', 'formats': 'CSV', 'status': 'planned',
         'columns': 'needs device samples (Stalker, 1080 Sprint, ...); the speed curve would replace split times'},
    ],
    ('P04', 'endurance'): [
        {'id': 'form', 'label': 'Entry form (distance and time)', 'formats': 'typed in the app', 'status': 'supported',
         'columns': 'distance, time, optional mean heart rate, effort, surface, steady-state VO2 and RER; one run per entry'},
        {'id': 'video', 'label': 'Side-view running video', 'formats': 'MP4 / MOV / AVI / M4V / WEBM (up to 200 MB)',
         'status': 'supported', 'columns': 'one runner, camera still at hip height; 50 frames/s or more for contact time; required with every run entry'},
        {'id': 'fit', 'label': 'Watch activity file (Garmin, Polar, Coros)', 'formats': '.fit / .gpx', 'status': 'planned',
         'columns': 'needs a FIT/GPX reader; enter distance, time and heart rate in the form for now'},
    ],
    ('P05', 'sleep'): [
        {'id': 'form', 'label': 'Entry form (bedtime, wake time, hours asleep)', 'formats': 'typed in the app', 'status': 'supported',
         'columns': 'date, bedtime, wake time, optional hours asleep, time to fall asleep, awakenings, 1-5 quality, where slept'},
        {'id': 'psg', 'label': 'Lab sleep study (EDF hypnogram)', 'formats': '.edf', 'status': 'planned',
         'columns': 'scored hypnogram (Sleep-EDF style); reader drafted and paused'},
        {'id': 'wearable', 'label': 'Wearable sleep export (Oura, WHOOP, Garmin)', 'formats': 'CSV / API', 'status': 'planned',
         'columns': 'needs a device connector; type the night in the form for now'},
    ],
    ('P05', 'wellness'): [
        {'id': 'form', 'label': 'Wellness questionnaire (5 items, 1-5)', 'formats': 'typed in the app', 'status': 'supported',
         'columns': 'fatigue, sleep quality, muscle soreness, stress, mood (McLean et al. 2010 anchors)'},
    ],
    ('P05', 'sleep_study'): [
        {'id': 'psg', 'label': 'Overnight PSG: signal EDF + scored hypnogram', 'formats': '.edf (+ EDF+ or CSV/TXT hypnogram)',
         'status': 'supported', 'columns': 'EEG channel(s) such as Fpz-Cz or C4-M1; hypnogram in 30 s epochs (W, N1, N2, N3, REM '
                                           'or R&K 1-4, R); PhysioNet Sleep-EDF layout works as is'},
        {'id': 'psg_auto', 'label': 'PSG EDF without hypnogram (YASA staging)', 'formats': '.edf', 'status': 'supported',
         'columns': 'set the shelf staging to psg_auto_yasa; estimated stages are kept apart from scored nights'},
        {'id': 'wearable_export', 'label': 'Wearable sleep export (Oura, WHOOP, Garmin)', 'formats': 'CSV / API', 'status': 'planned',
         'columns': 'device connector not built; type the night in P05 Sleep for now'},
    ],
    ('P05', 'recovery_blood'): [
        {'id': 'lab_pdf', 'label': 'Lab report PDF (with a text layer), read automatically', 'formats': '.pdf', 'status': 'supported',
         'columns': 'CK, CRP, urea / BUN, morning cortisol, total testosterone (any subset) read with units, lab ranges and draw '
                    'date, nothing to type; anything not read for sure is left out and listed in the report; the PDF is kept. '
                    'Scans are not read (no OCR)'},
    ],
    ('P05', 'soreness'): [
        {'id': 'form', 'label': 'Soreness rating (0-10)', 'formats': 'typed in the app', 'status': 'supported',
         'columns': 'overall muscle soreness 0 not sore - 10 severely sore; optional legs and upper body (Sikorski et al. 2013)'},
    ],
    ('P05', 'perceived_recovery'): [
        {'id': 'form', 'label': 'Perceived Recovery Status (0-10)', 'formats': 'typed in the app', 'status': 'supported',
         'columns': 'one rating, 0 very poorly recovered - 10 very well recovered (Laurent et al. 2011)'},
    ],
    ('P11', 'event'): [
        {'id': 'form', 'label': 'Performance typed in the app + optional video', 'formats': 'typed; MP4 / MOV / AVI / WEBM',
         'status': 'supported',
         'columns': 'sport, event, distance and time or weight and reps; side-view video analysed for running, cycling and '
                    'lifting (swimming stored only)'},
        {'id': 'results', 'label': 'Race result services and GPS files', 'formats': 'FIT / GPX / results APIs', 'status': 'planned',
         'columns': 'needs connectors'},
    ],
    ('P09', 'injury_blood'): [
        {'id': 'pdf', 'label': 'Lab report PDF', 'formats': 'PDF with a text layer (no scans)', 'status': 'supported',
         'columns': '25-OH vitamin D, ferritin, haemoglobin, CK, CRP, testosterone with units, lab ranges and draw date'},
        {'id': 'more', 'label': 'Estradiol, free T3, IGF-1, bone turnover markers', 'formats': 'PDF', 'status': 'planned',
         'columns': 'REDs and bone markers (IOC 2023); not read yet'},
    ],
    ('P09', 'injury_eeg'): [
        {'id': 'eeg', 'label': 'Resting EEG file', 'formats': 'EDF, BDF, FIF', 'status': 'supported',
         'columns': 'any EEG montage; relative delta / theta / alpha / beta power, theta : beta, alpha peak frequency'},
    ],
    ('P09', 'injury_screen'): [
        {'id': 'form', 'label': 'Screening tests typed in the app', 'formats': 'typed', 'status': 'supported',
         'columns': 'Nordic hamstring force L/R, hip adduction and abduction force, single-leg hop L/R, Y-balance anterior '
                    'reach L/R, simple reaction time, previous injury'},
    ],
    ('P08', 'conditions'): [
        {'id': 'form', 'label': 'Day entry: place, "Source today\'s weather" (or typed), last flight, jet lag rating',
         'formats': 'typed in the app', 'status': 'supported',
         'columns': 'MET Norway forecast (temperature, humidity, wind, rain, cloud; CC BY 4.0); places and time zones from '
                    'GeoNames (CC BY 4.0); flight start and end city with local departure and arrival times'},
        {'id': 'wbgt', 'label': 'Measured WBGT meter readings', 'formats': 'typed', 'status': 'planned',
         'columns': 'a measured wet-bulb globe temperature at the venue is better than the estimate'},
    ],
    ('P07', 'intake'): [
        {'id': 'form', 'label': 'Day entry: body weight, body fat % + method, foods and grams', 'formats': 'typed in the app',
         'status': 'supported',
         'columns': 'foods picked from USDA FoodData Central SR Legacy (7,793 foods, public domain) with grams; energy, carbohydrate, '
                    'protein, fat, fibre, sugars, caffeine, 11 vitamins and 9 minerals computed by Atlas'},
        {'id': 'apps', 'label': 'Food-logging app exports (MyFitnessPal, Cronometer)', 'formats': 'CSV / API', 'status': 'planned',
         'columns': 'needs a connector; type the day in the form for now'},
    ],
    ('P06', 'checkin'): [
        {'id': 'email', 'label': 'Emailed check-in (athlete answers through a private link)', 'formats': 'sent from the app',
         'status': 'supported',
         'columns': 'BRUMS 24 mood words (0-4), DASS-21 stress items (0-3), WHO-5 (0-5), 11 Atlas motivation / mindset / '
                    'workload items (0-10, not a validated scale) and 5 open questions kept word for word; filed as the baseline '
                    'or testing session the coach chose'},
    ],
    ('P05', 'morning_hr'): [
        {'id': 'rr', 'label': 'Morning recording: RR-interval export or raw ECG', 'formats': 'TXT / CSV / TSV, uploaded',
         'status': 'supported',
         'columns': 'Polar Sensor Logger, Polar Flow (elapsed s + RR ms), Elite HRV / Kubios (one RR per line), Kubios report, '
                    'HRV Logger, or raw ECG CSV with "# fs_hz:"; resting HR, RMSSD and ln RMSSD computed by Atlas; lines that are '
                    'not intervals are listed in the report'},
    ],
}


def for_module(pipeline_id: str, module_id: str) -> list[dict]:
    out = []
    for item in INPUTS.get((pipeline_id, module_id), []):
        x = dict(item)
        if x.get('template'):
            x['template_url'] = f'/api/v3/templates/{x["template"]}'
        out.append(x)
    return out


def template_path(name: str) -> Path | None:
    known = {i['template'] for items in INPUTS.values() for i in items if i.get('template')}
    if name not in known:
        return None
    path = TEMPLATE_DIR / name
    return path if path.is_file() else None
