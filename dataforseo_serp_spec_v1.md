# Fetch search results from DataForSEO instead of SerpAPI — spec and plan v1

Drafted and approved 2026-12-21. Built. DS.9 was run 2026-12-24; the choice of default is open. Spec IDs: `DS.x`.
Effort tier: Full (external calls, data path, report inputs).

## Problem

- The SerpAPI Free plan allows 250 searches a month. The complete 2026-12-11 run of
  `keywords_Couples Counselling Keywords.csv` (17 keywords) made 97 calls: 53 Google,
  17 autocomplete, 14 AI Overview, 13 Maps. That is two full runs a month.
- On 2026-12-19 the allowance ran out mid-run: 3 of 17 keywords were fetched. The run
  summary says "SerpAPI refused the request" and does not say why.
- DataForSEO credentials are already in `.env`, used for Domain Authority only.

- No reason for choosing SerpAPI is recorded in the git history or docs. It was in the first
  working version (2026-02-11); DataForSEO was added on 2026-03-30, for Domain Authority.

## Outcome

One config value selects who answers the search calls. Reports, workbook, JSON,
handoff and database keep their present format. SerpAPI stays available as the way back.

## Cost estimate, 17-keyword run (list prices read 2026-12-21)

| Call | Count | Unit price | Total |
|---|---|---|---|
| Google, 30 results, Live | 17 | $0.004 + 2 × $0.002 | $0.136 |
| AI Overview add-on | 17 | $0.002 (docs disagree: $0.002 to $0.004) | $0.034–0.068 |
| Expanding questions | 17 | up to 4 × $0.00015 | $0.010 |
| Autocomplete, Live | 17 | $0.002 | $0.034 |
| Maps, Live | 13 | $0.002 | $0.026 |
| **Total** | | | **about $0.24–0.27** |

`resolve_poisoned_results: false` is documented to take $0.002 off each Google call, about
$0.03 a run. The Standard queue is cheaper but answers in minutes and needs polling; v1
uses Live. Prices exclude tax and any minimum deposit, which was not checked.

## Decisions to confirm

1. **Keep SerpAPI as a switch.** Proposed: yes, default `serpapi` until DS.9 passes, then
   change the default. Costs one config key; gives a way back without a code change.
2. **30 results per keyword.** Proposed: keep, so reports are unchanged. 287 of the 457
   organic rows on 2026-12-11 were below rank 10. Ten results would save about $0.07 a run.
3. **Drop the AI Overview probe without a location.** Proposed: yes under DataForSEO. It
   asks about a different market and the report already excludes it from AIO exposure.
4. **Question expansion depth.** Proposed: 1, then set it from S0.3.
5. **Live test spend.** S0 and DS.9 together: a ceiling of $1.00.

## Step 0 — checks before any code

Results are written into this file before the build starts. S0.1 is free; the rest cost cents.

- **S0.1** Free: read the account balance (`/v3/appendix/user_data`), and look up the exact
  `location_name` for North Vancouver in the Google locations list. If the city is absent,
  stop and ask: a different location changes what is measured.
  **Done 2026-12-21.** Balance $43.47. Account limit reads 10 per day in total (taken to be
  dollars). `North Vancouver,British Columbia,Canada` exists, the same name `config.yml` uses,
  but twice: City (code 1001931) and Municipality (code 9105106). The app will send the code
  1001931, because the name alone is ambiguous. The account price list shows $0.002 per Live
  Google request; whether the poisoned-results check adds to it is settled by S0.2.
- **S0.2** One Google Live request for "couples therapy" at depth 30 with the AI Overview
  option. Record the `cost` returned, the item types, and the real field names. The docs
  were read partly through a summary, so this response is the authority for the mapping.
- **S0.3** The same request with question expansion at 1 and at 4. Record questions
  returned and cost.
- **S0.4** One Maps and one autocomplete request. Record whether Maps by location name
  returns North Vancouver businesses, and which autocomplete location is accepted.

The responses are saved, with account fields removed, as `tests/fixtures/dataforseo_*.json`.
DataForSEO's free sandbox returns dummy data, so it can test the connection but not the mapping.

### Results, 2026-12-21 (test spend about $0.17 of the $1.00)

- **S0.2** 30 results with the AI Overview option: $0.009. Google returns most result
  links as `google.com/goto` wrappers. DataForSEO's `resolve_goto_urls` option resolved
  them but took 121–134 seconds per request. Its separate converter
  (`appendix/goto_url_converter`, $0.001 per request of up to 100 links) resolves the same
  links, so the app makes one search call and one converter call per keyword.
- **Converter speed varies.** 3–5 seconds on links already looked up; 75–82 seconds for
  three fresh keywords; one request passed 110 seconds. Smaller batches sent together did
  not help. A 17-keyword run will therefore take roughly 30 minutes or more.
