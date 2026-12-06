# Pipeline Atlas: implementation status

Specification: [`docs/spec/Athletic_Performance_Intelligence_NeuroBuddy_Implementation_Specification.pdf`](spec/Athletic_Performance_Intelligence_NeuroBuddy_Implementation_Specification.pdf) (v1.0, 04 December 2026).
Source baseline: branch `Bio-Med-Pipeline-Atlas` at `b3c70cb` (Neuro-Buddy `fb0a628` without the demo site). Baseline tests before this work: 147 passed, 6 skipped.

Each feature is labelled as the specification asks: **implemented/tested**, **fixture-only**, **blocked** or **deferred**.

## Release P0 (this change)

| Spec section | Feature | Status |
|---|---|---|
| 01, 03 | Three top-level tabs: Pipeline Atlas, Reports, AI Analysis; atlas grid of 11 pipelines with sub-pipelines, dataset/report counts and run status | implemented/tested (browser-driven) |
| 03 | Deep-linkable workspaces `#pipeline/P01/hrv`, breadcrumb, sub-pipeline selector, last pipeline/protocol/window remembered | implemented |
| 05 | Shared directory: the existing `teams`/`athletes` tables, UUID identity, same IDs in EEG and HRV, same-name athletes kept separate | implemented/tested |
| 04, 05 | Pipeline shelves (baseline/testing, protocol, provenance, SHA-256 per file, status: No data, Importing, Needs files, Ready, Processing, Report ready, Failed) | implemented/tested |
| 06 | PhysioNet nsr2db connector: allowlisted dataset/version, RECORDS/ANNOTATORS/SHA256SUMS manifest, record preview, checksum-verified atomic import, no arbitrary URL fetch | implemented/tested offline with a manifest fixture. **Live download not verified**: the build sandbox cannot reach physionet.org |
| 06 | Downloads intake for HRV (RR CSV/TXT, WFDB .hea + beat annotations) | implemented/tested |
| 08 | Drag objects `{kind,id,pipeline_id,module_id}` with MIME `application/x-api-workspace-object`; Select buttons as keyboard alternative; `/api/v3/jobs/validate` before Run; mismatches explained, never converted | implemented/tested |
| 08 | Job lifecycle (queued → running → generating_report → completed / failed / interrupted), idempotency key from inputs + parameters + engine, retry, team jobs per athlete with blocked list | implemented/tested |
| 12 | Shared baseline service: sample SD (ddof=1), min sessions, building state, zero variance handled, no leakage of the test session, versioned immutable snapshots, log model for RMSSD/SDNN | implemented/tested |
| 13 | P01 HRV: RR from MIT beat annotations (reader cross-checked against the `wfdb` library) or RR tables; NN filter (normal beats, 300–2000 ms, 20 % change); RMSSD, SDNN, pNN50, mean NN, mean HR; quality grading; descriptive single report and comparison report | implemented/tested with known-answer fixtures |
| 13 | Frequency-domain HRV | deferred (reported as not computed) |
| 09 | Reports tab: automatic registration, Team → Athlete → Pipeline → Sub-pipeline tree, filters, revisions (earlier versions kept), sandboxed preview, Open original, Download, Evidence JSON; 8 required HTML sections | implemented/tested |
| 09 | Report folders (owner request 2026-12-05): Team → Athlete → one folder per pipeline (for example "Physiological" for all P01 parts, "Neural & cognitive" for P02) → one subfolder per part → longitudinal report (baseline vs testing, z scores) with a folder below it holding one single report per baseline file (oldest first) and one for the testing file; built for every P01 part by the shared runner (`parent_id`, `group_role` columns) and mirrored for P02 EEG from the run's existing per-recording reports. File reports are listed with `GET /api/v3/reports?include_files=true` only, so AI evidence and reference views still count each comparison once. A new longitudinal revision retires the old folder | implemented/tested (`tests/atlas/test_report_folders.py`) |
| 09 | Delete buttons in Reports, with a confirmation: `DELETE /api/v3/reports/{id}` (a longitudinal report goes with its revisions and its file reports; a file report goes alone; uploaded files stay so it can be re-run; EEG uses the existing v2 job delete, an EEG file report is removed from the folder) and `DELETE /api/v3/teams/{id}` (team, athletes, uploaded files in every pipeline including EEG, jobs, reports, baselines; refused while a job or import runs) | implemented/tested |
| 09b | Delete teams and shelves on every pipeline page (owner request 2026-12-06): **Delete team** on each team folder (same as Reports: team, athletes, files in every pipeline including EEG, jobs, reports, baselines). **Delete shelves** on a team (all its shelves in this pipeline), an athlete (in this pipeline) and a part (one athlete, one part); single shelves keep their ×. `POST /api/v3/shelves/delete` with `team_id` or `athlete_id`, optional `pipeline_id`, `module_id`, `role`; teams, athletes and reports are kept; refused (nothing deleted) while any of those shelves is importing or processing. P02 EEG keeps its own team / athlete / shelf delete buttons | implemented/tested |
| P11b | P11 sports and video (owner request 2026-12-06 03:48Z): the sport dropdown (running, swimming, cycling, lifting, rowing, other) also picks the video analysis and the form says what it measures; one athlete can hold baselines in several sports (one comparison per sport and event). Swimming video: **stroke rate only** (arm cycles per minute from the wrist moving round the shoulder, above-water side view, autocorrelation 0.8-3 s with sub-frame interpolation; refused when the arm is tracked in < 35 % of frames, < 3 cycles or rhythm r < 0.4); swimming joint angles are not measured (land-trained pose models lose the limbs under water). Pose landmarks gained elbows and wrists. SYNTHETIC athlete MS01 (MS01run/swim/cyc/lift, 5 sessions each with a synthetic pose track): faster 5000 m, same 100 m time with +5 cycles/min, saddle raised (knee 24 deg at the bottom of the stroke), shallower squat | implemented/tested |
| 14 | P02 EEG = existing Neuro-Buddy engine and workspace, untouched; its completed reports appear under P02 in Reports and AI Analysis (read-only mirror, no copying) | implemented/tested |
| 10, 11 | AI Analysis: drag report/athlete/team, latest per sub-pipeline, date range, exclusions shown, deterministic evidence package with P01–P11 + P10 sections, preview + download, per-athlete AI runs (never pooled), P10 HTML report, AI reports excluded from AI input by default, numbers in AI text checked against evidence | implemented/tested with a mocked AI provider. Uses the existing `NEUROBUDDY_AI_*` configuration |
| 10, 11b | AI analysis of every pipeline (owner request 2026-12-06 03:48Z, prompt `atlas-ai-prompt/3`): Claude (the Neuro-Buddy provider, `NEUROBUDDY_AI_PROVIDER=anthropic`) gets the latest report of every pipeline for one athlete and writes one section per pipeline (P01 to P09 and P11, each on its own, case by case) and a **combined analysis across pipelines**: findings lined up by date (only findings close in time are linked), agreements and disagreements between pipelines with evidence IDs from each, competing explanations, and a prioritised list of checks. The HTML report puts each pipeline's AI reading under that pipeline's deterministic tables, then the combined analysis; unstructured AI text is shown whole | implemented/tested |

