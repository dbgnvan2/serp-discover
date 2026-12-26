# SERP Intelligence Tool

## Global standards

Read the relevant file from `~/.claude/standards/` before starting work:

| Standard | When |
|---|---|
| `learnings.md` | Any data-path, fetch, scoring, or report code — P1–P10 checklist |
| `external-api.md` | Any call to SerpAPI, DataForSEO, Moz, Anthropic, or other HTTP endpoints |
| `llm-integration.md` | Any change to prompt building, LLM validation logic, or model selection |
| `security.md` | Secrets in `.env`, input validation, HTTPS |
| `file-maintainability.md` | Any new module or significant refactor |
| `ui-regression.md` | Any change to the tkinter GUI |



Market intelligence tool for Living Systems Counselling (livingsystems.ca),
a Bowen Family Systems Theory nonprofit in North Vancouver, BC. Scrapes
Google SERPs via SerpAPI, generates content briefs via a configurable LLM provider, scores
keyword feasibility via Domain Authority gap analysis.

## Always do this

- **Activate venv first**: `source venv/bin/activate` before any Python
  command. Tests and scripts will fail in confusing ways without it.
- **Run tests with**: `python3 -m pytest test_*.py tests/ -q`
  (CI on 2026-12-16: 2793 passed, 13 skipped). CI fails when more than
  `SERP_MAX_SKIPPED` tests skip (set in `.github/workflows/tests.yml`); the 13
  are tests that need the uncommitted `serp_data.db` or the sibling
  `serp-compete` checkout. Judge the result by the **exit code**,
  not by grepping the summary line — `2 failed, 1227 passed` contains the word
  "passed" (P24). The run fixtures the report and brief tests read are
  committed under `tests/fixtures/`. tkinter works in the venv, so
  the GUI tests run locally. Each GUI test window takes keyboard focus on
  macOS, so while the user is at the machine run with `SERP_NO_GUI_TESTS=1`
  (GUI tests skip) and run the GUI tests only when the user says so.
  `conftest.py` fails the run when a test leaves a new file in `SERP Reports/`, and
  sends the probe's serp-compete export to each test's `tmp_path`. A pipeline
  run writing to `SERP Reports/` during the test run also trips it.
- **Never `git add .`** — the repo accumulates output and draft files that
  must stay local. Only commit files intentionally changed for the current
  chunk.
- **Push after each logical chunk** of work (feature module + tests,
  validation rule + tests, doc update). Don't accumulate sweeping diffs.
- **Document new functionality in `docs/USER_MANUAL.md`**: When adding new
  features or modifying user-facing behavior, update the manual to explain
  WHAT the feature does and WHY it matters. Use clear examples. Example: when
  implementing report ranking (feasibility > intent > confidence), explain
  each metric (Domain Authority gap, SERP intent classification), why each
  factor matters for keyword prioritization, and how they interact. Users
  should understand not just the feature, but the reasoning behind it.
- **Separate business logic tests from UI tests**: Business logic (data loading,
  validation, structure) should NOT require GUI frameworks. Only skip tests that
  actually need widget interaction. This prevents hidden bugs from going untested.
  Example: Don't skip "test that validates loaded data" just because treeview
  rendering isn't available — that test has nothing to do with the UI.
  
  **GUI Initialization Testing**: When adding new Tkinter tabs to ConfigManager,
  use source code inspection tests (no tkinter required) to catch initialization
  order bugs (e.g., initializing attributes AFTER super().__init__() call).
  See `tests/test_config_manager.py::TestTabInitializationOrder::test_tab_classes_have_instance_variables`.
  This catches patterns that would otherwise silently pass in venv but fail at runtime.

## Required env vars (in `.env`)

- `SERPAPI_KEY` — required for SERP fetching when `serp_provider` is
  `serpapi`.
- `ANTHROPIC_API_KEY` — used by the Claude engine in `probe_ai_visibility.py`, and by
  content brief generation only when `report_llm.provider` is empty and the shared key
  file is absent. The brief's provider and models are set under `report_llm` in
  `config.yml`; its key is read from `~/.config/llm/keys.json` (never from `.env`).
- `DATAFORSEO_LOGIN` + `DATAFORSEO_PASSWORD` — primary DA provider
  (pay-per-use), and SERP fetching when `serp_provider` is `dataforseo`.
