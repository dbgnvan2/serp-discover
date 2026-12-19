# TODO

What the finish plan (`finish_spec_v1.md`, 2026-12-16) left out on purpose, and
review findings not yet fixed. Each line says why it is not done.

## Left out on purpose

- **Keyword discovery** (`keyword_discovery_spec_v1.md`). Drafted 2026-12-15;
  not approved, so not built.
- **The 2026-11-14 review's eight missing features**: AI-crawler robots check,
  change-since-last-run, GSC striking distance, repeated probes, keyword gap,
  AI Mode, Google Business Profile, schema weight. New features, not finishing
  work; each needs its own spec.
- **A second client** (review M15–M17: no client key in the database, Living
  Systems fallbacks, Bowen logic always on). The tool serves one client by
  decision; README "A second client" says what it would take.
- **T.5 60-day link momentum.** The Moz API does not return link history, so
  there is nothing to compute it from.
- **Friendly `.xlsx` column headers.** The JSON and workbook share one field
  vocabulary that `validate_xlsx_vs_json.py` checks, and user formulas use the
  names. Needs a rename map applied at write time and a parity check that knows
  it. Deferred by the user, 2026-08-28.
- **Async model-list fetch at GUI start.** `serp-me.py` fetches the model list
  before the window opens; a 3 s timeout bounds the wait. Fix: fetch after the
  window is shown and refill the combobox.
- **serp-compete hard-codes `SERP Reports`** in `orchestrator.py`,
  `sov_analyzer.py` and `run_audit.sh`. Renaming the folder here leaves
  compete reading stale files from the old one. Fix: read
  `files.reports_dir` from serp-discover's `config.yml`.
- **Run outputs are recorded in the cwd's `config.yml`.** `pipeline_status.finish_run`
  and `run_pipeline.main` open `config.yml` relative to the current directory,
  while `serp_audit` reads the repo's. Run from elsewhere, the output paths
  go to a stray file and the probes read the previous run's JSON. Fix: use
  `process_config.config_path()` (tests write a cwd config and need updating).
  `files.input_csv`, `domain_overrides` and the candidates report are still
  cwd-relative too.