## P01 Physiological, all elements (PR 2, stacked on PR 1)

| Spec section | Feature | Status |
|---|---|---|
| 08 | Shared adapter contract (`adapter_base.py`): settings schema, intake check, content validation with rollback, sessions, generic runner, 8-section report, evidence rows, synthetic labelling | implemented/tested |
| 13 | P01 VO2 max: CPET CSV with declared units (L/min, mL/min, mL/kg/min) and plausibility check, body mass, trailing time-based averaging window (10-60 s), peak VO2 absolute and relative, VO2max label only when the plateau criterion is met (else VO2peak), RER peak as secondary criterion, HR peak, peak workload, HRR60, speed column for the plateau rule when there is no workload column, HR artifact rejection | implemented/tested: synthetic fixtures with known answers, and run on real CPET tests (PhysioNet treadmill-exercise-cardioresp, research use only, see below) |
| 12, 13 | Lab tests and device estimates kept apart (different metric IDs, never one baseline); protocols never mixed | implemented/tested |
| 13 | VO2 routed to P04 "VO2 max (from P01)" as a reference view: same report ID in the P04 branch of Reports, `/api/v3/references`, AI evidence counts it once under P01 with a reference note in P04 | implemented/tested |
| 05 | P05 "HRV / RHR trends" is a reference view of P01 HRV the same way | implemented/tested |
| 18 | Public CPET source | connector built and run privately. PhysioNet treadmill-exercise-cardioresp 1.0.1 is licensed for scientific research only, no sharing: off by default, needs an explicit licence acknowledgement, and the reports carry a RESEARCH USE ONLY banner. Not imported on the public preview |
| 13 | HRV frequency domain: cubic spline to 4 Hz, linear detrend, Welch PSD (Hann, 256 s segments, 50 % overlap), LF 0.04-0.15 Hz, HF 0.15-0.40 Hz, LF/HF (log model). Only 120-600 s windows with valid quality; PSD chart in the report | implemented/tested (known-answer sine tests) |
| 13 | HRV from raw ECG (CSV with `ecg_mv`/`ecg_uv`/`ecg` and declared sampling rate 100-2000 Hz, >= 60 s): NeuroKit2 cleaning and R-peak detection, then the same RR pipeline | implemented/tested (synthetic ECG with known RR) |
| 13 | HRV report visuals: tachogram, quality and beat counts, feature table, PSD, baseline trend charts for RMSSD, resting HR, SDNN, HF | implemented/tested |
| 13 | Lactate: stage CSV (watts or km/h), 2.0 and 4.0 mmol/L (OBLA) by interpolation, baseline + 1.0 mmol/L, Dmax (cubic fit, >= 4 stages), peak lactate, HR at 4 mmol/L; curve chart with all thresholds marked; "never reached" notes | implemented/tested: synthetic fixtures with known answers, and run on real Trinity College Dublin GXT tests (Zenodo 10841412) cross-checked against the lab's published values |
| 13 | Cardiovascular response / HR recovery: rest, exercise, recovery phases; pre-exercise resting HR, exercise peak (10 s), HRR30/60/120, HR rise; full curve and recovery zoom with HRR markers; warm-up phase; HR artifact rejection (more than 25 bpm from the +-30 s median); end-exercise HR = mean of the last 10 s; 3 or more artifacts within 15 s of the end of exercise (strap dropout) means end-exercise HR and HRR are not computed | implemented/tested: synthetic fixtures, and run on real treadmill tests (research use only) |
| 13 | Biomarkers: marker, value, unit, lab method, reference range, lab; censored results (`<x`, `>x`) kept but not used as numbers (shown as `<x` in every table); **standardised units** for ferritin (ng/mL), haemoglobin (g/dL), CK (U/L), 25-OH vitamin D (nmol/L, ng/mL x 2.496) and CRP (mg/L) with the original value kept; one metric per marker + standard unit + method (methods never pooled); reference range = the lab's own, else a **cited standard adult range** by sex (Mayo Clinic Laboratories catalogue for ferritin, Hb, CK, CRP; NIH ODS/NASEM for vitamin D), labelled lab or standard; context only, separate from the personal-baseline flag; no diagnosis; undated public samples allowed only when marked `date_not_released` | implemented/tested: synthetic panels, real NHANES and MIMIC-IV demo results, owner request 2026-12-05 |
| 15 | Statistics in every P01 report: sample SD (ddof = 1, df stated), minimum 2 earlier sessions per metric, owner decision 2026-12-05 ("building" otherwise; no upper limit, every compatible earlier session is used; exactly 1 test per comparison; with 2 sessions df = 1 and the report warns the range is imprecise; baseline method atlas-baseline/2), zero variance gives no z, log models for skewed metrics (RMSSD, SDNN, LF, HF, LF/HF), configurable flag threshold (2, 2.5, 3, 3.5 SD), duplicate input files excluded as not independent, tests never in their own reference, trend chart only with >= 2 numeric baseline values | implemented/tested |
| 09, 10 | One Physiological folder tree: under each athlete, every part (HRV, cardiovascular response, VO2 max, lactate, biomarkers) has its own Baseline and Testing shelves, can be filled from any part's page, and "Process this part" / Select switches to it. Each part lists the data types it accepts (supported vs planned), with a header-only CSV template per supported type (`/api/v3/templates/...`); unedited templates and placeholder dates are refused with a named reason | implemented/tested |
| 18 | Planned P01 formats, shown but refused: ECG in EDF/EDF+, native metabolic-cart files, FIT activity files, lab report PDFs | planned |
| 18 | Provider HRV/RHR summaries (Garmin, WHOOP, Oura, Polar) | blocked: app connectors need provider approval and credentials |