- `MOZ_TOKEN` — fallback DA provider, and the credential for the full Moz
  Data API (`api.moz.com/jsonrpc`). The account is the **Starter Medium**
  API plan, *not* the free tier. The real row allowance is read at runtime
  via `quota.lookup` (`moz_jsonrpc.quota_lookup`) and recorded in
  `config.yml` as `moz.rows_per_month` — never hardcode a plan figure.
- `GEMINI_API_KEY` — **optional**; enables the Gemini engine in
  `probe_ai_visibility.py` (G.1). Missing key = engine skipped with a
  warning, never an abort.
- `OPENAI_API_KEY` / `PERPLEXITY_API_KEY` — **optional**; the ChatGPT and
  Perplexity engines, same rule.
- The four engine keys above do not have to be in `.env`. Any one the
  environment does not carry is filled from the shared key registry
  (`~/.config/llm/keys.json`) using the provider named in
  `ai_visibility.key_registry_providers`; the environment wins where both
  have one. An engine with no key anywhere is skipped and reported as not
  measured, never as a zero.
- `GSC_CREDENTIALS_PATH` — **optional**; path to the Google Search Console
  service-account JSON key used by `run_gsc_analysis.py` (G.4).

Tests do not require API keys — all external calls are mocked.

## Output naming

`market_analysis_{topic}_{YYYYMMDD_HHMM}.{json,xlsx,md}` plus
`competitor_handoff_{topic}_{YYYYMMDD_HHMM}.json`. Every run report (these,
and the content-opportunities, advisory, feasibility, GSC and AI-visibility
reports) is written to `files.reports_dir` (default `SERP Reports/`), never
the repo root. serp-compete reads the handoff and AI-visibility export there.

Topic slug derives from the keyword CSV filename (lowercase, spaces →
underscores). The audit records
the keyword file and output paths in `config.yml` only when a run has written
all its outputs; the GUI passes the keyword file to the run as `SERP_INPUT_CSV`
and writes nothing to `config.yml` before or during a run.

## Configuration files

- `config.yml` — operational settings. See `docs/config_reference.md` for
  the full key list.
- `domain_overrides.yml` — manual entity-type overrides
  (e.g. `psychologytoday.com: directory`).
- `intent_mapping.yml` — SERP intent rule table (spec v2). First-match-wins,
  top of file = highest priority. Edit this file to refine intent rules; do
  not push exceptions into Python.
- `clinical_dictionary.json` — Bowen vs medical-model vocabulary tiers. **Lives in
  `serp-compete`, not this repo**: no file of this name exists here and no code here
  reads one. Do not create a second copy — edit compete's.
- `strategic_patterns.yml` — Bowen pattern definitions (triggers, reframes, content angles, and the optional `Content_Angle_Example` worked opening rendered in report section 4). Add patterns here; no Python required. **The file's own rule at its head binds the triggers:** vocabulary only somebody inside the trap would use, never a word that appears everywhere in the topic domain. Four triggers that violated it were removed in review chunk D6 (D-M-26), and section 4 now prints how many of the scanned SERP text blocks (snippets, ad copy, related searches — not the ranking pages' own text) carry each trigger, so a pattern that fired in one block of twenty reads as such.

## Editorial content lives in config files

Trigger words, classification rules, mapping tables, vocabulary lists,
brief routing rules, and any other content that requires editorial judgment
to refine belongs in YAML or JSON, not in Python source.

When adding a new editorial knob (a new trigger list, a new mapping table,
a new routing rule), check whether similar editorial content already exists
elsewhere in the codebase. If so, externalise the older content in the same
change. Do not leave old hardcoded content in place while new content moves to
YAML — this produces a codebase where similar things live in different places
and reviewers can't find the editorial surface.

Test for "is this editorial content?": if a non-developer reading the file
might reasonably want to change a value (a trigger word, a category label,
a routing rule), it's editorial. If only a developer would touch it (a
class structure, a function signature, an algorithm), it's code.

