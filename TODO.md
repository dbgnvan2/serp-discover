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

## Review findings not fixed

- **`EntityClassifier()` reads `domain_overrides.yml` relative to the working
  directory** (`brief_data_extraction.py`, `citation_table.py` build it with no
  path), so run from another directory every override is dropped without a
  warning. Fix: resolve the default against the repo root. (Finish chunk 3.)
- **The enricher's host check sees only canonical address literals.**
  `url_enricher.refusal_reason` refuses `127.0.0.1` but not `2130706433` or
  `127.1`, does not resolve names, and does not re-check redirects. Inputs are
  Google results, so exposure is low. Fix: resolve and check every address;
  follow redirects by hand. (Finish chunk 2.)
