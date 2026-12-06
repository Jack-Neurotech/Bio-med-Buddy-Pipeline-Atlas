# Bio-Med Pipeline Atlas: agent instructions

Read before changing code. The same rules apply to Claude Code and Cursor (`.cursor/rules/api-workspace.mdc`).

- Specification: `neurobuddy-coach/docs/spec/Athletic_Performance_Intelligence_NeuroBuddy_Implementation_Specification.pdf`.
  Status and backlog: `neurobuddy-coach/docs/ATLAS_STATUS.md`. Update that table with every feature, labelled
  implemented/tested, fixture-only, blocked or deferred.
- The Atlas lives in its own repository (FlolabsInnovationsGroup/BIO-MED-PIPELINE). One pipeline per pull request, stacked on the previous one; nothing merges to `main` without the owner's OK. Never touch the Neuro-Buddy repository, its Railway Coach service or Vercel. There is no demo site.
- New sub-pipelines implement `backend/atlas/adapter_base.Adapter` and register in `backend/atlas/adapters.py`; the shared runner in `api.py` does baselines, comparison, evidence and report registration. Synthetic fixtures live in `backend/atlas/fixtures/` and must say SYNTHETIC in the file and the report.
- No login or password in the app (owner decision).
- Neuro-Buddy EEG is pipeline P02. Preserve `neurobuddy_v2/`, the `/api/v2` routes, baseline/testing shelves and drag behaviour. New Atlas code lives in `neurobuddy-coach/backend/atlas/` (API `/api/v3`) and `neurobuddy-coach/v2/atlas.js|css`.
- Teams and athletes are the shared `teams`/`athletes` tables. Never merge people by name.
- One adapter per sub-pipeline: inputs → features → baseline (`backend/atlas/baseline.py`) → compare → HTML report with the 8 required sections + evidence JSON. Register reports atomically.
- Never replace genuine processing with decorative graphs or invented values. Planned pipelines show their requirements, not placeholder results.
- AI explains deterministic evidence only; it never calculates. Keep the numeric check.
- Run the baseline tests before and after a change: `cd neurobuddy-coach && python -m pytest -q`. Add known-answer tests for every calculation.