Editorial content currently lives in:
- `intent_mapping.yml` — SERP intent rule table, including `unusable_content_types`
  (the page types this table cannot act on: never read, or read and untypable)
  and section 1b's `content_type_usable: "no"` rules, which let a known
  directory / government / publisher host settle the intent when the page's own
  type could not be established. Gated on the page's TYPE, not on whether it
  was fetched — gating on the fetch classified one site two ways, since a page
  read as `other` was dropped while the same site's unread page was inferred.
  A usable content type always wins over the host. Excluded by design: `counselling` (a practice's
  own site may rank with a blog post or a services page) and `media` (social
  and retail hosts share the type with news). A host-inferred row is counted
  separately in `serp_intent.evidence.host_inferred_classified_count` and never
  raises the classification-coverage bucket. Also `off_topic_entity_types` +
  `off_topic_min_share` — the entity types that sit outside this client's
  market and how much of a result page they must hold before a keyword with no
  verdict reports `🚫 Off-topic SERP` instead of `❓ Intent unknown`. Section
  1a gives `job_board` no intent at all, read page or not: a job listing holds
  no counselling-search intent, and giving it one would file an employment SERP
  under `commercial_investigation` beside the therapist directories (added
  2026-11-19)
- `strategic_patterns.yml` — Bowen patterns (triggers, status quo, reframes)
- `url_pattern_rules.yml` — URL pattern fallbacks for content classifier
- `domain_overrides.yml` — manual entity-type overrides
- `classification_rules.json` — content type and entity type pattern lists (includes the `publisher` entity type + `publisher_domains` list added for the yoast_geo_upgrade Y.8 citation table; the Y.8 citation category is sourced from this file via the existing classifier, never a parallel list; and `job_board_domains`, checked BEFORE `directory_domains` so an employment SERP is never filed beside a page of therapist directories; and `education_domains`, the university hosts that are not `.edu` (finish FN.16). A new entity type also needs a `DOMAIN_REVIEW_TAG_STYLES` colour in `serp-me.py` and an entry in `config_validators._LITERAL_ENTITY_TYPES` — both are guarded by tests, which is how the omission was caught)
- `clinical_dictionary.json` — Bowen vs medical vocabulary tiers (in `serp-compete`, not here)
- `feasibility_messages.yml` — feasibility vocabulary: status labels + icons, the
  per-keyword "why there is no verdict" sentences, the coverage phrases printed
  beside every mean (long + table-cell forms) and how a Client DA cell states its
  own provenance. The ONLY home for these words — four Python copies of the status
  map are how one unmeasured state came to carry two labels ("No DA Data" and
  "Not Measured") in different outputs. The minimum itself is a threshold, not
  wording, so it lives in config as `technical.min_da_for_verdict` and
  `feasibility.MIN_DA_FOR_VERDICT` reads it (added review chunk D2a). Also
  `minima_cell`, the §5c "Weakest (non-dir)" table cell for each of the five
  states — it was f-strings in Python and rendered `0 (0?)`, a bare figure in
  brackets and a question mark naming nothing, which on one keyword hid the
  run's strongest pro-client evidence; the five SENTENCES for the same states
  were already here (added 2026-11-21). Also
  `no_data_section`, what report section 5c says when no DA was measured at
  all — it names no Moz plan figure, and it names `run_feasibility.py`,
  because `run_pipeline.py` does not run feasibility and credentials alone
  therefore do not fill the section in (added 2026-11-18 from a live run).
  Also `pivot_cell` (the §5c Pivot cell for both reports, via
  `feasibility.pivot_cell`; it names why no pivot applies, never a play),
  `strength` (which side of the DA comparison §1 says the client is on), and
  `pivot_strategy` (the pivot sentence and "Why this works" line, which say
  "an area you serve" — they claimed a practitioner "physically present" in a
  neighbourhood the client is not in) (added 2026-12-03, RF.3-5)
- `serp_vocab.yml` `display_phrase_exclusions` — words that drop a phrase from
  "Terms to work in" and §3 wherever they sit in it (rating, reviews, book,
  netflix, bcbs...). Bare numbers are dropped in code. The 2026-12-02 run
  listed `1 604` and `counseling bcbs` as terms to write with (added
  2026-12-03, RF.1-2)
- `serp_vocab.yml` `local_intent` — `markers`, the phrases that state local
  intent in a keyword's own words, and `near_me_phrase`, the same word used to
  generate a "near me" question variant. The markers permit a neighbourhood
  pivot whatever the SERP was classified as, and never refuse one: `family of
  origin therapist near me` was refused a pivot as `commercial_investigation`
  while the report explained that proximity applies "only when the searcher
  wants a service in a place". `near_me_phrase` must be one of `markers` and a
  test enforces it; it was a Python literal in `profile_questions` while the
  gate knew nothing about it (added 2026-11-21)
