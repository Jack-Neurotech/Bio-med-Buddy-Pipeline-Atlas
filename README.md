# Bio-Med Pipeline Atlas

**This is the Atlas development branch (`Bio-Med-Pipeline-Atlas`).** All future Atlas changes are made here. It started from Neuro-Buddy `main` at `fb0a628` (which includes the V2 math spec) with the marketing demo site removed. `main` and the hosted Neuro-Buddy deploys (Railway Coach, Vercel demo site) are not affected by this branch.

The Atlas is the Athletic Performance Intelligence workspace (see the engineering specification of 04 December 2026). It has three top-level tabs: **Pipeline Atlas**, **Reports** and **AI Analysis**. The atlas lists 11 pipelines; Neuro-Buddy's EEG engine (pipeline v0.7.1, unchanged) is pipeline **P02 Neural & cognitive**, opened from the atlas with its original Dataset Library, Analysis and Advanced Analysis views. No simulated analysis has been substituted. Node.js is not needed.

What works in this release (each item tested):

| Pipeline | Status |
|---|---|
| P01 Physiological / HRV + resting HR | Implemented: PhysioNet nsr2db connector (manifest + SHA-256 checked) and Downloads (RR CSV/TXT, WFDB header + beat annotations); RMSSD, SDNN, pNN50, mean NN, mean HR; personal baseline (≥3 sessions, same protocol); HTML report + evidence JSON |
| P02 Neural / EEG | Existing Neuro-Buddy engine and workspace; its reports appear in the shared Reports and AI Analysis tabs |
| P10 Personalized intelligence | AI Analysis tab: deterministic evidence package across pipelines, sectioned AI report filed under P10 |
| P01 VO2 max, P05 Sleep, P03, P04, P06–P09, P11 | Listed in the atlas as planned; no processing yet |

Teams and athletes are shared by every pipeline (same UUIDs as the EEG workspace). The Atlas API is under `/api/v3`; every Neuro-Buddy `/api/v2` route is unchanged.

## Mac / Linux / VS Code
Prerequisites: Python 3.11 or 3.12 recommended (3.10+ works), and internet access for the first dependency install. From the repository root run:

```sh
bash start.command
```

The script creates `neurobuddy-coach/.venv`, installs the dependencies, starts the backend, waits until it is ready, and opens http://127.0.0.1:8765/#atlas (the Pipeline Atlas) in your browser. Keep the terminal open. Ctrl+C stops it. If port 8765 is already in use, stop the old server first. Inside VS Code you can use Simple Browser: Show with the same URL.

Data is kept in `neurobuddy-coach/data/` by default (set `NEUROBUDDY_DATA_DIR` to move it). Back up this directory. Optional sleep dependencies are described in `neurobuddy-coach/README.md`.

## Manual startup
```sh
cd neurobuddy-coach
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8765
```

Windows: `neurobuddy-coach/start.bat`, or the same steps with `py -m venv .venv` and `.venv\Scripts\python`.

## Tests
```sh
cd neurobuddy-coach
.venv/bin/python -m pytest -q
```

## Distribution
This is a local application, not a public hosted URL. Do not expose the unauthenticated backend to the public internet.

## Dependency note
`neurobuddy-coach/requirements.txt` pins `opentelemetry-api>=1.44,<1.46`. opentelemetry-api 1.46.0 made `get_logger()` keyword-only, and FastAPI 0.165's built-in telemetry still calls it positionally, so a fresh install answered every request with HTTP 500. Lift the pin once FastAPI ships a fix.
