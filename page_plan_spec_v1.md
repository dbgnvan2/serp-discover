# Page plan: which pages to improve, which to write — spec and plan v1

Drafted and approved 2026-12-25. Step 0 lists and the four rule changes approved 2026-12-26. Spec IDs: `PP.x`. Effort tier: Full.
Follows `dataforseo_serp_spec_v1.md` and `docs/dataforseo_comparison.md`.

## Problem

| # | Gap | Evidence |
|---|---|---|
| G1 | The report plans one page per phrase. | Run `20261222_082142`, section 1: "17 searches were analysed, so there are 17 pages to consider". Those 17 phrases form 6 topics when phrases sharing 4 or more top-10 pages are grouped. |
| G2 | It never looks at the client's own site. | It tells the reader to "restructure the page" for phrases with no page. No code reads the sitemap. The client's page is known only when it ranks, and it ranked for 0 of 17. |
| G3 | Search Console is read by search, not by page. | `gsc_client._fetch_all_rows` asks for `query` only, so no report can say which page appears for a search. |
| G4 | Provider choice is all or nothing. | One `serp_provider` setting. A SerpAPI run costs about 97 of 250 monthly searches; what it adds is related searches and AI Overview sources. |

A read-only Search Console check on 2026-12-25 showed that the data supports this: it returns
which page appears for each search, no page address names couples or marriage counselling, and
several existing pages sit just outside page one for other topics. The figures are client data
and are kept out of this public repository.

## Outcome

One short report, `page_plan_<topic>_<timestamp>.md` with a `.json`, holding two lists:

1. **Pages to improve** — the page, the searches it appears for, its position, what to change.
2. **Pages to write** — one per topic, the phrases it covers, page type, questions to answer,
   which existing page should link to it.

Then a short **"Your decision"** list for topics the tool cannot settle.

## How it works

1. **Start: DataForSEO.** Run every phrase. About $0.24 for 17.
2. **Group** phrases into topics by shared top-10 pages.
3. **Match** each topic to the site's pages (sitemap, page titles and headings, Search Console).
4. **Decide** improve, write, or your decision.
5. **More depth: SerpAPI, on request.** Main phrase of chosen topics only. Adds related searches,
   AI Overview text and cited sites to the same report.

Steps 2–4 make no paid call and can be repeated on any saved run.

## Decisions to confirm

1. **DataForSEO becomes the default provider.** SerpAPI stays available as a full switch.
2. **Grouping:** 4 of 10 shared pages. At 3 the 17 phrases make 5 topics; at 5, 8.
3. **Depth is started by you, never automatic.** Per phrase: 3 result pages and one AI Overview
   follow-up, so up to 4 searches; 6 topics use about 24. It shows the count and your remaining
   searches first, and stops at a ceiling of 40.
4. **Home page and `/counselling/` do not count as a topic's page.** They are listed as general
   pages in config. A topic only they cover is "write", linked from them.
5. **Search Console: Canada, all devices, 90 days.** The existing report stays desktop only.
6. **Market report section 1 becomes one option per topic.** Tests that expect one per phrase
   will need changing; I will list each one before touching it.
7. **No AI model decides.** Rules and measured data only, with the reason printed.

## Step 0 — checks before code (free)

- S0.1 Read titles and main headings of the site's pages; confirm no couples page exists under
  another name. Record the page count and any page Search Console knows but the sitemap omits.
- S0.2 Run the grouping and match by hand on the 2026-12-22 run. **You check the resulting
  lists before the report is built.** If they look wrong, the rules change first.

### Step 0 results, 2026-12-25

- 149 addresses read, all answered. 11 are known to Search Console but not in the sitemap;
  most are old addresses that redirect, so their figures must be added to the page they lead to.
- No couples, marriage or premarital counselling page exists under another name.
- Draft lists written to `SERP Reports/page_plan_draft_20261225.md` (private). Approved 2026-12-26.
- Rule changes the trial showed are needed:
  1. A page's kind matters. The podcast episode "Marriage with Phil Klever" matched "marriage
     counselling" by title. Podcast, team, training and event pages can be linked from a topic
     page but are not the topic's page.
  2. A match needs the topic's whole subject, not one word ("trust" matched the intake page).
  3. Topics that differ only by place, and whose place you serve, become one page. That joins
     "couples counselling", "couples counselling vancouver" and "marriage counselling bc".
  4. A page known by its old address counts under its new one.

## Design

| Part | Where |
|---|---|
| Grouping and decisions, no network | `page_plan.py` (new) |
| Sitemap and own-page reading, cached | `site_pages.py` (new); uses `http_retry` and the `enrichment` page reader |
| Page-and-search rows | `gsc_client.py`: one new method, sharing the existing paging and retry code |
| SerpAPI depth | `serp_depth.py` (new), through `serp_fetch` with the provider named per call |
| Command and report | `run_page_plan.py` (new), same pattern as `run_gsc_analysis.py` |
| GUI | "Page plan" and "Add SerpAPI depth" buttons in `serp-me.py` |
| Rules and wording | `page_plan_rules.yml` (new): thresholds, general pages, exclusions, sentences |
| Section 1 by topic | `generate_insight_report.py`, using `page_plan.py` |

`serp_audit.py` is not changed (2,198 lines, limit 2,200). No new dependency.

**Grouping.** The phrase sharing 4+ pages with the most others becomes a main phrase and takes
them; repeat on what is left. Ties go to file order. Topics whose main phrases share 2–3 pages
are marked "could be one page".