- `serp_vocab.yml` `ads_shortlist` — the Moz intent labels that make a phrase
  worth paying for (`ad_grade_intents`) and the first-match-wins trigger words
  that file it into a Google Ads ad group, for `keyword_enrich.py`. They were
  Python literals in that script while it was untracked, beside a `local`
  label Moz never returns (added 2026-11-22)
- `serp_vocab.yml` `fetch_status` — the words a row's `Fetch_Status` can
  carry (`enriched`, `blocked` with `{status}`, `fetch_retryable`,
  `unreachable`, `not_attempted`, `not_destination_page`) plus
  `blocked_warning`, the "N of M pages blocked" line. Also `db_cleanup` — the
  words for the "N database cleanup step(s) failed" row, rendered by
  `db_connect.cleanup_failure_warning()` (added review chunk Y13). Tool 2
  renders the same sentence from its own `briefing_messages.json` `db_cleanup`
  section (added review chunk Y17; before that it had no editorial text file
  at all and the words were a Python constant). The two files still have to be
  changed together — the sentence is the same fact in both tools. On Tool 2's
  side this one sentence is also the one that degrades: it is said from inside
  an `except` and from an `atexit` hook, where the messages file may itself be
  what is broken, so `db_connect.FALLBACK_CLEANUP_WARNING` carries a built-in
  wording and the warning says it was used. Also `classification_coverage` —
  the report's §0 line saying how many ranked results were classified and
  what stopped the rest. Both numbers come from the keywords' own
  `serp_intent.evidence` and `fetch_coverage` blocks, so the figure is the one
  the per-keyword sections print, over the same top-10 window. Also
  `fetch_status.reasons` — the same states as a PHRASE for those sentences,
  which were a second Python copy in `brief_data_extraction`. Before it
  the report stated "0 of 10 URLs could be classified" per keyword and said
  nowhere what caused it, so the 2026-11-18 run recommended no page for any
  keyword without naming a reason (added 2026-11-19). `fetch_retryable` and
  `unreachable` are two facts: every attempt failed at the network layer after
  the retries, versus no request could be made at all (added review chunk Y2). The ONLY home for these words; `enrichment.status_text` reads them
  (added review chunk D2c / D-C-20)
- `page_plan_rules.yml` — the page plan report's judgements and all its wording:
  the shared-pages number that makes phrases one topic, places served, words that
  mean the same, general pages and page kinds that are never a topic's page,
  excluded searches, and `owner_questions` (matters the report asks instead of
  deciding). No fallback in code: a missing file stops the report (PP, 2026-12-26)
- `gsc_messages.yml` — Google Search Console fetch-outcome vocabulary: the
  `label` / `cell` / `coverage` words for each of the three states
  (`measured` / `measured_absent` / `not_reached`, the `gsc_client.STATUS_*`
  constants) plus the report and log `lines`. The ONLY home for these words —
  "GSC answered nothing" and "the fetch never reached this" shared one label
  because the wording was Python literals in three places (added review
  chunk D2b)
- `ai_visibility_messages.yml` — the words for every "not measured" state in
  the AI-visibility family. Per engine: `label` / `cell` / `coverage` per
  state (`answered` / `failed` / `not_measured` / `not_comparable`) plus the
  report `lines`. Per sentiment brand: a classification that failed, a call
  budget that ran out before the answer was classified, and a brand no answer
  portrayed. Per foundational sub-score: the structure sub-score's two `n/a`
  reasons (no client page in any enriched top-10 / no schema contexts
  configured) and the marker printed instead of a Δ when the sub-score's
  definition changed. The ONLY home for these words — an engine that was
  never asked, one whose every call failed, and two engines that cited
  nothing are three facts, none of them a zero, and the wording was four
  Python literals across `probe_ai_visibility.py`, `engine_transfer.py` and
  `engine_recommendations.py` (added review chunk D3a; the sentiment and
  foundational states added by its cold review in D3b)
- `brief_pattern_routing.yml` — brief PAA / keyword / intent-slot routing (added I.1), and
  `intent_text`, the brief's "Likely intent" phrase with its trigger words (finish FN.16)
- `brief_validation_rules.yml` — what the brief validator checks the brief's numbers
  against: `numeric_claims` (per field: the words of the issue message, the tolerance,
  and the one-capture-group regexes that find the claim in the prose) for
  `client_rank`, `total_results`, `volume`, `avg_serp_da` and `gap`, plus
  `market_size_phrases`, the market-size wording that requires a measured monthly
  volume — that keyword's own, inside its section. The ONLY home for these — `client_rank` and
  `avg_serp_da` appeared nowhere in the validator, so a figure the model restated
  wrongly was written out as fact (added review chunk D4c). `total_results`
  counts as unmeasured unless it exceeds the results the run asked for
  (`Results_Requested`, else `serpapi.num`): Google has largely stopped
  publishing its index estimate and returns the fetched page's own result
  count, 98-100 for all ten queries of the 2026-11-19 run, so the brief was
  stating a page size as each keyword's market scale (2026-11-19)
