import copy
import os
import json
import yaml
import threading
from datetime import datetime
from abc import ABC, abstractmethod
from pathlib import Path

from yaml_io import save_yaml_preserving_comments
from config_tab_models import (
    TabFileState, RowModel, save_changed_tabs, merge_settings_edits,
    update_record, apply_rule_row, restore_hidden, positive_only_fields,
    EDITORIAL_SOURCE_FILES, parse_source, write_source, editorial_file_path,
    structural_errors_for_text, SECTION_VALUE,
)

try:
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog, scrolledtext, Text
    TKINTER_AVAILABLE = True
except ImportError:
    TKINTER_AVAILABLE = False
    # Provide dummy classes for testing without tkinter
    class tk:
        pass
    class ttk:
        class Frame:
            pass
    class messagebox:
        pass

from config_validators import (
    validate_intent_mapping,
    validate_strategic_patterns,
    validate_brief_pattern_routing,
    validate_intent_classifier_triggers,
    validate_config_yml,
    validate_domain_overrides,
    validate_classification_rules,
    validate_url_pattern_rules,
    VALID_INTENTS,
    VALID_CONTENT_TYPES,
    VALID_ENTITY_TYPES,
)


# Registry: file_path -> (validator_func, data_loader, data_dumper)
VALIDATORS_BY_FILE = {
    "intent_mapping.yml": validate_intent_mapping,
    "strategic_patterns.yml": validate_strategic_patterns,
    "brief_pattern_routing.yml": validate_brief_pattern_routing,
    "intent_classifier_triggers.yml": validate_intent_classifier_triggers,
    "config.yml": validate_config_yml,
    "domain_overrides.yml": validate_domain_overrides,
    "classification_rules.json": validate_classification_rules,
    "url_pattern_rules.yml": validate_url_pattern_rules,
}

# Help text registry
HELP_BY_FILE = {
    "intent_mapping.yml": (
        "INTENT MAPPING: Core decision engine for SERP search result classification.\n\n"
        "PURPOSE: Determines what the searcher actually wants (their 'intent') based on what they found in the SERP.\n\n"
        "WHY IT MATTERS: Search intent directly affects content strategy. A 'comparison shopping' user needs different content "
        "than someone seeking service booking. Wrong intent = wrong strategy.\n\n"
        "HOW IT WORKS: Rules evaluated top-to-bottom (first match wins). Each rule matches on 4 factors:\n"
        "  • Content Type: What kind of page is it? (service, guide, directory, news, etc.)\n"
        "  • Entity Type: Who runs it? (counselling provider, directory, nonprofit, legal firm, etc.)\n"
        "  • Local Pack: Is there a Google Local 3-pack in this SERP?\n"
        "  • Domain Role: Whose domain is it? (client, known competitor, or other)\n\n"
        "EXAMPLE: A guide page on a counselling provider's site + local pack present = 'informational' "
        "(the user is researching, not shopping). If no local pack = 'transactional' (the user is ready to book).\n\n"
        "EDIT THIS WHEN: A brief feels wrong because the searcher intent was misread."
    ),
    "strategic_patterns.yml": (
        "STRATEGIC PATTERNS: Bowen Family Systems therapeutic reframing patterns.\n\n"
        "PURPOSE: Each pattern maps a trigger (emotional or behavioral cue) to a therapeutic reframe.\n"
        "When content briefs detect these patterns in user search behavior, they can apply the reframe.\n\n"
        "STRUCTURE:\n"
        "  • Pattern_Name: Unique identifier (must match brief_pattern_routing.yml pattern_name)\n"
        "  • Triggers: 4+ keywords that signal this pattern is present\n"
        "  • Status_Quo_Message: Current unhelpful belief or behavior\n"
        "  • Bowen_Bridge_Reframe: Systems-focused reinterpretation\n"
        "  • Content_Angle: How content should address this pattern\n\n"
        "EXAMPLE:\n"
        "  Pattern: 'pursuer_distancer'\n"
        "  Triggers: ['pursue', 'withdraw', 'distance', 'avoid', 'chase']\n"
        "  Status_Quo: 'If I pursue more, they will eventually understand'\n"
        "  Reframe: 'Pursuit triggers protective distance; differentiation creates connection'\n"
        "  Angle: 'Content on creating space vs. pursuing; individual regulation'"
    ),
    "brief_pattern_routing.yml": (
        "BRIEF PATTERN ROUTING: Maps strategic patterns to content attributes.\n\n"
        "PURPOSE: Determines which Bowen patterns (from strategic_patterns.yml) to mention in briefs,\n"
        "and which People Also Ask themes and keywords associate with each pattern.\n\n"
        "STRUCTURE:\n"
        "  • pattern_name: Must exactly match Pattern_Name from strategic_patterns.yml\n"
        "  • paa_themes: Which People Also Ask question themes relate to this pattern\n"
        "  • paa_categories: How PAA questions in those themes should be categorized\n"
        "  • keyword_hints: Keywords suggesting this pattern is relevant to the search\n"
        "  • intent_slot_descriptions: Context descriptions for content brief slots\n\n"
        "EXAMPLE:\n"
        "  pattern_name: 'pursuer_distancer'\n"
        "  paa_themes: ['communication', 'relationships', 'marriage']\n"
        "  paa_categories: ['patterns', 'conflict', 'connection']\n"
        "  keyword_hints: ['pursue', 'withdraw', 'distance', 'chase']\n"
        "  intent_slot_descriptions: { context: 'Pursue-distance relational pattern' }\n\n"
        "EDIT WHEN: Adding new patterns or refining which PAA themes/keywords trigger each pattern."
    ),
    "intent_classifier_triggers.yml": (
        "INTENT CLASSIFIER TRIGGERS: Vocabularies for classifying People Also Ask questions.\n\n"
        "PURPOSE: Helps categorize PAA questions into Bowen vs. medical-model thinking patterns.\n"
        "Questions with 'external locus' triggers indicate blaming/externalizing.\n"
        "Questions with 'systemic' triggers indicate systems thinking.\n\n"
        "STRUCTURE:\n"
        "  medical_triggers:\n"
        "    multi_word: Multi-word phrases (e.g., 'when should I')\n"
        "    single_word: Single words (e.g., 'anxiety', 'depression')\n"
        "  systemic_triggers:\n"
        "    multi_word: Multi-word phrases (e.g., 'how can we', 'what patterns')\n"
        "    single_word: Single words (e.g., 'differentiation', 'triangulation')\n\n"
        "EXAMPLE:\n"
        "  medical: ['anxiety', 'depression', 'should I medicate', 'coping strategies']\n"
        "  systemic: ['patterns', 'pursue-distance', 'how can we', 'differentiation']\n\n"
        "EDIT WHEN: Improving classification of PAA questions or adding new trigger vocabularies."
    ),
    "config.yml": (
        "Operational settings for SerpAPI, file paths, thresholds, and enrichment options. "
        "Edit these to customize tool behavior (API keys, output folders, etc.)."
    ),
    "domain_overrides.yml": (
        "DOMAIN OVERRIDES: Manual corrections for misclassified domains.\n\n"
        "PURPOSE: When the tool auto-classifies a domain incorrectly, override it here without changing code.\n\n"
        "HOW IT WORKS:\n"
        "  Domain: example.com\n"
        "  Entity Type: What this domain actually is (e.g., 'counselling', 'directory', 'nonprofit')\n\n"
        "EXAMPLE:\n"
        "  psychologytoday.com → directory (even though individual pages may look like 'service' pages)\n"
        "  livewell.com → nonprofit (if classifier thought it was 'counselling')\n\n"
        "WHAT IS ENTITY TYPE?\n"
        "A category describing who runs the domain. Options: counselling, legal, directory, nonprofit, "
        "government, media, professional_association, education.\n\n"
        "USE THIS WHEN: The tool classifies a domain wrong and you see it affecting multiple keywords."
    ),
    "classification_rules.json": (
        "CLASSIFICATION RULES: Vocabulary and patterns for identifying content types and entity types.\n\n"
        "Entity Types: Valid categories (counselling, legal, directory, nonprofit, government, media, "
        "professional_association, education). Must match those used in intent_mapping.yml and domain_overrides.yml.\n\n"
        "Entity Type Descriptions: Human-readable labels (e.g., 'counselling' = 'Direct counselling or therapy service providers')."
    ),
    "url_pattern_rules.yml": (
        "URL pattern fallbacks for content classification. Used when other classification "
        "methods fail. Patterns are regex; they are evaluated top-to-bottom (first-match-wins)."
    ),
    # Review chunk Y15 — the ten editorial files that had no editor. Each is
    # edited as source, so the help text says what the file decides and what
    # changing it changes, which is what a reader of raw YAML needs.
    "feasibility_messages.yml": (
        "FEASIBILITY WORDING: every word the report uses about whether a keyword "
        "is winnable.\n\n"
        "HOLDS: the status labels and their icons; the per-keyword sentence "
        "explaining why a keyword has no verdict; the coverage phrase printed "
        "beside every mean (long form and table-cell form); and how a Client DA "
        "cell states where its figure came from.\n\n"
        "WHY IT MATTERS: this is the ONLY home for these words. Four Python "
        "copies of the status map are how one unmeasured state came to carry two "
        "different labels — 'No DA Data' and 'Not Measured' — in different "
        "outputs.\n\n"
        "NOT HERE: the minimum DA for a verdict is a threshold, not wording. It "
        "is config.yml technical.min_da_for_verdict."
    ),
    "page_plan_rules.yml": (
        "PAGE PLAN: what the page plan report decides by, and its wording.\n\n"
        "HOLDS: how many shared results make two searches one topic, the places "
        "you serve, words that mean the same, general pages, searches to leave "
        "out, questions the report puts to you, and the SerpAPI limits.\n\n"
        "WHY IT MATTERS: the grouping number decides how many pages you are told "
        "to write. Section 1 of the market report uses the same grouping."
    ),
    "gsc_messages.yml": (
        "SEARCH CONSOLE WORDING: the words for each of the three outcomes of a "
        "Search Console fetch — measured, measured-and-absent (GSC answered, and "
        "the answer was nothing), and not-reached (the fetch never happened).\n\n"
        "EACH STATE HAS: a label, a table-cell form, a coverage phrase, and the "
        "report and log lines.\n\n"
        "WHY IT MATTERS: 'GSC answered nothing' and 'the fetch never reached "
        "this' are two different facts, and they shared one label while the "
        "wording was Python literals in three places. Keep them distinguishable."
    ),
    "ai_visibility_messages.yml": (
        "AI VISIBILITY WORDING: the words for every 'not measured' state in the "
        "AI-visibility family.\n\n"
        "HOLDS: per engine, a label / cell / coverage phrase for each of "
        "answered, failed, not-measured and not-comparable, plus the report "
        "lines; per sentiment brand, a classification that failed, a call budget "
        "that ran out before the answer was classified, and a brand no answer "
        "portrayed; and the structure sub-score's two 'n/a' reasons.\n\n"
        "WHY IT MATTERS: an engine that was never asked, one whose every call "
        "failed, and two engines that cited nothing are three facts and none of "
        "them is a zero. Do not collapse them into one phrase."
    ),
    "serp_vocab.yml": (
        "SERP VOCABULARY: the word lists the SERP audit matches on, and the "
        "sentences it prints about what it could not do.\n\n"
        "HOLDS: stop words; People Also Ask category triggers; service tokens; "
        "AI-alternative and situational probe query templates (keyed by persona, "
        "with an optional {service} placeholder); E-E-A-T credential tokens and "
        "review markers; fetch_status — the words a row's Fetch_Status can carry, "
        "plus the 'N of M pages blocked' line; and db_cleanup, the words for a "
        "failed database cleanup step.\n\n"
        "WHY IT MATTERS: 'every attempt failed at the network layer' and 'no "
        "request could be made at all' are two facts, not one. Tool 2 has no "
        "vocabulary file, so its copy of the cleanup sentence is a Python "
        "constant and the two must be changed together."
    ),
    "glossary.yml": (
        "GLOSSARY: a plain-English definition for every term of art the market "
        "report uses — SERP, PAA, AIO, DA gap, extraction play, commodity "
        "score.\n\n"
        "HOW IT IS USED: the report renders a Glossary section containing only "
        "the terms that run actually used. A standing test fails the build when a "
        "guarded term appears in a report with no entry here, so adding a term of "
        "art to the report means adding it here.\n\n"
        "ALSO HOLDS: 'columns' — plain-English meanings for the .xlsx headers, "
        "written to the workbook's Glossary sheet — and 'sheet_guidance', the "
        "workbook Help text.\n\n"
        "NOTE: workbook headers are never renamed; the field vocabulary is a "
        "contract that validate_xlsx_vs_json.py checks."
    ),
    "play_routing.yml": (
        "RECOMMENDED PLAYS: the decision table that turns a keyword's measured "
        "signals into one of five plays — rank, extraction, reformat, local pivot, "
        "deprioritise.\n\n"
        "HOW IT WORKS: ordered rules, first match wins, top of file is highest "
        "priority. Each play also carries its label and its strategy text, plus "
        "the variant used when no Domain Authority was measured.\n\n"
        "ALSO HOLDS: validation.da_gap_claim_phrases — the phrases the brief "
        "validator HARD-fails on when the model restates a DA-gap direction for a "
        "keyword whose DA was never measured.\n\n"
        "EDIT WHEN: the play a keyword gets does not match what you would advise."
    ),
    "engine_profiles.yml": (
        "ENGINE PROFILES: per-engine source bias and the 'what to change here' "
        "advice, for ChatGPT (openai), Perplexity, Gemini and Claude.\n\n"
        "HOLDS: each engine's retrieval backend, its source-bias phrases, an "
        "indicative and dated average citation count, its reach and referral-click "
        "tiers, and the editorial list of recommended content moves that the "
        "report joins into per-engine advice.\n\n"
        "WHY IT MATTERS: this is the ONLY place engine advice lives — none is "
        "hardcoded in Python.\n\n"
        "CONFIDENCE CAVEAT (binding): the directional findings are high "
        "confidence; the numbers are indicative and shift over time. Re-measure "
        "rather than trusting a figure's age."
    ),
    "report_writing_directives.yml": (
        "REPORT DIRECTIVES: the 'When you write:' line rendered under each "
        "analytical section of the market report.\n\n"
        "ALSO HOLDS: the page_types labels used by the What To Write content "
        "plan; the mixed-intent strategy descriptions and their worked examples; "
        "the section-5 examples; and unwritable_content_types — classifier "
        "buckets such as 'other' and 'N/A' that must never be named to a reader "
        "as a format to write.\n\n"
        "DEGRADES SAFELY: a missing or malformed file means no directives, never "
        "an aborted report."
    ),
    "brief_validation_rules.yml": (
        "BRIEF VALIDATION: what the validator checks the brief's numbers "
        "against before the brief is written.\n\n"
        "HOLDS: numeric_claims — per field (client rank, total results, volume, "
        "average SERP DA, gap) the words of the issue message, the tolerance, and "
        "the one-capture-group regexes that find the claim in the prose — plus "
        "market_size_phrases, the market-size wording that requires a measured "
        "monthly volume for that keyword, inside that keyword's own section.\n\n"
        "WHY IT MATTERS: client rank and average SERP DA appeared nowhere in the "
        "validator, so a figure the model restated wrongly was written out as "
        "fact."
    ),
    "schema_recommendations.yml": (
        "SCHEMA RECOMMENDATIONS: the schema.org markup the content brief "
        "recommends, per page type and context.\n\n"
        "EDIT WHEN: the markup advice a brief gives is wrong for this client's "
        "site, or a new page type needs its own recommendation."
    ),
}