**Decision, first match wins.**

| Condition | Result |
|---|---|
| Result page is off-topic by the existing rule in `intent_mapping.yml` | Not worth a page; reason given |
| One of your pages is about the topic (title, main heading or address) | Improve |
| Two or more are | Your decision: choose one, combine or link |
| A page not about the topic ranks in the top 30, or appears in Search Console | Your decision: extend it or write a new one |
| Only general pages, or none | Write |

**Improve, from Search Console alone.** Also lists pages at positions 5–30 with 30 or more
impressions for a search outside the keyword file. Brand names, numbers and excluded words are
dropped, and the report says how many.

**What to change.** Your page against the top results, using only what was read: questions not
answered, topic words missing from title and headings, page type, length, markup, author and
credentials. A competitor page that could not be read is left out of the comparison and counted.

**Order.** Improve: by impressions. Write: by phrases covered, then impressions, then preferred
intent. Domain Authority is shown when `run_feasibility.py` has run. No traffic forecast.

**Two providers.** Depth never adds or changes a rank. Every item from it is marked "SerpAPI,
date". If SerpAPI has no searches left, the page plan is still written and says so.

**Private data.** Reports and caches with Search Console figures go to `SERP Reports/` and the
database, both gitignored. Test fixtures use invented figures and searches.

**Differences from the design, found while building.**
- A page whose text mentions the topic's distinctive word 5 or more times is also "your decision".
- `owner_questions` in the rules file lists matters only you can settle (for example, whether a
  service is offered); a matching topic goes to "your decision".
- Search Console rows are not cached: it is one or two free requests per run.
- A search whose page is a podcast or training page goes to "your decision", not "improve".

## Acceptance criteria and tests

All in `tests/test_page_plan.py` unless named.

| ID | Criterion | Verified by |
|---|---|---|
| PP.1 | The saved 2026-12-22 results group into 6 topics; every phrase is in exactly one. | `test_pp1_groups_real_run` |
| PP.2 | Threshold comes from config; a phrase with no results is listed as not grouped. | `test_pp2_threshold_and_missing` |
| PP.3 | Site pages are the union of sitemap and Search Console. A sitemap that fails gives "could not read the site", never "write". | `test_pp3_failed_sitemap_is_not_write` |
| PP.4 | Page-and-search rows page fully; a part failure is marked incomplete. | `test_pp4_gsc_page_rows` |
| PP.5 | Each decision row above has a test, in order. General pages never produce "improve". | `test_pp5_decision_table` |
| PP.6 | Every improve item names page, search, position, impressions and at least one measured change, or says none was found. | `test_pp6_improve_item` |
| PP.7 | Every write item names main phrase, phrases covered, page type, questions and a page to link from. | `test_pp7_write_item` |
| PP.8 | Search Console-only improvements respect position, impressions and exclusions, and state the number dropped. | `test_pp8_gsc_only` |
| PP.9 | Depth calls SerpAPI only for chosen main phrases, stops at the ceiling, makes no Maps or autocomplete call. | `test_pp9_depth_calls` |
| PP.10 | Depth never alters ranks; items carry provider and date; no searches left still gives a report. | `test_pp10_depth_is_separate` |
| PP.11 | Depth responses are kept, and a repeat within the resume window is not paid for twice. | `test_pp11_depth_reuse` |
| PP.12 | Market report section 1 has one option per topic and lists the other phrases. | `test_pp12_section1_topics` |
| PP.13 | Without Search Console access the plan still runs and says which facts are missing. | `test_pp13_no_gsc` |
| PP.14 | Buttons disable on click and restore after reload; a second start is refused. | `test_pp14_buttons` (GUI, on Mini1) |
| PP.15 | `serp_provider` ships as `dataforseo`; preflight and docs agree. | `test_pp15_default_provider` |
| PP.16 | JSON matches `page_plan_schema.json`. | `test_pp16_schema` |

**Not testable by code:** whether the lists are right. You judge them at S0.2 and again on the
first live report.

## Build order

1. S0, then your check of the lists.
2. PP.1, PP.2, PP.5 grouping and decisions.
3. PP.3, PP.4 site pages and Search Console.
4. PP.6–PP.8, PP.13, PP.16 the report. **Usable from here, from the command line.**
5. PP.12, PP.15 section 1 and the default provider.
6. PP.9–PP.11 SerpAPI depth.
7. PP.14 buttons. One `learning-qa` pass; docs in the same commits.

## Cost

| | Per use |
|---|---|
| DataForSEO, 17 phrases | about $0.24, 35 minutes (measured) |
| Page plan | free; reads about 100 of your own pages the first time |
| SerpAPI depth, 6 topics | about 24 of 250 searches (calculated) |
| Live checks while building | one depth pass; within the $1.00 already approved for DataForSEO |

## What could go wrong

- **Groups shift.** The 2026-12-11 SerpAPI run overlapped far less (14 topics at the same
  setting). The report prints its date and provider; compare plans before dropping a page idea.
- **Word matching misses a page** that covers a topic under another name. S0.1 checks this now;
  every "write" item shows the closest existing page so you can overrule it.
- **Few impressions.** Some searches have only a handful. Such figures are printed as counts.
- **Impressions are not the right audience.** A page can appear often for an unrelated search.
  Exclusions are yours to edit.

## Not in v1

Writing page text; publishing to WordPress; keyword volumes and discovery
(`keyword_discovery_spec_v1.md`); reading DataForSEO's filter buttons; tracking whether a
change worked.