- `intent_classifier_triggers.yml` — PAA External Locus / Systemic vocabularies (added I.2)
- `schema_recommendations.yml` — schema.org markup recommendations for the brief (added seo_geo_review G.2)
- `serp_vocab.yml` — SERP audit vocabulary: stop words, PAA category triggers, service tokens, AI-alternative query templates (added seo_geo_review C.4); `eeat_signals` credential tokens and review markers (added seo_geo_deferred G.3); `situational_templates` probe query templates — persona-keyed map `{persona_label: [templates...]}` supporting an optional `{service}` placeholder (added seo_geo_deferred T.5; restructured to persona-keyed by yoast_geo_upgrade Y.4)
- `glossary.yml` — plain-English definitions for every term of art the market
  report uses (SERP, PAA, AIO, DA gap, extraction play, commodity score...). The
  report renders `## A. Glossary` containing only the terms that run actually
  used. A standing guard (`tests/test_report_content_direction.py::TestCD5JargonGuard`)
  fails the build when a guarded term appears in the report with no entry here
  (added report_content_direction CD.4/CD.5). Also holds `columns:` — plain-English
  meanings for the .xlsx headers, written to the workbook's Glossary sheet — and
  `sheet_guidance`, the workbook Help text (both CD.9). Regenerate the standalone
  `docs/glossary.md` with
  `python3 generate_insight_report.py --glossary-out docs/glossary.md`; a test
  fails when it is stale. Workbook headers are never renamed: the JSON/xlsx field
  vocabulary is a contract `validate_xlsx_vs_json.py` checks
- `report_writing_directives.yml` — the "**When you write:**" line rendered under
  each analytical report section, plus the `page_types` labels used by the
  "What To Write" content plan, the `mixed_intent_strategies` descriptions +
  worked examples (moved out of a Python dict in CD.7), the section-5 `examples`,
  and `unwritable_content_types` (classifier buckets like "other"/"N/A" that must
  never be named as a format to write), and `keyword_actions`, the seven Section 0
  action labels (finish FN.16). Missing/malformed file degrades to no
  directives, never an aborted report (added report_content_direction CD.1/CD.2/CD.7)
- `play_routing.yml` — "Recommended Play" decision table: ordered, first-match-wins rules mapping pre-computed keyword signals to one of five plays (rank / extraction / reformat / local_pivot / deprioritize), plus each play's label + strategy_text, the `strategy_text_unknown_feasibility` variant used when no DA was measured, and `validation.da_gap_claim_phrases` — the phrases `brief_validation.py` HARD-fails on when the LLM restates a DA-gap direction for an unmeasured keyword (added seo_geo_review chip A; the variant + validation list added review chunk D4a)
- `engine_profiles.yml` — per-engine (chatgpt/`openai`, perplexity, gemini, claude) source-bias profiles: `retrieval_backend`, `source_bias` phrases, indicative+dated `avg_citations`, `reach_tier`/`referral_click_tier`, and the editorial `recommended_content_moves` list joined by `engine_recommendations.py` to produce per-engine "what to change here" advice. This is the ONLY place engine advice lives — no engine advice is hardcoded in Python. Vendor/temporal confidence caveat is binding: directional findings are high confidence, the numbers are indicative and shift over time — re-measure (added yoast_geo_upgrade Y.10)
- `client_profiles.yml` — per-client profile blocks (keyed by client slug) driving persona-segmented AI-visibility question generation: `brand_name`, `domain`, `location`, `primary_city`, `secondary_cities`, `service_description`, and `personas` (each with `label`, `needs`, verbatim `seed_questions`, and per-city-expanding `templates` under open, per-client funnel/intent tiers). Edited in the GUI "Client Profile & Queries" tab (added yoast_geo_upgrade Y.1 / Y.13)
- `config.yml` `ai_visibility.generic_source_stoplist` /
  `ai_visibility.negative_terms` — two word lists. The stoplist drops
  harvested competitor `Source` labels that are ordinary words, not brands
  ("Indeed" matched "Indeed, there are many options" and took a leaderboard
  rank); `negative_terms` holds phrases that contain a client name pattern but
  are not a mention of the client ("living systems theory" is the subject this
  client teaches about). `known_brands` is never filtered (added review
  chunk D3b)