HELP_BY_FIELD = {
    "intent_mapping.rules[].intent": (
        "Primary intent category. Options:\n"
        "  - informational: User seeking information (how-to, definitions, research)\n"
        "  - commercial_investigation: Evaluating products/services before purchase\n"
        "  - transactional: Ready to buy/take action\n"
        "  - navigational: Looking for specific website/brand\n"
        "  - local: Geographic/local business search\n"
        "  - uncategorised: Unclassifiable by other rules"
    ),
    "intent_mapping.rules[].match.content_type": (
        "SERP content type to match. Must be one of: "
        + ", ".join(sorted(VALID_CONTENT_TYPES))
    ),
    "intent_mapping.rules[].match.entity_type": (
        "Entity type to match. Must be one of: "
        + ", ".join(sorted(VALID_ENTITY_TYPES)) + ", or 'any' (wildcard)"
    ),
    "strategic_patterns.yml[].Pattern_Name": (
        "Unique pattern identifier. Must match a pattern_name in brief_pattern_routing.yml exactly."
    ),
    "brief_pattern_routing.yml[].pattern_name": (
        "Must match a Pattern_Name from strategic_patterns.yml. Determines which PAA questions and keywords "
        "associate with each content brief."
    ),
    "domain_overrides.yml[].entity_type": (
        "Force a specific entity type for this domain. Must be one of: "
        + ", ".join(sorted(VALID_ENTITY_TYPES))
    ),
    # Config.yml field help
    "config.yml.serp_provider": "Who answers the search calls: 'serpapi' or 'dataforseo'.",
    "config.yml.dataforseo_serp.location_name": "Must be the same text as serpapi.location; the run stops when they differ.",
    "config.yml.dataforseo_serp.location_code": "DataForSEO's code for that place (1001931 is the City of North Vancouver).",
    "config.yml.dataforseo_serp.depth": "Google results per keyword. Each 10 above the first 10 costs more.",
    "config.yml.dataforseo_serp.timeout_seconds": "Seconds to wait for one DataForSEO search or link look-up.",
    "config.yml.serpapi.engine": "Search engine to use. 'google' for web search, 'google_maps' for maps.",
    "config.yml.serpapi.gl": "Geographic location code (e.g., 'ca' for Canada, 'us' for USA).",
    "config.yml.serpapi.location": "The market Google is asked about. Must name the same city as feasibility.non_profit_location, or the run measures one city and scores another. Use SerpAPI's own name for the place: https://serpapi.com/locations.json?q=<city>",
    "config.yml.feasibility.non_profit_location": "The market the feasibility verdicts and neighbourhood pivots assume. Must name the same city as serpapi.location.",
    "config.yml.serpapi.hl": "Language code (e.g., 'en' for English, 'fr' for French).",
    "config.yml.serpapi.num": "Number of results per SERP page (max 100). Higher = slower but more comprehensive.",
    "config.yml.serpapi.google_max_pages": "How many pages of Google results to fetch.",
    "config.yml.serpapi.google_max_results": "Total maximum Google results to collect (roughly pages × num).",
    "config.yml.serpapi.retry_max_attempts": "Total tries for one SerpAPI call, not extra ones: 3 means two retries and 1 means no retry at all. One more than http_retry.attempts on purpose — a SERP fetch is paid, single-vendor, and the run cannot continue without it.",
    "config.yml.serpapi.retry_backoff_seconds": "Delay (seconds) before the first SerpAPI retry; it doubles with each further attempt, plus a little jitter. Zero or less would make every transient failure terminal, so it is refused and the default used.",
    # The other half of the same policy. It had no help text at all while
    # SerpAPI's two keys did, so the GUI showed one of the tool's two retry
    # budgets and not the other (review chunk Y7). The wording states total
    # tries and the shape of the growth, because the first draft said "how
    # many times to retry" of a total and "doubles" of a linear backoff — help
    # text that would have walked an operator into no retry at all on the paid
    # fetch (P1, cold review of the same chunk).
    "config.yml.http_retry.attempts": "Total tries for one call to any non-SerpAPI host (DataForSEO, Moz, Search Console, the AI-engine probes, the page fetch), not extra ones: 2 means one retry and 1 means no retry at all.",
    "config.yml.http_retry.backoff_seconds": "Delay (seconds) before the first retry of a non-SerpAPI call; it grows linearly with the attempt number (1x, 2x, 3x), and does not double. Zero or less would make every transient failure terminal, so it is refused and the default used.",
    "config.yml.http_retry.max_retry_after_seconds": "Cap on how long the tool will honour a server's own Retry-After header, so a host asking for an hour cannot stall the run.",
    # The other two timeout classes, each in the section that owns the work.
    # The derived guard in tests/test_y7_one_retry_budget.py found these two
    # missing once it read the paths off `http_retry.TIMEOUT_SOURCES` instead
    # of a hand-written list (cold review of chunk Y7).
    "config.yml.enrichment.timeout_seconds": "How long to wait for one ranked competitor page to answer. Shorter than the API wait because every row of the top 10 is fetched; a page that does not answer is recorded as not read, never as empty.",
    "config.yml.ai_visibility.timeout_seconds": "How long to wait for one AI-engine answer. Much longer than the API wait because these models search the web before answering; an engine that does not answer is recorded as not measured, never as a zero.",
    "config.yml.serpapi.timeout_seconds": "How long to wait for one SerpAPI search to answer before it counts as a failure. The default of 60 is twice the slowest of 296 real calls measured on 2026-11-14.",
    "config.yml.report_llm.timeout_seconds": "How long to wait for one content-brief answer from the report LLM. Longer than the other waits on purpose: the model reads the whole keyword profile before it writes.",
    "config.yml.report_llm.main_max_tokens": "The most tokens the main brief answer may use. Too low truncates the brief mid-section; the validator then reports a brief that does not match its own data.",
    "config.yml.report_llm.advisory_max_tokens": "The most tokens one advisory answer may use. Smaller than the main limit because an advisory is a paragraph, not a brief.",
    "config.yml.database.path": "Where the run history database file lives. A plain name like serp_data.db means a file in this tool's own folder, wherever you start the tool from — leave it alone unless you keep the history somewhere else, in which case give the full path. Pointing this at a file that does not exist yet creates an empty history: the reports that compare a run against earlier ones will have nothing to compare.",
    "config.yml.database.lock_timeout_seconds": "How long a write waits for another writer's database lock before it fails with 'database is locked'. Raise it if a run reports that error; a run started while another is still writing is the usual cause. Capped at 300 seconds, because a longer wait freezes this window rather than reporting anything.",
    "config.yml.http_retry.timeout_seconds": "How long to wait for one API call to answer. The two other waits live beside the work they belong to: enrichment.timeout_seconds for one ranked competitor page, ai_visibility.timeout_seconds for one engine answer.",
    "config.yml.serpapi.no_cache": "Set to true to bypass SerpAPI cache and always fetch fresh results.",
    "config.yml.files.input_csv": "CSV file with keywords to research (relative or absolute path).",
    "config.yml.files.output_folder": "Where to save analysis results (xlsx, json, md files).",
    "config.yml.enrichment.enabled": "Whether to fetch extra data (domain age, enrichment details). Slows down analysis but more complete.",
    "config.yml.enrichment.max_urls_per_keyword": "How many URLs per keyword to analyze for enrichment (higher = more thorough).",
    "config.yml.app.append_location_to_query": "Add the location to each keyword's search text. Leave off: the location setting already makes the search local, and adding the place name makes Google answer a different search (results about local services rather than the topic).",
    "config.yml.app.always_fetch_maps": "Fetch Google Maps results for every keyword, not only when Google shows a local pack. Costs one extra search per keyword.",
    "config.yml.app.balanced_mode": "Use balanced approach: medium thoroughness, medium speed.",
    "config.yml.serp_intent.thresholds.primary_share": "Confidence threshold for primary intent (0.0-1.0). Higher = only certain results marked as primary.",
    "config.yml.serp_intent.thresholds.confidence_high": "Share of the classified results the leading intent must hold for the verdict's certainty to read 'high' (0.0-1.0). Not the same as classification coverage, which counts how many results could be classified at all.",
    "config.yml.serp_intent.thresholds.confidence_medium": "Share of the classified results the leading intent must hold for the certainty to read 'medium' (0.0-1.0); below this it reads 'low'.",
    "config.yml.client.preferred_intents": "Only report on these intent types (leave empty for all). Example: ['informational', 'local']",
    "config.yml.feasibility.client_da": "Your domain authority (estimated). Used to assess feasibility vs. competitors.",
    "config.yml.feasibility.enabled": "Whether to calculate Domain Authority feasibility scores.",
    "config.yml.feasibility.pivot_serp_fetch": "When feasibility is low, fetch more SERPs to find better opportunities.",
}


class ListEditor(ttk.Frame):
    """A list of text entries edited one row at a time.

    Purpose: let a non-developer add, change, remove and reorder list entries
             without typing YAML.
    Spec:    gui_list_editing_spec_v1.md#GL.1, #GL.2
    Tests:   tests/test_gui_list_editing.py::test_gl1_list_editor_operations,
             tests/test_gui_list_editing.py::test_gl2_list_editor_refuses_blank_and_duplicate

    Each entry carries a tag the caller supplies (the keyword editor uses the
    source row index, so a renamed keyword keeps its row's other columns). An
    added entry's tag is None. The action methods return an error sentence,
    or None when they changed the list; the buttons show that sentence.
    """

    def __init__(self, parent, items, tags=None, height=8, on_change=None):
        # State before super().__init__ (TestTabInitializationOrder).
        self._entries = list(zip(items, tags if tags is not None else [None] * len(items)))
        self._on_change = on_change
        super().__init__(parent)
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.listbox = tk.Listbox(body, height=height, exportselection=False)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scroll.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.listbox.bind("<<ListboxSelect>>", self._fill_entry)

        controls = ttk.Frame(self)
        controls.pack(fill="x", pady=(4, 0))
        self.entry_var = tk.StringVar(value="")
        entry = ttk.Entry(controls, textvariable=self.entry_var, width=30)
        entry.pack(side="left", fill="x", expand=True)
        entry.bind("<Return>", lambda _e: self._run(self.add))
        for label, action in (("Add", self.add), ("Replace", self.replace),
                              ("Remove", self.remove),
                              ("Move up", lambda: self.move(-1)),
                              ("Move down", lambda: self.move(1))):
            ttk.Button(controls, text=label,
                       command=lambda a=action: self._run(a)).pack(side="left", padx=(4, 0))
        self._redraw()

    def set_items(self, items, tags=None):
        """Replace every entry (used when the file is reloaded)."""
        self._entries = list(zip(items, tags if tags is not None else [None] * len(items)))
        self._redraw()

    # --- reading ---------------------------------------------------------
    def get(self):
        """The entries' text, in the shown order."""
        return [text for text, _tag in self._entries]

    def get_entries(self):
        """``[(text, tag), ...]`` in the shown order."""
        return list(self._entries)

    def selected_index(self):
        sel = self.listbox.curselection()
        return sel[0] if sel else None

    # --- actions ---------------------------------------------------------
    def add(self):
        text = self.entry_var.get().strip()
        problem = self._check(text, skip=None)
        if problem:
            return problem
        self._entries.append((text, None))
        self._changed(len(self._entries) - 1)
        self.entry_var.set("")
        return None

    def replace(self):
        index = self.selected_index()
        if index is None:
            return "Select an entry to replace first."
        text = self.entry_var.get().strip()
        problem = self._check(text, skip=index)
        if problem:
            return problem
        self._entries[index] = (text, self._entries[index][1])
        self._changed(index)
        return None

    def remove(self):
        index = self.selected_index()
        if index is None:
            return "Select an entry to remove first."
        del self._entries[index]
        self._changed(min(index, len(self._entries) - 1))
        return None

    def move(self, delta):
        index = self.selected_index()
        if index is None:
            return "Select an entry to move first."
        target = index + delta
        if not 0 <= target < len(self._entries):
            return None
        entries = self._entries
        entries[index], entries[target] = entries[target], entries[index]
        self._changed(target)
        return None

    # --- internals -------------------------------------------------------
    def _check(self, text, skip):
        if not text:
            return "An entry cannot be blank."
        for i, (existing, _tag) in enumerate(self._entries):
            if i != skip and existing.lower() == text.lower():
                return f"'{text}' is already in the list."
        return None

    def _run(self, action):
        problem = action()
        if problem:
            messagebox.showwarning("List", problem, parent=self)

    def _fill_entry(self, _event=None):
        index = self.selected_index()
        if index is not None:
            self.entry_var.set(self._entries[index][0])

    def _changed(self, select):
        self._redraw(select)
        if self._on_change:
            self._on_change()

    def _redraw(self, select=None):
        self.listbox.delete(0, tk.END)
        for text, _tag in self._entries:
            self.listbox.insert(tk.END, text)
        if select is not None and 0 <= select < len(self._entries):
            self.listbox.selection_set(select)
            self.listbox.see(select)


def _is_text_list(value):
    """A list the ListEditor can edit: every item is a string (empty counts)."""
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


class BaseConfigTab(TabFileState, ttk.Frame):
    """Abstract base class for all configuration tabs.

    Loading, change detection and saving live in TabFileState (no tkinter),
    which refuses to write a file that failed to load or changed on disk.
    """

    def __init__(self, parent, file_name: str, file_type: str,
                 directory: str = None):
        """
        Args:
            parent: Parent widget
            file_name: Name of config file (e.g., 'intent_mapping.yml')
            file_type: 'yaml' or 'json'
            directory: where the file lives. The repo's own directory by
                default, NOT the current one — see
                `config_tab_models.EDITORIAL_DIR` for what the cwd cost.
                Passed only by tests.
        """
        super().__init__(parent)
        self.file_name = file_name
        self.file_type = file_type
        self.file_path = editorial_file_path(file_name, directory)
        self.current_data = None
        self.edited_data = None
        self.load_current_data()
        # The banner is packed BEFORE the tab's own body: `render_ui` packs a
        # frame with `expand=True`, and a bottom-packed label added after it
        # was squeezed to one pixel — `winfo_ismapped()` returned 0, so the
        # one thing saying the file could not be read was invisible (the cold
        # review of chunk Y15, finding 1).
        self._show_load_error()
        self.render_ui()

    def _load_error_message(self) -> str:
        """What the banner says. A tab that can save a repair overrides it."""
        return (f"{self.file_name} could not be read: {self.load_error}\n"
                "This tab will not be saved. Fix the file, then use Discard "
                "Changes.")

    def _show_load_error(self):
        """Put a visible banner on a tab whose file could not be read."""
        if not self.load_error or not TKINTER_AVAILABLE:
            return
        ttk.Label(
            self, text=self._load_error_message(),
            foreground="red", wraplength=700, justify="left",
        ).pack(side="bottom", anchor="w", padx=10, pady=5)

    def render_ui(self):
        """Render tab UI. Must be implemented by subclasses."""
        # Default: show placeholder
        placeholder = ttk.Label(
            self,
            text=f"Tab UI for {self.file_name}\n(Placeholder for Phase 1)",
            foreground="gray"
        )
        placeholder.pack(padx=20, pady=20)

    def get_edited_data(self):
        """Extract current form values into a data structure."""
        return self.current_data

    def validate(self):
        """Validate file-specific constraints. Return (is_valid, errors, warnings)."""
        validator = VALIDATORS_BY_FILE.get(self.file_name)
        if not validator:
            return (True, [], [])

        data = self.get_edited_data()
        is_valid, errors, warnings = validator(data)
        return (is_valid, errors, warnings)

    def revert_to_disk(self):
        """Reload from disk, discard unsaved changes."""
        if TKINTER_AVAILABLE:
            for child in list(self.winfo_children()):
                child.destroy()
        self.load_current_data()
        self._show_load_error()
        self.render_ui()