## P01 public dataset connectors (link + dataset ID)

The import dialog's "Public dataset" panel and `/api/v3/datasets` resolve a landing-page link plus a dataset ID to a
fixed, allowlisted manifest (no guessed file names, no arbitrary URLs), verify checksums, list records and import one
record into an athlete's Baseline or Testing shelf. For datasets with repeated sessions of one person,
`POST /api/v3/datasets/{id}/series` (import dialog: "Repeated sessions of one person") imports every session into one
athlete: earlier sessions on Baseline shelves, oldest first, the latest on Testing (`max_baselines` keeps the most recent).
Open datasets checked 2026-12-05 with NO linkable repeats: Trinity lactate (anonymous tests), NHANES, nsr2db, Zenodo
6403278 / 24190482 / 5727800 (one test each), race-walker yearly summaries 15180067 (summary values only, no stage or
breath data, athlete IDs across years not documented). Repeated VO2 max and HR recovery tests exist only in the
research-only Malaga set (16 people with 3-5 tests, 100 with 2). No open repeated lactate step tests were found. Code: `backend/atlas/datasets.py`. Driver script:
`scripts/run_p01_public_datasets.py`. Captured manifests are tested offline in `tests/atlas/test_p01_datasets.py`.

| Part | Dataset ID | Link | Files and data types | Licence | Checksums | Ran on real data |
|---|---|---|---|---|---|---|
| HRV (repeats) | `zenodo-21490601` 1.0.0 | https://zenodo.org/records/21490601 | `Measurement_data.zip`: JSON per participant, Polar H10 RR (ms) per session, "Start of the meditation" marker; 14 adults (20-25 y, not athletes), 694 usable sessions (28-62 per person); last 240 s of the seated pre-meditation baseline; dates de-identified, order kept | CC BY 4.0 | md5 from the Zenodo record API | yes: S04 (61 baselines + 1 test), S09 (57 + 1), window 0-240 s |
| Biomarkers (repeats) | `physionet-mimic-iv-demo` 2.2 | https://physionet.org/content/mimic-iv-demo/2.2/ | `hosp/labevents.csv.gz` + `hosp/d_labitems.csv.gz`: ferritin, CRP (standard), CK, 25-OH vit D, Hb with the lab's ranges; 100 **hospital patients, not athletes**; dates shifted per patient, order real; first result of the day per marker | ODbL 1.0 | SHA256SUMS.txt | yes: patients 10015860 (22 + 1), 10014354 (33 + 1) |
| HRV | `physionet-nsr2db` 1.0.0 | https://physionet.org/content/nsr2db/1.0.0/ | WFDB `.hea` + `.ecg` beat annotations (128 Hz), 54 ~24 h records; one record per person, so single mode | ODC-By 1.0 | SHA256SUMS.txt | yes: nsr001, nsr002 (300 s window from 3600 s) |
| VO2 max | `physionet-treadmill-cpet` 1.0.1 | https://physionet.org/content/treadmill-exercise-cardioresp/1.0.1/ | `test_measure.csv` (time s, speed km/h, HR bpm, VO2 and VCO2 mL/min, RR, VE) + `subject-info.csv` (age, weight kg, height, sex); 992 tests, 857 participants, 116 with 2-5 repeated tests; no test dates | Contributor Review Health Data License 1.5.0: **research use only, no sharing** | SHA256SUMS.txt | yes, private sandbox only: participants 492 and 506, athlete mode |
| Cardiovascular response | same as VO2 max | same | same file, HR and phase (warm-up, exercise, recovery walk at 5 km/h) | same | same | yes, private sandbox only |
| Lactate | `zenodo-10841412` v2 | https://zenodo.org/records/10841412 | `data_v2.zip`: 835 `.xlsx` graded exercise tests (stage, power W or speed km/h, HR, VO2, blood lactate mmol/L) + `Data_Summary.xlsx`; anonymous single tests, so single mode | CC BY 4.0 | md5 from the Zenodo record API | yes: A537 (cycling), A45 and A1042 (running) |
| Biomarkers | `cdc-nhanes-2017-2018` | https://wwwn.cdc.gov/nchs/nhanes/continuousnhanes/default.aspx?BeginYear=2017 | SAS XPT: FERTIN_J ferritin ng/mL, HSCRP_J hs-CRP mg/L, CBC_J haemoglobin g/dL, VID_J 25(OH)D nmol/L, BIOPRO_J CK IU/L; no exam dates, no reference ranges | US public domain | none published; file must start with the XPT `HEADER` | yes: SEQN 93705, 93706 |
| Lactate + biomarkers (repeats, SYNTHETIC) | `atlas-synthetic-p01` 1 | shipped in `backend/atlas/fixtures/synthetic_p01/`, made by `python -m backend.atlas.synthetic` (fixed seeds) | Lactate: 3 synthetic athletes x 5 Trinity-style step tests (rest + 3-min stages, lactate 0.1 mmol/L, HR). Labs: 3 synthetic athletes x 5-7 morning fasted panels, some draws in other units, CRP `<0.6`. **Not real people**: `# synthetic: true`, SYNTHETIC DATA banner. Owner asked for it 2026-12-05 because no open data repeats these parts for one person | CC0 1.0 (generated) | SHA-256 recorded; a test checks the files match the generator | yes: SL01-SL03 (4 + 1), SB01-SB03 (4-6 + 1) |

Real-data cross-checks: Trinity A537 2 mmol/L 217.8 W (lab 222 W, graphical method), Dmax 230.1 W (lab Tlac 232 W,
segmented regression); A45 15.22 km/h (lab 15.2); A1042 20.22 km/h (lab 20.2). NHANES values match the raw XPT.
Real data found two bugs, both fixed and tested: PhysioNet answers file requests with a 302 to S3, which the connector
read as an empty body; and chest-strap HR dropouts (for example 160 to 124 bpm for 12 s at the end of exercise) gave
negative HR recovery.

