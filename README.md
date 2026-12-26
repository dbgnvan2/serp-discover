# SERP Intelligence Tool

**v1.5.0** — see [CHANGELOG.md](CHANGELOG.md). The version is written in `_version.py` and nowhere else; the GUI title and every market report's header carry it, so a report says which build produced it.

Market intelligence for [Living Systems Counselling](https://livingsystems.ca) — a Bowen Family Systems Theory nonprofit in North Vancouver, BC.

The tool scrapes Google search results (SERPs) for a keyword set, enriches and classifies every competitor URL, scores how feasible it is for Living Systems to rank, and uses an Anthropic LLM to write a strategic content brief that maps what people are actually searching for to content Living Systems can realistically create.

---

## What it produces

For each keyword set you run, the tool writes these files into the `SERP Reports/` folder (set by `files.reports_dir` in `config.yml`):

| File | What it is |
|------|-----------|
| `market_analysis_<topic>_<timestamp>.json` | Full structured data — the source of truth for all downstream steps |
| `market_analysis_<topic>_<timestamp>.xlsx` | Same data in Excel, one sheet per data type |
| `market_analysis_<topic>_<timestamp>.md` | Markdown summary |
| `competitor_handoff_<topic>_<timestamp>.json` | Validated competitor list for Tool 2 (serp-compete) |
| `content_opportunities_<topic>_<timestamp>.md` | LLM content brief — which pages to create and why |
| `advisory_briefing_<topic>_<timestamp>.md` | Executive advisory — strategic framing and priorities |
| `feasibility_<topic>_<timestamp>.md` | Domain Authority gap analysis — how hard each keyword is to rank for |

---

## One-time setup

**Prerequisites:** Python 3.12+, a SerpAPI account, and an LLM API account (Anthropic, Google or any OpenAI-dialect provider) for the content brief.

```bash
cd /path/to/serp-discover
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Create a `.env` file at the repo root:

```
SERPAPI_KEY=your_serpapi_key
ANTHROPIC_API_KEY=your_anthropic_key
DATAFORSEO_LOGIN=your_dataforseo_email
DATAFORSEO_PASSWORD=your_dataforseo_password
```

- **DataForSEO** — answers the SERP fetches (`serp_provider: dataforseo` in `config.yml`)
- **SerpAPI** — optional: extra detail for the page plan (`run_page_plan.py --depth`), or all SERP fetches with `serp_provider: serpapi`
- **Anthropic** — `ANTHROPIC_API_KEY` is used for the content brief only when no `report_llm.provider` is set and the shared key file is absent; otherwise the brief uses the provider in `~/.config/llm/keys.json` named under `report_llm` in `config.yml`
- **DataForSEO** — required for Domain Authority feasibility scoring (pay-per-use, ~$0.002/domain, cached 30 days)

---

## Daily workflow — GUI launcher

The GUI is the recommended way to run everything:

```bash
source venv/bin/activate
python3 serp-me.py
```

The launcher walks through each step in order. After a pipeline run it automatically updates `config.yml` so all downstream steps find the right files.

### Steps in order

| Step | What it does |
|------|-------------|
| **1. Run Full Pipeline** | Fetches SERPs, classifies every URL, writes the market-analysis JSON/XLSX/MD and the competitor handoff, and stores history in SQLite. This is the expensive step (SerpAPI calls). Ranked by intent only; feasibility comes from step 3. |
| **2. Review Domain Overrides** | Opens a checklist of domains whose entity type (counselling, directory, legal, etc.) may need correcting. Approving updates `domain_overrides.yml` and regenerates the outputs. |
| **3. Run Feasibility Analysis (Moz DA)** | Scores each keyword by Domain Authority gap, suggests neighbourhood pivots, and regenerates the report feasibility-ranked. Needs DataForSEO or Moz credentials. Run before step 4. |
| **4. List Content Opportunities** | Calls the configured LLM to write the content brief and advisory briefing, ranked by feasibility. |
| **5. List Volatility Keywords** | Lists the keywords tracked for rank volatility (`visualize_volatility.py --keyword` draws a chart). |
| **6. Export History to CSV** | Dumps every database table to `exports/<table>.csv`. |
| **7. Verify Database** | Checks that the enrichment tables are populated. |
| **Edit Configuration** | Opens Configuration Manager — edit all config files (intent mapping, patterns, rules, settings) in a GUI. Validates before save, backup before write. See "Configuration Manager" section below. |

### Configuration Manager

Click the **"Edit Configuration"** button in the launcher to open a GUI for editing all configuration files without a text editor:

- **Intent Mapping** — Define rules mapping SERP characteristics to intent verdicts (informational, transactional, local, etc.).
- **Strategic Patterns** — Add Bowen Family Systems patterns with triggers, status quo message, and content angles.
- **Brief Pattern Routing** — Route patterns to content brief sections (PAA themes, categories, keyword hints).
- **Intent Classifier Triggers** — Define medical and systemic trigger vocabularies for intent classification.
- **Config Settings** — Edit operational settings (SerpAPI, file paths, thresholds, client preferences).
- **Domain Overrides** — Manual entity-type overrides per domain (e.g., psychologytoday.com = directory).
- **Classification Rules** — Entity-type definitions and descriptions.
- **URL Pattern Rules** — Fallback URL patterns for pages the classifier couldn't categorize.

**Features:**
- Every field has a help button (`?`) showing what it means and why it matters.
- Validation before save checks schema rules and cross-file constraints (e.g., pattern names, entity types).
- Backup and restore — save backs up before writing; if save fails, restores from backup automatically.
- CRUD operations — add, edit, delete, reorder entries; order-sensitive files preserve first-match-wins evaluation order.

For details, see `docs/config_reference.md#configuration-manager-gui`.

### API usage modes

Set in the launcher before running step 1:

| Mode | Pages fetched | AI follow-up | When to use |
|------|-------------|-------------|-------------|
| **Low API** | 1 Google, 1 Maps | No | Quick monitoring check |
| **Balanced** *(default)* | 3 Google, 1 Maps | Defend/Strengthen only | Regular analysis runs |
| **Deep Research** | Configurable | Yes (up to 5 calls) | Quarterly strategic research |

---

## Command-line equivalents

If you prefer the CLI or are running headlessly:

```bash
source venv/bin/activate

# Full pipeline
python3 run_pipeline.py

# Content brief only (after pipeline has run)
python3 generate_content_brief.py --json "SERP Reports"/market_analysis_<topic>_<timestamp>.json --list

# Feasibility analysis only (free re-run — uses DA cache)
python3 run_feasibility.py --json "SERP Reports"/market_analysis_<topic>_<timestamp>.json

# Re-classify without re-fetching
python3 refresh_analysis_outputs.py \
  --json "SERP Reports"/market_analysis_<topic>_<timestamp>.json \
  --xlsx "SERP Reports"/market_analysis_<topic>_<timestamp>.xlsx

# Export SQLite history to CSV
python3 export_history.py

# Plot rank volatility for a keyword
python3 visualize_volatility.py --keyword "couples counselling North Vancouver"
```

---

## Keyword files

Keywords are stored in CSV files, one keyword per row, no header. Name the file to match the topic:

```
keywords_couples_therapy.csv
keywords_estrangement.csv
keywords_Couple_Marriage_RelationshipLocal.csv
```

The output slug is derived from the filename (e.g. `keywords_couples_therapy.csv` → outputs named `market_analysis_couples_therapy_<timestamp>.*`).

---

## Configuration — `config.yml`

Key sections:

```yaml
serpapi:
  location: North Vancouver,British Columbia,Canada   # must name the same city as feasibility.non_profit_location
  google_max_pages: 3        # pages per keyword (Balanced mode)
  maps_max_pages: 3

files:
  input_csv: keywords_Couple_Marriage_RelationshipLocal.csv   # recorded by the audit after a successful run

enrichment:
  max_urls_per_keyword: 5    # URLs fully fetched and analysed per keyword

feasibility:
  enabled: true
  client_da: 35              # Living Systems domain authority
  pivot_serp_fetch: true     # check local 3-pack for pivot keywords

audit_targets:
  n: 10                      # top-N competitor URLs sent to serp-compete (Tool 2)
  omit_from_audit: []        # domains to exclude from handoff

client:
  preferred_intents:         # intents Living Systems can produce content for
    - informational
    - transactional
    - local

analysis_report:
  client_name: Living Systems Counselling
  client_domain: livingsystems.ca
  location: North Vancouver, BC, Canada
  framework_description: Bowen Family Systems Theory ...
```

**`domain_overrides.yml`** — manual entity type corrections for specific domains (e.g. forcing `psychologytoday.com` to `directory`).

**`intent_mapping.yml`** — rule table mapping `(content_type, entity_type, local_pack, domain_role)` → SERP intent. Edit this to refine intent assignments; domain judgment lives here, not in Python.

---

## Feasibility scoring

Gap = average competitor Domain Authority − Living Systems DA (35).

| Gap | Status | What it means |
|-----|--------|---------------|
| ≤ 5 | ✅ High Feasibility | Rankable with content quality alone |
| 6–15 | ⚠️ Moderate Feasibility | Needs local backlink building |
| > 15 | 🔴 Low Feasibility | High-authority incumbents — pivot to neighbourhood variant |
| — | ❓ Not Measured | No competitor DA was fetched — no verdict, no pivot |

Low-feasibility keywords get a neighbourhood pivot suggestion (e.g. "Couples Counselling" → "Couples Counselling Lonsdale"). DA results are cached in SQLite for 30 days — re-running feasibility within that window costs nothing.

---

## LLM models

The content brief uses two model calls:

| Pass | Default model | Purpose |
|------|-------------|---------|
| Main report | `report_llm.main_model` in `config.yml` | Full per-keyword analysis and recommendations |
| Advisory briefing | `report_llm.advisory_model` in `config.yml` | Executive framing |

You can override both in the GUI launcher or with `--llm-model` / `--advisory-model` CLI flags.

Both calls go to one provider: the entry named by `report_llm.provider` in
`config.yml`, looked up in the shared key file `~/.config/llm/keys.json` (via
the `../global-api-config` `llm_providers` module). Anthropic and
OpenAI-dialect providers work; Google models use Google's OpenAI-compatible
endpoint. No model ID is hardcoded in Python. If the provider fails, the step
fails; there is no fallback to another provider.

The GUI model dropdowns list that provider's **live model list** at startup,
filtered by `report_llm.model_include` / `model_exclude`. If the shared config
or the network is unavailable, they hold the two models named in `config.yml`.
A configured model that is no longer live is not offered, and the GUI defaults
to the first available model instead.

**Approximate LLM cost per run:** $0.08–$0.40 with Claude models, depending on
model and keyword count. Not measured for other providers.

---

## What's new in this version (v2)

This version adds deterministic pre-computed fields to every keyword profile, preventing the LLM from guessing at data the tool already knows:

| Field | Example value | Description |
|-------|--------------|-------------|
| `serp_intent.primary_intent` | `"informational"` | Intent verdict for the top-10 organic results. `null` when fewer than 5 URLs could be classified. `"mixed"` when no single intent clears the threshold. |
| `serp_intent.is_mixed` | `false` | `true` when `primary_intent == "mixed"`. |
| `serp_intent.confidence` | `"high"` | `high` (≥8 classified), `medium` (≥5), `low` (<5). Count-based, not ratio-based. |
| `serp_intent.intent_distribution` | `{"informational": 7, "transactional": 1}` | Integer counts per intent bucket among classified organic URLs. |
| `serp_intent.evidence.organic_url_count` | `10` | Top-10 organic URLs processed. |
| `serp_intent.mixed_components` | `["informational", "transactional"]` | Populated only when `is_mixed: true`. |
| `title_patterns.dominant_pattern` | `"how_to"` | Set when one pattern reaches `title_patterns.dominant_threshold` of the `title_patterns.top_n` titles read (`config.yml`; 4 of 10 by default). `null` otherwise. Never `"other"`. |
| `mixed_intent_strategy` | `"backdoor"` | When `is_mixed: true`: `compete_on_dominant`, `backdoor`, or `avoid`. `null` otherwise. |

**Validator changes:** contradicting `primary_intent`, `is_mixed`, or `title_patterns.dominant_pattern` is a HARD failure (no retry). Contradicting `mixed_intent_strategy` is a SOFT failure (one retry).

**Rule files:**
- `intent_mapping.yml` — maps `(content_type, entity_type, local_pack, domain_role)` → SERP intent. Edit this file to refine intent assignments without touching Python.
- `url_pattern_rules.yml` — URL-path fallback rules for pages the HTML enricher couldn't classify. Edit to improve classification rates.

See `docs/intent_mapping_rationale.md` for the rationale behind each mapping decision.

---

## What the LLM receives (pre-computed fields)

To keep the LLM honest and reduce hallucination, the tool pre-computes deterministic verdicts before sending anything to the model:

- **`serp_intent`** — primary intent (informational / commercial_investigation / transactional / navigational / local / uncategorised), whether the SERP is mixed-intent, and confidence level. Driven by `intent_mapping.yml`.
- **`title_patterns`** — shape analysis of the top organic titles (how_to, what_is, best_of, etc.). How many titles are read and how many must share a shape before `dominant_pattern` is set are `title_patterns.top_n` and `title_patterns.dominant_threshold` in `config.yml` (10 and 4 by default; a threshold above `top_n` can never be reached, so it is refused with a warning).
- **`mixed_intent_strategy`** — when the SERP is mixed-intent: `compete_on_dominant`, `backdoor`, or `avoid`. Driven by `client.preferred_intents` in `config.yml`.

The validator hard-fails if the LLM report contradicts `serp_intent.primary_intent`, `is_mixed` or `title_patterns.dominant_pattern`, and soft-fails (one retry) on `mixed_intent_strategy` or `entity_label` contradictions. (Until review chunk D6 this sentence listed `title_patterns` among the retryable failures; the code has always blocked it, and the paragraph above said so.) If validation fails after retry, a companion `.validation.md` file is written explaining the rejected claims.

---

## Competitor handoff (Tool 1 → Tool 2)

After every pipeline run, the tool writes:

```
SERP Reports/competitor_handoff_<topic>_<timestamp>.json
```

This is the input file for **serp-compete** (Tool 2), which audits the top competitor pages in depth. The file is validated against `handoff_schema.json` (draft-07) before being written — if validation fails, no file is written and the error is logged. The `audit_targets` block in `config.yml` controls how many URLs are included and which domains to exclude.

See `docs/handoff_contract.md` for the full field-by-field schema contract between Tool 1 and Tool 2.

---

## Backwards compatibility

Runs produced before the v2 upgrade (pre-2026-05-01) do not contain the `serp_intent`, `title_patterns`, or `mixed_intent_strategy` fields. All three fields are nullable on read — the content brief generator skips validation for any keyword profile where they are absent. Re-running `generate_content_brief.py` against a pre-v2 JSON is safe; the new report sections will simply be empty.

---

## Report Clarity & Decisiveness (RC Spec)

The market analysis markdown report now includes a comprehensive Executive Summary (Section 0) that ranks keywords by feasibility, intent alignment, and confidence. Key improvements:

**Section 0 — Executive Summary**
- **Best Opportunity Keyword** — Ranked by: (1) Domain Authority gap (High > Moderate > Low), (2) SERP intent alignment with client capabilities, (3) Confidence score
- **Keyword Action Table** — Every keyword receives one of 7 actions (the labels are editable in `report_writing_directives.yml` `keyword_actions`): ✅ Pursue, ⚠️ Pursue with effort, 📊 Unranked, 🔴 Pivot or skip, ❓ Intent unknown, ⛔ Mismatched intent, 🚫 Off-topic SERP (no verdict, and at least half the ranked results are outside this market — a job board, not a competitor)
- **Content Brief Priority** — Identifies which content brief to write first based on best opportunity keyword

**Section 2 — PAA (Questions)**
- Questions now ordered by frequency across keywords (most common first)
- Removed editorializing language ("frantically searching for")

**Section 4 — Strategic Patterns**
- Evidence blocks show competitor titles that contain pattern trigger words (up to 3 examples per pattern)
- Template labels distinguish editorial content from data-driven insights

**Section 5c — Feasibility**
- Always rendered; explains DA gaps or (when unavailable) provides credential instructions

**Section 5 — Entity Dominance**
- Interpretive sentence explains SERP entity type dominance based on configurable thresholds

**Section 6 — Volatility**
- Suppresses misleading "nan" values; explains when keyword set mismatch prevents comparison

**Content Brief Sequencing**
- Briefs are recommended in order of best opportunity keyword + ranking score (feasibility > intent > confidence)

See `report_clarity_spec.md` and `docs/spec_coverage.md` for full implementation details.

---

## Domain override review

After a pipeline run the GUI auto-opens a domain override checklist if candidates exist. You can also run it manually:

```bash
python3 generate_domain_override_candidates.py \
  --json "SERP Reports"/market_analysis_<topic>_<timestamp>.json \
  --overrides domain_overrides.yml \
  --out domain_override_candidates.md
```

After approving overrides, refresh the analysis without re-fetching:

```bash
python3 refresh_analysis_outputs.py \
  --json "SERP Reports"/market_analysis_<topic>_<timestamp>.json \
  --xlsx "SERP Reports"/market_analysis_<topic>_<timestamp>.xlsx
```

---

## A second client

The tool serves one client (Living Systems). Its config is data rather than
code, but running it for a second client would need, beyond its own copy of
`config.yml`, `domain_overrides.yml` and `client_profiles.yml`:

- **A client key in the database.** `serp_data.db` stores no client or topic,
  so a second client's runs would appear in the first one's trend tables
  (AI-visibility index, brand mentions, AIO exposure).
- **No Living Systems fallbacks.** A missing `analysis_report.client_domain`
  gives the brief `livingsystems.ca` and the Bowen framework text, and
  `ai_visibility.geo_context` names North Vancouver.
- **Bowen logic that can be switched off.** An empty `strategic_patterns.yml`
  raises, and a run with no pattern match still emits a Bowen record.

None of this is built; the 2026-11-14 review lists the details (M15-M17).

## Testing

```bash
source venv/bin/activate
pip install -r requirements-dev.txt   # once: adds pytest
python3 -m pytest test_*.py tests/ -q
```

Judge the run by the exit code. About 2,800 tests; 13 skip on a clean checkout
(they need the local `serp_data.db` or the sibling `serp-compete` checkout), and
CI fails if more than that skip. Set `SERP_NO_GUI_TESTS=1` to skip the tkinter
GUI tests, which take keyboard focus on macOS.

All tests run without API keys — external calls are mocked.

---

## Output file naming

Files are written to `SERP Reports/` and follow this convention:

```
market_analysis_<topic>_<YYYYMMDD_HHMM>.json
competitor_handoff_<topic>_<YYYYMMDD_HHMM>.json
content_opportunities_<topic>_<YYYYMMDD_HHMM>.md
advisory_briefing_<topic>_<YYYYMMDD_HHMM>.md
feasibility_<topic>_<YYYYMMDD_HHMM>.md
```

The `<topic>` slug comes from the keyword CSV filename. The GUI updates `config.yml` with the latest paths after each run so all downstream steps automatically find the right files.