class DomainOverridesTab(BaseConfigTab):
    """Tab for domain_overrides.yml with full CRUD operations."""

    def __init__(self, parent):
        self.tree = None
        self.entity_type_var = None
        super().__init__(parent, "domain_overrides.yml", "yaml")

    def render_ui(self):
        """Render domain overrides editor with treeview and buttons."""
        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, padx=10, pady=10)

        # Header
        ttk.Label(
            frame,
            text="Domain Overrides Configuration",
            font=("Helvetica", 12, "bold")
        ).pack(anchor="w", pady=(0, 5))

        help_text = HELP_BY_FILE.get("domain_overrides.yml", "")
        ttk.Label(frame, text=help_text, wraplength=600, justify="left").pack(anchor="w", pady=(0, 10))

        # Treeview with columns
        tree_frame = ttk.Frame(frame)
        tree_frame.pack(fill="both", expand=True, pady=(0, 10))

        columns = ("domain", "entity_type")
        self.tree = ttk.Treeview(tree_frame, columns=columns, show="headings", height=12)
        self.tree.heading("domain", text="Domain")
        self.tree.heading("entity_type", text="Entity Type")
        self.tree.column("domain", width=300)
        self.tree.column("entity_type", width=200)

        scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscroll=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # Load data into treeview
        self._load_treeview_data()

        # Buttons
        button_frame = ttk.Frame(frame)
        button_frame.pack(fill="x", pady=(0, 10))

        ttk.Button(button_frame, text="+ Add", command=self._add_row).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="Delete", command=self._delete_row).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="Edit", command=self._edit_row).pack(side="left")

    def _load_treeview_data(self):
        """Populate treeview with current data from domain_overrides.yml."""
        # Clear existing
        for item in self.tree.get_children():
            self.tree.delete(item)

        # Load from current_data (dict of domain -> entity_type)
        if isinstance(self.current_data, dict):
            for domain, entity_type in sorted(self.current_data.items()):
                self.tree.insert("", "end", values=(domain, entity_type))

    def _add_row(self):
        """Add a new domain override row."""
        if not TKINTER_AVAILABLE:
            return

        dialog = tk.Toplevel(self)
        dialog.title("Add Domain Override")
        dialog.geometry("400x150")
        dialog.transient(self.master)

        ttk.Label(dialog, text="Domain:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
        domain_entry = ttk.Entry(dialog, width=30)
        domain_entry.grid(row=0, column=1, padx=10, pady=10)

        ttk.Label(dialog, text="Entity Type:").grid(row=1, column=0, padx=10, pady=10, sticky="w")
        entity_type_combo = ttk.Combobox(
            dialog, values=sorted(VALID_ENTITY_TYPES), width=27
        )
        entity_type_combo.grid(row=1, column=1, padx=10, pady=10)

        def save():
            domain = domain_entry.get().strip()
            entity_type = entity_type_combo.get().strip()

            if not domain or not entity_type:
                messagebox.showwarning("Incomplete", "Both domain and entity type required")
                return

            self.tree.insert("", "end", values=(domain, entity_type))
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=2, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=2, column=1, padx=10, pady=10, sticky="e")

    def _delete_row(self):
        """Delete selected row."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a domain to delete")
            return

        for item in selected:
            self.tree.delete(item)

    def _edit_row(self):
        """Edit selected row."""
        if not TKINTER_AVAILABLE:
            return

        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a domain to edit")
            return

        item = selected[0]
        domain, entity_type = self.tree.item(item)["values"]

        dialog = tk.Toplevel(self)
        dialog.title(f"Edit: {domain}")
        dialog.geometry("400x150")
        dialog.transient(self.master)

        ttk.Label(dialog, text="Domain:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
        domain_entry = ttk.Entry(dialog, width=30)
        domain_entry.insert(0, domain)
        domain_entry.grid(row=0, column=1, padx=10, pady=10)

        ttk.Label(dialog, text="Entity Type:").grid(row=1, column=0, padx=10, pady=10, sticky="w")
        entity_type_combo = ttk.Combobox(
            dialog, values=sorted(VALID_ENTITY_TYPES), width=27
        )
        entity_type_combo.set(entity_type)
        entity_type_combo.grid(row=1, column=1, padx=10, pady=10)

        def save():
            new_domain = domain_entry.get().strip()
            new_entity_type = entity_type_combo.get().strip()

            if not new_domain or not new_entity_type:
                messagebox.showwarning("Incomplete", "Both domain and entity type required")
                return

            self.tree.item(item, values=(new_domain, new_entity_type))
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=2, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=2, column=1, padx=10, pady=10, sticky="e")

    def get_edited_data(self):
        """Extract treeview data back into dict format."""
        data = {}
        for item in self.tree.get_children():
            domain, entity_type = self.tree.item(item)["values"]
            data[domain] = entity_type
        return data


class ClassificationRulesTab(BaseConfigTab):
    """Tab for classification_rules.json with entity types and descriptions management."""

    def __init__(self, parent):
        self.entity_types_tree = None
        self.descriptions_tree = None
        super().__init__(parent, "classification_rules.json", "json")

    def render_ui(self):
        """Render classification rules editor with two sections: entity types and descriptions."""
        main_frame = ttk.Frame(self)
        main_frame.pack(fill="both", expand=True, padx=10, pady=10)

        # Header
        ttk.Label(
            main_frame,
            text="Classification Rules Configuration",
            font=("Helvetica", 12, "bold")
        ).pack(anchor="w", pady=(0, 5))

        help_text = HELP_BY_FILE.get("classification_rules.json", "")
        ttk.Label(main_frame, text=help_text, wraplength=600, justify="left").pack(anchor="w", pady=(0, 15))

        # Section 1: Entity Types
        entity_frame = ttk.LabelFrame(main_frame, text="Valid Entity Types", padding=10)
        entity_frame.pack(fill="both", expand=True, pady=(0, 15))

        ttk.Label(entity_frame, text="List of valid entity type values:", foreground="gray").pack(anchor="w", pady=(0, 5))

        tree_frame = ttk.Frame(entity_frame)
        tree_frame.pack(fill="both", expand=True, pady=(0, 10))

        self.entity_types_tree = ttk.Treeview(tree_frame, columns=("type",), show="headings", height=6)
        self.entity_types_tree.heading("type", text="Entity Type")
        self.entity_types_tree.column("type", width=300)

        scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=self.entity_types_tree.yview)
        self.entity_types_tree.configure(yscroll=scrollbar.set)
        self.entity_types_tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # Load entity types
        self._load_entity_types()

        # Entity types buttons
        entity_btn_frame = ttk.Frame(entity_frame)
        entity_btn_frame.pack(fill="x")

        ttk.Button(entity_btn_frame, text="+ Add Type", command=self._add_entity_type).pack(side="left", padx=(0, 5))
        ttk.Button(entity_btn_frame, text="Delete Type", command=self._delete_entity_type).pack(side="left")

        # Section 2: Entity Type Descriptions
        desc_frame = ttk.LabelFrame(main_frame, text="Entity Type Descriptions", padding=10)
        desc_frame.pack(fill="both", expand=True)

        ttk.Label(desc_frame, text="Descriptions for each entity type:", foreground="gray").pack(anchor="w", pady=(0, 5))
        ttk.Label(desc_frame, text="(Double-click a row to edit, or select and click 'Edit' button)", foreground="blue", font=("Helvetica", 9)).pack(anchor="w", pady=(0, 5))

        tree_frame2 = ttk.Frame(desc_frame)
        tree_frame2.pack(fill="both", expand=True, pady=(0, 10))

        self.descriptions_tree = ttk.Treeview(tree_frame2, columns=("type", "description"), show="headings", height=6)
        self.descriptions_tree.heading("type", text="Entity Type")
        self.descriptions_tree.heading("description", text="Description")
        self.descriptions_tree.column("type", width=200)
        self.descriptions_tree.column("description", width=400)

        scrollbar2 = ttk.Scrollbar(tree_frame2, orient="vertical", command=self.descriptions_tree.yview)
        self.descriptions_tree.configure(yscroll=scrollbar2.set)
        self.descriptions_tree.pack(side="left", fill="both", expand=True)
        scrollbar2.pack(side="right", fill="y")

        # Load descriptions
        self._load_descriptions()

        # Add double-click to edit functionality
        self.descriptions_tree.bind("<Double-1>", lambda e: self._edit_description())

        # Description buttons
        desc_btn_frame = ttk.Frame(desc_frame)
        desc_btn_frame.pack(fill="x")

        ttk.Button(desc_btn_frame, text="+ Add", command=self._add_description).pack(side="left", padx=(0, 5))
        ttk.Button(desc_btn_frame, text="Edit", command=self._edit_description).pack(side="left", padx=(0, 5))
        ttk.Button(desc_btn_frame, text="Delete", command=self._delete_description).pack(side="left")

    def _load_entity_types(self):
        """Populate entity types treeview with current data."""
        # Clear existing
        for item in self.entity_types_tree.get_children():
            self.entity_types_tree.delete(item)

        # Load from current_data
        if isinstance(self.current_data, dict) and "entity_types" in self.current_data:
            for entity_type in sorted(self.current_data["entity_types"]):
                self.entity_types_tree.insert("", "end", values=(entity_type,))

    def _load_descriptions(self):
        """Populate descriptions treeview with current data."""
        # Clear existing
        for item in self.descriptions_tree.get_children():
            self.descriptions_tree.delete(item)

        # Load from current_data
        if isinstance(self.current_data, dict) and "entity_type_descriptions" in self.current_data:
            descriptions = self.current_data["entity_type_descriptions"]
            for entity_type in sorted(descriptions.keys()):
                description = descriptions[entity_type]
                self.descriptions_tree.insert("", "end", values=(entity_type, description))

    def _add_entity_type(self):
        """Add a new entity type."""
        if not TKINTER_AVAILABLE:
            return

        dialog = tk.Toplevel(self)
        dialog.title("Add Entity Type")
        dialog.geometry("350x120")
        dialog.transient(self.master)

        ttk.Label(dialog, text="Entity Type:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
        type_entry = ttk.Entry(dialog, width=25)
        type_entry.grid(row=0, column=1, padx=10, pady=10)

        def save():
            entity_type = type_entry.get().strip()

            if not entity_type:
                messagebox.showwarning("Incomplete", "Entity type name required")
                return

            self.entity_types_tree.insert("", "end", values=(entity_type,))
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=1, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=1, column=1, padx=10, pady=10, sticky="e")

    def _delete_entity_type(self):
        """Delete selected entity type."""
        selected = self.entity_types_tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select an entity type to delete")
            return

        for item in selected:
            self.entity_types_tree.delete(item)

    def _add_description(self):
        """Add a new entity type description."""
        if not TKINTER_AVAILABLE:
            return

        dialog = tk.Toplevel(self)
        dialog.title("Add Description")
        dialog.geometry("450x180")
        dialog.transient(self.master)

        ttk.Label(dialog, text="Entity Type:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
        type_combo = ttk.Combobox(dialog, width=25)
        type_combo.grid(row=0, column=1, padx=10, pady=10)

        # Populate with current entity types
        entity_types = [self.entity_types_tree.item(i)["values"][0] for i in self.entity_types_tree.get_children()]
        type_combo["values"] = sorted(entity_types)

        ttk.Label(dialog, text="Description:").grid(row=1, column=0, padx=10, pady=10, sticky="nw")
        desc_text = Text(dialog, width=30, height=4)
        desc_text.grid(row=1, column=1, padx=10, pady=10)

        def save():
            entity_type = type_combo.get().strip()
            description = desc_text.get("1.0", "end").strip()

            if not entity_type or not description:
                messagebox.showwarning("Incomplete", "Both entity type and description required")
                return

            self.descriptions_tree.insert("", "end", values=(entity_type, description))
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=2, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=2, column=1, padx=10, pady=10, sticky="e")

    def _edit_description(self):
        """Edit selected description."""
        if not TKINTER_AVAILABLE:
            return

        selected = self.descriptions_tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a description to edit")
            return

        item = selected[0]
        entity_type, description = self.descriptions_tree.item(item)["values"]

        dialog = tk.Toplevel(self)
        dialog.title(f"Edit: {entity_type}")
        dialog.geometry("450x180")
        dialog.transient(self.master)

        ttk.Label(dialog, text="Entity Type:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
        type_combo = ttk.Combobox(dialog, width=25)
        type_combo.grid(row=0, column=1, padx=10, pady=10)

        # Populate with current entity types
        entity_types = [self.entity_types_tree.item(i)["values"][0] for i in self.entity_types_tree.get_children()]
        type_combo["values"] = sorted(entity_types)
        type_combo.set(entity_type)

        ttk.Label(dialog, text="Description:").grid(row=1, column=0, padx=10, pady=10, sticky="nw")
        desc_text = Text(dialog, width=30, height=4)
        desc_text.insert("1.0", description)
        desc_text.grid(row=1, column=1, padx=10, pady=10)

        def save():
            new_entity_type = type_combo.get().strip()
            new_description = desc_text.get("1.0", "end").strip()

            if not new_entity_type or not new_description:
                messagebox.showwarning("Incomplete", "Both entity type and description required")
                return

            self.descriptions_tree.item(item, values=(new_entity_type, new_description))
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=2, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=2, column=1, padx=10, pady=10, sticky="e")

    def _delete_description(self):
        """Delete selected description."""
        selected = self.descriptions_tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a description to delete")
            return

        for item in selected:
            self.descriptions_tree.delete(item)

    def get_edited_data(self):
        """Extract treeview data back into dict format matching classification_rules.json schema."""
        data = self.current_data.copy() if isinstance(self.current_data, dict) else {}

        # Extract entity types
        entity_types = []
        for item in self.entity_types_tree.get_children():
            entity_types.append(self.entity_types_tree.item(item)["values"][0])
        # Same members as loaded: keep the file's own order, so an untouched
        # tab is not reported as changed and the list is not re-sorted on save.
        loaded = data.get("entity_types")
        if not (isinstance(loaded, list) and sorted(map(str, loaded)) == sorted(map(str, entity_types))):
            data["entity_types"] = sorted(entity_types)

        # Extract descriptions
        descriptions = {}
        for item in self.descriptions_tree.get_children():
            entity_type, description = self.descriptions_tree.item(item)["values"]
            descriptions[entity_type] = description
        data["entity_type_descriptions"] = descriptions

        return data


class IntentMappingTab(BaseConfigTab):
    """Tab for intent_mapping.yml with CRUD and reordering support."""

    def __init__(self, parent):
        self.tree = None
        self._rows = RowModel()      # tree item id -> the full rule it shows
        self._hidden_rules = []      # (index, rule) for rules the tree cannot show
        super().__init__(parent, "intent_mapping.yml", "yaml")

    def render_ui(self):
        """Render intent mapping editor with treeview and CRUD buttons."""
        main_frame = ttk.Frame(self)
        main_frame.pack(fill="both", expand=True, padx=10, pady=10)

        # Header
        ttk.Label(
            main_frame,
            text="Intent Mapping Configuration (Rules are evaluated top-to-bottom)",
            font=("Helvetica", 12, "bold")
        ).pack(anchor="w", pady=(0, 5))

        help_text = HELP_BY_FILE.get("intent_mapping.yml", "")
        ttk.Label(main_frame, text=help_text, wraplength=600, justify="left").pack(anchor="w", pady=(0, 10))

        # Treeview with columns
        tree_frame = ttk.Frame(main_frame)
        tree_frame.pack(fill="both", expand=True, pady=(0, 10))

        columns = ("content_type", "entity_type", "local_pack", "domain_role", "intent")
        self.tree = ttk.Treeview(tree_frame, columns=columns, show="headings", height=12)
        self.tree.heading("content_type", text="Content Type")
        self.tree.heading("entity_type", text="Entity Type")
        self.tree.heading("local_pack", text="Local Pack")
        self.tree.heading("domain_role", text="Domain Role")
        self.tree.heading("intent", text="Intent")
        self.tree.column("content_type", width=100)
        self.tree.column("entity_type", width=100)
        self.tree.column("local_pack", width=90)
        self.tree.column("domain_role", width=120)
        self.tree.column("intent", width=120)

        scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscroll=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # Load data into treeview
        self._load_treeview_data()

        # Buttons frame
        button_frame = ttk.Frame(main_frame)
        button_frame.pack(fill="x", pady=(0, 10))

        ttk.Button(button_frame, text="+ Add", command=self._add_rule).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="Edit", command=self._edit_rule).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="Delete", command=self._delete_rule).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="↑ Up (Higher Priority)", command=self._move_up).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="↓ Down (Lower Priority)", command=self._move_down).pack(side="left", padx=(0, 5))

        # Info text
        ttk.Label(main_frame, text="Note: Rules at the TOP are evaluated FIRST (highest priority). When a rule matches, no further rules are checked.",
                  foreground="blue", justify="left").pack(anchor="w", pady=(10, 0))

    def _load_treeview_data(self):
        """Populate treeview with rules from intent_mapping.yml."""
        # Clear existing
        for item in self.tree.get_children():
            self.tree.delete(item)

        # Load from current_data
        self._rows.clear()
        self._hidden_rules = []
        if isinstance(self.current_data, dict) and "rules" in self.current_data:
            for index, rule in enumerate(self.current_data["rules"]):
                if not (isinstance(rule, dict) and "match" in rule):
                    self._hidden_rules.append((index, rule))
                    continue
                match = rule["match"]
                content_type = match.get("content_type", "")
                entity_type = match.get("entity_type", "")
                local_pack = match.get("local_pack", "")
                domain_role = match.get("domain_role", "")
                intent = rule.get("intent", "")
                item = self.tree.insert("", "end", values=(content_type, entity_type, local_pack, domain_role, intent))
                self._rows.bind(item, rule)

    def _add_rule(self):
        """Add a new intent mapping rule."""
        if not TKINTER_AVAILABLE:
            return

        dialog = tk.Toplevel(self)
        dialog.title("Add Intent Mapping Rule")
        dialog.geometry("550x380")
        dialog.transient(self.master)

        # Content Type
        ttk.Label(dialog, text="Content Type:", font=("Helvetica", 10, "bold")).grid(row=0, column=0, padx=10, pady=10, sticky="w")
        ttk.Label(dialog, text="(What kind of page? guide, service, directory, news, pdf, etc.)", foreground="gray", font=("Helvetica", 9)).grid(row=0, column=1, padx=10, pady=(10, 0), sticky="w")
        ct_combo = ttk.Combobox(dialog, values=sorted(VALID_CONTENT_TYPES) + ["any"], width=30)
        ct_combo.grid(row=1, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Entity Type
        ttk.Label(dialog, text="Entity Type:", font=("Helvetica", 10, "bold")).grid(row=2, column=0, padx=10, pady=10, sticky="w")
        ttk.Label(dialog, text="(Who runs it? counselling, directory, nonprofit, etc.)", foreground="gray", font=("Helvetica", 9)).grid(row=2, column=1, padx=10, pady=(10, 0), sticky="w")
        et_combo = ttk.Combobox(dialog, values=sorted(VALID_ENTITY_TYPES) + ["any"], width=30)
        et_combo.grid(row=3, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Local Pack
        ttk.Label(dialog, text="Local Pack:", font=("Helvetica", 10, "bold")).grid(row=4, column=0, padx=10, pady=10, sticky="w")
        ttk.Label(dialog, text="(Is Google Local 3-pack in SERP?)", foreground="gray", font=("Helvetica", 9)).grid(row=4, column=1, padx=10, pady=(10, 0), sticky="w")
        lp_combo = ttk.Combobox(dialog, values=["yes", "no", "any"], width=30)
        lp_combo.grid(row=5, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Intent
        ttk.Label(dialog, text="Intent:", font=("Helvetica", 10, "bold")).grid(row=6, column=0, padx=10, pady=10, sticky="w")
        ttk.Label(dialog, text="(What does the searcher want?)", foreground="gray", font=("Helvetica", 9)).grid(row=6, column=1, padx=10, pady=(10, 0), sticky="w")
        intent_combo = ttk.Combobox(dialog, values=sorted(VALID_INTENTS), width=30)
        intent_combo.grid(row=7, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Domain Role (optional)
        ttk.Label(dialog, text="Domain Role:", font=("Helvetica", 10, "bold")).grid(row=8, column=0, padx=10, pady=10, sticky="w")
        ttk.Label(dialog, text="(client, known_competitor, other, any)", foreground="gray", font=("Helvetica", 9)).grid(row=8, column=1, padx=10, pady=(10, 0), sticky="w")
        dr_combo = ttk.Combobox(dialog, values=["client", "known_competitor", "other", "any"], width=30)
        dr_combo.set("other")
        dr_combo.grid(row=9, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        def save():
            if not all([ct_combo.get(), et_combo.get(), lp_combo.get(), intent_combo.get(), dr_combo.get()]):
                messagebox.showwarning("Incomplete", "All fields required")
                return

            self.tree.insert("", "end", values=(
                ct_combo.get(),
                et_combo.get(),
                lp_combo.get(),
                dr_combo.get(),
                intent_combo.get()
            ))
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=10, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=10, column=1, padx=10, pady=10, sticky="e")

    def _edit_rule(self):
        """Edit selected rule."""
        if not TKINTER_AVAILABLE:
            return

        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a rule to edit")
            return

        item = selected[0]
        content_type, entity_type, local_pack, domain_role, intent = self.tree.item(item)["values"]

        dialog = tk.Toplevel(self)
        dialog.title(f"Edit Rule: {intent}")
        dialog.geometry("550x380")
        dialog.transient(self.master)

        # Content Type
        ttk.Label(dialog, text="Content Type:", font=("Helvetica", 10, "bold")).grid(row=0, column=0, padx=10, pady=10, sticky="w")
        ttk.Label(dialog, text="(What kind of page? guide, service, directory, news, pdf, etc.)", foreground="gray", font=("Helvetica", 9)).grid(row=0, column=1, padx=10, pady=(10, 0), sticky="w")
        ct_combo = ttk.Combobox(dialog, values=sorted(VALID_CONTENT_TYPES) + ["any"], width=30)
        ct_combo.set(content_type)
        ct_combo.grid(row=1, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Entity Type
        ttk.Label(dialog, text="Entity Type:", font=("Helvetica", 10, "bold")).grid(row=2, column=0, padx=10, pady=10, sticky="w")
        ttk.Label(dialog, text="(Who runs it? counselling, directory, nonprofit, etc.)", foreground="gray", font=("Helvetica", 9)).grid(row=2, column=1, padx=10, pady=(10, 0), sticky="w")
        et_combo = ttk.Combobox(dialog, values=sorted(VALID_ENTITY_TYPES) + ["any"], width=30)
        et_combo.set(entity_type)
        et_combo.grid(row=3, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Local Pack
        ttk.Label(dialog, text="Local Pack:", font=("Helvetica", 10, "bold")).grid(row=4, column=0, padx=10, pady=10, sticky="w")
        ttk.Label(dialog, text="(Is Google Local 3-pack in SERP?)", foreground="gray", font=("Helvetica", 9)).grid(row=4, column=1, padx=10, pady=(10, 0), sticky="w")
        lp_combo = ttk.Combobox(dialog, values=["yes", "no", "any"], width=30)
        lp_combo.set(local_pack)
        lp_combo.grid(row=5, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Intent
        ttk.Label(dialog, text="Intent:", font=("Helvetica", 10, "bold")).grid(row=6, column=0, padx=10, pady=10, sticky="w")
        ttk.Label(dialog, text="(What does the searcher want?)", foreground="gray", font=("Helvetica", 9)).grid(row=6, column=1, padx=10, pady=(10, 0), sticky="w")
        intent_combo = ttk.Combobox(dialog, values=sorted(VALID_INTENTS), width=30)
        intent_combo.set(intent)
        intent_combo.grid(row=7, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Domain Role
        ttk.Label(dialog, text="Domain Role:", font=("Helvetica", 10, "bold")).grid(row=8, column=0, padx=10, pady=10, sticky="w")
        ttk.Label(dialog, text="(client, known_competitor, other, any)", foreground="gray", font=("Helvetica", 9)).grid(row=8, column=1, padx=10, pady=(10, 0), sticky="w")
        dr_combo = ttk.Combobox(dialog, values=["client", "known_competitor", "other", "any"], width=30)
        dr_combo.set(domain_role)
        dr_combo.grid(row=9, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        def save():
            if not all([ct_combo.get(), et_combo.get(), lp_combo.get(), intent_combo.get(), dr_combo.get()]):
                messagebox.showwarning("Incomplete", "All fields required")
                return

            self.tree.item(item, values=(
                ct_combo.get(),
                et_combo.get(),
                lp_combo.get(),
                dr_combo.get(),
                intent_combo.get()
            ))
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=10, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=10, column=1, padx=10, pady=10, sticky="e")

    def _delete_rule(self):
        """Delete selected rule."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a rule to delete")
            return

        for item in selected:
            self.tree.delete(item)

    def _move_up(self):
        """Move selected rule up in priority (earlier in list, evaluated sooner)."""
        selected = self.tree.selection()
        if not selected or len(selected) != 1:
            messagebox.showwarning("Single Selection", "Select exactly one rule to move")
            return

        item = selected[0]
        index = self.tree.index(item)

        if index == 0:
            messagebox.showinfo("Already at Top", "This rule is already at the top priority (evaluated first)")
            return

        values = self.tree.item(item)["values"]
        self.tree.delete(item)
        # Insert at the new position and keep the selection
        new_item = self.tree.insert("", index - 1, values=values)
        self._rows.move(item, new_item)
        self.tree.selection_set(new_item)
        messagebox.showinfo("Moved", f"Rule moved up to position {index} (rules are evaluated top-to-bottom)")

    def _move_down(self):
        """Move selected rule down in priority (later in list, evaluated later)."""
        selected = self.tree.selection()
        if not selected or len(selected) != 1:
            messagebox.showwarning("Single Selection", "Select exactly one rule to move")
            return

        item = selected[0]
        index = self.tree.index(item)
        items = self.tree.get_children()

        if index >= len(items) - 1:
            messagebox.showinfo("Already at Bottom", "This rule is already at the lowest priority (evaluated last)")
            return

        values = self.tree.item(item)["values"]
        self.tree.delete(item)
        # Insert at the new position and keep the selection
        new_item = self.tree.insert("", index + 1, values=values)
        self._rows.move(item, new_item)
        self.tree.selection_set(new_item)
        messagebox.showinfo("Moved", f"Rule moved down to position {index + 2} (rules are evaluated top-to-bottom)")

    def get_edited_data(self):
        """The loaded file with the tree's rows applied.

        Each row updates the rule it was loaded from, so keys the tree does not
        show (rationale) and other top-level keys are kept.
        """
        data = copy.deepcopy(self.current_data) if isinstance(self.current_data, dict) else {}
        if self.tree is None:
            return data
        shown = [
            apply_rule_row(self._rows.get(item), self.tree.item(item)["values"])
            for item in self.tree.get_children()
        ]
        data["rules"] = restore_hidden(shown, self._hidden_rules)
        return data