## P03 Biomechanical: gait and running (stacked on P01, owner request 2026-12-05)

Goal: running footage of one athlete gives a personal movement baseline (at least 2 earlier sessions), and each new
session is compared with it. Engine `atlas-gait/1.0.0` (`backend/atlas/gait.py`), one adapter for the `gait` part.

| Spec section | Feature | Status |
|---|---|---|
| 13 | Side-view running video (MP4/MOV/AVI/M4V/WEBM, up to 200 MB): MediaPipe Pose Landmarker (Apache-2.0 model, downloaded on first use and pinned by SHA-256), VIDEO mode, frames scaled to 960 px wide, analysed part set by start (s) and length (4-60 s, default 20 s); landmarks cached next to the video. Model files checked against SHA-256 (full model hash cross-checked with the host's published MD5). Measured on the preview server: about 0.6 s of compute per video second (full model) | implemented/tested (no-runner video refused with a reason). Needs system libraries `libgl1 libegl1 libgles2 libglib2.0-0` (missing on python:3.13-slim: the production boot script must install them; without them uploads get a clear message to use a pose CSV) |
| 13 | Pose landmark CSV (template `gait_pose_landmarks_template.csv`): same 2D processing as video; pixel or normalised coordinates | implemented/tested |
| 13 | 2D metrics: cadence, stride time, contact time and duty factor (only at >= 50 frames/s), knee flexion at contact and peak in stance, hip extension relative to the trunk, trunk lean, foot angle at contact with Altman & Davis strike class, pelvis vertical oscillation in % of leg length (uncalibrated video: no cm), signed symmetry index for step time and knee flexion (only with both legs well tracked) | implemented/tested: hand-built pose with exact angles, synthetic runners with known settings |
| 13 | Gait events: Zeni et al. 2008 heel-forward candidate, then touchdown and toe-off from foot height (lowest foot point within 2 % of leg length of the ground level); 2nd-order zero-lag Butterworth 8 Hz (or 0.4 x fps) | implemented/tested. Known bias: contact time about 1-3 frames long (+20-50 ms at 60 fps) |
| 13 | Report: 8 sections, test vs baseline knee and hip curves over the gait cycle (baseline mean +-1 SD), stride table, quality notes (fps, far leg hidden, few strides), declared speed compared between sessions, no injury diagnosis | implemented/tested |
| 12 | Video 2D values (`.pose2d`) and lab 3D values (`.mocap3d`) have separate metric IDs and are never pooled; compare like speed, task and conditions (protocol per shelf) | implemented/tested |
| 18 | Running Injury Clinic kinematic dataset (figshare 24255795, CC BY 4.0, code MIT): runners with repeat visits; one run per visit closest to that runner's median speed (within 0.25 m/s); the 22.7 GB zip is read by byte ranges (size check, zip directory, one Deflate64 member with CRC-32 check), only the lab's descriptive variables are kept; signs follow the dataset's `gait_steps.m`. Peak pelvic drop is shown per leg as published but not compared (the pelvis frontal angle is one signal, so left and right peaks carry mirrored signs) | implemented/tested offline; run on the preview |
| 18 | `atlas-synthetic-p03`: 3 labelled SYNTHETIC runners x 5 sessions of 60 fps side-view pose tracks (cadence retraining, stable, left calf strain story). No open video of one runner filmed on several days exists | implemented/tested |
| 13 | Running-form reference (owner request 2026-12-05: compare coach videos with footage of model form). Every P03 report (single video or longitudinal) gets "Comparison with the running-form reference": (a) published values of 97 trained runners at 10-12 km/h (Folland et al. 2017, mean +- SD) for cadence, contact time, duty factor, peak knee flexion, trunk lean and foot angle, with what the research says and that it conflicts in places (Moore 2016 review, Heiderscheit et al. 2011, Souza 2016); vertical oscillation and hip extension get the direction of evidence only (no comparable number); (b) reference footage: shelves with role `reference` (any athlete, whole workspace) are analysed with their own default settings, and the session is compared with their mean +- SD (z, "outside" beyond 2 SD; SD floored at the repeat precision of video measures) plus knee/hip curves against the reference band. Reference shelves never count as personal baselines. Stated as a reference, not a target or diagnosis | implemented/tested |
| 18 | Reference footage: no openly licensed side-view clip of one runner in model form was found that tracks reliably (18 clips tested from Mixkit, Pexels and Wikimedia Commons: slow-motion stock clips stored at 24 fps, front or oblique views, treadmill rails hiding the legs, or race footage with several runners where tracking jumps between people). `atlas-synthetic-p03` therefore adds REF01-REF03: labelled SYNTHETIC reference runners built to the published typical values, one clip each, until the coach uploads real reference clips | implemented/tested |
| 13 | Overground footage: ground level and leg length are taken within +-0.6 s, so a runner passing a still camera works; contacts not confirmed by foot height fall back to the Zeni frame (no contact time for that stride). Implausible tracking (pelvis oscillation > 25 % of leg length or step-time asymmetry > 25 %) sets quality to limited with a note | implemented/tested |
| 18 | Planned, shown but refused: C3D/TRC motion capture, foot/pelvis IMU (Stryd, RunScribe, Garmin running dynamics), force plate / instrumented treadmill | planned |

## P04 Endurance and performance: strength, sprints, endurance (owner request 2026-12-05)

Goal: three sections, each with a personal baseline (at least 2 earlier sessions, no upper limit) and one testing
session per round. One adapter per part: `atlas-strength/1.0.0`, `atlas-sprint/1.0.0`, `atlas-endurance/1.0.0`
(`backend/atlas/strength.py`, `sprint.py`, `endurance.py`; shared intake `perf_common.py`). P03 stays the general
gait measurement; P04 is about performance.

| Spec section | Feature | Status |
|---|---|---|
| 13 | Inputs only (owner correction 2026-12-05 18:48Z): no CSV logs or templates in P04, no "+ Upload data" or shelf buttons on P04 parts. "+ Enter baseline session" / "+ Enter testing session" store the typed values as one JSON entry (`p04.<part>/1`) on a new shelf; baseline and testing are entered the same way; a failed check deletes the new shelf. A CSV dropped on a P04 shelf is refused unless it is a pose landmark file (used only by SYNTHETIC athletes in place of a video) | implemented/tested |
| 13 | Sprints and endurance REQUIRE the video of the athlete running: the form will not save without it and the adapter refuses an entry without one ("has no video"); a video that cannot be tracked still keeps the typed values, with a note | implemented/tested |
| 13 | Video and quality: the video is checked (format, frame rate, length) when the session is saved; pose tracking (P03 engine) runs when the part is processed, which for a testing session now starts on save. A low frame rate only removes contact time (endurance < 50 fps) or all video values (sprint < 60 fps); the typed distance/time stay comparable. Too-short or implausible tracking drops the video values with a note, never the typed values (checked with a 31 fps phone screen recording, privately) | implemented/tested |
| 12 | Saving a TESTING session in the entry form starts processing straight away (owner 2026-12-05): validate, then an athlete job for that part; the banner says when the report is ready, or why it was not processed (fewer than 2 baselines of the same exercise / event / session type) | implemented (checked in the browser) |
| 13 | Strength: exercise dropdown (19 lifts + "other") and the weight (kg), optional reps. "Weight lifted" is the main value compared with the baselines (pull-up, chin-up, dip: the added weight). Only with reps: e1RM Epley and Brzycki from the best set with <= 10 reps possible (reps + reps in reserve, Zourdos 2016 RPE scale; Mayhew 2008 on accuracy), Olympic lifts and body-mass lifts without body mass: no e1RM. Relative strength, volume load and total reps only when an imported entry carries body mass or several sets. The exercise is the compatibility key | implemented/tested (known answers) |
| 13 | Sprints: time, average speed; acceleration profile from >= 3 timed positions (Samozino et al. 2016 simple method: vmax, tau, F0, V0, Pmax, RFmax, DRF; air drag with height and body mass, else left out and stated; optional time offset); flying start, hand timing and < 30 m are handled with notes or limited quality. Sprint video (P03 engine) only at >= 60 frames/s: step frequency, contact and flight time, step length (vmax / step frequency, only for the maximal-velocity phase), trunk lean, knee at contact. Protocol = distance_start_timing | implemented/tested (model recovers known vmax/tau; F0 = vmax/tau without drag) |
| 13 | Endurance: speed and pace; running economy as oxygen cost (ml O2/kg/km) only when a gas analyser's steady-state VO2 is entered at a submaximal effort with RER < 1 (Barnes & Kilding 2015); otherwise a labelled heart-rate PROXY (metres per heartbeat, kind `proxy`; Vesterinen et al. 2014 context); Riegel 10 km equivalent for races/time trials of 1.5-42.2 km; optional running video: cadence, step length, contact time, duty factor, vertical oscillation, trunk lean, peak knee flexion, each with what Folland 2017 / Moore 2016 say about economy. Protocol = effort_run_surface | implemented/tested |
| 12 | Athlete run: one comparison per protocol (latest testing shelf of each exercise / event / session type, each against its own baselines); the report shows the compared key in the title and section 2 | implemented/tested |
| 18 | `atlas-synthetic-p04`: labelled SYNTHETIC athletes, 5 sessions each: ST01-ST03 (back squat, bench press, weighted pull-up; weight only, like the form), SP01-SP03 (30 m with 5/10/20 m gates from the Samozino model, 120 fps pose CSV), EN01-EN03 (road runs with HR; EN03 treadmill with gas analyser). No open dataset has repeated strength, sprint and run sessions of the same athletes | implemented/tested |
| 13 | Running economy for sprints: stated as not applicable (no steady state, largely anaerobic); force-orientation and step measures shown instead (Morin et al. 2011) | implemented/tested |
| 18 | Planned, shown but refused: velocity-based training devices, radar/laser speed traces, watch FIT/GPX files; P04 workload and agility parts | planned |

## P05 Recovery and readiness: sleep, wellness, soreness, perceived recovery, morning heart check (owner request 2026-12-05)

Typed inputs only (owner preference from P04): no files or CSV. One adapter per part in `backend/atlas/recovery.py`
(`atlas-sleep-typed/1.0.0`, `atlas-wellness/1.0.0`, `atlas-morning-heart/1.0.0`); entry JSON `p05.<part>/1`. At least 2
baselines (unlimited), 1 testing morning per round; saving a testing session starts the comparison.

| Spec section | Feature | Status |
|---|---|---|
| 13 | Sleep: bedtime, wake time, optional hours asleep, time to fall asleep, awakenings, 1-5 quality, where slept (protocol night_home / night_away / night_altitude). Time in bed, total sleep, efficiency, latency, awakenings, quality, midpoint. Population guidance shown as context only (Hirshkowitz 2015, Ohayon 2017, Walsh 2021); no diagnosis | implemented/tested (known answers) |
| 13 | Wellness: McLean et al. 2010 five items 1-5 (fatigue, sleep quality, soreness, stress, mood), total 5-25; items rated 2 or lower get a "talk with the athlete" note (Saw et al. 2016 on subjective measures) | implemented/tested |
| 13 | Muscle soreness (owner 2026-12-05 19:47Z): 0-10 perceived soreness scale, 0 not sore - 10 severely sore (Sikorski et al. 2013), overall required, legs and upper body optional; protocol pss_0_10; higher = more sore. Limits cite Nosaka 2002 (soreness is not muscle damage) | implemented/tested |
| 13 | Perceived recovery: Perceived Recovery Status scale 0-10 (Laurent et al. 2011; 0 very poorly recovered / extremely tired, 5 adequately, 10 very well recovered / highly energetic), protocol prs_0_10; 0-2 gets a "talk with the athlete" note. Module id `perceived_recovery` | implemented/tested |
| 13 | Every P05 stat gets a trend graph (baselines, test dot, personal range band) and the test z score in its caption; the z caption is generic (`render.trend_chart`) so other pipelines' trend graphs show it too | implemented/tested |
| 13 | Morning heart check: resting HR on waking, optional RMSSD from an app, ln RMSSD (Plews et al. 2013), position as compatibility key; raw RR/ECG stays in P01 HRV (linked as "HRV / RHR trends") | implemented/tested |
| 13 | Readiness: no composite score (none validated); each report explains this and every marker is shown against the athlete's own range. The "Recovery / readiness" overview part stays planned | planned (by design) |
| 18 | `atlas-synthetic-p05`: SYNTHETIC RC01 (short sleep before the test morning), RC02 (stable), RC03 (after a recovery week), 7 mornings x 5 parts (RC01 test also very sore + PRS 2; RC03 less sore + PRS 9) | implemented/tested |
| 13 | Sleep study (owner 2026-12-05 20:07Z): `backend/atlas/sleep_study.py` (`atlas-sleep-study/1.0.0`), PSG EDF + hypnogram (EDF+ annotations or text, one stage per 30 s line). Protocol psg_manual (scored hypnogram) or psg_auto_yasa (YASA estimate, never compared with scored nights). Architecture: TST, SPT, sleep maintenance efficiency, efficiency and latency (only with lights-off/on), WASO, awakenings, REM latency, N1/N2/N3/REM %, N3 and REM minutes, stage shifts/h. Known answers tested | implemented/tested |
| 13 | Sleep EEG with the Neuro-Buddy (P02) logic: `legacy_combined.band_power` (Welch, 30 s epochs) per stage, artifact rule abs > 500 uV or SD < 0.3 uV, mains audit (`line_noise_audit`, 50/60 Hz setting); delta in NREM and N3, relative delta, early/late SWA ratio, sigma in N2, beta in NREM, theta in REM (log transform for z); spindles and slow waves from `sleep_advanced.microstructure` (YASA) on N2/N3. Hypnogram SVG. Needs `requirements-sleep.txt` (yasa) in production | implemented/tested (2 Hz sine known answer, spike rejection) |
| 13 | Sleep-EEG measures linked to recovery: cited associations table in every sleep-study report (Fullagar 2015, Walsh 2021, Hausswirth 2014, Murphy 2024 meta-analysis, Lastella 2018, Shapiro 1981, Taylor 1997, Borbely 1982, Park 2021, Nishida & Walker 2007, Perlis 2001) and a "recovery reading" card citing Meeusen 2013: associations, not a diagnosis | implemented |
| 13 | Recovery blood markers (owner 21:45Z: from the lab report PDF, not typed): `recovery_blood` adapter in recovery.py. CK, CRP, urea (as BUN), cortisol, testosterone, T:C ratio (nmol/nmol x 1000). Units converted with the P01 biomarker catalogue (`biomarkers.standardise_key`); standard adult ranges by sex (Mayo Clinic Labs) shown as context only; protocol = sample time (morning_fasted / after_training). Cortisol, testosterone and urea are P05-only catalogue entries so P01 CSV import is unchanged. Limits cite Hecksteden 2016, Mougios 2007, Meeusen 2013, Adlercreutz 1986 | implemented/tested |
| 13 | Lab report PDFs (`backend/atlas/labpdf.py`, `atlas-labpdf/1.1.0`, pypdf text layer in layout mode): result lines read into marker, value (censored `<x` kept as text), unit, lab range, lab flag; draw date (dd/mm vs mm/dd marked ambiguous unless other dates in the report settle it), sex, fasting. Names that must not be confused are refused (free testosterone, CK-MB, 1,25-dihydroxyvitamin D, HbA1c, BUN/creatinine ratio, urine cortisol); hs-CRP kept as its own assay; urea mg/dL converted to BUN (/2.144). Unread lines naming a marker are listed. Scans/photos refused (no OCR). `POST /api/v3/labpdf/extract` stores nothing | implemented/tested (3 SYNTHETIC layouts: US table with previous-result column, US in/out-of-range with units after the range, EU SI with decimal commas). No real Quest/LabCorp report tested |
| 13 | Upload only (owner 22:14Z, replaces the review form): the coach uploads the PDF and nothing else; the server reads it when the session is checked and processed. Only results read for sure are used; an ambiguous or missing draw date leaves the session undated; censored (`<x`), unit-less, unreadable or not-found results are left out of the statistics and listed under "Not used from the PDF" in the report. The report records the PDF's SHA-256 and parser version. A PDF with no usable result is refused with the reasons. The lab's own range (converted) replaces the standard range when printed. Saved JSON + PDF sessions from the earlier review form still load (hash checked) | implemented/tested |
| 13 | P01 biomarkers (owner yes 21:46Z): the same upload-only lab PDF; the server turns the sure results into the existing results CSV form (`biomarkers.pdf_to_csv`, `# not_used` listed in the report). CSV upload unchanged | implemented/tested |
| 13 | P01 cross-reference: sleep, morning heart check and sleep-study reports show resting HRV (RMSSD, SDNN) and resting HR from this athlete's P01 HRV reports (table with z and link, trend charts), so they are not typed twice (`api._p01_cross`) | implemented/tested |
| 18 | `physionet-sleep-edfx` connector (Sleep-EDF Expanded, ODC-By): sleep-cassette PSG + hypnogram pairs, sha256-checked; only 2 nights per person, so reports are baseline-building, not a full comparison | implemented/tested (mocked fetch) |
| 18 | `atlas-synthetic-p05` gained recovery_blood (4 weekly tests), sleep_study (3 SYNTHETIC PSG nights per athlete, 100 Hz Fpz-Cz/Pz-Oz with spindles and slow waves, ~12 MB each) and hrv (5 min RR from the morning entries, for the P01 cross-reference). RC01 test night short and broken with less delta, RC03 better | implemented/tested |
| 13 | Morning heart check from the recording (owner 22:48Z, replaces typed RHR/RMSSD): `atlas-morning-heart/2.0.0`. The coach uploads the RR export or raw ECG (position picked, nothing typed). `hrv.read_rr_export` reads Polar Sensor Logger, Polar Flow (elapsed s + RR ms), one RR per line (Elite HRV, Kubios series), Kubios report RR section, HRV Logger (layouts from the RRational data-format guide); raw ECG via the P01 NeuroKit2 path. Non-interval lines skipped and listed, and the interval after a gap is never paired. Recordings >= 2 min: first 60 s skipped, next <= 5 min analysed (Esco & Flatt 2014); RHR, RMSSD, ln RMSSD from `hrv.features`; SDNN/pNN50 shown. Date from timestamps, Kubios Date line or the file name, else undated. App summary screens/PDFs are not read. Typed mornings saved earlier still load. Synthetic RC01-03 mornings are recordings in three app layouts. Not tested with files from a real strap or app | implemented/tested |
| 18 | Wearable sleep exports (Oura, WHOOP, Garmin) | planned (typed sleep covers wearable numbers) |

## P06 Psychological and behavioural: emailed mood / motivation / stress check-in (owner request 2026-12-05 23:31Z)

The coach presses "+ Send baseline check-in" or "+ Send testing check-in", types the athlete's email and sends. The
athlete answers through a private link (no account); the answers are filed as that baseline or testing session and
appear in the part's Responses window. At least 2 answered baselines (unlimited), 1 testing check-in per round; an
answered testing check-in is compared automatically. Adapter `backend/atlas/checkin.py` (`atlas-checkin/1.0.0`), form
`atlas-checkin/1`, athlete page `checkin_page.py`, mailer `mailer.py`, entry JSON `p06.checkin/1`.

| Spec section | Feature | Status |
|---|---|---|
| 13 | Questionnaire: BRUMS 24 mood adjectives 0-4 (6 subscales 0-16 + total mood disturbance; Terry et al. 1999/2003), DASS-21 stress items 1, 6, 8, 11, 12, 14, 18 0-3 raw sum (public domain; no severity bands, no score to the athlete, per the UNSW DASS FAQ), WHO-5 0-5 x 4 = 0-100 (Topp 2015), 11 Atlas items 0-10 for motivation, mindset, coping with workload, demand (labelled NOT a validated scale), 5 open questions on managing the workload, pressure, recovery, mindset and messages to the coach | implemented/tested (known answers) |
| 13 | Open answers are kept word for word and shown to the coach; Atlas does not score, summarise or classify them. Safeguarding line shown above them | implemented/tested |
| 13 | Neutral follow-up line when WHO-5 is below 50 or a score leaves the athlete's own range; no clinical label, no diagnosis | implemented/tested |
| 18 | Requests: table `atlas_checkin_requests`; `POST /api/v3/checkins`, `GET /api/v3/checkins`, `POST .../{id}/resend`, `DELETE .../{id}` (cancel), `GET .../{id}/response`, `GET /api/v3/checkins/mail-status`. Link token 256-bit (`secrets.token_urlsafe(32)`), expires after 3/7/14 days, works once (claimed atomically). 30 sends per hour, 10 open per athlete | implemented/tested |
| 18 | Live Responses (owner 2026-12-06): while a check-in is waiting, the open P06 view checks `GET /api/v3/checkins` every 4 s (paused when the tab is hidden) and reloads the shelves and Responses when an answer arrives; an answered testing check-in carries its auto-run `job_id`, so the coach sees "report ready" without refreshing | implemented/tested (browser check) |
| 18 | Athlete page `/checkin/{token}`: plain HTML, no script, CSP `default-src 'none'`, no-referrer, noindex, no-store; answers kept on a validation error; thank-you page shows no score | implemented/tested |
| 18 | Email: SMTP from `ATLAS_SMTP_HOST`, `ATLAS_SMTP_PORT`, `ATLAS_SMTP_USER`, `ATLAS_SMTP_PASSWORD`, `ATLAS_MAIL_FROM`, `ATLAS_PUBLIC_BASE_URL`. Without a host: DEV MODE, nothing is emailed, the coach copies the link. A delivery error is shown, never raised. Not tested against a real provider | implemented/tested (dev mode); SMTP blocked on owner's provider and key |
| 18 | `atlas-synthetic-p06`: SYNTHETIC PS01 (heavy block plus exams before the test), PS02 (steady), PS03 (better after a lighter week), 6 weekly check-ins each, written answers are examples written by Atlas | implemented/tested |
| 18 | Licence follow-ups for the owner: WHO-5 2024 WHO document is CC BY-NC-SA 3.0 IGO (CORC: free, no permission); BRUMS items openly distributed, norms not used; DASS FAQ 21 allows apps only for a defined group with results to the clinician/researcher. SMS-II (CSDT permission for commercial use) and PSS-10 (free MAPI ePROVIDE request) not included | blocked on owner |
| 18 | Coach login / consent records for check-in answers | deferred (owner decision: no login) |

## P07 Nutrition and body composition: weight, body fat, daily food intake (owner request 2026-12-06 00:07Z)

Each baseline or testing session is one day for one athlete: body weight, optional body fat % with its method, and
the foods eaten with grams. The coach picks each food from a searchable list and types the grams; Atlas computes
energy, carbohydrate, fat, protein, fibre, sugars and 20 vitamins and minerals. At least 2 baseline days (unlimited),
1 testing day per round; saving a testing day processes the part automatically. Adapter `backend/atlas/nutrition.py`
(`atlas-nutrition/1.0.0`), food table `backend/atlas/foods.py`, entry JSON `p07.intake/1`, protocol `day_<training|rest|competition>`.

| Spec section | Feature | Status |
|---|---|---|
| 14 | Food table: USDA FoodData Central SR Legacy 2018-04 (U.S. Government work, public domain), 29 nutrients by FDC nutrient id, values per 100 g copied unchanged. Full table (~7,800 foods) downloaded by the server on first start, SHA-256 checked (`b80817...6fd0`), cached as `datasets/usda-fdc-sr-legacy/sr_legacy_2018-04_index.json.gz`; bundled 71-food subset used until then and by the tests. `GET /api/v3/foods?q=`, `/foods/status`, `/foods/{fdc_id}` | implemented/tested (subset); full download checked on the preview |
| 14 | Missing values: a nutrient the table does not give for a food is unknown, never zero. If foods without a value make up more than 10% of the day's grams, that nutrient is not computed for the day and the report says so | implemented/tested |
| 14 | Body weight (required, 25-250 kg). Body fat % stored per method (DXA, air displacement, skinfold equation, lab BIA, scale BIA, other) as separate metrics, never compared across methods (Ackland et al. 2012) | implemented/tested |
| 14 | Context ranges, no diagnosis: carbohydrate 3-12 g/kg by load, protein 1.2-2.0 g/kg, fat 20-35% of energy (Thomas, Erdman & Burke 2016 joint position statement); protein 1.4-2.0 g/kg (ISSN, Jäger et al. 2017); vitamins and minerals vs NASEM DRIs (RDA/AI, adults 19-30, by sex). One day is not usual intake (NASEM 2000), so DRI rows are context, not a deficiency finding | implemented/tested |
| 14 | Longitudinal: weight, body fat per method, energy, macros, per-kg values and micronutrients z-scored against the athlete's own baseline days of the same kind of day | implemented/tested |
| 14 | `atlas-synthetic-p07`: SYNTHETIC NU01 (under-fuelled test day), NU02 (steady), NU03 (extra protein on the test day), 6 weekly days each, foods from the bundled subset | implemented/tested |
| 14 | Supplements, branded or non-US foods, recipes, food-logging app import (MyFitnessPal, Cronometer) | planned |

## P08 Environment and context: weather, heat and travel (owner request 2026-12-06 00:35Z)

One session = one day: place (GeoNames cities15000, CC BY 4.0, downloaded by the server; 215-place subset bundled),
"Source today's weather" (MET Norway Locationforecast 2.0 compact, CC BY 4.0, nearest forecast hour, 10-minute cache,
4-decimal coordinates; set `ATLAS_WEATHER_CONTACT` to add a contact to the User-Agent as the MET terms ask) or typed
values, and an optional flight (start and end city, local departure and arrival). Adapter `environment.py`
(`atlas-environment/1.0.0`), entry `p08.conditions/1`, protocol `conditions_<outdoor|indoor>`.

| Spec section | Feature | Status |
|---|---|---|
| 15 | Temperature, humidity, wind, dew point (Magnus), heat index (NWS algorithm and categories), estimated WBGT (BoM approximation, labelled estimate), place altitude | implemented/tested (known answers) |
| 15 | Flight: time zones crossed from IANA offsets at the travel times (DST included), direction, flight time, days since arrival, estimated adjustment left (1 day per zone from 3 zones: Roach & Sargent 2019; Lee & Galvez 2012), athlete jet-lag rating 0-10 | implemented/tested |
| 15 | `GET /api/v3/places`, `/places/status`, `/weather/now?place_id=` (MET fetch never raises to the UI; 502 with a message) | implemented/tested (MET mocked; live fetch checked on the preview) |
| 15 | `atlas-synthetic-p08`: WX01 heat wave, WX02 steady Denver altitude, WX03 London-Tokyo flight 2 days before the test | implemented/tested |
| 15 | Measured WBGT meter input, surface / routine | planned |

## P09 Injury prevention: blood markers, resting EEG, screening tests (owner request 2026-12-06 00:35Z)

No injury-risk score: changes from the athlete's own baseline plus the published association (Bahr 2016). Adapters in
`injury.py`.

| Spec section | Feature | Status |
|---|---|---|
| 16 | `injury_blood`: lab report PDF only (same reader as P05), 25-OH vitamin D, ferritin, haemoglobin, CK, CRP, testosterone; vitamin D below 75 nmol/L note (Ruohola 2006); evidence table (Davey 2016, Lappe 2008, IOC REDs 2023) | implemented/tested (SYNTHETIC PDFs only) |
| 16 | `injury_eeg`: EDF/BDF/FIF via MNE, 1-40 Hz filter, 2-s segments, 150 uV rejection, relative delta/theta/alpha/beta, theta:beta, alpha peak; no prediction claim (McPherson 2019; Patricios 2023) | implemented/tested (known-answer sines, SYNTHETIC EDF) |
| 16 | `injury_screen`: Nordic L/R (Opar 2015), hip add:abd (Tyler 2001), hop LSI (Grindem 2016), Y-balance anterior difference (Plisky 2006), reaction time (Swanik 2007), previous injury | implemented/tested |
| 16 | `atlas-synthetic-p09`: IJ01 falling vitamin D / ferritin, IJ02 steady, IJ03 hamstring strain + head knock | implemented/tested |
| 16 | Estradiol, free T3, IGF-1, bone turnover markers; acute:chronic load (disputed, Impellizzeri 2020); return to performance | planned |

## P10 removed as a pipeline card (owner 2026-12-06 00:35Z)

The AI Analysis section does this job. `P10` stays as a hidden id (`hidden: true`) so AI reports already filed under it
still load, now labelled "AI analysis".

## P11 Competition: sport and event performance with movement video (owner request 2026-12-06 00:35Z)

One session = one performance: sport, event, time over a distance or weight lifted (+ reps), optional side-view video.
Protocol = sport + event. Adapter `competition.py` (`atlas-competition/1.0.0`), entry `p11.event/1`.

| Spec section | Feature | Status |
|---|---|---|
| 17 | Time, speed, pace; weight, Epley e1RM | implemented/tested |
| 17 | Video: running = P03 gait values; cycling = knee flexion at bottom / top of the stroke (25-35 deg fitting range, Bini 2011); lifting = deepest knee / hip flexion and largest trunk lean; swimming stored, not analysed | implemented/tested (cycling known-answer pose track); no real cycling or lifting video tested |
| 17 | `atlas-synthetic-p11`: CO01 5000 m PB, CO02 steady 100 m freestyle, CO03 squat down after injury (no video) | implemented/tested |
| 17 | Race results / GPS file connectors, historical comparison | planned |

## Not in this release

| Item | Status |
|---|---|
| P05 wearable sleep exports, readiness overview | planned (typed parts, sleep study, blood markers are implemented) |
| P04 workload and agility; P06 RPE and consistency; P07 hydration, energy expenditure, metabolic; P08 surface/routine; P09 load and return to performance; P11 history | listed in the atlas as planned (spec P2) |
| App connectors (Garmin, WHOOP, Oura, Strava, Polar, TrainingPeaks) | blocked: need provider approval and credentials |
| Organization membership, consent and authorization checks | deferred. Owner decision 2026-11-27: no login/password in the app |
| Optional AI team summary | deferred (teams are analyzed athlete by athlete) |
