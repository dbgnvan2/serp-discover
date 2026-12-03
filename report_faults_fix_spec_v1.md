# Report faults fix — spec and plan v1

Drafted 2026-12-02 from the couples-counselling run
(`market_analysis_couples_counselling_keywords_20261202_1956.md`). Approved 2026-12-03.
RF.4 changed during the build: see below.

## Problem

The run fetched all 17 keywords and the data checks pass, but five things the
report says are wrong or contradict each other.

| # | Fault | Where it comes from |
|---|---|---|
| F1 | "Terms to work in" lists phone numbers, star ratings and off-topic searches: `1 604`, `5 0 rating`, `cad call 1`, `couples therapy season 5`, `near protocol`, `counseling bcbs`, `vancouver wa`. | `pattern_matching.get_display_ngrams` keeps any span with two content words; digits count as words. Off-topic related searches and autocomplete pass straight in. |
| F2 | §5c's Pivot column says `(informational — extraction play)` on rows whose Play column says Rank play or Deprioritise. | `generate_insight_report.py:2100` and `run_feasibility.py:805` (two copies) append "extraction play" to every refused pivot, whatever the real play is. |
| F3 | The pivot suggests West Vancouver because "a practitioner physically present in West Vancouver" can outrank directories. The practice is in North Vancouver. | `feasibility.py:1329` builds the sentence in Python. It picks the first entry of `feasibility.neighborhoods` (West Vancouver) and states presence there as fact. |
| F4 | `relationship counseling` is labelled "High Feasibility" beside "they are stronger than you" (gap +2). | `generate_insight_report.py:904`: the "level" noise floor is 2.0 and the test is `< 2`, so +2 reads as "stronger". The High band runs above the noise floor, so a High keyword can be one where competitors are slightly stronger. |
| F5 | Every rank-play keyword gets "Local service page", including ones Google treats as information searches (`couples counselling for trust issues`). | `generate_insight_report.py:974`: `is_local` is true whenever a map pack appears. Almost every counselling search shows one. |

## Decisions to confirm

1. **F5:** should a map pack alone make the page a local service page? Proposed:
   no. The local page type applies when the intent is `local`, a mixed intent
   includes `local`, or the keyword carries a `local_intent.markers` phrase or
   names a place (`names_place`). An information search with a map pack gets
   the default page type, and the "map pack sits above" sentence stays.
2. **F3:** which neighbourhood should a pivot suggest? Approved: a new
   `client_neighbourhoods` key. **Changed during the build:** the docs already
   define `feasibility.neighborhoods` as the areas the client serves, so a second
   list would be a second way to say the same thing. The existing list is used,
   the city itself is skipped, and the order in `config.yml` decides which
   neighbourhood is suggested (West Vancouver is first today).

## Acceptance criteria

| ID | Criterion | Test |
|---|---|---|
| RF.1 | A display phrase containing a token that is all digits is dropped. | `tests/test_report_faults_fix.py::TestRF1RF2DisplayPhrases::test_rf1_numeric_tokens_dropped` |
| RF.2 | A display phrase containing a word from a new `serp_vocab.yml` `display_phrase_exclusions` list is dropped. The list starts with: rating, ratings, reviews, rated, call, book, booking, cad, season, protocol, bcbs, wa, reddit, netflix. | `…::test_rf2_exclusion_list_applied`, `…::test_rf2_list_must_be_strings` |
| RF.3 | The Pivot cell for a refused pivot states only the reason (for example `no pivot: informational search`) and names no play. One function in `feasibility.py` renders it for both callers. | `tests/test_report_faults_fix.py::TestRF3RefusedPivotCell` |
| RF.4 | The pivot sentence and "Why this works" line come from `feasibility_messages.yml`, claim no physical presence, and say "an area you serve". The pivot picks the first `feasibility.neighborhoods` entry that is not the city itself. With none, the status is `No neighbourhood configured` and the cell and strategy say so. | `tests/test_report_faults_fix.py::TestRF4PivotNeighbourhood` |
| RF.5 | A gap at or under the noise floor reads "effectively level" (`<=`, not `<`). A positive gap above it, under a High status, reads "they are slightly stronger, within the range rated High". The words live in `feasibility_messages.yml`. | `tests/test_report_faults_fix.py::TestRF5StrengthWording` |
| RF.6 | The page type uses the local variant only under the rule in decision 1. | `tests/test_report_faults_fix.py::TestRF6LocalPageType` |
| RF.7 | Re-rendering the 2026-12-02 JSON shows none of the F1–F5 faults. | `generate_insight_report.py` run on that JSON; checked by hand and recorded in the commit |

## Implementation order

1. F1 / RF.1–2: filter in `get_display_ngrams`, list in `serp_vocab.yml`. Tests first.
2. F2 / RF.3: one helper in `feasibility.py`, both callers use it.
3. F4 / RF.5: wording moved to `feasibility_messages.yml`, comparison fixed.
4. F5 / RF.6: `is_local` rule (after decision 1).
5. F3 / RF.4: home city skipped, empty-list status, messages moved to YAML.
6. Docs: `docs/methodology.md` (pivot and page-type rules), `docs/config_reference.md`
   (page-type rule), `docs/USER_MANUAL.md` (what the pivot means), `AGENTS.md`
   editorial-content list (two new YAML entries). Full suite, cold learning-qa
   pass (tier: Full, report and scoring code).
7. RF.7: re-render the 2026-12-02 report. No new SerpAPI searches are needed.

## Data format change

`keyword_feasibility[].strategy` text changes wording. No field is added,
renamed or removed. `competitor_handoff_*.json` is not touched.

## Risks

- RF.2's exclusion list may drop a real phrase (`book` in "book a session").
  The list is editorial and can be edited without code.
- RF.6 changes the page type for most keywords in past reports when they are
  re-rendered.

## Adjacent issues found, not fixed

- The "Write first" line picks a Bowen pattern brief (`The Fusion Trap`) that
  no keyword maps to, and says so. Worth its own look.
- `couples therapist vancouver` is marked "Mismatched intent" because
  `commercial_investigation` is not in `client.preferred_intents`. That may be
  a config choice rather than a fault.
- The individual-keywords CSV has two typos (`life transisitionn therapy`,
  `register clinical counsellor`). That is input data, not code.