class StrategicPatternsTab(BaseConfigTab):
    """Tab for strategic_patterns.yml with pattern editing support."""

    def __init__(self, parent):
        self.tree = None
        self._rows = RowModel()      # tree item id -> the full pattern it shows
        super().__init__(parent, "strategic_patterns.yml", "yaml")

    def render_ui(self):
        """Render strategic patterns editor with treeview and CRUD buttons."""
        main_frame = ttk.Frame(self)
        main_frame.pack(fill="both", expand=True, padx=10, pady=10)

        # Header
        ttk.Label(
            main_frame,
            text="Strategic Patterns Configuration",
            font=("Helvetica", 12, "bold")
        ).pack(anchor="w", pady=(0, 5))

        help_text = HELP_BY_FILE.get("strategic_patterns.yml", "")
        ttk.Label(main_frame, text=help_text, wraplength=600, justify="left").pack(anchor="w", pady=(0, 10))

        # Treeview with columns
        tree_frame = ttk.Frame(main_frame)
        tree_frame.pack(fill="both", expand=True, pady=(0, 10))

        columns = ("pattern_name", "triggers_count", "status")
        self.tree = ttk.Treeview(tree_frame, columns=columns, show="headings", height=12)
        self.tree.heading("pattern_name", text="Pattern Name")
        self.tree.heading("triggers_count", text="Triggers")
        self.tree.heading("status", text="Status")
        self.tree.column("pattern_name", width=200)
        self.tree.column("triggers_count", width=100)
        self.tree.column("status", width=200)

        scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscroll=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # Bind double-click for editing
        self.tree.bind("<Double-1>", lambda e: self._edit_pattern())

        # Load data into treeview
        self._load_treeview_data()

        # Buttons
        button_frame = ttk.Frame(main_frame)
        button_frame.pack(fill="x")

        ttk.Button(button_frame, text="+ Add Pattern", command=self._add_pattern).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="Edit", command=self._edit_pattern).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="Delete", command=self._delete_pattern).pack(side="left")

    def _load_treeview_data(self):
        """Populate treeview with patterns from strategic_patterns.yml."""
        # Clear existing
        for item in self.tree.get_children():
            self.tree.delete(item)

        # Load from current_data
        self._rows.clear()
        if isinstance(self.current_data, list):
            for pattern in self.current_data:
                if isinstance(pattern, dict):
                    pattern_name = pattern.get("Pattern_Name", "")
                    triggers = pattern.get("Triggers", [])
                    triggers_count = len(triggers) if isinstance(triggers, list) else 0

                    # Status: check if required fields are present
                    required_fields = ["Status_Quo_Message", "Bowen_Bridge_Reframe", "Content_Angle"]
                    missing = [f for f in required_fields if f not in pattern or not pattern[f]]
                    status = "✓ Complete" if not missing else f"✗ Missing: {', '.join(missing)}"

                    item = self.tree.insert("", "end", values=(pattern_name, triggers_count, status))
                    self._rows.bind(item, pattern)

    def _add_pattern(self):
        """Add a new strategic pattern."""
        if not TKINTER_AVAILABLE:
            return

        self._edit_pattern(is_new=True)

    def _edit_pattern(self, is_new=False):
        """Edit or create a strategic pattern."""
        if not TKINTER_AVAILABLE:
            return

        if not is_new:
            selected = self.tree.selection()
            if not selected:
                messagebox.showwarning("No Selection", "Please select a pattern to edit")
                return
            item = selected[0]
            pattern_name = self.tree.item(item)["values"][0]

            # The full pattern behind this row, including earlier unsaved edits
            pattern_data = self._rows.get(item)
            if not pattern_data:
                messagebox.showerror("Error", "Pattern not found")
                return
        else:
            pattern_data = {
                "Pattern_Name": "",
                "Triggers": [],
                "Status_Quo_Message": "",
                "Bowen_Bridge_Reframe": "",
                "Content_Angle": ""
            }
            item = None

        dialog = tk.Toplevel(self)
        dialog.title("Edit Pattern" if not is_new else "Add Pattern")
        dialog.geometry("600x500")
        dialog.transient(self.master)

        # Pattern Name
        ttk.Label(dialog, text="Pattern Name:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
        name_entry = ttk.Entry(dialog, width=40)
        name_entry.insert(0, pattern_data.get("Pattern_Name", ""))
        name_entry.grid(row=0, column=1, padx=10, pady=10)

        # Triggers (multiline)
        ttk.Label(dialog, text="Triggers (one per line):", justify="left").grid(row=1, column=0, padx=10, pady=10, sticky="nw")
        triggers_text = Text(dialog, width=40, height=4)
        triggers_list = pattern_data.get("Triggers", [])
        if isinstance(triggers_list, list):
            triggers_text.insert("1.0", "\n".join(triggers_list))
        triggers_text.grid(row=1, column=1, padx=10, pady=10)

        # Status Quo Message
        ttk.Label(dialog, text="Status Quo Message:", justify="left").grid(row=2, column=0, padx=10, pady=10, sticky="nw")
        sqm_text = Text(dialog, width=40, height=3)
        sqm_text.insert("1.0", pattern_data.get("Status_Quo_Message", ""))
        sqm_text.grid(row=2, column=1, padx=10, pady=10)

        # Bowen Bridge Reframe
        ttk.Label(dialog, text="Bowen Bridge Reframe:", justify="left").grid(row=3, column=0, padx=10, pady=10, sticky="nw")
        bbr_text = Text(dialog, width=40, height=3)
        bbr_text.insert("1.0", pattern_data.get("Bowen_Bridge_Reframe", ""))
        bbr_text.grid(row=3, column=1, padx=10, pady=10)

        # Content Angle
        ttk.Label(dialog, text="Content Angle:", justify="left").grid(row=4, column=0, padx=10, pady=10, sticky="nw")
        ca_text = Text(dialog, width=40, height=3)
        ca_text.insert("1.0", pattern_data.get("Content_Angle", ""))
        ca_text.grid(row=4, column=1, padx=10, pady=10)

        def save():
            pattern_name = name_entry.get().strip()
            triggers_str = triggers_text.get("1.0", "end").strip()
            triggers = [t.strip() for t in triggers_str.split("\n") if t.strip()]
            status_quo = sqm_text.get("1.0", "end").strip()
            reframe = bbr_text.get("1.0", "end").strip()
            content_angle = ca_text.get("1.0", "end").strip()

            # Validation
            if not all([pattern_name, triggers, status_quo, reframe, content_angle]):
                messagebox.showwarning("Incomplete", "All fields required")
                return

            # Check trigger min length
            bad_triggers = [t for t in triggers if len(t) < 4]
            if bad_triggers:
                messagebox.showwarning("Validation", f"Triggers must be 4+ chars: {', '.join(bad_triggers)}")
                return

            triggers_count = len(triggers)

            # Update or insert, and keep what was typed (the tree shows only a summary)
            record = update_record(pattern_data, {
                "Pattern_Name": pattern_name,
                "Triggers": triggers,
                "Status_Quo_Message": status_quo,
                "Bowen_Bridge_Reframe": reframe,
                "Content_Angle": content_angle,
            })
            if item:
                self.tree.item(item, values=(pattern_name, triggers_count, "✓ Complete"))
                row = item
            else:
                row = self.tree.insert("", "end", values=(pattern_name, triggers_count, "✓ Complete"))
            self._rows.bind(row, record)

            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=5, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=5, column=1, padx=10, pady=10, sticky="e")

    def _delete_pattern(self):
        """Delete selected pattern."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a pattern to delete")
            return

        for item in selected:
            self.tree.delete(item)

    def get_edited_data(self):
        """The patterns behind the tree's rows, in tree order."""
        if self.tree is None:
            return self.current_data
        patterns = self._rows.records(self.tree.get_children())
        if not patterns and not isinstance(self.current_data, list):
            return self.current_data      # missing/empty file and nothing added: not an edit
        # Entries the tree cannot show (not a mapping) are kept, not dropped.
        if isinstance(self.current_data, list):
            patterns += [p for p in self.current_data if not isinstance(p, dict)]
        return patterns