- **S0.3** Questions returned: 4 with no expansion, 6 at depth 1, 15 at depth 4. Depth 1
  kept. The AI Overview, ads and related searches vary between identical requests.
- **S0.4** Maps by location code returned 20 businesses for $0.002. Autocomplete accepts
  the city or the country; the country (2124) is used because SerpAPI's is country-wide.
- **Estimated cost of a 17-keyword run: $0.23**, calculated from these prices.

### Full run, 2026-12-22 (run `20261222_082142`, Moz off)

- 17 of 17 keywords fetched in 35 minutes; 68 requests, $0.2406. JSON and workbook agree.
- 508 organic results, 29-30 per keyword. No Google wrapper links left; 2 results have only the
  site's address because the link look-up failed.
- Top-10 sites shared with the SerpAPI run of 2026-12-19 (3 keywords): 73%. With the SerpAPI run
  of 2026-12-11: 26%. Those two SerpAPI runs share 46% with each other.
- Fewer than SerpAPI on 2026-12-11: related searches 61 against 209, AI Overview citations 55
  against 110. More: questions 102 against 68. Not a same-day comparison; DS.9 (`docs/dataforseo_comparison.md`) is.
- Total test spend to 2026-12-24, DS.9 included: about $0.49 of the $1.00.

## Design

`serp_fetch.fetch_with_status` already takes the search client as a parameter and uses only
three things from it: `client(params)`, `.timeout` and `.get_dict()`.

**New module `dataforseo_serp.py`**: a class with that interface. It takes the
SerpAPI-style params the app builds today, sends the matching DataForSEO request, and
returns a response in SerpAPI's shape. `parse_data` and everything after it do not change.

| App asks for (`engine`) | DataForSEO endpoint | Mapped to |
|---|---|---|
| `google` | `serp/google/organic/live/advanced` | `organic_results`, `related_questions`, `related_searches`, `ai_overview`, `local_results.places`, `ads`, `answer_box`, `search_metadata.google_url` |
| `google_maps` | `serp/google/maps/live/advanced` | `local_results` |
| `google_autocomplete` | `serp/google/autocomplete/live/advanced` | `suggestions` |

- **Fewer calls.** One request returns all 30 results and the AI Overview. The adapter returns
  no next-page link and no AI Overview token, so the existing page loop and follow-up do not run.
- **Rank** comes from `rank_group` (position among organic results), not `rank_absolute`,
  which also counts ads and other blocks.
- **Errors.** The adapter raises a transport error for 5xx, timeouts and rate limiting (40202),
  so the existing retry loop handles them. Refusals (40100, 40210 no funds, 40501) are settled
  and not retried. 40102 "no search results" is a successful empty answer. A task-level error
  inside a top-level 20000 is an error.
- **Classification by code, not wording.** `serp_fetch` recognises settled errors by words in
  the message. The adapter returns an explicit settled flag, which `serp_fetch` checks first.
- **Selection** lives in `serp_fetch`, because `serp_audit.py` is at its 2,200-line limit
  (`test_i63_main_module_size`). Lines added there must be offset by lines removed.
- **Bing** (`bing_check.py`) and the related-questions follow-up in Deep Research stay on
  SerpAPI. Under DataForSEO they report as not run, with the reason.

**Config (`config.yml`)**

```yaml
serp_provider: serpapi        # serpapi | dataforseo
dataforseo_serp:
  location_name: North Vancouver,British Columbia,Canada   # must equal serpapi.location
  location_code: 1001931      # North Vancouver, City (S0.1)
  autocomplete_location_code: 2124
  depth: 30
  maps_depth: 20
  people_also_ask_click_depth: 1
  load_async_ai_overview: true
  resolve_poisoned_results: true
  timeout_seconds: 180
```

Language, country and device come from the existing `serpapi` block, so they are stated once.
No new dependency: `requests` is already used.

## Acceptance criteria and tests

New tests go in `tests/test_dataforseo_serp.py` unless named otherwise. All HTTP is mocked.