- `config.yml` `gsc.min_bucket_size` / `gsc.position_bands` — the shape of the
  sponge comparison: which position bands queries are grouped into and how many
  queries a band needs in both buckets before it reports a median, plus
  `gsc.reformat_max_position`, the deepest position the reformat shortlist
  considers. Editorial:
  the bands decide which queries count as ranking comparably, and a client whose
  pages sit deeper wants different ones. Both were Python constants (added
  review chunk Y4)
- `config.yml` `serp_provider` / `dataforseo_serp.*` — who answers the search
  calls (SerpAPI or DataForSEO) and what DataForSEO is asked for: the market's
  location code, results per keyword, question click depth. `location_name` must
  equal `serpapi.location`, or the run stops: the code is what is sent, so an old
  code would measure the previous market under the new one's name
  (added 2026-12-21, dataforseo_serp_spec_v1.md)
- `config.yml` `database.path` — where the SQLite history database lives.
  Editorial: a user may keep the history outside the repo, on another volume or
  under a per-client directory. It was the bare literal `"serp_data.db"` at 24
  sites in 17 modules with no config key at all, every one of them relative to
  the current working directory, so a reader started from another directory
  created a new empty database beside itself rather than reporting that the
  history was missing. `db_connect` now owns the name — it is the only module
  that contains the literal — a relative path resolves against the repo root,
  and every call site asks `db_connect.database_path()` at call time
  (added review chunk Y12)