class BriefPatternRoutingTab(BaseConfigTab):
    """Tab for brief_pattern_routing.yml with pattern routing management."""

    def __init__(self, parent):
        self.tree = None
        self.intent_descriptions = {}
        self._rows = RowModel()      # tree item id -> the full pattern it shows
        super().__init__(parent, "brief_pattern_routing.yml", "yaml")

    def render_ui(self):
        """Render brief pattern routing editor with patterns and intent descriptions."""
        main_frame = ttk.Frame(self)
        main_frame.pack(fill="both", expand=True, padx=10, pady=10)

        # Header
        ttk.Label(
            main_frame,
            text="Brief Pattern Routing Configuration",
            font=("Helvetica", 12, "bold")
        ).pack(anchor="w", pady=(0, 5))

        help_text = HELP_BY_FILE.get("brief_pattern_routing.yml", "")
        ttk.Label(main_frame, text=help_text, wraplength=600, justify="left").pack(anchor="w", pady=(0, 10))

        # Intent Slot Descriptions section
        desc_frame = ttk.LabelFrame(main_frame, text="Intent Slot Descriptions", padding=10)
        desc_frame.pack(fill="x", pady=(0, 15))

        ttk.Label(desc_frame, text="How intent buckets appear in the brief:", foreground="gray").pack(anchor="w", pady=(0, 5))

        # Load intent descriptions
        self.intent_descriptions = self.current_data.get("intent_slot_descriptions", {}) if isinstance(self.current_data, dict) else {}

        desc_text_frame = ttk.Frame(desc_frame)
        desc_text_frame.pack(fill="both", expand=True, pady=(0, 10))

        ttk.Label(desc_text_frame, text="Intent → Description (one per line, format: intent: description):", foreground="gray").pack(anchor="w")
        self.desc_text = Text(desc_text_frame, width=60, height=6)
        self._load_intent_descriptions()
        self.desc_text.pack(fill="both", expand=True)

        # Pattern routing section
        pattern_frame = ttk.LabelFrame(main_frame, text="Pattern Routing", padding=10)
        pattern_frame.pack(fill="both", expand=True)

        ttk.Label(pattern_frame, text="Pattern-to-PAA routing rules:", foreground="gray").pack(anchor="w", pady=(0, 5))

        # Treeview with columns
        tree_frame = ttk.Frame(pattern_frame)
        tree_frame.pack(fill="both", expand=True, pady=(0, 10))

        columns = ("pattern_name", "themes_count", "categories_count", "keywords_count")
        self.tree = ttk.Treeview(tree_frame, columns=columns, show="headings", height=10)
        self.tree.heading("pattern_name", text="Pattern Name")
        self.tree.heading("themes_count", text="Themes")
        self.tree.heading("categories_count", text="Categories")
        self.tree.heading("keywords_count", text="Keywords")
        self.tree.column("pattern_name", width=200)
        self.tree.column("themes_count", width=80)
        self.tree.column("categories_count", width=100)
        self.tree.column("keywords_count", width=100)

        scrollbar = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscroll=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # Bind double-click for editing
        self.tree.bind("<Double-1>", lambda e: self._edit_pattern())

        # Load data into treeview
        self._load_treeview_data()

        # Buttons
        button_frame = ttk.Frame(pattern_frame)
        button_frame.pack(fill="x")

        ttk.Button(button_frame, text="+ Add Pattern", command=self._add_pattern).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="Edit", command=self._edit_pattern).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="Delete", command=self._delete_pattern).pack(side="left")

    def _load_intent_descriptions(self):
        """Load intent descriptions into text widget."""
        self.desc_text.delete("1.0", "end")
        for intent in sorted(self.intent_descriptions.keys()):
            self.desc_text.insert("end", f"{intent}: {self.intent_descriptions[intent]}\n")

    def _load_treeview_data(self):
        """Populate treeview with patterns from brief_pattern_routing.yml."""
        # Clear existing
        for item in self.tree.get_children():
            self.tree.delete(item)

        # Load from current_data
        self._rows.clear()
        if isinstance(self.current_data, dict) and "patterns" in self.current_data:
            for pattern in self.current_data["patterns"]:
                if isinstance(pattern, dict):
                    pattern_name = pattern.get("pattern_name", "")
                    themes = len(pattern.get("paa_themes", []))
                    categories = len(pattern.get("paa_categories", []))
                    keywords = len(pattern.get("keyword_hints", []))

                    item = self.tree.insert("", "end", values=(pattern_name, themes, categories, keywords))
                    self._rows.bind(item, pattern)

    def _add_pattern(self):
        """Add a new pattern."""
        if not TKINTER_AVAILABLE:
            return

        self._edit_pattern(is_new=True)

    def _edit_pattern(self, is_new=False):
        """Edit or create a pattern routing rule."""
        if not TKINTER_AVAILABLE:
            return

        if not is_new:
            selected = self.tree.selection()
            if not selected:
                messagebox.showwarning("No Selection", "Please select a pattern to edit")
                return
            item = selected[0]
            pattern_name = self.tree.item(item)["values"][0]

            # The full pattern behind this row, including earlier unsaved edits
            pattern_data = self._rows.get(item)
            if not pattern_data:
                messagebox.showerror("Error", "Pattern not found")
                return
        else:
            pattern_data = {
                "pattern_name": "",
                "paa_themes": [],
                "paa_categories": [],
                "keyword_hints": []
            }
            item = None

        dialog = tk.Toplevel(self)
        dialog.title("Edit Pattern" if not is_new else "Add Pattern")
        dialog.geometry("600x500")
        dialog.transient(self.master)

        # Pattern Name
        ttk.Label(dialog, text="Pattern Name:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
        name_entry = ttk.Entry(dialog, width=40)
        name_entry.insert(0, pattern_data.get("pattern_name", ""))
        name_entry.grid(row=0, column=1, padx=10, pady=10)

        # PAA Themes
        ttk.Label(dialog, text="PAA Themes (one per line):", justify="left").grid(row=1, column=0, padx=10, pady=10, sticky="nw")
        themes_text = Text(dialog, width=40, height=4)
        themes = pattern_data.get("paa_themes", [])
        if isinstance(themes, list):
            themes_text.insert("1.0", "\n".join(themes))
        themes_text.grid(row=1, column=1, padx=10, pady=10)

        # PAA Categories
        ttk.Label(dialog, text="PAA Categories (one per line):", justify="left").grid(row=2, column=0, padx=10, pady=10, sticky="nw")
        categories_text = Text(dialog, width=40, height=3)
        categories = pattern_data.get("paa_categories", [])
        if isinstance(categories, list):
            categories_text.insert("1.0", "\n".join(categories))
        categories_text.grid(row=2, column=1, padx=10, pady=10)

        # Keyword Hints
        ttk.Label(dialog, text="Keyword Hints (one per line):", justify="left").grid(row=3, column=0, padx=10, pady=10, sticky="nw")
        keywords_text = Text(dialog, width=40, height=3)
        keywords = pattern_data.get("keyword_hints", [])
        if isinstance(keywords, list):
            keywords_text.insert("1.0", "\n".join(keywords))
        keywords_text.grid(row=3, column=1, padx=10, pady=10)

        def save():
            pattern_name = name_entry.get().strip()
            themes_str = themes_text.get("1.0", "end").strip()
            themes_list = [t.strip() for t in themes_str.split("\n") if t.strip()]
            categories_str = categories_text.get("1.0", "end").strip()
            categories_list = [c.strip() for c in categories_str.split("\n") if c.strip()]
            keywords_str = keywords_text.get("1.0", "end").strip()
            keywords_list = [k.strip() for k in keywords_str.split("\n") if k.strip()]

            # Validation
            if not all([pattern_name, themes_list, categories_list, keywords_list]):
                messagebox.showwarning("Incomplete", "All fields required (themes, categories, keywords)")
                return

            # Update or insert, and keep what was typed (the tree shows only counts)
            record = update_record(pattern_data, {
                "pattern_name": pattern_name,
                "paa_themes": themes_list,
                "paa_categories": categories_list,
                "keyword_hints": keywords_list,
            })
            summary = (pattern_name, len(themes_list), len(categories_list), len(keywords_list))
            if item:
                self.tree.item(item, values=summary)
                row = item
            else:
                row = self.tree.insert("", "end", values=summary)
            self._rows.bind(row, record)

            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=4, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=4, column=1, padx=10, pady=10, sticky="e")

    def _delete_pattern(self):
        """Delete selected pattern."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a pattern to delete")
            return

        for item in selected:
            self.tree.delete(item)

    def get_edited_data(self):
        """The loaded file with the description box and the tree's rows applied."""
        data = copy.deepcopy(self.current_data) if isinstance(self.current_data, dict) else {}
        if self.tree is None:
            return data

        # Parse intent descriptions from text widget
        intent_descriptions = {}
        desc_lines = self.desc_text.get("1.0", "end").strip().split("\n")
        for line in desc_lines:
            if ":" in line:
                intent, desc = line.split(":", 1)
                intent_descriptions[intent.strip()] = desc.strip()
        # Written only when the text differs from what was loaded, so an
        # untouched box does not reformat the stored descriptions.
        loaded = data.get("intent_slot_descriptions") or {}
        if intent_descriptions != {str(k).strip(): str(v).strip() for k, v in loaded.items()}:
            data["intent_slot_descriptions"] = intent_descriptions

        patterns = self._rows.records(self.tree.get_children())
        if patterns or "patterns" in data:
            data["patterns"] = patterns
        return data


class IntentClassifierTriggersTab(BaseConfigTab):
    """Tab for intent_classifier_triggers.yml with medical and systemic trigger management."""

    def __init__(self, parent):
        self.medical_mw_text = None
        self.medical_sw_text = None
        self.systemic_mw_text = None
        self.systemic_sw_text = None
        super().__init__(parent, "intent_classifier_triggers.yml", "yaml")

    def render_ui(self):
        """Render intent classifier triggers editor with two sections: medical and systemic."""
        main_frame = ttk.Frame(self)
        main_frame.pack(fill="both", expand=True, padx=10, pady=10)

        # Header
        ttk.Label(
            main_frame,
            text="Intent Classifier Triggers Configuration",
            font=("Helvetica", 12, "bold")
        ).pack(anchor="w", pady=(0, 5))

        help_text = HELP_BY_FILE.get("intent_classifier_triggers.yml", "")
        ttk.Label(main_frame, text=help_text, wraplength=600, justify="left").pack(anchor="w", pady=(0, 10))

        # Medical Triggers Section
        medical_frame = ttk.LabelFrame(main_frame, text="Medical Triggers", padding=10)
        medical_frame.pack(fill="both", expand=True, pady=(0, 15))

        # Medical Multi-word
        ttk.Label(medical_frame, text="Multi-word triggers (one per line):", foreground="gray").pack(anchor="w", pady=(0, 5))
        self.medical_mw_text = Text(medical_frame, width=60, height=5)
        self.medical_mw_text.pack(fill="both", expand=True, pady=(0, 10))

        # Medical Single-word
        ttk.Label(medical_frame, text="Single-word triggers (one per line, min 3 chars):", foreground="gray").pack(anchor="w", pady=(0, 5))
        self.medical_sw_text = Text(medical_frame, width=60, height=6)
        self.medical_sw_text.pack(fill="both")

        # Systemic Triggers Section
        systemic_frame = ttk.LabelFrame(main_frame, text="Systemic Triggers", padding=10)
        systemic_frame.pack(fill="both", expand=True)

        # Systemic Multi-word
        ttk.Label(systemic_frame, text="Multi-word triggers (one per line):", foreground="gray").pack(anchor="w", pady=(0, 5))
        self.systemic_mw_text = Text(systemic_frame, width=60, height=5)
        self.systemic_mw_text.pack(fill="both", expand=True, pady=(0, 10))

        # Systemic Single-word
        ttk.Label(systemic_frame, text="Single-word triggers (one per line, min 3 chars):", foreground="gray").pack(anchor="w", pady=(0, 5))
        self.systemic_sw_text = Text(systemic_frame, width=60, height=6)
        self.systemic_sw_text.pack(fill="both")

        # Load data
        self._load_data()

    def _load_data(self):
        """Load triggers from intent_classifier_triggers.yml into text widgets."""
        if isinstance(self.current_data, dict):
            # Medical triggers
            medical = self.current_data.get("medical_triggers", {})
            if isinstance(medical, dict):
                mw = medical.get("multi_word", [])
                if isinstance(mw, list):
                    self.medical_mw_text.insert("1.0", "\n".join(mw))

                sw = medical.get("single_word", [])
                if isinstance(sw, list):
                    self.medical_sw_text.insert("1.0", "\n".join(sw))

            # Systemic triggers
            systemic = self.current_data.get("systemic_triggers", {})
            if isinstance(systemic, dict):
                mw = systemic.get("multi_word", [])
                if isinstance(mw, list):
                    self.systemic_mw_text.insert("1.0", "\n".join(mw))

                sw = systemic.get("single_word", [])
                if isinstance(sw, list):
                    self.systemic_sw_text.insert("1.0", "\n".join(sw))

    def get_edited_data(self):
        """The loaded file with the four trigger lists replaced by the text boxes."""
        loaded = self.current_data if isinstance(self.current_data, dict) else {}
        data = copy.deepcopy(loaded)
        data.setdefault("version", 1)

        # Parse medical triggers
        medical_mw_str = self.medical_mw_text.get("1.0", "end").strip()
        medical_mw = [t.strip() for t in medical_mw_str.split("\n") if t.strip()]

        medical_sw_str = self.medical_sw_text.get("1.0", "end").strip()
        medical_sw = [t.strip() for t in medical_sw_str.split("\n") if t.strip()]

        data["medical_triggers"] = update_record(loaded.get("medical_triggers"), {
            "multi_word": medical_mw,
            "single_word": medical_sw
        })

        # Parse systemic triggers
        systemic_mw_str = self.systemic_mw_text.get("1.0", "end").strip()
        systemic_mw = [t.strip() for t in systemic_mw_str.split("\n") if t.strip()]

        systemic_sw_str = self.systemic_sw_text.get("1.0", "end").strip()
        systemic_sw = [t.strip() for t in systemic_sw_str.split("\n") if t.strip()]

        data["systemic_triggers"] = update_record(loaded.get("systemic_triggers"), {
            "multi_word": systemic_mw,
            "single_word": systemic_sw
        })

        return data