| ID | Criterion | Test |
|---|---|---|
| DS.1 | The saved Google response maps to every field in the design table, and `parse_data` turns it into organic, question, related-search, citation, local and ad rows. | `test_ds1_google_fixture_parses_to_rows` |
| DS.2 | Rank equals `rank_group`; a page with ads does not shift organic ranks. | `test_ds2_rank_ignores_ads` |
| DS.3 | A 30-result keyword with an AI Overview makes one Google request; no page or token follow-up. | `test_ds3_one_request_per_keyword` |
| DS.4 | Maps and autocomplete fixtures map to the fields the app reads. | `test_ds4_maps_fields`, `test_ds4_autocomplete_fields` |
| DS.5 | 5xx, timeout and 40202 are retried within the existing budget; 40100, 40210 and 40501 make one call; 40102 is an empty success; a task error under a top-level 20000 is not success. | `test_ds5_error_codes` (one case per code) |
| DS.6 | The run summary states the provider's reason, for example "out of funds", for both providers. After an out-of-funds refusal the remaining keywords are recorded as not attempted, with no further calls. | `test_ds6_refusal_reason_reported`, `test_ds6_stops_when_out_of_funds` |
| DS.7 | A resumed run never reuses the other provider's stored response. Stored SerpAPI calls keep their present key. Credentials appear in no log or stored file. | `test_ds7_resume_separates_providers`, `test_ds7_no_credentials_written` |
| DS.8 | Provider is recorded on the run and shown in the report header. `Rank_Delta` is not calculated between runs from different providers, and the report says why. | `test_ds8_no_delta_across_providers` |
| DS.9 | Live comparison on three keywords, both providers, same day (after the SerpAPI reset on 2026-12-24). See below. | Output: `docs/dataforseo_comparison.md` |
| DS.10 | `run_feasibility.py` pivot checks and `keyword_enrich.py` autocomplete use the selected provider, and run with no SerpAPI key when it is DataForSEO. | `test_ds10_feasibility_uses_provider`, `test_ds10_enrich_uses_provider` |
| DS.11 | Each run prints calls made and the total `cost` DataForSEO returned. A missing cost reads "not reported", never $0. | `test_ds11_cost_reported` |
| DS.12 | An unknown provider, a blank location or missing credentials stops the run before the first paid call, naming the setting. A SerpAPI key is not required for DataForSEO. | `test_ds12_preflight` |
| DS.13 | With `serp_provider: serpapi`, existing behaviour is unchanged. | The existing test suite, unmodified |

**DS.9 needs your judgment.** Two SerpAPI runs eight days apart shared only 2–3 sites per
keyword in the top 10, so no fixed match score proves equivalence. The comparison lists, per
keyword: shared top-10 sites, questions, AI Overview present or not, local businesses, and
missing fields. Proposed bar for changing the default: every field populated that SerpAPI
populates, and at least 6 of 10 top sites shared on two of the three keywords. SerpAPI cost:
about 17 of the 250 searches.

## Build order

1. **S0** checks and fixtures. Stop if the location is missing or real cost exceeds $0.50 a run.
2. **DS.1–DS.4** mapping. Depends on the S0 fixtures.
3. **DS.5, DS.6, DS.12** errors and preflight.
4. **DS.7, DS.8, DS.11** resume, history and cost.
5. **DS.10** the two standalone callers.
6. **DS.9** live comparison, then stop for your decision on the default.

Each step: tests first, commit, `learning-qa` pass over the diff, push. GUI tests stay off
(`SERP_NO_GUI_TESTS=1`). Docs updated in the same commits: `docs/config_reference.md`,
`docs/methodology.md`, `docs/architecture.md`, `docs/USER_MANUAL.md`,
`docs/run_readiness_checklist.md`, `README.md`, `AGENTS.md`, `docs/spec_coverage.md`.

## What could go wrong

- **History.** Ranks from the two providers are not comparable. DS.8 prevents false movement;
  the first DataForSEO run shows no rank changes.
- **`total_results`** is not passed on. DataForSEO's figure was 75–117 for city searches,
  which the brief validator would have accepted as a market size.
- **A retry can be charged twice** if DataForSEO bills a request that timed out on our side.
  Existing retry limit applies; DS.11 cannot see the cost of a lost response and says so.
- **Expanded questions** add rows, which can change question counts between runs.

## Not in v1

- The Standard queue, and any spending cap beyond DS.6.
- Keyword discovery (`keyword_discovery_spec_v1.md`). Its autocomplete calls would use this
  adapter, and question expansion here covers part of its gap G2. Build this first.
- Chrome as a collector. It worked on three keywords on 2026-12-21 but is personalised,
  slow, and restricted by Google's terms. Spot checks only.

## Until this is built

`SERP_LOW_API_MODE=1` should cut this file to about 61 calls a run (17 Google, 17
autocomplete, up to 14 AI Overview, 13 Maps). It keeps page one only.

## Adjacent issues found, not fixed

- `run_feasibility._serpapi_get` calls SerpAPI directly instead of through `serp_fetch`, so its
  calls are not stored for resume or counted. DS.10 moves it.
- The app recorded no ads on 2026-12-11 or 2026-12-19, while Chrome showed ads for all three
  keywords on 2026-12-21. Cause not investigated; S0.2 shows whether DataForSEO returns them.