- `config.yml` `database.lock_timeout_seconds` — how long a writer waits for
  another writer's SQLite lock before the write fails with `database is
  locked`. Editorial: how long a concurrent write may block is a judgement
  about how the tool is driven, and the GUI runs `refresh_analysis_outputs` in
  the same process as a run. It was `sqlite3.connect`'s undeclared default of
  5, chosen by nobody. `db_connect.connection` passes it with `setdefault`;
  `process_config.apply` — the one function called by every loader of
  `config.yml` that runs a step; the GUI's own editor read is not one, because
  it loads the file to edit rather than to run — applies it beside the retry
  policy (added review chunk Y11)
- `config.yml` `http_retry` — `attempts` / `backoff_seconds` /
  `max_retry_after_seconds`, the retry policy for every outbound HTTP call
  routed through `http_retry`. Editorial: how long the tool may spend on a
  flaky host is a judgement, and SerpAPI's own retry has been configurable
  since the start, so one of the two policies could be tuned and the other
  could not. every entry point that loads the config applies it
  once at startup — one setting, every call site (added review chunk Y4)
- `config.yml` `http_retry.timeout_seconds` / `enrichment.timeout_seconds` /
  `ai_visibility.timeout_seconds` — the three timeout classes: one API call,
  one ranked competitor page, one engine answer. Editorial: they are three
  different waits and a single number has to be wrong for one of them, and
  each lives in the section that owns the work rather than a fourth home.
  `http_retry.resolve_retry_policy` reads all three through
  `timeouts.seconds_from_config` and the call sites ask for them by function
  (`request_timeout()` / `page_fetch_timeout()` / `llm_timeout()`), never as a
  default argument, which binds at import. They were per-module Python
  constants in four clients (added review chunk Y5)
- `config.yml` `ai_visibility.key_registry_providers` — which shared-key-registry
  provider (`~/.config/llm/keys.json`) supplies each engine's API key when the
  environment carries none. Editorial: the registry holds eleven providers and
  which of them this tool may spend is the owner's decision. The environment
  always wins, so a key placed in `.env` for this tool is never overridden. A
  provider named here must be one whose key authenticates against the engine's
  OWN endpoint — the probes call Anthropic, Gemini, OpenAI and Perplexity
  direct and ignore a registry `base_url`. Blank means no provider is
  configured, which is a different fact from one that failed: every engine
  variable is listed even when blank, so "no key on this machine"
  (Perplexity) is visible beside the others. Before this map the four engines
  read environment variables only while the brief read the registry, so on a
  machine whose keys live in the registry the brief was written and all four
  engines skipped with "KEY is not set" (added 2026-11-19)
- `config.yml` `ai_visibility.brand_relevant_categories` — the classifier
  categories in which a cited domain carrying no `known_brands` entry is a
  rival the gazetteer is missing. Editorial: which categories hold this
  client's rivals. A directory or a publisher has no brand by design, so the
  whole-table "not in known_brands" count is high on every run and says
  nothing; this names the subset worth acting on (added the cold review of
  review chunk Y5)
- `config.yml` `thresholds_provenance` — one line per threshold family saying
  where that family's numbers came from (a study and a date, a decision record,
  a calibration). Printed in the report's §A appendix. A family left blank
  prints as "editorial, uncalibrated", because every band and weight in this
  tool is a judgement somebody made and a reader could not tell those from
  measurements (added review chunk D6 / D-M-21)
- `config.yml` `feasibility.directory_entity_types` — which entity types count
  as a directory when the report prints the weakest NON-directory competitor
  beside the mean. Editorial: a directory holding a top-10 slot is not evidence
  a DA-35 clinic can hold one (added review chunk D6 / D-M-09)
- `config.yml` `moz.search_intent.repo_to_moz_intent` — maps this repo's
  intent labels onto Moz's four so the two classifications can be compared.
  Editorial: Moz has no `local` label, and `null` means "not comparable"
  rather than "disagrees". Cross-check only — `intent_mapping.yml` stays the
  verdict (added moz_api_upgrade_spec_v1.md T.3)
- `config.yml` `feasibility.client_da` + `client_da_source` — the client's own
  Domain Authority as a FALLBACK (a live measurement always wins), and who
  measured it and when. Editorial: the figure is only meaningful on one
  provider's scale, and which provider measured it is what decides whether a
  different measurement means the value is stale or simply on another scale.
  It was `35` with no provenance while DataForSEO measured 32, so a run with
  no provider reachable scored every keyword three points wrong and nothing
  asked for it to be fixed. Both producers resolve the pair through
  `feasibility.resolve_client_da_config`, and `shared_config`'s `client.da` /
  `client.da_source` win over it (added 2026-11-21)
- `config.yml` `serpapi.maps_zoom` — the zoom sent with a Maps query pinned by
  NAME. SerpAPI requires `z` (or `m`) with `location` and answers 400 without
  it, so every pivot local-pack check had always failed; the audit passed
  `z=14` as a Python literal and the standalone feasibility pass passed
  nothing. Editorial: the zoom decides how wide the local pack is (added
  2026-11-21)
- `play_routing.yml` rule 3b / signal `has_local_intent_marker` — a keyword
  carrying a `local_intent.markers` phrase routes to the local pivot play.
  Without it the table keyed local routing on the classified intent alone and
  the same report printed the extraction play beside a neighbourhood-pivot
  recommendation for one keyword, on one row (added 2026-11-21)
- `config.yml` `feasibility.pivotable_intents` — the SERP intents for which a
  neighbourhood pivot is meaningful (default local + transactional). Editorial:
  a client serving a different market widens it. It was a Python tuple beside
  the function it gates while its sibling `client.preferred_intents` lived in
  config (added review chunk D4b's cold review)
- `config.yml` `moz.keyword_metrics.min_volume_for_investment` — the monthly
  search volume below which a keyword is reported as too small to invest in.
  Editorial: it is a judgement about this client's market, and it is a *demand*
  threshold — it replaced a test on Google's `Total_Results` page-count estimate,
  which is absent on many SERPs (added review chunk D4b)
- `config.yml` `moz.keyword_metrics.locale` / `engine` / `device` — the Moz
  keyword-metrics query context. Editorial: `locale` decides which market's
  demand figures the brief quotes (`en-CA` for this client) and changes which
  keywords have any record at all (added moz_api_upgrade_spec_v1.md T.2)
- `config.yml` `gsc.min_impressions` / `gsc.reformat_ctr_margin` — how much
  traffic a query needs before its CTR counts, and how far below the no-AIO
  median a query must sit to be shortlisted for reformatting. Editorial: both
  are judgements about this client's traffic, and "below the median" on its own
  shortlists half of any set (added review chunk D5)
- `config.yml` `gsc.country` / `gsc.device` — the country and device the GSC
  pull is restricted to, so the clicks are measured over the same population as
  the SERP fetch. Absent → mirrors `serpapi.gl` / `serpapi.device`; `all` turns
  the filter off and the report says the two sides are not comparable (added
  review chunk D5)
- `config.yml` `gsc_demand.bands.source` and `aio_exposure.sources.*` — where
  the branded-share bands and the three modelled AI-Overview constants come
  from. Editorial: a study and a date. Empty means the report states them as the
  owner's working assumption, which is what they are until someone records one
  (added review chunk D5)
- `config.yml` `moz.site_metrics.link_count_fields` — which of Moz's link-count
  fields are kept on each site-metrics result and cached (added
  moz_api_upgrade_spec_v1.md T.1). `moz.site_metrics.scope` sets the query
  scope (domain / subdomain / subfolder / url)
- `config.yml` — operational settings, including the editorial `known_brands`
  list (competitor brand names / domains) used by the Y.7 gazetteer and Y.8
  citation brand attribution; `aivi.weights` (Y.6 composite weighting, default
  equal 25% each); `brand_mentions.llm_extraction` (Y.7 gated LLM pass, OFF by
  default); `sentiment.enabled` (Y.9 gated sentiment, OFF by default);
  `foundational.weights` (Y.12 foundational readiness sub-score weighting,
  default equal thirds); and `engine_prioritization.weights` (Y.10 platform
  -prioritisation blend weights: opportunity / reach / referral)
- `brand_mentions_candidates_<topic>_<ts>.md` — **candidate-review file** (like
  `domain_override_candidates.md`): LLM-surfaced brand names not yet in
  `known_brands`, written by Y.7 for the user to promote into `known_brands`.
  No silent taxonomy growth — new brands never enter the gazetteer automatically.

When in doubt, ask the user before adding new editorial content to a `.py` file.

## Reference documentation

For details, read these as needed (do not preload):

- `docs/architecture.md` — module map and data flow diagram.
- `docs/database.md` — SQLite schema and tables.
- `docs/api_modes.md` — Low API / Balanced / Deep Research modes.
- `docs/feasibility.md` — DA scoring thresholds and pivot logic.
- `docs/spec_v2_fields.md` — pre-computed `serp_intent`, `title_patterns`,
  `mixed_intent_strategy` fields and their validators.
- `docs/gui_steps.md` — `serp-me.py` GUI step reference.
- `docs/intent_classification.md` — PAA External Locus / Systemic / General
  tagging.
- `docs/config_reference.md` — `config.yml` keys.
- `docs/run_readiness_checklist.md` — what must be in place for a run in
  which nothing is skipped for want of a credential or a switch, and the
  three ceilings no configuration removes.

## LLM validation policy

`generate_content_brief.py` validates LLM outputs before writing:

- **HARD-fail (abort)**: AI Overview count mismatch versus extracted data;
  `serp_intent.primary_intent` or `is_mixed` contradictions;
  `title_patterns.dominant_pattern` contradictions (mechanically checkable
  against the profile, so it blocks; this doc listed it under retryable
  failures until review chunk D6, while the validator has always blocked it).
- **SOFT-fail (1 retry)**: wording issues, `mixed_intent_strategy`
  contradictions, `entity_label` contradictions. Retry uses the correction
  prompt.
- Failed validations are written to `*.validation.md` for inspection.

`test_validation_consistency.py` is a canary that scans the prompt files
for `keyword_profiles.<field>` references and asserts each has a
corresponding rule in `validate_llm_report`. Run it after adding any new
pre-computed field to a keyword profile to catch missed validators early.

## Version number

`_version.py` holds `__version__` and is the only place the number is
written. The GUI title and the market report's header read it. Bumping it
means three things in one commit: edit `_version.py`, add the matching
`## [x.y.z]` section to `CHANGELOG.md`, and tag `vx.y.z` in BOTH repos —
`serp-compete` carries the same number on purpose, because the two exchange
a `competitor_handoff_*.json` and a review that changes one side of that
contract changes both. `tests/test_version_is_stamped.py` fails the build
when the changelog's newest entry and `_version.py` disagree.

## Methodology doc is a contract

When modifying any file referenced in `docs/methodology.md`, update that doc
in the same change. The methodology doc is part of the contract, not a side
artifact — it must stay in sync with the code it describes.

## Spec traceability for this project

This project uses spec IDs throughout. When working from a spec:

- The `serp_tools_upgrade_spec_v2.md` and follow-up fix specs live in
  the repo root (not `docs/specs/`).
- Code that implements a spec criterion includes a `Spec:` reference in
  its docstring per the user-level workflow rules.
- After any spec-driven change, regenerate `docs/spec_coverage.md` to
  reflect current implementation status.
