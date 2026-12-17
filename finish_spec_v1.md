# Finishing serp-discover — spec and plan v1

Drafted and approved 2026-12-16. Built 2026-12-16: all 27 criteria done; commits per
criterion in `docs/spec_coverage.md`. Spec IDs: `FN.x`. What it left out is in `TODO.md`.

## What "finished" means here

The tool already does what its specs promised. All 87 findings of the
2026-11-04 review are fixed, and every spec-coverage row is done except T.5
(the Moz API has no 60-day link history). What is left comes from the
2026-11-14 review, `TODO.md`, and stale docs.

Proposed definition: **finished = one client (Living Systems), counselling
market, every known correctness fault fixed, every doc true, the test suite
proves what it claims, and nothing left on the backlog.** New features are a
separate decision (see "Out of scope").

## Decisions to confirm

1. **Single client.** The 11-14 review's multi-client faults (M14 docs, M15 no
   client key in the database, M16 Living Systems fallback, M17 Bowen logic
   always on) only matter if a second client is coming. Proposed: finished =
   single client. The three multi-client docs in `docs/` describe a feature
   that does not exist, and one has a `rm -f *.yml *.json` recipe; they are
   deleted (FN.20). M15–M17 are recorded as "would need building for a second
   client" in README, not built.
2. **Public repo.** The repo is public and its history holds client data
   (output files, run paths). Making it private is a GitHub setting you change;
   rewriting history is destructive and not proposed. Your call; nothing in
   this plan depends on it.
3. **Sentiment budget.** With the shipped `max_total_calls: 60` and 20
   questions × 3 engines, the sentiment pass always gets 0 calls. Proposed:
   leave sentiment off and say so in the plan line (FN.12), rather than raise
   the paid ceiling.
4. **`visibility_cliff` (workplan decision 5)** — never answered. Proposed:
   keep it, since serp-compete owns it; record the answer and close it.
5. **Old status/plan docs.** `docs/` holds ~20 dated status and plan files
   (`*_status_2026*.md`, `implementation_plan_*.md`) that restate git history,
   which the global docs rule forbids. Proposed: delete them (FN.21); git keeps
   them.

## Acceptance criteria

### Chunk 1 — Results that are wrong or silently lost (Full tier)

| ID | Criterion | Test |
|---|---|---|
| FN.1 (M11) | `strategic_flags.content_priorities` is written to `market_analysis_*.json`, so the GUI's "AI query alternatives" and priority mode act on real data. | `tests/test_finish_chunk1.py::test_content_priorities_in_analysis_json` |
| FN.2 (M6) | Brief validation counts the keyword sections it found; a keyword whose section is missing is a reported failure, not a skipped check. | `…::test_missing_keyword_section_is_reported` |
| FN.3 (M12) | "Review Domain Overrides" and the two sibling actions use the topic selected in the GUI, not the last run's. | `…::test_domain_review_uses_selected_topic` (source/logic test, no window) |
| FN.4 (M9) | The audit's per-keyword loop survives one keyword's exception (logged, counted "N of M failed", others kept); the AI probe saves each engine's rows as it finishes. | `tests/test_pipeline_exit_codes.py::test_one_keyword_failure_keeps_the_rest`, `…::test_probe_saves_per_engine` |
| FN.5 | An unmeasured intent is blank in the Overview sheet, not the string `"null"`. | `…::test_overview_unmeasured_intent_is_blank` |
| FN.6 | Moz "quota spent" (HTTP 403) and "never called" are two states in the brief data. | `…::test_moz_quota_spent_is_not_not_fetched` |
| FN.7 | A failed `keyword_profiles` build makes the run exit non-zero. | `…::test_profile_build_failure_exits_nonzero` |
| FN.8 | A pivot whose Maps check did not run reads "not checked", not "not in local pack". | `…::test_local_pack_not_checked_state` |
| FN.9 | Keywords left out of rank deltas carry a "not comparable" stability the brief prompt defines, and the "N of M not compared" note reaches the report. | `…::test_rank_delta_exclusion_reported` |
| FN.10 | `generate_insight_report` reads `config.yml` once per report, not per keyword. | Fixed earlier in Y11 (`0d78725`): `tests/test_y11_a_rollback_is_not_the_diagnosis.py::TestTheReportReadsTheConfigOnce` |

### Chunk 2 — External calls hardened (Full tier)