class ConfigSettingsTab(BaseConfigTab):
    """Tab for config.yml with nested section editing."""

    def __init__(self, parent):
        self.section_widgets = {}  # Maps section_name -> dict of field_name -> widget
        # (section, field) -> ListEditor on a page of its own (Neighbourhoods).
        # Registered back into section_widgets on every render, so this tab
        # saves it with the rest of config.yml: two tabs writing one file
        # would each overwrite the other's edits.
        self.page_editors = {}
        self.section_var = None
        self._canvas = self._scroll_frame = None
        self.section_frames = {}  # Maps section_name -> LabelFrame for collapsing
        self._parse_errors = []   # fields whose text did not parse on the last read
        super().__init__(parent, "config.yml", "yaml")

    def render_ui(self):
        """Render config.yml editor with collapsible sections and type-aware widgets."""
        if not TKINTER_AVAILABLE:
            return

        self.section_widgets = {}
        self.section_frames = {}
        main_frame = ttk.Frame(self)
        main_frame.pack(fill="both", expand=True, padx=10, pady=10)

        # Header
        ttk.Label(
            main_frame,
            text="Configuration Settings",
            font=("Helvetica", 12, "bold")
        ).pack(anchor="w")

        help_text = HELP_BY_FILE.get("config.yml", "")
        ttk.Label(
            main_frame,
            text=help_text,
            wraplength=700,
            justify="left",
            foreground="gray"
        ).pack(anchor="w", pady=(5, 15))

        # Go to a section: config.yml has ~30 sections and the one wanted
        # (feasibility, with the neighbourhood list) was far down the page.
        goto_frame = ttk.Frame(main_frame)
        goto_frame.pack(fill="x", pady=(0, 8))
        ttk.Label(goto_frame, text="Go to section:").pack(side="left", padx=(0, 6))
        self.section_var = tk.StringVar(value="")
        sections = list(self.current_data) if isinstance(self.current_data, dict) else []
        goto = ttk.Combobox(goto_frame, textvariable=self.section_var,
                            values=sections, state="readonly", width=30)
        goto.pack(side="left")
        goto.bind("<<ComboboxSelected>>",
                  lambda _e: self.show_section(self.section_var.get()))

        # Create scrolled canvas for sections
        canvas_frame = ttk.Frame(main_frame)
        canvas_frame.pack(fill="both", expand=True)

        canvas = tk.Canvas(canvas_frame)
        scrollbar = ttk.Scrollbar(canvas_frame, orient="vertical", command=canvas.yview)
        scrollable_frame = ttk.Frame(canvas)

        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )

        canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self._canvas, self._scroll_frame = canvas, scrollable_frame

        # The mouse wheel scrolls the page while the pointer is over it. Bound
        # on enter and released on leave, so other pages and the lists inside
        # this one keep their own wheel.
        def _wheel(event):
            if event.delta:
                step = -1 if event.delta > 0 else 1
                canvas.yview_scroll(step * max(1, abs(event.delta) // 120), "units")
        canvas.bind("<Enter>", lambda _e: canvas.bind_all("<MouseWheel>", _wheel))
        canvas.bind("<Leave>", lambda _e: canvas.unbind_all("<MouseWheel>"))

        # Render sections
        if isinstance(self.current_data, dict):
            for section_name, section_data in self.current_data.items():
                self._render_section(scrollable_frame, section_name, section_data)
        self._register_page_editors()

    def _register_page_editors(self):
        """Put the separate pages' editors back in section_widgets, showing
        the values just loaded (a Discard reloads them)."""
        for (section, field), editor in self.page_editors.items():
            value = (self.current_data or {}).get(section, {}).get(field)
            if section in self.section_widgets and _is_text_list(value):
                editor.set_items(value)
                self.section_widgets[section][field] = (editor, "strlist")

    def show_section(self, section_name):
        """Scroll the page so the named section is at the top."""
        frame = self.section_frames.get(section_name)
        if frame is None:
            return
        self.update_idletasks()
        height = self._scroll_frame.winfo_height() or 1
        self._canvas.yview_moveto(frame.winfo_y() / height)

    def _render_section(self, parent, section_name, section_data):
        """Render a top-level section with type-aware widgets."""
        if not TKINTER_AVAILABLE:
            return

        # Create collapsible section
        section_frame = ttk.LabelFrame(parent, text=section_name, padding=10)
        section_frame.pack(fill="x", padx=5, pady=5)

        self.section_widgets[section_name] = {}
        self.section_frames[section_name] = section_frame

        if isinstance(section_data, dict) and section_data:
            for key, value in section_data.items():
                if (section_name, key) in SEPARATE_PAGE_FIELDS:
                    ttk.Label(section_frame, foreground="gray",
                              text=f"{key}: edited on the "
                                   f"{SEPARATE_PAGE_FIELDS[(section_name, key)]} page"
                              ).pack(anchor="w", pady=5)
                    continue
                self._render_field(section_frame, section_name, key, value)
        else:
            # A top-level value that is not a mapping of fields — a list, a
            # scalar, a null, or an empty mapping. It used to print as a
            # read-only label, which made `known_brands` (the competitor-brand
            # gazetteer the Y.7 brand pass and Y.8 citation attribution both
            # read) the one editorial list in config.yml that the config
            # editor could not edit.
            if _is_text_list(section_data):
                # GL.3: `known_brands` and other top-level lists of text.
                self._render_text_list(section_frame, section_name,
                                       SECTION_VALUE, section_data)
            else:
                self._render_yaml_value(section_frame, section_name,
                                        SECTION_VALUE, section_data)

    def _render_text_list(self, parent, section_name, field_name, value):
        """A ListEditor for a list of text (GL.3), registered as "strlist"."""
        if not TKINTER_AVAILABLE:
            return
        editor = ListEditor(parent, value)
        editor.pack(side="left", fill="both", expand=True)
        self.section_widgets[section_name][field_name] = (editor, "strlist")

    def _render_yaml_value(self, parent, section_name, field_name, value,
                           with_label=True):
        """An editable YAML box for a value whose own type says nothing.

        A `None`, an empty list and an empty mapping all carry no example of
        what belongs in them, and a widget chosen by type would be a
        Checkbutton for one and nothing at all for the others. The operator
        types YAML and it is parsed as YAML, `null` included.
        """
        if not TKINTER_AVAILABLE:
            return
        if with_label:
            frame = ttk.Frame(parent)
            frame.pack(fill="x", pady=5)
            label = field_name if field_name != SECTION_VALUE else "value"
            ttk.Label(frame, text=f"{label}:", width=25, anchor="w").pack(
                side="left", padx=(0, 10))
        else:
            # The caller already drew this field's label and help button.
            frame = parent
        text = tk.Text(frame, height=4, width=40)
        if value is None:
            # "" rather than "null": an empty box reads as "nothing here yet",
            # and parses back to None.
            rendered = ""
        else:
            rendered = yaml.safe_dump(
                value, default_flow_style=False, sort_keys=False).rstrip()
        text.insert("1.0", rendered)
        text.pack(side="left", fill="both", expand=True)
        self.section_widgets[section_name][field_name] = (text, "yaml")

    def _render_field(self, parent, section_name, field_name, value):
        """Render a single field with type-aware widget."""
        if not TKINTER_AVAILABLE:
            return

        field_frame = ttk.Frame(parent)
        field_frame.pack(fill="x", pady=5)

        # Label with help button
        label_frame = ttk.Frame(field_frame)
        label_frame.pack(side="left", padx=(0, 10))

        ttk.Label(
            label_frame,
            text=f"{field_name}:",
            width=25,
            anchor="w"
        ).pack(side="left", padx=(0, 5))

        # Add help button (?)
        help_key = f"config.yml.{section_name}.{field_name}"
        if help_key in HELP_BY_FIELD:
            help_text = HELP_BY_FIELD[help_key]
            def show_help(ht=help_text):
                messagebox.showinfo(f"Help: {field_name}", ht)
            ttk.Button(label_frame, text="?", width=2, command=show_help).pack(side="left")

        # Widget based on type
        widget = None
        if isinstance(value, bool):
            var = tk.BooleanVar(value=value)
            widget = ttk.Checkbutton(field_frame, variable=var)
            widget.pack(side="left")
            self.section_widgets[section_name][field_name] = (var, "bool")

        elif isinstance(value, int):
            var = tk.IntVar(value=value)
            widget = ttk.Spinbox(
                field_frame,
                from_=1 if (section_name, field_name) in positive_only_fields()
                else 0,
                to=10000,
                textvariable=var,
                width=20
            )
            widget.pack(side="left", fill="x", expand=True)
            self.section_widgets[section_name][field_name] = (var, "int")

        elif isinstance(value, float):
            var = tk.DoubleVar(value=value)
            widget = ttk.Spinbox(
                field_frame,
                from_=0.1 if (section_name, field_name)
                in positive_only_fields() else 0.0,
                to=10000.0,
                increment=0.1,
                textvariable=var,
                width=20
            )
            widget.pack(side="left", fill="x", expand=True)
            self.section_widgets[section_name][field_name] = (var, "float")

        elif isinstance(value, str):
            # Check if it looks like a file path
            if "path" in field_name.lower() or "file" in field_name.lower() or "folder" in field_name.lower():
                entry = ttk.Entry(field_frame, width=40)
                entry.insert(0, value)
                entry.pack(side="left", fill="x", expand=True, padx=(0, 10))

                def browse():
                    file_path = filedialog.askopenfilename(initialdir=os.path.dirname(value) or ".")
                    if file_path:
                        entry.delete(0, tk.END)
                        entry.insert(0, file_path)

                ttk.Button(field_frame, text="Browse", width=10, command=browse).pack(side="left")
                self.section_widgets[section_name][field_name] = (entry, "str")
            else:
                entry = ttk.Entry(field_frame, width=40)
                entry.insert(0, value)
                entry.pack(side="left", fill="x", expand=True)
                self.section_widgets[section_name][field_name] = (entry, "str")

        elif _is_text_list(value):
            # GL.3: one row per entry instead of a three-line YAML box,
            # which showed three of feasibility.neighborhoods' seven entries.
            self._render_text_list(field_frame, section_name, field_name, value)

        elif isinstance(value, list):
            # A list of non-text items (gsc.position_bands): YAML box.
            text = tk.Text(field_frame, height=3, width=40)
            text.insert("1.0", yaml.safe_dump(value, default_flow_style=False).rstrip())
            text.pack(side="left", fill="both", expand=True)
            self.section_widgets[section_name][field_name] = (text, "list")

        elif isinstance(value, dict) and value:
            # Use Text widget for dicts
            text = tk.Text(field_frame, height=3, width=40)
            text.insert("1.0", yaml.safe_dump(value, default_flow_style=False).rstrip())
            text.pack(side="left", fill="both", expand=True)
            self.section_widgets[section_name][field_name] = (text, "dict")

        else:
            # `None` and an empty mapping. Both used to fall through with no
            # widget at all, so a key the operator is meant to fill in — a
            # blank `thresholds_provenance` family, which the report prints as
            # "editorial, uncalibrated" until somebody records a source —
            # could only be filled in by hand-editing the file. The field
            # frame is already packed, so the box goes in it.
            self._render_yaml_value(field_frame, section_name, field_name,
                                    value, with_label=False)

    def _raw_values(self):
        """Widget contents as {section: {field: (raw, type)}}, unparsed."""
        raw = {}
        for section_name, fields in self.section_widgets.items():
            raw[section_name] = {}
            for field_name, (widget, field_type) in fields.items():
                if field_type == "bool":
                    value = widget.get()
                elif field_type in ("int", "float"):
                    # The variable's text, not .get(): .get() raises on a typo.
                    value = widget._tk.globalgetvar(widget._name)
                elif field_type in ("str", "strlist"):
                    value = widget.get()
                else:
                    value = widget.get("1.0", tk.END)
                raw[section_name][field_name] = (value, field_type)
        return raw

    def has_unsaved_changes(self):
        """A field that does not parse counts as a change, so Save All and Close
        report it instead of dropping it silently."""
        if self.load_error:
            return False
        data = self.get_edited_data()
        return bool(self._parse_errors) or data != self.current_data

    def get_edited_data(self):
        """config.yml as loaded, with the edited fields applied.

        Keys that have no widget (top-level lists such as known_brands, null
        values, empty mappings) are kept exactly as loaded.
        """
        if not TKINTER_AVAILABLE:
            return self.current_data
        data, self._parse_errors = merge_settings_edits(self.current_data, self._raw_values())
        return data

    def validate(self):
        """File validation plus any field that did not parse."""
        is_valid, errors, warnings = super().validate()
        errors = list(errors) + list(self._parse_errors)
        return (is_valid and not self._parse_errors, errors, warnings)


class UrlPatternRulesTab(BaseConfigTab):
    """Tab for url_pattern_rules.yml with regex pattern editor."""

    def __init__(self, parent):
        self.tree = None
        super().__init__(parent, "url_pattern_rules.yml", "yaml")

    def render_ui(self):
        """Render URL pattern rules editor with treeview and buttons."""
        if not TKINTER_AVAILABLE:
            return

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, padx=10, pady=10)

        # Header
        ttk.Label(
            frame,
            text="URL Pattern Rules Configuration",
            font=("Helvetica", 12, "bold")
        ).pack(anchor="w")

        help_text = HELP_BY_FILE.get("url_pattern_rules.yml", "")
        ttk.Label(
            frame,
            text=help_text,
            wraplength=700,
            justify="left",
            foreground="gray"
        ).pack(anchor="w", pady=(5, 15))

        # Info text
        info_text = (
            "Note: Patterns are evaluated top-to-bottom (first match wins). Each pattern is a Python regex "
            "matched against the full URL (lowercased)."
        )
        ttk.Label(
            frame,
            text=info_text,
            wraplength=700,
            justify="left",
            foreground="blue",
            font=("Helvetica", 9, "italic")
        ).pack(anchor="w", pady=(0, 10))

        # Treeview for rules
        columns = ("Pattern", "Entity Types", "Content Type", "Rationale")
        self.tree = ttk.Treeview(frame, columns=columns, height=12, show="tree headings")

        self.tree.column("#0", width=0, stretch=False)
        self.tree.column("Pattern", width=250, stretch=True)
        self.tree.column("Entity Types", width=150, stretch=True)
        self.tree.column("Content Type", width=100, stretch=True)
        self.tree.column("Rationale", width=200, stretch=True)

        self.tree.heading("Pattern", text="Pattern (Regex)")
        self.tree.heading("Entity Types", text="Entity Types")
        self.tree.heading("Content Type", text="Content Type")
        self.tree.heading("Rationale", text="Rationale")

        self.tree.pack(fill="both", expand=True, pady=(0, 10))

        # Buttons
        button_frame = ttk.Frame(frame)
        button_frame.pack(fill="x")

        ttk.Button(button_frame, text="+ Add Pattern", command=self._add_rule).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="Edit", command=self._edit_rule).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="Delete", command=self._delete_rule).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="↑ Up (Higher Priority)", command=self._move_up).pack(side="left", padx=(0, 5))
        ttk.Button(button_frame, text="↓ Down (Lower Priority)", command=self._move_down).pack(side="left")

        # Load data
        self._load_treeview_data()

    def _load_treeview_data(self):
        """Populate treeview with rules from url_pattern_rules.yml."""
        if not TKINTER_AVAILABLE:
            return

        for item in self.tree.get_children():
            self.tree.delete(item)

        # Load from current_data
        if isinstance(self.current_data, dict) and "url_pattern_rules" in self.current_data:
            for rule in self.current_data["url_pattern_rules"]:
                if isinstance(rule, dict):
                    pattern = rule.get("pattern", "")
                    entity_types = ", ".join(rule.get("entity_types", []))
                    content_type = rule.get("content_type", "")
                    rationale = rule.get("rationale", "")
                    self.tree.insert("", "end", values=(pattern, entity_types, content_type, rationale))

    def _add_rule(self):
        """Add a new URL pattern rule."""
        if not TKINTER_AVAILABLE:
            return

        dialog = tk.Toplevel(self)
        dialog.title("Add URL Pattern Rule")
        dialog.geometry("700x400")
        dialog.transient(self.master)

        # Pattern
        ttk.Label(dialog, text="Pattern (Regex):", font=("Helvetica", 10, "bold")).grid(
            row=0, column=0, padx=10, pady=10, sticky="w"
        )
        ttk.Label(
            dialog,
            text="Python regex matched against the full URL (lowercased). Examples: /blog/, .*\\.com$, /(?:service|therapy)/",
            foreground="gray",
            font=("Helvetica", 9)
        ).grid(row=0, column=1, padx=10, pady=(10, 0), sticky="w")
        pattern_entry = ttk.Entry(dialog, width=50)
        pattern_entry.grid(row=1, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Entity Types
        ttk.Label(dialog, text="Entity Types:", font=("Helvetica", 10, "bold")).grid(
            row=2, column=0, padx=10, pady=10, sticky="w"
        )
        ttk.Label(
            dialog,
            text="Comma-separated (e.g., counselling, nonprofit, any)",
            foreground="gray",
            font=("Helvetica", 9)
        ).grid(row=2, column=1, padx=10, pady=(10, 0), sticky="w")
        entity_types_entry = ttk.Entry(dialog, width=50)
        entity_types_entry.insert(0, "any")
        entity_types_entry.grid(row=3, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Content Type
        ttk.Label(dialog, text="Content Type:", font=("Helvetica", 10, "bold")).grid(
            row=4, column=0, padx=10, pady=10, sticky="w"
        )
        ttk.Label(
            dialog,
            text="e.g., service, guide, directory, article",
            foreground="gray",
            font=("Helvetica", 9)
        ).grid(row=4, column=1, padx=10, pady=(10, 0), sticky="w")
        content_type_combo = ttk.Combobox(dialog, values=sorted(VALID_CONTENT_TYPES), width=47)
        content_type_combo.grid(row=5, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Rationale
        ttk.Label(dialog, text="Rationale (Optional):", font=("Helvetica", 10, "bold")).grid(
            row=6, column=0, padx=10, pady=10, sticky="nw"
        )
        ttk.Label(
            dialog,
            text="Why this pattern matches this content type",
            foreground="gray",
            font=("Helvetica", 9)
        ).grid(row=6, column=1, padx=10, pady=(10, 0), sticky="w")
        rationale_text = tk.Text(dialog, height=4, width=50)
        rationale_text.grid(row=7, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        def save():
            pattern = pattern_entry.get().strip()
            entity_types_str = entity_types_entry.get().strip()
            content_type = content_type_combo.get().strip()
            rationale = rationale_text.get("1.0", tk.END).strip()

            if not pattern:
                messagebox.showwarning("Incomplete", "Pattern is required")
                return
            if not content_type:
                messagebox.showwarning("Incomplete", "Content Type is required")
                return

            # Validate regex
            try:
                import re
                re.compile(pattern)
            except Exception as e:
                messagebox.showerror("Invalid Regex", f"Pattern is not valid regex: {e}")
                return

            # Parse entity types
            entity_types_list = [et.strip() for et in entity_types_str.split(",")]

            self.tree.insert("", "end", values=(pattern, ", ".join(entity_types_list), content_type, rationale))
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=8, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=8, column=1, padx=10, pady=10, sticky="e")

    def _edit_rule(self):
        """Edit selected rule."""
        if not TKINTER_AVAILABLE:
            return

        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a rule to edit")
            return

        item = selected[0]
        pattern, entity_types, content_type, rationale = self.tree.item(item)["values"]

        dialog = tk.Toplevel(self)
        dialog.title(f"Edit Pattern: {pattern[:50]}")
        dialog.geometry("700x400")
        dialog.transient(self.master)

        # Pattern
        ttk.Label(dialog, text="Pattern (Regex):", font=("Helvetica", 10, "bold")).grid(
            row=0, column=0, padx=10, pady=10, sticky="w"
        )
        pattern_entry = ttk.Entry(dialog, width=50)
        pattern_entry.insert(0, pattern)
        pattern_entry.grid(row=1, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Entity Types
        ttk.Label(dialog, text="Entity Types:", font=("Helvetica", 10, "bold")).grid(
            row=2, column=0, padx=10, pady=10, sticky="w"
        )
        entity_types_entry = ttk.Entry(dialog, width=50)
        entity_types_entry.insert(0, entity_types)
        entity_types_entry.grid(row=3, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Content Type
        ttk.Label(dialog, text="Content Type:", font=("Helvetica", 10, "bold")).grid(
            row=4, column=0, padx=10, pady=10, sticky="w"
        )
        content_type_combo = ttk.Combobox(dialog, values=sorted(VALID_CONTENT_TYPES), width=47)
        content_type_combo.set(content_type)
        content_type_combo.grid(row=5, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        # Rationale
        ttk.Label(dialog, text="Rationale (Optional):", font=("Helvetica", 10, "bold")).grid(
            row=6, column=0, padx=10, pady=10, sticky="nw"
        )
        rationale_text = tk.Text(dialog, height=4, width=50)
        rationale_text.insert("1.0", rationale)
        rationale_text.grid(row=7, column=0, columnspan=2, padx=10, pady=(0, 10), sticky="ew")

        def save():
            pattern = pattern_entry.get().strip()
            entity_types = entity_types_entry.get().strip()
            content_type = content_type_combo.get().strip()
            rationale = rationale_text.get("1.0", tk.END).strip()

            if not pattern or not content_type:
                messagebox.showwarning("Incomplete", "Pattern and Content Type are required")
                return

            # Validate regex
            try:
                import re
                re.compile(pattern)
            except Exception as e:
                messagebox.showerror("Invalid Regex", f"Pattern is not valid regex: {e}")
                return

            self.tree.item(item, values=(pattern, entity_types, content_type, rationale))
            dialog.destroy()

        def cancel():
            dialog.destroy()

        ttk.Button(dialog, text="Save", command=save).grid(row=8, column=0, padx=10, pady=10, sticky="w")
        ttk.Button(dialog, text="Cancel", command=cancel).grid(row=8, column=1, padx=10, pady=10, sticky="e")

    def _delete_rule(self):
        """Delete selected rule."""
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("No Selection", "Please select a rule to delete")
            return

        for item in selected:
            self.tree.delete(item)

    def _move_up(self):
        """Move selected rule up in priority."""
        selected = self.tree.selection()
        if not selected or len(selected) != 1:
            messagebox.showwarning("Single Selection", "Select exactly one rule to move")
            return

        item = selected[0]
        index = self.tree.index(item)

        if index == 0:
            messagebox.showinfo("Already at Top", "This rule is already at the top priority (evaluated first)")
            return

        values = self.tree.item(item)["values"]
        self.tree.delete(item)
        new_item = self.tree.insert("", index - 1, values=values)
        self.tree.selection_set(new_item)
        messagebox.showinfo("Moved", f"Rule moved up to position {index} (rules are evaluated top-to-bottom)")

    def _move_down(self):
        """Move selected rule down in priority."""
        selected = self.tree.selection()
        if not selected or len(selected) != 1:
            messagebox.showwarning("Single Selection", "Select exactly one rule to move")
            return

        item = selected[0]
        index = self.tree.index(item)
        items = self.tree.get_children()

        if index >= len(items) - 1:
            messagebox.showinfo("Already at Bottom", "This rule is already at the lowest priority (evaluated last)")
            return

        values = self.tree.item(item)["values"]
        self.tree.delete(item)
        new_item = self.tree.insert("", index + 1, values=values)
        self.tree.selection_set(new_item)
        messagebox.showinfo("Moved", f"Rule moved down to position {index + 2} (rules are evaluated top-to-bottom)")

    def get_edited_data(self):
        """The loaded file with ``url_pattern_rules`` rebuilt from the tree.

        A row is matched to its loaded rule by pattern, so keys the tree does
        not show stay on the rule."""
        loaded = self.current_data if isinstance(self.current_data, dict) else {}
        data = copy.deepcopy(loaded)
        data.setdefault("version", 1)
        by_pattern = {r.get("pattern"): r for r in loaded.get("url_pattern_rules") or []
                      if isinstance(r, dict)}

        rules = []
        for item in self.tree.get_children():
            pattern, entity_types, content_type, rationale = self.tree.item(item)["values"]
            entity_types_list = [et.strip() for et in entity_types.split(",")]

            rule = update_record(by_pattern.get(pattern), {
                "pattern": pattern,
                "entity_types": entity_types_list,
                "content_type": content_type,
            })
            rule.pop("rationale", None)
            if rationale:
                rule["rationale"] = rationale

            rules.append(rule)

        data["url_pattern_rules"] = rules
        return data


# ---------------------------------------------------------------------------
# Client Profile & Queries tab (Y.13) — data layer.
#
# Spec: yoast_geo_upgrade_spec_v1.md#Y.13. The tab edits the SELECTED client's
# block in client_profiles.yml (Y.1). These module-level functions hold all the
# load/validate/save/preview logic so the round-trip and validation contracts
# are testable WITHOUT tkinter (per CLAUDE.md: business logic must not require
# the GUI framework). The tab is a thin widget layer over them.
# ---------------------------------------------------------------------------

CLIENT_PROFILES_FILE = "client_profiles.yml"


def load_client_profiles_file(path):
    """Load the whole client_profiles.yml mapping (slug -> block).

    Returns a plain dict; a missing file yields {} (the tab starts empty and
    the user can add the first client). Malformed YAML raises so the tab can
    surface the error rather than silently discarding the user's file.
    """
    if not os.path.exists(path):
        return {}
    with open(path, "r") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(
            "client_profiles.yml must be a mapping of client slug -> profile"
        )
    return data


def validate_client_block(block):
    """Validate one client's profile block. Return (is_valid, errors, warnings).

    Enforces the minimum contract so a saved block round-trips through
    profile_questions.load_client_profiles + generate: every persona needs a
    non-empty label, tier names must be unique within a persona, and the block
    must be a mapping. Editorial content itself is not second-guessed.
    Spec: yoast_geo_upgrade_spec_v1.md#Y.13.4.
    """
    errors = []
    warnings = []
    if not isinstance(block, dict):
        return (False, ["Client profile must be a mapping."], [])

    personas = block.get("personas")
    if personas is None:
        warnings.append("Client has no personas — no questions will be generated.")
        personas = []
    if not isinstance(personas, list):
        return (False, ["'personas' must be a list."], warnings)

    seen_labels = set()
    for i, persona in enumerate(personas):
        if not isinstance(persona, dict):
            errors.append(f"Persona #{i + 1} is not a mapping.")
            continue
        label = str(persona.get("label") or "").strip()
        if not label:
            errors.append(f"Persona #{i + 1} has an empty label.")
        elif label in seen_labels:
            errors.append(f"Duplicate persona label: {label!r}.")
        else:
            seen_labels.add(label)

        intents = persona.get("intents")
        if intents is not None:
            if not isinstance(intents, dict):
                errors.append(
                    f"Persona {label or i + 1}: 'intents' must be a mapping of "
                    "tier name -> tier block."
                )
            # dict keys are unique by construction, but guard string coercion
            # for tier blocks being mappings.
            elif not all(isinstance(v, dict) for v in intents.values()):
                errors.append(
                    f"Persona {label or i + 1}: each intent tier must be a mapping."
                )

    # PP.3: a seed with a placeholder is dropped by the generator; say so
    # here, where the user edits it, using the generator's own rule.
    import profile_questions
    for label, seed in profile_questions.placeholder_seeds(block):
        warnings.append(
            f"Persona {label}: seed question {seed!r} contains a placeholder "
            "and will not be asked. Seeds are sent word for word; move it "
            "under templates."
        )

    return (len(errors) == 0, errors, warnings)


def validate_client_profiles(data):
    """Validate the whole client_profiles.yml (every block). Registry-shaped."""
    if not isinstance(data, dict):
        return (False, ["client_profiles.yml must be a mapping."], [])
    errors = []
    warnings = []
    for slug, block in data.items():
        ok, errs, warns = validate_client_block(block)
        errors.extend(f"{slug}: {e}" for e in errs)
        warnings.extend(f"{slug}: {w}" for w in warns)
    return (len(errors) == 0, errors, warnings)


def upsert_client_block(all_data, slug, block):
    """Return a new mapping with *slug* set to *block*, other clients intact.

    The single save path (Y.13.2): only the selected client's block is
    replaced; every other client's block is preserved byte-for-byte. Never
    mutates the input mapping.
    """
    updated = dict(all_data or {})
    updated[str(slug)] = block
    return updated


def preview_client_questions(all_data, slug):
    """Generate the question preview for the selected client (Y.13.3).

    Pure — calls profile_questions.generate; NO network/API call. Returns the
    list of {question, persona, city, intent} dicts, or [] for an unknown slug.
    """
    import profile_questions
    block = (all_data or {}).get(slug)
    if not isinstance(block, dict):
        return []
    return profile_questions.generate(block)


class EditorialSourceTab(BaseConfigTab):
    """A validated source editor for one editorial file (review chunk Y15).

    The ten files this serves had no editor at all: the rule that editorial
    content belongs in YAML was followed, and the consequence it exists for —
    that somebody other than a developer can change it — was not delivered.
    They are edited as source rather than as a widget form because they nest
    arbitrarily; what this adds over a text editor is that the file is
    discoverable here, its syntax is checked before the write, its own
    validator runs, and it joins Save All, Discard and the unsaved-changes
    prompt.

    Comments survive exactly, including ones the user adds, because the text
    is written verbatim rather than re-dumped from the parsed structure.
    """

    def __init__(self, parent, file_name: str, file_type: str, title: str,
                 directory: str = None):
        # Set before super().__init__, which calls render_ui — initialising
        # instance state afterwards is the bug class this GUI has produced
        # before (tests/test_config_manager.py::TestTabInitializationOrder).
        self.title = title
        self.source_widget = None
        self.source_text = ""
        self._parse_error = None
        super().__init__(parent, file_name, file_type, directory)

    def load_current_data(self):
        """Load the parsed data, and the raw text the tab shows."""
        self._parse_error = None
        super().load_current_data()
        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                self.source_text = f.read()
        except OSError as e:
            # `TabFileState.load_current_data` treats a missing file as an
            # empty mapping, which is right for a file a tab may create. A
            # file named in the declaration table is one that exists, so an
            # empty editor here means the tab is pointed at the wrong path —
            # which is exactly what the cwd bug did (the cold review of chunk
            # Y15, finding 2). Say so rather than showing a blank page.
            self.source_text = ""
            if not self.load_error:
                self.load_error = f"{type(e).__name__}: {e}"

    def render_ui(self):
        if not TKINTER_AVAILABLE:
            return
        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, padx=10, pady=10)

        ttk.Label(frame, text=self.title,
                  font=("Helvetica", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, text=HELP_BY_FILE.get(self.file_name, ""),
                  wraplength=700, justify="left",
                  foreground="gray").pack(anchor="w", pady=(5, 10))
        ttk.Label(frame,
                  text=(f"Editing {self.file_name} directly. Comments are "
                        f"kept as you write them. The syntax is checked "
                        f"before anything is saved."),
                  wraplength=700, justify="left").pack(anchor="w",
                                                       pady=(0, 10))

        self.source_widget = scrolledtext.ScrolledText(
            frame, wrap="none", width=100, height=30,
            font=("Menlo", 11))
        self.source_widget.insert("1.0", self.source_text)
        self.source_widget.pack(fill="both", expand=True)

    def _edited_text(self) -> str:
        if not TKINTER_AVAILABLE or self.source_widget is None:
            return self.source_text
        # "end-1c", not tk.END: a Tk text widget carries an implicit final
        # newline, so tk.END returned the content plus one "\n" and every
        # save of an unchanged file appended a blank line (the cold review of
        # chunk Y15, finding 5).
        return self.source_widget.get("1.0", "end-1c")

    def get_edited_data(self):
        """The edited source, parsed. A parse failure keeps the loaded data.

        The failure is remembered so `validate` reports it and the tab refuses
        to save, rather than writing text nothing could read.
        """
        data, self._parse_error = parse_source(self._edited_text(),
                                               self.file_type)
        return self.current_data if data is None else data

    def has_unsaved_changes(self):
        """Any change to the text counts, so Save All and the close prompt
        report it instead of dropping it silently.

        The text, not just the parsed data: an edit to a comment alone parses
        to exactly what was loaded, and so does text that does not parse at
        all (`get_edited_data` keeps the loaded data in that case). Comparing
        structures only would call both of those "no change".
        """
        # No early return on `load_error`, unlike the base: the raw text is
        # what this tab edits and it loaded fine, so a syntax repair typed in
        # here is a real change. The base's rule — never write over a file
        # that was never read — belongs to a form that would re-dump a
        # structure it could not parse; this tab writes the user's own text
        # and re-parses it first, so there is nothing to lose. Returning
        # False here discarded the repair with no prompt (the cold review of
        # chunk Y15, finding 1).
        data = self.get_edited_data()
        return (data != self.current_data
                or self._edited_text().rstrip("\n")
                != self.source_text.rstrip("\n"))

    def save_blocker(self):
        """A file that would not parse does not block this tab's save.

        `validate` re-parses the text before anything is written, so a repair
        is safe; a file changed on disk since it loaded still blocks, because
        saving would discard somebody else's edit.
        """
        if self.changed_on_disk():
            return (f"{self.file_name} changed on disk after it was loaded. "
                    f"Use Discard Changes to reload it, then redo the edit.")
        return None

    def _load_error_message(self) -> str:
        return (f"{self.file_name} could not be read: {self.load_error}\n"
                "Fix the syntax here and save, or use Discard Changes.")

    def validate(self):
        # Parse the text that is on screen now. `_parse_error` is set by
        # `get_edited_data`, and `BaseConfigTab.validate` returns early
        # without calling it for a file that has no validator — so reading
        # the remembered error here would read the result of whenever the
        # text was last parsed, which for most of these files is never
        # (P16, a stale read). This was found by driving a real tab: a broken
        # edit to glossary.yml saved successfully.
        self.get_edited_data()
        is_valid, errors, warnings = super().validate()
        if self._parse_error:
            return (False,
                    list(errors) + [f"{self.file_name} does not parse: "
                                    f"{self._parse_error}"],
                    warnings)
        # Valid YAML is not a valid rule table: the file's own loader is what
        # knows the difference, and deleting `rules:` from play_routing.yml
        # saved cleanly and killed the next run (the cold review of chunk
        # Y15, finding 3).
        structural = structural_errors_for_text(
            self.file_name, self._edited_text(), self.file_type)
        if structural:
            return (False, list(errors) + structural, warnings)
        return (is_valid, errors, warnings)

    def save_to_disk(self):
        """Validate, then write the user's own text.

        `TabFileState.save_to_disk` re-dumps the parsed structure through
        `save_yaml_preserving_comments`, which merges into the comments
        already on disk — so a comment the user added in this editor would be
        discarded. The checks it makes (a file that never loaded, a file
        changed on disk, the file's validator) all still run.
        """
        blocker = self.save_blocker()
        if blocker:
            return (False, blocker)
        is_valid, errors, _warnings = self.validate()
        if not is_valid:
            return (False, f"Validation failed for {self.file_name}:\n"
                           + "\n".join(errors))
        text = self._edited_text()
        try:
            write_source(self.file_path, text)
        except Exception as e:
            # `Exception`, matching `TabFileState.save_to_disk`: anything that
            # escapes here escapes `save_changed_tabs` too, and the user is
            # then never told which files were already written (the cold
            # review of chunk Y15, finding 6).
            return (False, f"Failed to save {self.file_name}: {e}")
        self.source_text = text
        self.current_data = copy.deepcopy(self.get_edited_data())
        self._disk_mtime = self._file_mtime()
        return (True, f"Saved {self.file_name}")


class ClientProfileTab(BaseConfigTab):
    """Tab for client_profiles.yml — edit the SELECTED client's profile block,
    add/remove personas and funnel/intent tiers, and preview the generated
    questions with no API spend.

    Spec: yoast_geo_upgrade_spec_v1.md#Y.13. Instance variables are initialized
    BEFORE super().__init__() (per the CLAUDE.md GUI init-order rule) because
    super().__init__ calls load_current_data + render_ui, which reference them.
    """

    def __init__(self, parent, client_dir=None):
        # Init-order rule: declare every attribute render_ui() touches first.
        self.client_selector = None
        self.selected_slug = None
        self.personas_tree = None
        self.preview_widget = None
        self.field_vars = {}
        super().__init__(parent, CLIENT_PROFILES_FILE, "yaml")

    def load_current_data(self):
        """Load the whole client_profiles.yml mapping (slug -> block)."""
        self.load_error = None
        self._disk_mtime = self._file_mtime()
        try:
            self.current_data = load_client_profiles_file(self.file_path)
        except Exception as e:
            self.current_data = {}
            self.load_error = f"{type(e).__name__}: {e}"
        # Default selection: first client slug, if any.
        slugs = list(self.current_data.keys())
        if self.selected_slug not in slugs:
            self.selected_slug = slugs[0] if slugs else None

    def validate(self):
        """Validate the full mapping via the dedicated client-profile validator."""
        return validate_client_profiles(self.get_edited_data())

    def preview_questions(self):
        """Return generated questions for the currently selected client (no API)."""
        return preview_client_questions(self.get_edited_data(), self.selected_slug)

    def render_ui(self):
        """Render the profile editor. Requires tkinter; degrades to a label."""
        if not TKINTER_AVAILABLE:
            return
        for child in list(self.children.values()):
            child.destroy()
        main = ttk.Frame(self)
        main.pack(fill="both", expand=True, padx=10, pady=10)

        # Client selector row (the "selected client" this tab operates on).
        top = ttk.Frame(main)
        top.pack(fill="x", pady=(0, 10))
        ttk.Label(top, text="Client:").pack(side="left")
        slugs = list(self.current_data.keys())
        self.client_selector = ttk.Combobox(
            top, values=slugs, state="readonly", width=30)
        if self.selected_slug:
            self.client_selector.set(self.selected_slug)
        self.client_selector.pack(side="left", padx=(6, 0))
        self.client_selector.bind(
            "<<ComboboxSelected>>", lambda _e: self._on_client_change())

        ttk.Label(
            main,
            text="Edit this client's brand, cities, personas and funnel "
                 "queries. Seed questions are probed verbatim; templates "
                 "expand per city. Use Preview to see the exact questions "
                 "before any paid run — generation costs nothing.",
            foreground="gray", wraplength=760, justify="left",
        ).pack(anchor="w", pady=(0, 10))

        # Simple field editors for the scalar profile fields.
        block = self.current_data.get(self.selected_slug or "", {}) or {}
        self.field_vars = {}
        for key in ("brand_name", "domain", "location", "primary_city"):
            row = ttk.Frame(main)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=key, width=18).pack(side="left")
            var = tk.StringVar(value=str(block.get(key, "")))
            self.field_vars[key] = var
            ttk.Entry(row, textvariable=var, width=50).pack(
                side="left", fill="x", expand=True)

        # Preview button + output.
        ttk.Button(
            main, text="Preview generated questions",
            command=self._render_preview,
        ).pack(anchor="w", pady=(10, 4))
        self.preview_widget = scrolledtext.ScrolledText(main, height=12)
        self.preview_widget.pack(fill="both", expand=True)

    def _on_client_change(self):
        if self.client_selector is not None:
            self.selected_slug = self.client_selector.get() or None
            self.render_ui()

    def _render_preview(self):
        if self.preview_widget is None:
            return
        rows = self.preview_questions()
        self.preview_widget.delete("1.0", "end")
        if not rows:
            self.preview_widget.insert("end", "(no questions — add personas)\n")
            return
        for r in rows:
            tier = r.get("intent") or "-"
            city = r.get("city") or "-"
            self.preview_widget.insert(
                "end", f"[{r['persona']} / {tier} / {city}] {r['question']}\n")

    def get_edited_data(self):
        """Merge the edited scalar fields for the selected client back into the
        full mapping, preserving every OTHER client's block untouched."""
        if not self.selected_slug:
            return dict(self.current_data or {})
        block = dict((self.current_data or {}).get(self.selected_slug, {}) or {})
        for key, var in (self.field_vars or {}).items():
            try:
                block[key] = var.get()
            except Exception:
                pass
        return upsert_client_block(self.current_data, self.selected_slug, block)


#: config.yml fields that have a page of their own -> that page's name.
SEPARATE_PAGE_FIELDS = {("feasibility", "neighborhoods"): "Neighbourhoods"}


class NeighbourhoodsPage(ttk.Frame):
    """feasibility.neighborhoods on a page of its own (2026-12-03).

    Purpose: let the user find and reorder the neighbourhood list without
             searching the Settings page.
    Spec:    gui_list_editing_spec_v1.md (follow-up)
    Tests:   tests/test_gui_list_editing.py::test_neighbourhoods_page
    The list is saved by the Settings tab, with the rest of config.yml.
    """

    def __init__(self, parent, settings_tab):
        self.settings_tab = settings_tab
        super().__init__(parent)
        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, padx=10, pady=10)
        ttk.Label(frame, text="Neighbourhoods",
                  font=("Helvetica", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, wraplength=640, justify="left", foreground="gray", text=(
            "The areas you serve (config.yml feasibility.neighborhoods). When a "
            "keyword is too competitive, the report suggests the same keyword "
            "with a neighbourhood added. It suggests the FIRST area in this list "
            "that is not your own city, so put the area you most want to be "
            "found in at the top. Your city (from the search location) is never "
            "suggested. Click Save All to save.")).pack(anchor="w", pady=(5, 10))
        current = (settings_tab.current_data or {}).get("feasibility", {}).get(
            "neighborhoods") or []
        self.editor = ListEditor(frame, list(current), height=12)
        self.editor.pack(fill="both", expand=True)
        settings_tab.page_editors[("feasibility", "neighborhoods")] = self.editor
        settings_tab._register_page_editors()


#: The name each form page shows in the Configuration Manager's page list.
#: The file name is added in brackets, so either can be looked for.
PAGE_TITLES = {
    "config.yml": "Settings",
    CLIENT_PROFILES_FILE: "Client Profile & Queries",
    "domain_overrides.yml": "Domain Overrides",
    "classification_rules.json": "Classification Rules",
    "intent_mapping.yml": "Intent Mapping",
    "strategic_patterns.yml": "Strategic Patterns",
    "brief_pattern_routing.yml": "Brief Pattern Routing",
    "intent_classifier_triggers.yml": "Intent Classifier Triggers",
    "url_pattern_rules.yml": "URL Pattern Rules",
}


class ConfigManagerWindow:
    """Main Configuration Manager window with tabbed interface."""

    def __init__(self, root, log_func=None):
        """
        Args:
            root: Parent Tkinter window
            log_func: Optional function to log messages to main window
        """
        self.root = root
        self.log = log_func or (lambda msg: print(msg))
        self.window = tk.Toplevel(root)
        self.window.title("Configuration Manager")
        self.window.geometry("1000x700")
        self.window.transient(root)
        # The window's X button goes through the same unsaved-changes prompt.
        self.window.protocol("WM_DELETE_WINDOW", self.close_window)

        # Header
        header_frame = ttk.Frame(self.window)
        header_frame.pack(fill="x", padx=15, pady=15)

        ttk.Label(
            header_frame,
            text="Configuration Manager",
            font=("Helvetica", 14, "bold")
        ).pack(anchor="w")

        ttk.Label(
            header_frame,
            text="Edit editorial configuration files (YAML/JSON) with validation and help guidance.",
            foreground="gray"
        ).pack(anchor="w")

        # Footer first, packed to the bottom, so Save All stays visible
        # however tall a page is.
        footer_frame = ttk.Frame(self.window)
        footer_frame.pack(side="bottom", fill="x", padx=15, pady=(0, 15))

        # A list of pages on the left, not a notebook tab strip. Nineteen tabs
        # did not fit across the window, and Settings (config.yml), the 7th,
        # was cut off: "I CAN NOT FIND THIS IN THE CONFIG editor" (2026-12-03).
        body = ttk.Frame(self.window)
        body.pack(fill="both", expand=True, padx=15, pady=(0, 10))
        self.page_list = tk.Listbox(body, width=30, exportselection=False)
        self.page_list.pack(side="left", fill="y", padx=(0, 10))
        container = ttk.Frame(body)
        container.pack(side="left", fill="both", expand=True)
        container.rowconfigure(0, weight=1)
        container.columnconfigure(0, weight=1)

        self.tabs = [
            ConfigSettingsTab(container),
            ClientProfileTab(container),
            DomainOverridesTab(container),
            ClassificationRulesTab(container),
            IntentMappingTab(container),
            StrategicPatternsTab(container),
            BriefPatternRoutingTab(container),
            IntentClassifierTriggersTab(container),
            UrlPatternRulesTab(container),
        ]

        # Review chunk Y15 — one page per editorial file that has no bespoke
        # form, declared in `config_tab_models.EDITORIAL_SOURCE_FILES`. A new
        # editorial file is a row in that table, and a standing guard fails
        # the build when one is added with no editor at all.
        self.tabs.extend(
            EditorialSourceTab(container, file_name, file_type, title)
            for file_name, file_type, title, _check in EDITORIAL_SOURCE_FILES
        )

        titles = dict(PAGE_TITLES)
        titles.update({file_name: title
                       for file_name, _type, title, _check
                       in EDITORIAL_SOURCE_FILES})
        # Pages shown in the list; self.tabs stays the files that are saved.
        neighbourhoods = NeighbourhoodsPage(container, self.tabs[0])
        self.pages = [self.tabs[0], neighbourhoods] + self.tabs[1:]
        self.page_titles = []
        for page in self.pages:
            page.grid(row=0, column=0, sticky="nsew")
            if page is neighbourhoods:
                title = "Neighbourhoods (config.yml)"
            else:
                title = f"{titles.get(page.file_name, page.file_name)} ({page.file_name})"
            self.page_titles.append(title)
            self.page_list.insert(tk.END, title)
        self.page_list.bind("<<ListboxSelect>>", lambda _e: self.show_page(
            self.page_list.curselection()[0] if self.page_list.curselection() else 0))
        self.show_page(0)

        ttk.Button(
            footer_frame,
            text="Validate All",
            command=self.validate_all
        ).pack(side="left", padx=(0, 10))

        ttk.Button(
            footer_frame,
            text="Save All",
            command=self.save_all
        ).pack(side="left", padx=(0, 10))

        ttk.Button(
            footer_frame,
            text="Discard Changes",
            command=self.discard_changes
        ).pack(side="left", padx=(0, 10))

        ttk.Button(
            footer_frame,
            text="Close",
            command=self.close_window
        ).pack(side="left")

        self.log("[Config Manager] Window opened\n")
        for tab in self.tabs:
            if tab.load_error:
                self.log(f"[Config Manager] {tab.file_name} could not be read "
                         f"({tab.load_error}); it will not be saved\n")

    def show_page(self, index):
        """Show one page (a former tab) and mark it in the list."""
        self.pages[index].tkraise()
        self.page_list.selection_clear(0, tk.END)
        self.page_list.selection_set(index)

    def validate_all(self):
        """Validate all tabs."""
        all_valid = True
        errors_by_file = {}

        for tab in self.tabs:
            is_valid, errors, warnings = tab.validate()
            if not is_valid:
                all_valid = False
                errors_by_file[tab.file_name] = errors

        if all_valid:
            messagebox.showinfo("Validation", "All configuration files are valid.")
            self.log("[Config Manager] All files validated successfully\n")
        else:
            error_msg = "Validation failed:\n\n"
            for file_name, errors in errors_by_file.items():
                error_msg += f"{file_name}:\n"
                for error in errors:
                    error_msg += f"  - {error}\n"
            messagebox.showerror("Validation Failed", error_msg)
            self.log("[Config Manager] Validation failed\n")

    def save_all(self):
        """Save the tabs that changed. Returns True when nothing failed.

        Everything is checked before the first write; unchanged files are not
        rewritten.
        """
        ok, saved, problems = save_changed_tabs(self.tabs)
        if not ok:
            message = "Nothing more was saved:\n\n" + "\n".join(f"- {p}" for p in problems)
            if saved:
                message += "\n\nAlready written: " + ", ".join(saved)
            messagebox.showerror("Save Failed", message)
            self.log(f"[Config Manager] Save failed: {'; '.join(problems)}\n")
            return False

        summary = (f"Saved {len(saved)} of {len(self.tabs)} files ({', '.join(saved)}); "
                   "the others are unchanged." if saved else "No changes to save.")
        if problems:
            summary += "\n\nNot saved or not checked:\n" + "\n".join(f"- {p}" for p in problems)
        messagebox.showinfo("Save", summary)
        self.log(f"[Config Manager] {summary}\n")
        return True

    def discard_changes(self):
        """Discard unsaved changes and revert to disk."""
        has_changes = any(tab.has_unsaved_changes() for tab in self.tabs)
        if not has_changes:
            stale = [tab for tab in self.tabs if tab.needs_reload()]
            for tab in stale:
                tab.revert_to_disk()
            if stale:
                names = ", ".join(tab.file_name for tab in stale)
                messagebox.showinfo("Reloaded", f"Reloaded from disk: {names}")
                self.log(f"[Config Manager] Reloaded from disk: {names}\n")
            else:
                messagebox.showinfo("Discard", "No unsaved changes to discard.")
            return

        confirm = messagebox.askyesno(
            "Discard Changes",
            "Discard all unsaved changes and reload from disk?"
        )
        if confirm:
            for tab in self.tabs:
                tab.revert_to_disk()
            messagebox.showinfo("Success", "All changes discarded.")
            self.log("[Config Manager] Changes discarded, data reloaded from disk\n")

    def close_window(self):
        """Close the configuration manager window."""
        has_changes = any(tab.has_unsaved_changes() for tab in self.tabs)
        if has_changes:
            confirm = messagebox.askyesnocancel(
                "Unsaved Changes",
                "You have unsaved changes. Save before closing?"
            )
            if confirm is None:
                return  # Cancel
            elif confirm and not self.save_all():
                return  # save failed: keep the window and the edits

        self.window.destroy()
        self.log("[Config Manager] Window closed\n")