| ID | Criterion | Test |
|---|---|---|
| FN.11 | `run_feasibility.py` SerpAPI GETs go through `http_retry`; `url_enricher` caps response size and refuses non-http(s) hosts; `run_pipeline.py` has a per-step timeout from config. | `tests/test_finish_chunk2.py::test_feasibility_uses_retry`, `…::test_enricher_size_cap`, `…::test_pipeline_step_timeout` |
| FN.12 | The probe's plan line says when the sentiment budget is 0 and why. | `…::test_zero_sentiment_budget_stated` |
| FN.13 | The Moz site-metrics cache key includes `scope`. | `…::test_moz_cache_key_includes_scope` |
| FN.14 | The probe's `.env` reader strips quotes the way `python-dotenv` does (or uses it). | `…::test_env_quotes_stripped` |
| FN.15 | The GSC `save_demand` failure logs its traceback. | `…::test_save_demand_logs_traceback` |

### Chunk 3 — Editorial content out of Python; dead code out (Mixed tier)

| ID | Criterion | Test |
|---|---|---|
| FN.16 | The seven keyword-action labels (`generate_insight_report.py:1317-1380`), the ubc.ca/sfu.ca list (`classifiers.py:182`), and the brief-rendering wording (`brief_rendering.py:~98`) move to YAML/JSON. | existing output tests unchanged + `tests/test_finish_chunk3.py::test_no_editorial_literals` |
| FN.17 | One `load_brief_pattern_routing`; `validate_cross_file_constraints` either called on save or removed; `enrichment.enable_domain_age` removed from config; the unsourced "max 3 for free tier" text removed. | `…::test_single_routing_loader`, existing config tests |
| FN.18 | `classification_rules.json`: the unmatchable `psychologytoday.com/us/blog` path and `amazon.ca` in `media_domains` corrected. | `…::test_classification_rules_entries` |
| FN.19 | The client's city comes from one function used by `serp_audit`, `run_feasibility` and the report. | `…::test_one_city_source` |

### Chunk 4 — Tests that prove what they claim (Light tier)

| ID | Criterion | Test |
|---|---|---|
| FN.22 (T2) | The ~66 tests that skip for want of a gitignored `output/` file run against a committed, trimmed fixture under `tests/fixtures/`. Skip count drops to the tests that genuinely need a live DB or serp-compete. | suite skip count, recorded in AGENTS.md |
| FN.23 (T3) | The handoff-schema test finds serp-compete relative to the repo, not `/Users/davemini2/...`. | `test_moz_competitor.py` handoff tests |
| FN.24 | CI fails if the skip count rises above the recorded figure. | `.github/workflows/tests.yml` step |

### Chunk 5 — Docs true, hygiene (None/Light tier)

| ID | Criterion | Proof |
|---|---|---|
| FN.20 | Multi-client docs deleted (decision 1); README says what a second client would need. | files absent; README section |
| FN.21 | Dated status/plan docs deleted (decision 5); stale "Draft" headers on built specs corrected. | files absent |
| FN.25 | README and USER_MANUAL step lists match the launcher; `client.da` wording, test counts, COMPETITIVE_POSITIONING AI-visibility claim corrected; `docs/database.md` covers every table (generated from the schema, with a test that it is current). | `tests/test_finish_chunk5.py::test_database_doc_lists_every_table` |
| FN.26 | `pytest` moves to `requirements-dev.txt`; `git gc` run (local only, no rewrite). | file diff; `git count-objects -vH` before/after |
| FN.27 | `TODO.md` holds only what this plan leaves out on purpose, each with its reason; `docs/spec_coverage.md` regenerated. | file |

## Order

Chunk 1 → 2 → 3 → 4 → 5. Each chunk: tests first, build, full suite with
`SERP_NO_GUI_TESTS=1` here and the GUI tests on Mini1, one cold `learning-qa`
pass, commit, push. A checkpoint report after chunks 1 and 3 (the Full-tier
ones). Expect five to six sessions of work.

## Out of scope (recorded in TODO.md with the reason)

- New features: keyword discovery (`keyword_discovery_spec_v1.md`, drafted
  2026-12-15, not approved), and the 11-14 review's eight missing features
  (AI-crawler robots check, change-since-last-run, GSC striking distance,
  repeated probes, keyword gap, AI Mode, GBP, schema weight).
- Multi-client (M15–M17), unless decision 1 goes the other way.
- T.5 60-day link momentum: the API cannot provide it.
- A friendly-header layer on the .xlsx (deferred by you 2026-08-28).
- Async model-list fetch at GUI start (3 s ceiling already bounds it).
