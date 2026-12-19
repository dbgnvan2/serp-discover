import pandas as pd
import time
import os
import report_paths
import re
import sys
import random
from dotenv import load_dotenv
import logging
import json
from datetime import datetime, timezone
from collections import Counter
import hashlib
import jsonschema
import db_connect
import generate_insight_report
import generate_content_brief
import pattern_matching
import pivot_pass
import query_variants
import bing_check
import handoff_writer
import keyword_input
import process_config
from domain_utils import normalize_domain
import yaml
import metrics
import pipeline_status
import brief_validation
import brief_data_extraction
import serp_checkpoint
import serp_fetch
import link_recovery
import timeouts
from run_feasibility import (  # requests errors carry api_key in the URL
    DEFAULT_LOCATION, _scrub_secrets)
from classifiers import ContentClassifier, EntityClassifier
from url_enricher import UrlEnricher
from storage import SerpStorage

try:
    from serpapi import GoogleSearch
    SERPAPI_AVAILABLE = True
except ImportError:
    GoogleSearch = None
    SERPAPI_AVAILABLE = False


try:
    import moz_client as moz_client_mod   # write_metrics: see the Moz/DA pass
    from moz_client import MozClient, credentials_present
    MOZ_AVAILABLE = credentials_present()
except ImportError:
    moz_client_mod = None
    MozClient = None
    MOZ_AVAILABLE = False

import enrichment
import feasibility as feasibility_module
import intent_verdict
import serp_pagination
from serp_pagination import (
    _merge_google_pages, _merge_maps_pages, _parse_start_from_pagination)
from intent_classifier import IntentClassifier

try:
    from textblob import TextBlob
    TEXTBLOB_AVAILABLE = True
except ImportError:
    TEXTBLOB_AVAILABLE = False
try:
    from wordcloud import WordCloud
    import matplotlib.pyplot as plt
    VISUALIZATION_AVAILABLE = True
except ImportError:
    VISUALIZATION_AVAILABLE = False

# --- CONFIGURATION ---
load_dotenv()
API_KEY = os.getenv("SERPAPI_KEY")

# Load Config
CONFIG = {}
# The repo's own config.yml, not the cwd's: the GUI launches this script
# with `cwd=os.getcwd()`, so starting the GUI from another directory found
# no config at all and the whole run went to the built-in defaults — the
# database among them (the cold review of chunk Y12).
CONFIG_PATH = process_config.config_path()
if os.path.exists(CONFIG_PATH):
    with open(CONFIG_PATH, "r") as f:
        CONFIG = yaml.safe_load(f) or {}

# One mapping from config to the shared retry policy, applied before any
# outbound call is made: `http_retry`'s two helpers read the module defaults,
# so this reaches DataForSEO, Moz, GSC, the AI probes and the page fetch
# together (P25, review chunk Y4).
process_config.apply(CONFIG)

# Cross-tool shared config (out-of-repo). Path resolution, the
# SERP_SHARED_CONFIG env override, and malformed-file handling live in
# shared_config.py — the single owner of that contract (Spec:
# seo_geo_deferred_spec_v1.md#C.9).
from shared_config import load_shared_config, shared_config_path

SHARED_CONFIG_PATH = shared_config_path()
SHARED_CONFIG = load_shared_config()

# The launcher names the keyword file in the environment; config.yml is the fallback.
INPUT_FILE = (os.environ.get("SERP_INPUT_CSV", "").strip()
              or report_paths.from_config(CONFIG.get("files", {}).get("input_csv", "keywords.csv")))


def _derive_output_slug(input_csv):
    """Return a normalized lowercase slug from the keyword CSV filename.

    Examples:
        keywords.csv                  -> keywords
        keywords_estrangement.csv     -> estrangement
        Substance_Use.csv             -> substance_use
        Basic Series Tape 7.csv       -> basic_series_tape_7
    """
    stem = os.path.splitext(os.path.basename(input_csv))[0]
    if stem.lower().startswith("keywords_"):
        stem = stem[len("keywords_"):]
    return stem.lower().replace(" ", "_")


def _resolve_output_names(input_csv):
    """Fresh timestamped (xlsx, json, md) output filenames for the keyword CSV.

    Names already in config.yml are never reused: they belong to an earlier
    run, and config.yml is only updated once this run's outputs are written.
    """
    slug = _derive_output_slug(input_csv)
    ts = datetime.now().strftime("%Y%m%d_%H%M")
    return tuple(
        report_paths.report_path(f"market_analysis_{slug}_{ts}.{ext}")
        for ext in ("xlsx", "json", "md"))


OUTPUT_FILE, OUTPUT_JSON, OUTPUT_MD = _resolve_output_names(INPUT_FILE)

LOCATION = CONFIG.get("serpapi", {}).get("location", DEFAULT_LOCATION)
GOOGLE_ENGINE = CONFIG.get("serpapi", {}).get("engine", "google")
GOOGLE_GL = CONFIG.get("serpapi", {}).get("gl", "ca")
MAPS_ZOOM = str(CONFIG.get("serpapi", {}).get("maps_zoom", 14))  # SerpAPI requires `z` with `location` (docs/feasibility.md)
GOOGLE_HL = CONFIG.get("serpapi", {}).get("hl", "en")
GOOGLE_DEVICE = CONFIG.get("serpapi", {}).get("device", "desktop")
GOOGLE_NUM = int(CONFIG.get("serpapi", {}).get("num", 100))
GOOGLE_MAX_PAGES = max(1, int(CONFIG.get("serpapi", {}).get("google_max_pages", 3)))
GOOGLE_MAX_RESULTS = max(10, int(CONFIG.get("serpapi", {}).get("google_max_results", 300)))
MAPS_MAX_PAGES = max(1, int(CONFIG.get("serpapi", {}).get("maps_max_pages", 3)))
# The SerpAPI retry budget is resolved by `http_retry`, with the same
# validation as every other outbound call and read inside the fetch loop, not
# bound here at import (review chunk Y7).
SERPAPI_TIMEOUT_SECONDS = timeouts.serpapi_timeout(CONFIG)  # T1: the client default is 16.7 hours
REQUEST_DELAY_SECONDS = float(CONFIG.get("serpapi", {}).get("request_delay_seconds", 0.2))
AI_FALLBACK_WITHOUT_LOCATION = bool(
    CONFIG.get("serpapi", {}).get("ai_fallback_without_location", True)
)
RELATED_QUESTIONS_AI_FOLLOWUP = bool(
    CONFIG.get("serpapi", {}).get("related_questions_ai_followup", True)
)
RELATED_QUESTIONS_AI_MAX_CALLS = max(
    0, int(CONFIG.get("serpapi", {}).get("related_questions_ai_max_calls", 5))
)
# Spec: query_location_fix_spec_v1.md#QL.1/QL.3/QL.6 (replaces force_local_intent).
APPEND_LOCATION_TO_QUERY, ALWAYS_FETCH_MAPS = query_variants.resolve_location_settings(CONFIG.get("app"))
ENRICHMENT_ENABLED = CONFIG.get("enrichment", {}).get("enabled", True)
MAX_URLS_TO_ENRICH = CONFIG.get(
    "enrichment", {}).get("max_urls_per_keyword", 5)

# --- FEASIBILITY / MOZ ---
_feas_cfg = CONFIG.get("feasibility", {})
FEASIBILITY_ENABLED      = _feas_cfg.get("enabled", False)
FEASIBILITY_CLIENT_DA, CLIENT_DA_SOURCE_CFG = feasibility_module.resolve_client_da_config(_feas_cfg, SHARED_CONFIG.get("client"))
FEASIBILITY_LOCATION     = feasibility_module.resolve_client_location(_feas_cfg, SHARED_CONFIG.get("client") or {})
FEASIBILITY_PIVOT_FETCH  = _feas_cfg.get("pivot_serp_fetch", True)
FEASIBILITY_NEIGHBORHOODS = _feas_cfg.get("neighborhoods", [])
#: Which entity types count as a directory for the non-directory minimum
#: (D6.1). Read through the same resolver the standalone pass uses, so both
#: producers of `keyword_feasibility` answer with one list (D-C-19, P5).
DIRECTORY_ENTITY_TYPES = feasibility_module.resolve_directory_entity_types(CONFIG)
#: Same editorial list the standalone pass reads, so both gates agree (P5).
FEASIBILITY_PIVOTABLE_INTENTS = feasibility_module.resolve_pivotable_intents(CONFIG)
CLIENT_DOMAIN            = SHARED_CONFIG.get("client", {}).get("domain", CONFIG.get("analysis_report", {}).get("client_domain", ""))
MOZ_CACHE_TTL_DAYS       = int(CONFIG.get("moz", {}).get("cache_ttl_days", 30))
#: The client's own domain as a URL, so its DA can be fetched in the same
#: batch as the competitors' (D-M-05).
CLIENT_DA_URL            = f"https://{CLIENT_DOMAIN}" if CLIENT_DOMAIN else ""

# Editorial vocabulary lives in serp_vocab.yml (Spec: seo_geo_review C.4).
# The shared cross-tool config's "stop_words" still wins when present
# (single source of truth); serp_vocab.yml is the in-repo editorial source.
SERP_VOCAB = pattern_matching.SERP_VOCAB
STOP_WORDS = set(SHARED_CONFIG.get("stop_words") or SERP_VOCAB["stop_words"])
pattern_matching.STOP_WORDS = STOP_WORDS  # sync config-driven stop words
PAA_CATEGORY_TRIGGERS = SERP_VOCAB["paa_category_triggers"]
SERVICE_LIKE_TOKENS = tuple(SERP_VOCAB["service_like_tokens"])
AI_ALTERNATIVE_TEMPLATES = SERP_VOCAB["ai_alternative_templates"]
SITUATIONAL_TEMPLATES = query_variants.flatten_situational_templates(SERP_VOCAB["situational_templates"])  # persona-keyed map (Y.4); no profile in audit -> all blocks

# --- SITUATIONAL PROBES (Spec: seo_geo_deferred_spec_v1.md#T.5) ---
# "S"-label conversational query probes. Paid feature, off by default;
# capped at 6 extra SerpAPI calls per run (decision gate D-1).
_sit_cfg = CONFIG.get("situational_probes", {}) or {}
SITUATIONAL_PROBES_ENABLED = bool(_sit_cfg.get("enabled", False))
SITUATIONAL_MAX_PROBES_PER_RUN = max(0, int(_sit_cfg.get("max_probes_per_run", 6)))
SITUATIONAL_PROBES_PER_KEYWORD = max(0, int(_sit_cfg.get("probes_per_keyword", 2)))
SITUATIONAL_KEYWORDS_MODE = str(_sit_cfg.get("keywords", "priority"))
# A probe query must be this long to count as "situational" (the whole
# point is measuring 6+-word conversational queries).
SITUATIONAL_MIN_WORDS = 6

# --- BING SECONDARY-INDEX CHECK (Spec: seo_geo_deferred_spec_v1.md#G.5) ---
# One SerpAPI engine=bing call per root keyword when enabled. Default OFF
# (decision gate D-4); logic lives in bing_check.py.
_bing_cfg = CONFIG.get("bing_check", {}) or {}
BING_CHECK_ENABLED = bool(_bing_cfg.get("enabled", False))
BING_CHECK_NUM = max(1, int(_bing_cfg.get("num", 20)))

# Load Omitted Domains from external file (Single Source of Truth)
OMITTED_DOMAINS = set()
_omitted_path_rel = SHARED_CONFIG.get("filtering", {}).get("omitted_domains_path", "omitted_domains.txt")
_omitted_path = os.path.abspath(os.path.join(os.path.dirname(SHARED_CONFIG_PATH), _omitted_path_rel))
if os.path.exists(_omitted_path):
    try:
        with open(_omitted_path, 'r') as f:
            OMITTED_DOMAINS = set(line.strip().lower() for line in f if line.strip())
    except Exception as e:
        print(f"Warning: Could not load omitted domains from {_omitted_path}: {e}")

# The counter lives with the loop that increments it (`serp_fetch.CALL_COUNT`,
# review chunk Y8). Keeping a second one here is how a run reports a call count
# that is not the number of calls it made (P6).


def _env_bool(name, default=False):
    """Read boolean env var with common truthy/falsey values."""
    raw = os.getenv(name)
    if raw is None:
        return default
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "y", "on"}:
        return True
    if val in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _env_int(name, default):
    """Read int env var safely."""
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except (TypeError, ValueError):
        return default


AI_QUERY_ALTERNATIVES_ENABLED = _env_bool(
    "SERP_ENABLE_AI_QUERY_ALTERNATIVES",
    bool(CONFIG.get("app", {}).get("ai_query_alternatives_enabled", False))
)
LOW_API_MODE = _env_bool("SERP_LOW_API_MODE", False)
BALANCED_MODE = _env_bool(
    "SERP_BALANCED_MODE",
    bool(CONFIG.get("app", {}).get("balanced_mode", True))
)
SINGLE_KEYWORD_OVERRIDE = os.getenv("SERP_SINGLE_KEYWORD", "").strip()
NO_CACHE_ENABLED = _env_bool(
    "SERP_ENABLE_NO_CACHE",
    bool(CONFIG.get("serpapi", {}).get("no_cache", False))
)
DEEP_RESEARCH_MODE = _env_bool(
    "SERP_DEEP_RESEARCH_MODE",
    bool(CONFIG.get("app", {}).get("deep_research_mode", False))
)
DEFAULT_AI_QUERY_PRIORITY_ACTIONS = set(
    CONFIG.get("app", {}).get(
        "ai_query_priority_actions",
        ["defend", "strengthen", "enter_cautiously"],
    )
)
AI_PRIORITY_KEYWORDS_ENV = {
    item.strip() for item in os.getenv("SERP_AI_PRIORITY_KEYWORDS", "").split("||") if item.strip()
}

if not LOW_API_MODE and not BALANCED_MODE:
    GOOGLE_MAX_PAGES = max(1, _env_int("SERP_GOOGLE_MAX_PAGES", GOOGLE_MAX_PAGES))
    MAPS_MAX_PAGES = max(1, _env_int("SERP_MAPS_MAX_PAGES", MAPS_MAX_PAGES))
    RELATED_QUESTIONS_AI_MAX_CALLS = max(
        0, _env_int("SERP_RELATED_QUESTIONS_AI_MAX_CALLS", RELATED_QUESTIONS_AI_MAX_CALLS)
    )
    AI_FALLBACK_WITHOUT_LOCATION = _env_bool(
        "SERP_AI_FALLBACK_WITHOUT_LOCATION", AI_FALLBACK_WITHOUT_LOCATION
    )


def configure_runtime_mode():
    global AI_QUERY_ALTERNATIVES_ENABLED, RELATED_QUESTIONS_AI_FOLLOWUP
    global RELATED_QUESTIONS_AI_MAX_CALLS, GOOGLE_MAX_PAGES, MAPS_MAX_PAGES
    global AI_FALLBACK_WITHOUT_LOCATION, NO_CACHE_ENABLED
    global DEEP_RESEARCH_MODE, BALANCED_MODE, SITUATIONAL_PROBES_ENABLED

    if LOW_API_MODE:
        BALANCED_MODE = False
        DEEP_RESEARCH_MODE = False
        AI_QUERY_ALTERNATIVES_ENABLED = False
        RELATED_QUESTIONS_AI_MAX_CALLS = 2
        GOOGLE_MAX_PAGES = 1
        MAPS_MAX_PAGES = 1
        AI_FALLBACK_WITHOUT_LOCATION = False
        RELATED_QUESTIONS_AI_FOLLOWUP = False
        NO_CACHE_ENABLED = False
        # Low API mode never runs situational probes (T.5).
        SITUATIONAL_PROBES_ENABLED = False
        return

    if DEEP_RESEARCH_MODE:
        # Deep Research mode enables situational probes (T.5); the per-run
        # call cap (max_probes_per_run, gate D-1) still applies.
        SITUATIONAL_PROBES_ENABLED = True
        return

    if BALANCED_MODE:
        GOOGLE_MAX_PAGES = 3
        MAPS_MAX_PAGES = 1
        AI_FALLBACK_WITHOUT_LOCATION = True
        RELATED_QUESTIONS_AI_FOLLOWUP = False
        RELATED_QUESTIONS_AI_MAX_CALLS = 0
        NO_CACHE_ENABLED = False
        return

    if not DEEP_RESEARCH_MODE:
        RELATED_QUESTIONS_AI_FOLLOWUP = False
        RELATED_QUESTIONS_AI_MAX_CALLS = 0


def get_effective_ai_priority_actions():
    if LOW_API_MODE:
        return set()
    if BALANCED_MODE and not DEEP_RESEARCH_MODE:
        return {"defend", "strengthen"}
    return set(DEFAULT_AI_QUERY_PRIORITY_ACTIONS)


configure_runtime_mode()


def _apply_no_cache(params):
    """Add no_cache only when enabled."""
    if NO_CACHE_ENABLED:
        params["no_cache"] = True
    return params


def setup_logging(run_id):
    """Sets up logging for the script."""
    log_file = f"raw/{run_id}/serp_api.log"
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler(log_file),
            logging.StreamHandler()
        ]
    )


def _fetch_serp_api(params, status_out=None):
    """One SerpAPI call through `serp_fetch`.

    *status_out*, when given, receives ``fetch_status`` — one of
    `serp_fetch`'s ``STATUS_*`` words for the outcome.

    The loop itself lives in `serp_fetch` (review chunk Y8): it has its own
    failure taxonomy — a transport error is retried, a fault in this process
    is not, because every attempt costs a paid call — and this module is at
    its line ceiling. The client and the availability flag are passed rather
    than read there, so a caller that has replaced either on this module is
    honoured.
    """
    results, status = serp_fetch.fetch_with_status(
        params,
        timeout_seconds=SERPAPI_TIMEOUT_SECONDS,
        client=GoogleSearch,
        available=SERPAPI_AVAILABLE,
    )
    if status_out is not None:
        # One seam for every call site, so a caller that replaces this
        # function replaces all of them; the outcome comes back through a
        # mapping the caller owns rather than a second function or a module
        # global (P28). Six outcomes returned a bare `None`, so a fault in
        # this tool and a dead host were both recorded as "no SERP data
        # returned" (cold review of chunk Y8).
        status_out["fetch_status"] = status
    return results


def _extract_text_blocks_text(item):
    """Flattens AI related-question text blocks into a single snippet."""
    blocks = item.get("text_blocks", [])
    if not isinstance(blocks, list):
        return None
    parts = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("text"):
            parts.append(block.get("text"))
        elif block.get("snippet"):
            parts.append(block.get("snippet"))
        if isinstance(block.get("list"), list):
            for li in block.get("list"):
                if isinstance(li, dict) and li.get("snippet"):
                    parts.append(li.get("snippet"))
    if not parts:
        return None
    return " ".join(parts)


def fetch_serp_data(keyword, run_id):
    """
    Orchestrates primary and secondary SerpApi calls for a given keyword.
    Returns a dictionary of raw results from different engines.
    """
    all_results = {}
    aio_log = {
        "Run_ID": run_id,
        "Keyword": keyword,
        "has_ai_overview": False,
        "ai_overview_mode": "not_present",
        "page_token_received_at": None,
        "followup_started_at": None,
        "followup_latency_ms": None,
        "google_pages_fetched": 0,
        "maps_pages_fetched": 0,
        "related_questions_ai_calls": 0,
        "error": None
    }

    # --- 1. Primary SERP Request ---
    # A keyword that already names the place (or the wider place it sits in,
    # e.g. "vancouver" when the city is North Vancouver) is not given the
    # location again.
    query_term = query_variants.build_query_term(
        keyword, LOCATION, _serp_city(), APPEND_LOCATION_TO_QUERY)

    # Calculate params_hash for auditability
    # We hash the params before the API key is added (or we rely on the fact that API_KEY is constant)
    # To be safe and consistent, we hash the dictionary structure excluding the API key if we wanted,
    # but here we just hash the definition before the call.
    primary_params = {
        "engine": GOOGLE_ENGINE,
        "q": query_term,
        "location": LOCATION,
        "hl": GOOGLE_HL,
        "gl": GOOGLE_GL,
        "api_key": API_KEY,
        "num": GOOGLE_NUM,
        "device": GOOGLE_DEVICE
    }
    _apply_no_cache(primary_params)

    # Create a stable hash of the parameters for audit trails
    params_hash = hashlib.md5(json.dumps(
        primary_params, sort_keys=True).encode()).hexdigest()

    logging.info(f"  - Fetching main SERP for '{query_term}'...")
    _primary = {}
    primary_results = _fetch_serp_api(primary_params, status_out=_primary)
    primary_status = _primary.get("fetch_status")

    # Metadata capture
    created_at = datetime.now().isoformat()
    google_url = "N/A"

    if not primary_results:
        # Even on failure, we return metadata structure — carrying which
        # failure it was, so the run summary does not file a fault in this
        # tool as a missing SERP (cold review of chunk Y8).
        return {}, aio_log, {"run_id": run_id, "created_at": created_at,
                             "google_url": "N/A", "params_hash": params_hash,
                             "fetch_status": primary_status, "sent_query": query_term}

    google_url = primary_results.get(
        "search_metadata", {}).get("google_url", "N/A")

    # Bundle metadata for downstream processing
    query_metadata = {"run_id": run_id, "created_at": created_at,
                      "google_url": google_url, "params_hash": params_hash,
                      "fetch_status": primary_status, "sent_query": query_term}

    # Fetch additional Google pages, then merge.
    google_pages = [primary_results]
    seen_starts = set([0])
    next_start = _parse_start_from_pagination(primary_results)

    while (
        next_start is not None
        and len(google_pages) < GOOGLE_MAX_PAGES
        and len(_merge_google_pages(google_pages).get("organic_results", [])) < GOOGLE_MAX_RESULTS
    ):
        if next_start in seen_starts:
            break
        seen_starts.add(next_start)
        page_params = dict(primary_params)
        page_params["start"] = next_start
        logging.info(f"  - Fetching Google page start={next_start}...")
        page_results = _fetch_serp_api(page_params)
        if not page_results:
            break
        google_pages.append(page_results)
        next_start = _parse_start_from_pagination(page_results)
        time.sleep(REQUEST_DELAY_SECONDS)

    primary_results = _merge_google_pages(google_pages)
    aio_log["google_pages_fetched"] = len(google_pages)
    query_metadata["google_pages_fetched"] = len(google_pages)

    # Log top-level keys for debugging
    logging.info(f"Main SERP Keys: {sorted(primary_results.keys())}")

    # Log module booleans for easier debugging
    module_flags = {
        "has_ai_overview": "ai_overview" in primary_results,
        "has_local_results": "local_results" in primary_results,
        "has_knowledge_panel": "knowledge_graph" in primary_results,
        "has_ads": "ads" in primary_results,
        "has_related_questions": "related_questions" in primary_results
    }
    logging.info(f"Module Flags: {json.dumps(module_flags, indent=2)}")

    all_results['google'] = primary_results
    all_results['google_pages'] = google_pages
    serp_checkpoint.save_raw_json(run_id, 'google', primary_results)

    # Update AIO log with audit fields
    aio_log["created_at"] = created_at
    aio_log["google_url"] = google_url
    aio_log["params_hash"] = params_hash

    # --- 2. AI Overview Request (Conditional) ---
    # Logic: Only call if 'ai_overview' exists AND has a 'page_token'
    aio_data = primary_results.get("ai_overview")

    if not aio_data:
        aio_log["ai_overview_mode"] = "not_present"
        logging.info("AIO absent in main SERP.")

        if AI_FALLBACK_WITHOUT_LOCATION:
            logging.info("  - Running AI fallback probe without location bias...")
            fallback_params = {
                "engine": GOOGLE_ENGINE,
                "q": keyword,
                "hl": GOOGLE_HL,
                "gl": GOOGLE_GL,
                "device": GOOGLE_DEVICE,
                "num": 10,
                "api_key": API_KEY
            }
            _apply_no_cache(fallback_params)
            fallback_results = _fetch_serp_api(fallback_params)
            if fallback_results and fallback_results.get("ai_overview"):
                all_results["google_ai_overview_probe"] = fallback_results.get("ai_overview", {})
                aio_log["has_ai_overview"] = True
                aio_log["ai_overview_mode"] = "fallback_without_location"
                serp_checkpoint.save_raw_json(run_id, 'google_ai_overview_probe', fallback_results)
            else:
                logging.info("  - AI fallback probe also returned no ai_overview.")
    else:
        aio_log["has_ai_overview"] = True
        page_token = aio_data.get("page_token")

        if page_token:
            aio_log["ai_overview_mode"] = "token_followup"
            aio_log["page_token_received_at"] = datetime.now().isoformat()

            # Construct params for AIO call
            # Note: We do NOT send 'q' or 'location' again, just the token and engine.
            aio_params = {
                "engine": "google_ai_overview",
                "page_token": page_token,
                "api_key": API_KEY
            }
            _apply_no_cache(aio_params)

            start_time = datetime.now()
            aio_log["followup_started_at"] = start_time.isoformat()

            logging.info(f"  - Fetching AI Overview (token found)...")
            aio_results = _fetch_serp_api(aio_params)

            end_time = datetime.now()
            aio_log["followup_latency_ms"] = (
                end_time - start_time).total_seconds() * 1000

            if aio_results:
                aio_log["ai_overview_mode"] = "token_followup_success"
                all_results['google_ai_overview'] = aio_results
                serp_checkpoint.save_raw_json(run_id, 'google_ai_overview', aio_results)
            else:
                aio_log["ai_overview_mode"] = "token_followup_failed"
                aio_log["error"] = "API call returned None"
        else:
            # AI Overview is present but fully contained in the main response (no token needed)
            aio_log["ai_overview_mode"] = "direct_in_main"

    # --- 2b. Related Questions Follow-up (AI-overview type) ---
    if RELATED_QUESTIONS_AI_FOLLOWUP and RELATED_QUESTIONS_AI_MAX_CALLS > 0:
        related_pages = []
        token_queue = []
        seen_tokens = set()

        for item in primary_results.get("related_questions", []) or []:
            token = item.get("next_page_token")
            if token:
                token_queue.append(token)

        while token_queue and len(related_pages) < RELATED_QUESTIONS_AI_MAX_CALLS:
            token = token_queue.pop(0)
            if token in seen_tokens:
                continue
            seen_tokens.add(token)

            rq_params = {
                "engine": "google_related_questions",
                "next_page_token": token,
                "api_key": API_KEY
            }
            _apply_no_cache(rq_params)
            rq_results = _fetch_serp_api(rq_params)
            if not rq_results:
                continue

            related_pages.append(rq_results)
            for rq_item in rq_results.get("related_questions", []) or []:
                next_token = rq_item.get("next_page_token")
                if next_token and next_token not in seen_tokens:
                    token_queue.append(next_token)

            time.sleep(REQUEST_DELAY_SECONDS)

        if related_pages:
            all_results["google_related_questions"] = related_pages
            aio_log["related_questions_ai_calls"] = len(related_pages)
            serp_checkpoint.save_raw_json(run_id, "google_related_questions", related_pages)

    # --- 3. Google Maps Request (Conditional) ---
    # Logic: call if 'local_results' are present OR always_fetch_maps is on.
    has_local_pack = "local_results" in primary_results

    if has_local_pack or ALWAYS_FETCH_MAPS:
        logging.info(
            "  - Fetching Google Maps results (Local Pack detected or Forced)...")

        maps_params = {
            "engine": "google_maps",
            "q": query_term,
            "type": "search",
            "hl": GOOGLE_HL,
            "gl": GOOGLE_GL,
            "api_key": API_KEY
        }
        _apply_no_cache(maps_params)

        # Attempt to extract 'll' (latitude, longitude) from metadata to pin location
        # This ensures the maps view matches the SERP location context
        meta = primary_results.get("serpapi_search_metadata", {}) or primary_results.get("search_metadata", {})
        maps_url = meta.get("google_maps_url", "")
        ll_match = re.search(r"[?&]ll=([0-9\.\-]+,[0-9\.\-]+)", maps_url)

        if ll_match:
            maps_params["ll"] = ll_match.group(1)
        else:
            # Fallback to string location if coordinates not found
            maps_params["location"] = LOCATION
            maps_params["z"] = MAPS_ZOOM  # required with `location`; 400 without it

        maps_results = _fetch_serp_api(maps_params)
        if maps_results:
            maps_pages = [maps_results]
            seen_map_starts = set([0])
            next_map_start = _parse_start_from_pagination(maps_results)

            while next_map_start is not None and len(maps_pages) < MAPS_MAX_PAGES:
                if next_map_start in seen_map_starts:
                    break
                seen_map_starts.add(next_map_start)
                maps_page_params = dict(maps_params)
                maps_page_params["start"] = next_map_start
                logging.info(f"  - Fetching Google Maps page start={next_map_start}...")
                maps_page = _fetch_serp_api(maps_page_params)
                if not maps_page:
                    break
                maps_pages.append(maps_page)
                next_map_start = _parse_start_from_pagination(maps_page)
                time.sleep(REQUEST_DELAY_SECONDS)

            merged_maps = _merge_maps_pages(maps_pages)
            aio_log["maps_pages_fetched"] = len(maps_pages)
            query_metadata["maps_pages_fetched"] = len(maps_pages)
            all_results['google_maps'] = merged_maps
            all_results['google_maps_pages'] = maps_pages
            serp_checkpoint.save_raw_json(run_id, 'google_maps', merged_maps)

    return all_results, aio_log, query_metadata


def parse_data(keyword, results, query_metadata):
    """
    The 'Vacuum' function: Sucks up PAA, Related Searches, and Ads.
    Now handles a dictionary of results from multiple engines.
    """
    primary_results = results.get('google', {})
    parsing_warnings = []

    # Common fields for every row in every sheet (Auditability)
    common_fields = {
        "Root_Keyword": keyword,
        "Run_ID": query_metadata["run_id"],
        "Created_At": query_metadata["created_at"],
        "Google_URL": query_metadata["google_url"],
        "Params_Hash": query_metadata["params_hash"],
        "Sent_Query": query_metadata.get("sent_query"),
    }

    if not primary_results:
        return {}, [], [], [], [], [], [], [], [], []

    # --- 0. SERP MODULES & RICH FEATURES ---
    serp_modules = []
    rich_features = []
    module_keys = ["top_ads", "ai_overview", "local_pack", "local_results", "related_questions", "organic_results",
                   "bottom_ads", "related_searches", "knowledge_graph", "inline_videos", "top_stories",
                   "image_pack", "shopping_results", "discussions_and_forums", "filters", "local_map"]
    for i, key in enumerate(module_keys):
        if key in primary_results:
            serp_modules.append({**common_fields, "Module": key,
                                "Order": i+1, "Present": True, "Order_Source": "inferred"})
            if key == "knowledge_graph":
                if not primary_results[key].get("title"):
                    parsing_warnings.append({**common_fields, "Module": "knowledge_graph",
                                            "Field": "title", "Message": "Knowledge Graph title not found"})
                rich_features.append({**common_fields,
                                     "Feature": "Knowledge Panel", "Details": primary_results[key].get("title")})
            if key == "inline_videos":
                rich_features.append({**common_fields,
                                     "Feature": "Video Carousel", "Details": f"{len(primary_results[key])} videos"})
            if key == "image_pack":
                rich_features.append({**common_fields,
                                     "Feature": "Image Pack", "Details": f"{len(primary_results[key])} images"})
            if key == "top_stories":
                rich_features.append({**common_fields,
                                     "Feature": "Top Stories", "Details": f"{len(primary_results[key])} stories"})
            if key == "shopping_results":
                rich_features.append({**common_fields,
                                     "Feature": "Shopping Results", "Details": f"{len(primary_results[key])} results"})

    # --- 1. OVERVIEW (Top Organic) ---
    organic = primary_results.get("organic_results") or []

    metrics = {**common_fields,
               "Search_Query_Used": primary_results.get("search_parameters", {}).get("q"),
               "Total_Results": primary_results.get("search_information", {}).get("total_results"),
               # Lets brief_data_extraction._total_results_is_credible judge Total_Results against this run's own request.
               "Results_Requested": (primary_results.get("search_parameters", {}).get("num") or GOOGLE_NUM),
               }

    # --- SERP TERRAIN ANALYSIS (What features exist?) ---
    features = []
    if "inline_videos" in primary_results:
        features.append("Video Carousel")
    if "knowledge_graph" in primary_results:
        features.append("Knowledge Panel")
    if "answer_box" in primary_results:
        features.append("Featured Snippet")
    if "local_results" in primary_results:
        features.append("Local Map Pack")
    if "shopping_results" in primary_results:
        features.append("Shopping")
    if "top_stories" in primary_results:
        features.append("Top Stories")
    if "image_pack" in primary_results:
        features.append("Image Pack")

    metrics["SERP_Features"] = ", ".join(
        features) if features else "Standard Organic"

    # --- FEATURED SNIPPET (Position 0) ---
    answer_box = primary_results.get("answer_box", {})
    if not answer_box.get("title"):
        parsing_warnings.append({**common_fields, "Module": "answer_box",
                                "Field": "title", "Message": "Featured Snippet title not found"})
    metrics["Featured_Snippet_Title"] = answer_box.get("title", "N/A")
    metrics["Featured_Snippet_Link"] = answer_box.get("link", "N/A")
    metrics["Featured_Snippet_Snippet"] = answer_box.get("snippet", "N/A")

    # --- AI OVERVIEW (SGE) ---
    # Which source supplied the overview is part of the finding, not a detail
    # of how it was fetched (D2c.10, finding D-C-21). The un-located fallback
    # probe asks Google a different question from the one this run is about:
    # an overview it alone returns is not an overview on the located SERP.
    if results.get('google_ai_overview'):
        ai_candidate = results['google_ai_overview']
        ai_overview_mode = "token_followup"
    elif results.get('google_ai_overview_probe'):
        ai_candidate = results['google_ai_overview_probe']
        ai_overview_mode = "fallback_without_location"
    elif primary_results.get('ai_overview'):
        ai_candidate = primary_results['ai_overview']
        ai_overview_mode = "direct_in_main"
    else:
        ai_candidate = {}
        ai_overview_mode = "not_present"
    # google_ai_overview returns a full response envelope with ai_overview nested.
    ai_overview_data = ai_candidate.get("ai_overview", ai_candidate)
    if not ai_overview_data:
        ai_overview_mode = "not_present"

    related_ai_items = []
    for page in results.get("google_related_questions", []) or []:
        for rq_item in page.get("related_questions", []) or []:
            if rq_item.get("type") == "ai_overview":
                related_ai_items.append(rq_item)

    related_ai_text = None
    if related_ai_items:
        related_ai_text = _extract_text_blocks_text(related_ai_items[0])

    # B. Don't overload "Has_AI_Overview"
    unlocated = ai_overview_mode == "fallback_without_location"
    metrics["AI_Overview_Mode"] = ai_overview_mode
    # True only for an overview on the SERP this run actually asked for. An
    # overview only the un-located probe returned gets its own flag: it is
    # evidence that Google has an overview for the words, not that one
    # appears for a searcher in this market.
    metrics["Has_Main_AI_Overview"] = bool(ai_overview_data) and not unlocated
    metrics["Has_Unlocated_AI_Overview"] = bool(ai_overview_data) and unlocated
    if unlocated:
        parsing_warnings.append({**common_fields, "Module": "ai_overview",
                                 "Field": "Has_Main_AI_Overview",
                                 "Message": (
                                     "The located SERP returned no AI "
                                     "Overview; this one came from the "
                                     "un-located fallback probe, so it is "
                                     "not charged as AIO exposure for this "
                                     "market")})

    ai_overview_text = ai_overview_data.get("snippet") or _extract_text_blocks_text(ai_overview_data)

    if not ai_overview_text:
        parsing_warnings.append({**common_fields, "Module": "ai_overview",
                                "Field": "snippet", "Message": "AI Overview snippet not found"})

    metrics["AI_Overview"] = ai_overview_text or related_ai_text or "N/A"
    metrics["AI_Reading_Level"] = calculate_reading_level(
        metrics["AI_Overview"])
    metrics["AI_Sentiment"] = calculate_sentiment(metrics["AI_Overview"])
    metrics["AI_Subjectivity"] = calculate_subjectivity(metrics["AI_Overview"])

    ai_citations = []
    citation_rows = ai_overview_data.get("citations") or ai_overview_data.get("references") or []
    for citation in citation_rows:
        if not isinstance(citation, dict):
            continue
        if not citation.get("link"):
            parsing_warnings.append({**common_fields,
                                     "Module": "ai_citations", "Field": "link", "Message": "Citation link not found"})
        ai_citations.append({**common_fields,
                             "AI_Overview_Mode": ai_overview_mode,
                             "Title": citation.get("title"),
                             "Link": citation.get("link"),
                             "Source": citation.get("source"),
                             })

    # Capture Top 3 Organic Results (as per Project Context)
    for i in range(3):
        rank = i + 1
        if i < len(organic):
            if not organic[i].get("title"):
                parsing_warnings.append({**common_fields, "Module": "organic_results",
                                        "Field": "title", "Message": f"Rank {rank} title not found"})
            # C. Source-of-truth row-level check
            metrics[f"Rank_{rank}_Title"] = organic[i].get("title", "N/A")
            metrics[f"Rank_{rank}_Link"] = organic[i].get("link", "N/A")
            metrics[f"Rank_{rank}_Snippet"] = organic[i].get("snippet", "N/A")
            metrics[f"Rank_{rank}_Position"] = organic[i].get(
                "position", "N/A")
        else:
            metrics[f"Rank_{rank}_Title"] = "N/A"
            metrics[f"Rank_{rank}_Link"] = "N/A"
            metrics[f"Rank_{rank}_Snippet"] = "N/A"
            metrics[f"Rank_{rank}_Position"] = "N/A"

    # --- ALL ORGANIC RESULTS ---
    # P2 — the recovery counts have to reach a reader, not only the log.
    # parsing_warnings is the project's channel for "what the parse could not
    # read": it becomes the Parsing_Warnings sheet and the JSON key of the
    # same name, both checked by validate_xlsx_vs_json.py.
    wrapped_rows = sum(1 for item in organic if item.get("original_link"))
    if wrapped_rows:
        parsing_warnings.append({
            **common_fields, "Module": "organic_results", "Field": "link",
            "Message": (
                f"{wrapped_rows} of {len(organic)} result links arrived as "
                f"Google redirect wrappers; the site was recovered but not "
                f"the ranked page, so page-level figures read Not Measured")})
    for item in organic:
        if item.get("original_link") and not item.get("link"):
            parsing_warnings.append({
                **common_fields, "Module": "organic_results", "Field": "link",
                "Message": (
                    f"Rank {item.get('position', '?')}: the Google redirect "
                    f"wrapper carried no host in any field, so this result "
                    f"has no URL and is excluded from domain, authority and "
                    f"rank analysis")})

    organic_list = []
    for item in organic:
        organic_list.append({**common_fields,
                             "Rank": item.get("position", "N/A"),
                             "Title": item.get("title", "N/A"),
                             # A link recovery could not resolve reads "N/A"
                             # like every other missing field, not a blank cell.
                             "Link": item.get("link") or "N/A",
                             # Google wraps its result links; link_recovery
                             # recovers the site root but not the ranked page,
                             # so page-level enrichment has to know which it is.
                             "Is_Destination_Page": item.get(
                                 "link_is_destination_page", True),
                             # Three states, not two: a site root and a result
                             # with no URL at all are both "not the page", and
                             # only the second means nothing was measured.
                             "Link_Status": link_recovery.link_status(item),
                             "Snippet": item.get("snippet", "N/A"),
                             "Source": item.get("source", "N/A"),
                             "Content_Type": "N/A",
                             "Entity_Type": "N/A",
                             "Word_Count": "N/A",
                             "Rank_Delta": "N/A"
                             })

    # --- 2. PAA INTELLIGENCE (Questions) ---
    paa_list = []

    # Bridge Strategy Triggers — editorial list in serp_vocab.yml (C.4)
    trigger_map = PAA_CATEGORY_TRIGGERS

    metrics["Has_PAA_AI_Overview"] = False

    if "related_questions" in primary_results:
        for i, item in enumerate(primary_results["related_questions"]):
            if not item.get("question"):
                parsing_warnings.append({**common_fields, "Module": "related_questions",
                                        "Field": "question", "Message": "PAA question not found"})
            question_text = item.get("question", "")
            question_lower = question_text.lower() if question_text else ""

            category = "General"
            score = 1

            if question_lower:
                for cat, triggers in trigger_map.items():
                    if any(t in question_lower for t in triggers):
                        category = cat
                        score = 10
                        break

            # Check for AI Overview in PAA
            is_ai_paa = item.get("type") == "ai_overview"
            if is_ai_paa:
                metrics["Has_PAA_AI_Overview"] = True
                # Flatten text blocks if present
                if "text_blocks" in item:
                    # Simple flattening of text blocks
                    item["snippet"] = " ".join(
                        [b.get("text", "") for b in item.get("text_blocks", [])])

            paa_list.append({**common_fields,
                             "Rank": i + 1,
                             "Score": score,
                             "Category": category,
                             "Is_AI_Generated": is_ai_paa,
                             "Question": question_text,
                             "Snippet": item.get("snippet"),
                             "Link": item.get("link")
                             })

    if related_ai_items:
        metrics["Has_PAA_AI_Overview"] = True
        base_rank = len(paa_list)
        for idx, item in enumerate(related_ai_items, start=1):
            text_snippet = _extract_text_blocks_text(item)
            refs = item.get("references", [])
            first_ref = refs[0] if refs and isinstance(refs[0], dict) else {}
            paa_list.append({**common_fields,
                             "Rank": base_rank + idx,
                             "Score": 10,
                             "Category": "General",
                             "Is_AI_Generated": True,
                             "Question": item.get("question"),
                             "Snippet": text_snippet,
                             "Link": first_ref.get("link")
                             })

    # --- 3. STRATEGY EXPANSION (Related Searches & PASF) ---
    # This is the "Gold Mine" for new content ideas
    expansion_list = []

    # A. Standard "Related Searches" (Bottom of page)
    if "related_searches" in primary_results:
        for item in primary_results["related_searches"]:
            expansion_list.append({**common_fields,
                                   "Type": "Related Search",
                                   "Term": item.get("query"),
                                   "Link": item.get("link")
                                   })

    if "discussions_and_forums" in primary_results:
        # Per-thread detail (forum name, date) feeds the brief's outreach
        # surface analysis (Spec: seo_geo_review_20260704.md T.6).
        for item in primary_results["discussions_and_forums"]:
            expansion_list.append({**common_fields,
                                   "Type": "Discussion/Forum",
                                   "Term": item.get("title"),
                                   "Link": item.get("link"),
                                   "Forum": item.get("source"),
                                   "Date": item.get("date")
                                   })

    if "filters" in primary_results:
        for item in primary_results["filters"]:
            expansion_list.append({**common_fields,
                                   "Type": "SERP Filter",
                                   "Term": item.get("name"),
                                   "Link": item.get("link")
                                   })

    # B. "People Also Search For" (Often inside organic results)
    if "inline_people_also_search_for" in primary_results:
        for item in primary_results["inline_people_also_search_for"]:
            expansion_list.append({**common_fields,
                                   "Type": "PASF (Inline)",
                                   "Term": item.get("title"),
                                   "Link": item.get("link")
                                   })

    # C. "People Also Search For" (Knowledge Graph / Box)
    if "people_also_search_for" in primary_results:
        for item in primary_results["people_also_search_for"]:
            expansion_list.append({**common_fields,
                                   "Type": "PASF (Box)",
                                   "Term": item.get("name") or item.get("title"),
                                   "Link": item.get("link")
                                   })

    # --- 4. COMPETITOR RECON (Ads & Maps) ---
    competitor_list = []

    # Ads
    if "ads" in primary_results:
        for ad in primary_results["ads"]:
            if not ad.get("title"):
                parsing_warnings.append({**common_fields,
                                         "Module": "ads", "Field": "title", "Message": "Ad title not found"})
            competitor_list.append({**common_fields,
                                    "Type": "Paid Ad",
                                    "Block_Position": "top" if ad.get("block_position") == "top" else "bottom",
                                    "Name": ad.get("title"),
                                    "Snippet": ad.get("description"),
                                    "Position": ad.get("position"),
                                    "Link": ad.get("link"),
                                    "Sitelinks": json.dumps(ad.get("sitelinks")),
                                    "Callouts": json.dumps(ad.get("callouts"))
                                    })

    # --- 5. LOCAL PACK & MAPS RESULTS ---
    all_local_pack = []
    # a) From the main SERP
    if "local_results" in primary_results and "places" in primary_results["local_results"]:
        for i, place in enumerate(primary_results["local_results"]["places"]):
            if not place.get("title"):
                parsing_warnings.append({**common_fields, "Module": "local_results",
                                        "Field": "title", "Message": "Local Pack title not found"})
            website = place.get("links", {}).get(
                "website") or place.get("website")
            all_local_pack.append({**common_fields,
                                   "Source": "google_serp",
                                   "Rank": i + 1,
                                   "Name": place.get("title"),
                                   "Category": place.get("type"),
                                   "Rating": place.get("rating"),
                                   "Reviews": place.get("reviews"),
                                   "Address": place.get("address"),
                                   "Phone": place.get("phone"),
                                   "Website": website,
                                   "Place_ID": place.get("place_id")
                                   })

    # b) From the dedicated maps results
    maps_results = results.get('google_maps', {})
    if "local_results" in maps_results:
        for i, place in enumerate(maps_results["local_results"]):
            if not place.get("title"):
                parsing_warnings.append({**common_fields,
                                         "Module": "google_maps", "Field": "title", "Message": "Maps title not found"})
            all_local_pack.append({**common_fields,
                                   "Source": "google_maps",
                                   "Rank": i + 1,
                                   "Name": place.get("title"),
                                   "Category": place.get("type"),
                                   "Rating": place.get("rating"),
                                   "Reviews": place.get("reviews"),
                                   "Address": place.get("address"),
                                   "Phone": place.get("phone"),
                                   "Website": place.get("website"),
                                   "Place_ID": place.get("place_id")
                                   })

    return metrics, organic_list, paa_list, expansion_list, competitor_list, all_local_pack, ai_citations, serp_modules, rich_features, parsing_warnings


# Pattern matching functions relocated to pattern_matching.py (I.6)
get_ngrams = pattern_matching.get_ngrams
count_syllables = pattern_matching.count_syllables
calculate_reading_level = pattern_matching.calculate_reading_level
calculate_sentiment = pattern_matching.calculate_sentiment
calculate_subjectivity = pattern_matching.calculate_subjectivity
_dataset_topic_profile = pattern_matching._dataset_topic_profile
_STRATEGIC_PATTERNS_PATH = pattern_matching._STRATEGIC_PATTERNS_PATH
_PATTERN_REQUIRED_FIELDS = pattern_matching._PATTERN_REQUIRED_FIELDS
_validate_strategic_patterns = pattern_matching._validate_strategic_patterns
_load_strategic_patterns = pattern_matching._load_strategic_patterns
analyze_strategic_opportunities = pattern_matching.analyze_strategic_opportunities

# Query variant generation lives in query_variants.py (extracted alongside
# the T.5 situational probes to keep this module under the I.6.3 size cap).
# These binders supply the config-derived arguments.

def _serp_city():
    return feasibility_module.city_of(LOCATION)


def _autocomplete_query_variants(keyword):
    """Build fallback autocomplete queries for long/local phrases."""
    return query_variants.autocomplete_query_variants(keyword, _serp_city())


def _ai_query_alternatives(base_keyword):
    """Generate two AI-likely informational alternatives for a base query.

    Token list and question templates are editorial → serp_vocab.yml (C.4).
    """
    return query_variants.ai_query_alternatives(
        base_keyword, _serp_city(), SERVICE_LIKE_TOKENS, AI_ALTERNATIVE_TEMPLATES
    )


def load_priority_keywords_from_analysis(path):
    if not path or not os.path.exists(path):
        return set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return set()

    priorities = []
    if isinstance(data, dict):
        priorities = data.get("strategic_flags", {}).get("content_priorities", [])

    keywords = set()
    for item in priorities:
        action = item.get("action")
        keyword = (item.get("keyword") or "").strip()
        if keyword and action in get_effective_ai_priority_actions():
            keywords.add(keyword)
    return keywords


def get_ai_priority_keywords():
    if AI_PRIORITY_KEYWORDS_ENV:
        return set(AI_PRIORITY_KEYWORDS_ENV)
    analysis_path = report_paths.from_config(
        CONFIG.get("files", {}).get("output_json", "market_analysis_v2.json"))
    return load_priority_keywords_from_analysis(analysis_path)


def expand_keywords_for_ai(keywords):
    """
    Build query execution list.
    Returns tuples: (query_text, source_keyword, query_label).
    """
    expanded = []
    priority_keywords = get_ai_priority_keywords()
    for keyword in keywords:
        base = (keyword or "").strip()
        if not base:
            continue
        expanded.append((base, base, "A"))
        if not AI_QUERY_ALTERNATIVES_ENABLED:
            continue
        if base not in priority_keywords:
            continue
        ai_alts = _ai_query_alternatives(base)[:2]
        for idx, alt in enumerate(ai_alts, start=1):
            expanded.append((alt, base, f"A.{idx}"))
    return expanded


# --- SITUATIONAL (CONVERSATIONAL) QUERY PROBES ---
# Spec: seo_geo_deferred_spec_v1.md#T.5. "S"-label 6+-word situation-style
# queries measuring the AIO trigger rate by query length. Generation and
# execution logic live in query_variants.py; these binders supply config.

def fetch_situational_probe(query, run_id, probe_index):
    """Single-page SerpAPI fetch for one "S"-label probe.

    Exactly one paid call per probe (gate D-1): no pagination, no maps
    call, no enrichment, and no AI Overview token follow-up. Routed
    through the standard retry wrapper (_fetch_serp_api). Raw response is
    saved under raw/{run_id}/ (gitignored).
    Spec: seo_geo_deferred_spec_v1.md#T.5.
    """
    params = {
        "engine": GOOGLE_ENGINE,
        "q": query,
        "location": LOCATION,
        "hl": GOOGLE_HL,
        "gl": GOOGLE_GL,
        "device": GOOGLE_DEVICE,
        "num": 10,
        "api_key": API_KEY,
    }
    _apply_no_cache(params)
    results = _fetch_serp_api(params)
    if results:
        serp_checkpoint.save_raw_json(run_id, f"situational_probe_{probe_index}", results)
    return results


def run_situational_probes(root_keywords, paa_rows, run_id):
    """Execute the situational probe pass; returns (probe_rows, citation_rows).

    Probe rows (Query_Label "S") feed ONLY the AIO trigger-rate analysis
    and the AI Overview citation rows — no organic rows, no SQLite writes
    (volatility unaffected), no maps calls, no enrichment (T.5.3). With
    the feature disabled this makes zero SerpAPI calls (T.5.1).
    Spec: seo_geo_deferred_spec_v1.md#T.5.
    """
    if not SITUATIONAL_PROBES_ENABLED or SITUATIONAL_MAX_PROBES_PER_RUN <= 0:
        print(f"Situational probes: 0 SerpAPI calls (cap {SITUATIONAL_MAX_PROBES_PER_RUN}; disabled)")
        return [], []

    ordered = query_variants.situational_keyword_order(
        list(root_keywords), SITUATIONAL_KEYWORDS_MODE,
        report_paths.from_config(CONFIG.get("files", {}).get("output_json", "")))
    jobs = query_variants.generate_situational_probes(
        ordered, paa_rows,
        max_total=SITUATIONAL_MAX_PROBES_PER_RUN,
        per_keyword=SITUATIONAL_PROBES_PER_KEYWORD,
        templates=SITUATIONAL_TEMPLATES,
        city=_serp_city(),
        min_words=SITUATIONAL_MIN_WORDS)
    probe_rows, citation_rows = query_variants.execute_situational_probes(
        jobs, run_id, fetch_probe=fetch_situational_probe,
        client_domain=CLIENT_DOMAIN, request_delay=REQUEST_DELAY_SECONDS)

    print(f"Situational probes: {len(jobs)} SerpAPI calls (cap {SITUATIONAL_MAX_PROBES_PER_RUN})")
    return probe_rows, citation_rows


def fetch_autocomplete(keyword):
    """Fetches Google Autocomplete suggestions with fallback variants."""
    variants = _autocomplete_query_variants(keyword)
    merged_suggestions = []
    seen = set()
    last_response = None

    for variant in variants:
        params = {
            "engine": "google_autocomplete",
            "q": variant,
            "gl": GOOGLE_GL,
            "hl": GOOGLE_HL,
            "api_key": API_KEY
        }
        logging.info(f"  - Fetching Autocomplete for '{variant}'...")
        response = _fetch_serp_api(params)
        if not response:
            continue
        last_response = response

        for s in response.get("suggestions", []) or []:
            val = s.get("value") if isinstance(s, dict) else s
            if not val:
                continue
            dedupe_key = val.strip().lower()
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            merged_suggestions.append(s)

        # Keep API usage bounded once we have suggestions.
        if merged_suggestions:
            break

    if not last_response:
        return None

    out = dict(last_response)
    out["suggestions"] = merged_suggestions
    out["query_variants_tried"] = variants
    return out


# Handoff writer relocated to handoff_writer.py (I.6)
_HANDOFF_SCHEMA_PATH = handoff_writer._HANDOFF_SCHEMA_PATH
_HANDOFF_SCHEMA = handoff_writer._HANDOFF_SCHEMA
build_competitor_handoff = handoff_writer.build_competitor_handoff
from moz_competitor import build_handoff_block as moz_competitor_block


# Why specific sheets may be empty. Editorial text, so it lives in glossary.yml
# under `sheet_guidance` (CD.9). Binds at import: patch serp_audit.build_help_rows
# or gir._REPO_ROOT, not generate_insight_report.load_sheet_guidance.
build_help_rows = generate_insight_report.load_sheet_guidance



def load_keywords(input_file):
    """Load keywords from env override or CSV file.

    The body lives in `keyword_input`; this wrapper supplies the module-level
    override so that every caller and test keeps addressing
    `serp_audit.load_keywords`. Moved out on 2026-11-18 because hardening the
    CSV read would have pushed this module past its own line cap, and raising
    a cap to fit a fix is how the cap came to be needed.
    """
    return keyword_input.load_keywords(
        input_file, SINGLE_KEYWORD_OVERRIDE,
        header_tokens=(CONFIG.get("files") or {}).get(
            "keyword_csv_header_tokens"))


def main():
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    # The GUI runs several steps in one process, so a tally left by the
    # previous step would be reported as this run's (P6).
    db_connect.reset_cleanup_failures()
    setup_logging(run_id)
    return serp_checkpoint.tracked_run(run_id, INPUT_FILE, CONFIG, _run)


def _run(run_id):
    if not SERPAPI_AVAILABLE:
        logging.error(
            "Missing dependency: google-search-results (serpapi client). Run: pip install -r requirements.txt"
        )
        return pipeline_status.EXIT_FAILED

    if not API_KEY:
        logging.error(
            "SERPAPI_KEY environment variable not set. Please run: export SERPAPI_KEY='your_key'")
        return pipeline_status.EXIT_FAILED

    print(f"--- STARTING RUN: {run_id} --- keyword file: {INPUT_FILE} "
          f"({'SERP_INPUT_CSV' if os.environ.get('SERP_INPUT_CSV', '').strip() else 'config.yml'})")

    keywords = load_keywords(INPUT_FILE)
    if keywords is None:
        logging.error(f"No keywords loaded from {INPUT_FILE}; nothing to run.")
        return pipeline_status.EXIT_FAILED

    query_jobs = expand_keywords_for_ai(keywords)

    # Initialize Enrichment Modules
    storage = None
    if ENRICHMENT_ENABLED:
        # No `timeout=`: `process_config.apply(CONFIG)` above already
        # resolved `enrichment.timeout_seconds`, and the enricher asks it per
        # request. Passing it here too was the second of two mappings for one
        # setting, and the one the tests did not take (P25, review chunk Y5).
        enricher = UrlEnricher(user_agent=CONFIG.get("enrichment", {}).get("user_agent", "MarketIntelligenceBot/1.0"),
                               eeat_scan_chars=int(CONFIG.get("enrichment", {}).get("eeat_scan_chars", 8000)))
        content_classifier = ContentClassifier()
        entity_classifier = EntityClassifier(override_file=CONFIG.get(
            "files", {}).get("domain_overrides", "domain_overrides.yml"))
        storage = SerpStorage()
        # Params hash updated per keyword later, but run init here
        storage.save_run(run_id, "N/A")

    # Initialize Feasibility / Moz modules
    moz_client = None
    if FEASIBILITY_ENABLED and MOZ_AVAILABLE:
        try:
            moz_client = MozClient.from_config(CONFIG)
            print(f"--- MOZ DA enrichment: ENABLED (client_da={FEASIBILITY_CLIENT_DA}) ---")
        except RuntimeError as e:
            print(f"--- MOZ DA enrichment: DISABLED ({e}) ---")
    elif FEASIBILITY_ENABLED:
        print("--- MOZ DA enrichment: DISABLED (MOZ_TOKEN not set in .env) ---")

    intent_classifier = IntentClassifier()
    print(f"--- Intent classifier: ENABLED ---")

    # Pivot jobs are queued here and processed in a second pass after the main loop
    pending_pivot_jobs: list[tuple[str, str, str]] = []
    all_feasibility: list[dict] = []
    #: One entry per label-A keyword, filled in the fetch loop and consumed by
    #: `decide_pivots` after it (review chunk Y6).
    pending_feasibility: list[dict] = []

    # Data Containers
    all_metrics = []
    all_organic = []
    all_paa = []
    all_expansion = []
    all_competitors = []
    all_local_pack = []
    all_ai_citations = []
    all_serp_modules = []
    all_rich_features = []
    all_parsing_warnings = []
    all_aio_logs = []
    all_autocomplete = []
    failed_queries = []  # B2: every query that produced no usable SERP data

    print(f"--- Base keywords: {len(keywords)} ---")
    print(f"--- LOW API MODE: {LOW_API_MODE} ---")
    print(f"--- BALANCED MODE: {BALANCED_MODE} ---")
    print(f"--- DEEP RESEARCH MODE: {DEEP_RESEARCH_MODE} ---")
    print(f"--- AI query alternatives enabled: {AI_QUERY_ALTERNATIVES_ENABLED} ---")
    print(f"--- Situational probes enabled: {SITUATIONAL_PROBES_ENABLED} "
          f"(cap {SITUATIONAL_MAX_PROBES_PER_RUN}/run) ---")
    print(f"--- no_cache enabled: {NO_CACHE_ENABLED} ---")
    print(f"--- Google max pages: {GOOGLE_MAX_PAGES} | Maps max pages: {MAPS_MAX_PAGES} ---")
    print(f"--- Related-questions AI follow-up: {RELATED_QUESTIONS_AI_FOLLOWUP} ---")
    print(f"--- Related-questions AI max calls: {RELATED_QUESTIONS_AI_MAX_CALLS} ---")
    print(f"--- AI fallback without location: {AI_FALLBACK_WITHOUT_LOCATION} ---")
    print(f"--- Queries to run: {len(query_jobs)} ---")
    print(f"--- AI priority actions for A.1/A.2: {sorted(get_effective_ai_priority_actions())} ---")
    print(f"--- Append location to query: {APPEND_LOCATION_TO_QUERY} | Always fetch Maps: {ALWAYS_FETCH_MAPS} ---")
    print(f"--- BRIDGE STRATEGY: Mapping Symptoms -> Systems ---")

    for i, (keyword, source_keyword, query_label) in enumerate(query_jobs):
        # FN.4 (M9): one keyword's exception rolls back its rows and is counted
        # as failed; the run continues and ends partial.
        _buckets = (all_metrics, all_organic, all_paa, all_expansion, all_competitors,
                    all_local_pack, all_ai_citations, all_serp_modules, all_rich_features,
                    all_parsing_warnings, all_aio_logs, all_autocomplete,
                    pending_feasibility, failed_queries)
        _sizes = [len(b) for b in _buckets]
        try:
            print(f"\n{'='*60}")
            print(
                f"[{i+1}/{len(query_jobs)}] Analyzing ({query_label}) source='{source_keyword}' query='{keyword}'"
            )
            print(f"{'='*60}\n")

            raw_data_dict, aio_log, query_metadata = fetch_serp_data(
                keyword, run_id)
            aio_log["Source_Keyword"] = source_keyword
            aio_log["Query_Label"] = query_label
            aio_log["Executed_Query"] = keyword
            aio_log["Sent_Query"] = query_metadata.get("sent_query")
            all_aio_logs.append(aio_log)

            if not raw_data_dict:
                failed_queries.append({
                    "query": keyword, "source_keyword": source_keyword, "query_label": query_label,
                    # The outcome the fetch reported, not one word for all six:
                    # a resumed run re-pays a call per keyword, so "a fault in
                    # this tool" and "the host never answered" are different
                    # facts to the person deciding whether to resume (P2/P9).
                    "reason": serp_fetch.status_text(
                        query_metadata.get("fetch_status")
                        or serp_fetch.STATUS_TRANSPORT_FAILED)})
            if raw_data_dict:
                m, o, p, e, c, lp, ac, sm, rf, pw = parse_data(
                    keyword, raw_data_dict, query_metadata)
                if not m:
                    failed_queries.append({"query": keyword, "source_keyword": source_keyword,
                                           "query_label": query_label, "reason": "SERP data could not be parsed"})

                # Tag PAA questions with Bowen/medical intent
                for row in p:
                    intent = intent_classifier.classify_paa(row.get("Question", ""))
                    row["Intent_Tag"] = intent["intent"]
                    row["Intent_Confidence"] = intent["confidence"]

                if m:  # Only append if parsing was successful
                    m["Source_Keyword"] = source_keyword
                    m["Query_Label"] = query_label
                    m["Executed_Query"] = keyword
                    all_metrics.append(m)
                    for rows, bucket in (
                            (o, all_organic), (p, all_paa), (e, all_expansion),
                            (c, all_competitors), (lp, all_local_pack), (ac, all_ai_citations),
                            (sm, all_serp_modules), (rf, all_rich_features), (pw, all_parsing_warnings)):
                        for row in rows:
                            row["Source_Keyword"] = source_keyword
                            row["Query_Label"] = query_label
                            row["Executed_Query"] = keyword
                        bucket.extend(rows)

                    # --- ENRICHMENT LOOP ---
                    if not ENRICHMENT_ENABLED:
                        for item in o:
                            enrichment.mark_unmeasured(item, enrichment.DISABLED)
                    if ENRICHMENT_ENABLED:
                        print(f"  - Enriching {len(o)} organic results...")
                        # Update run params hash in storage now that we have it
                        storage.save_run(run_id, query_metadata["params_hash"])

                        fetch_outcomes = {}
                        for item in o:
                            url = item.get("Link")
                            if not url or url == "N/A":
                                enrichment.mark_unmeasured(
                                    item, enrichment.NO_URL)
                                continue

                            # 1. Save basic SERP result to DB. One host form: the
                            # hand-rolled netloc kept the port, the userinfo and
                            # the www. prefix, so the value handed to the
                            # classifier beside this row was not the canonical one
                            # every other table uses (review chunk Y4; chunk Y1
                            # routed eight sites through this and missed one).
                            domain = normalize_domain(url)
                            storage.save_serp_result(
                                run_id, source_keyword, "organic", item.get("Rank"),
                                item.get("Title"), url, domain, item.get("Snippet"),
                                query_label=query_label, sent_query=query_metadata.get("sent_query"),
                            )

                            # 2. Fetch & Enrich URL (Limit to top 5 to save
                            # time/bandwidth for now)
                            try:
                                rank_val = int(item.get("Rank", 99))
                            except (ValueError, TypeError):
                                rank_val = 99

                            # Classify every domain even when we skip HTML
                            # fetching for lower ranks. This avoids treating
                            # "not enriched" as "unclassified" downstream.
                            e_type, e_conf, e_ev = entity_classifier.classify(
                                domain, None)
                            item['Entity_Type'] = e_type
                            storage.save_domain_features(domain, e_type)

                            outcome = enrichment.enrich_row(
                                item, url, rank_val, MAX_URLS_TO_ENRICH,
                                enricher, content_classifier, entity_classifier,
                                storage, domain=domain)
                            fetch_outcomes[outcome] = fetch_outcomes.get(
                                outcome, 0) + 1

                        # P2 — "N of M pages blocked" reaches a reader, not only
                        # the log. parsing_warnings is the project's channel for
                        # what the run could not read.
                        unread = enrichment.unread_fetch_count(fetch_outcomes)
                        attempted = unread + fetch_outcomes.get(
                            enrichment.ENRICHED, 0)
                        if unread:
                            all_parsing_warnings.append({
                                "Root_Keyword": source_keyword,
                                "Run_ID": run_id,
                                "Created_At": query_metadata["created_at"],
                                "Google_URL": query_metadata["google_url"],
                                "Params_Hash": query_metadata["params_hash"],
                                "Source_Keyword": source_keyword,
                                "Query_Label": query_label,
                                "Executed_Query": keyword,
                                "Module": "url_enrichment",
                                "Field": "Fetch_Status",
                                "Message": enrichment.status_text(
                                    "blocked_warning", blocked=unread,
                                    attempted=attempted)})

                    # --- MOZ DA + FEASIBILITY ---
                    if FEASIBILITY_ENABLED and moz_client is not None:
                        keyword_urls = feasibility_module.url_window(
                            o, f"'{source_keyword}' feasibility", logging.warning)

                        if keyword_urls.window:
                            # Both sides of the gap off one provider's scale
                            # (D-M-05), in one cached batch. A window whose every
                            # position is unresolvable still gets a row, with
                            # coverage 0 of N — skipping it dropped the keyword
                            # out of the report with no record (P2).
                            moz_results = {}
                            if keyword_urls.urls:
                                moz_results = moz_client.get_moz_metrics(
                                    feasibility_module.with_client_url(
                                        keyword_urls.urls, CLIENT_DA_URL))
                                moz_client_mod.write_metrics(
                                    o, moz_results, storage, ENRICHMENT_ENABLED)
                            client_da, client_da_source = \
                                feasibility_module.client_da_from_batch(
                                    moz_results, CLIENT_DOMAIN, "moz",
                                    FEASIBILITY_CLIENT_DA, None,
                                    logging.info, logging.warning, CLIENT_DA_SOURCE_CFG)

                            # Entity type per ranking URL for the non-directory
                            # minimum (D6.1). The enrichment loop above classified
                            # every domain, so this needs no second classifier
                            # pass; "N/A" means the classifier could not tell and
                            # stays unknown.
                            entity_by_url = {}
                            for _row in o:
                                _u = _row.get("Link")
                                _e = (_row.get("Entity_Type") or "").strip()
                                if _u and _e and _e.upper() != "N/A":
                                    entity_by_url.setdefault(_u, _e)

                            # One definition of the input set, shared with
                            # run_feasibility.py (D-C-19). `o` is in rank order
                            # because the merged SERP rows are (D-C-01).
                            competitor_das = feasibility_module.competitor_da_window(
                                keyword_urls,
                                lambda u: (moz_results.get(u) or {}).get("da"),
                                client_domain=CLIENT_DOMAIN,
                                # Every domain is classified above, HTML-enriched
                                # or not, so the non-directory minimum (D6.1) is
                                # available in the pipeline too. "N/A" is the
                                # classifier saying it could not tell, which stays
                                # unknown rather than counting as a competitor.
                                entity_for_url=lambda u: entity_by_url.get(u),
                            )
                            # Label-A only: an AI-alternative query (A.1/A.2) is a
                            # different SERP, and its feasibility row used to
                            # overwrite the real keyword's verdict in the report
                            # while the play router kept the A row (D-C-19).
                            #
                            # No gate on `competitor_das`: an empty set means no
                            # competitor DA was measured, and compute_feasibility
                            # reports that as "Not Measured". Skipping the row
                            # instead dropped the keyword out of §5b and out of
                            # keywords_with_feas with no record that it was ever
                            # attempted (P2: surface, never silently drop).
                            if query_label == "A":
                                feas = feasibility_module.compute_feasibility(
                                    client_da, competitor_das,
                                    directory_types=DIRECTORY_ENTITY_TYPES,
                                )
                                # The figures are computed here, where the Moz
                                # batch is in hand. The PIVOT decision is not: it
                                # needs the measured SERP intent and entity
                                # distribution, and `keyword_profiles` does not
                                # exist until every keyword has been fetched. It
                                # was decided here with neither, so the token
                                # guess was the whole gate while the standalone
                                # `run_feasibility.py` passed the verdict the
                                # function documents as outranking it (Y6).
                                # `pivot_pass` decides it after this loop.
                                pending_feasibility.append({
                                    "keyword": source_keyword,
                                    "feas": feas,
                                    "client_da_source": client_da_source,
                                    # Gate the pivot on service intent —
                                    # informational keywords get no neighbourhood
                                    # variant (B.1.d). Still computed per keyword
                                    # here; it is the fallback when no intent was
                                    # measured.
                                    "is_service_like": query_variants.is_service_like(
                                        source_keyword, SERVICE_LIKE_TOKENS,
                                        FEASIBILITY_LOCATION),
                                })

            # --- AUTOCOMPLETE ---
            ac_data = fetch_autocomplete(keyword)
            if ac_data and "suggestions" in ac_data:
                for idx, s in enumerate(ac_data["suggestions"]):
                    # Handle both dict and string formats
                    val = s.get("value") if isinstance(s, dict) else s
                    rel = s.get("relevance") if isinstance(s, dict) else None
                    typ = s.get("type") if isinstance(s, dict) else None

                    all_autocomplete.append({
                        "Run_ID": run_id,
                        "Source_Keyword": source_keyword,
                        "Query_Label": query_label,
                        "Executed_Query": keyword,
                        "Rank": idx + 1,
                        "Suggestion": val,
                        "Relevance": rel,
                        "Type": typ
                    })

                    if ENRICHMENT_ENABLED:
                        storage.save_autocomplete_suggestion(
                            run_id, source_keyword, val, idx + 1, rel, typ)

        except Exception as exc:
            for b, n in zip(_buckets, _sizes):
                del b[n:]
            logging.exception(f"Query '{keyword}' ({query_label}) failed while "
                              f"being processed; its rows were dropped.")
            failed_queries.append({
                "query": keyword, "source_keyword": source_keyword, "query_label": query_label,
                "reason": f"{pipeline_status.PROCESSING_ERROR}: {type(exc).__name__}: {exc}"})
        time.sleep(1.2)  # Polite delay

    # B2: say how many queries produced data, and stop when none did.
    run_fetch_summary = pipeline_status.fetch_summary(len(query_jobs), failed_queries)
    _summary_line = pipeline_status.fetch_summary_line(run_fetch_summary)
    print(f"--- {_summary_line} ---")
    if failed_queries:
        logging.warning(_summary_line)
    if run_fetch_summary["fetched"] == 0:
        logging.error("No query returned usable SERP data; no output files were written.")
        return pipeline_status.EXIT_FAILED

    # --- PIVOT DECISION PASS ---
    # Now that every keyword has been fetched, the measured SERP intent and
    # entity distribution exist, so the pivot is decided on them rather than
    # on a word-list test over the keyword string (review chunk Y6).
    _feas_rows, _pivot_jobs = pivot_pass.decide_pivots(
        pending_feasibility,
        pivot_pass.build_pivot_profiles(
            all_metrics, all_organic, all_paa, all_local_pack,
            all_ai_citations, all_serp_modules, keywords,
            CONFIG, CLIENT_DOMAIN),
        location=FEASIBILITY_LOCATION,
        neighborhoods=FEASIBILITY_NEIGHBORHOODS,
        pivotable_intents=FEASIBILITY_PIVOTABLE_INTENTS,
        local_intent_markers=feasibility_module.resolve_local_intent_markers(SERP_VOCAB),
        pivot_fetch=FEASIBILITY_PIVOT_FETCH,
        storage=storage if ENRICHMENT_ENABLED else None,
        run_id=run_id,
    )
    all_feasibility.extend(_feas_rows)
    pending_pivot_jobs.extend(_pivot_jobs)

    # --- PIVOT KEYWORD FETCH PASS ---
    # Secondary SERP + Maps fetch for Low Feasibility keywords.
    # Maps is included when always_fetch_maps is on (the default) so the
    # local 3-pack can be checked for client domain presence.
    if pending_pivot_jobs:
        print(f"\n{'='*60}")
        print(f"Running {len(pending_pivot_jobs)} pivot keyword fetch(es)...")
        print(f"{'='*60}")

    for p_idx, (pivot_keyword, source_keyword, query_label) in enumerate(pending_pivot_jobs):
        print(f"\n[Pivot {p_idx+1}/{len(pending_pivot_jobs)}] '{pivot_keyword}' "
              f"(from '{source_keyword}')")

        raw_pivot, aio_log_p, meta_p = fetch_serp_data(pivot_keyword, run_id)
        if not raw_pivot:
            logging.warning(f"[Pivot] No data returned for '{pivot_keyword}' — skipping.")
            run_fetch_summary["pivot_failed"].append(pivot_keyword)
            continue

        _, p_organic, _, _, _, p_local_pack, _, _, _, _ = parse_data(
            pivot_keyword, raw_pivot, meta_p
        )

        # Check local pack for client domain — the geographic relevance signal
        client_in_local_pack = feasibility_module.local_pack_presence(
            raw_pivot, p_local_pack, CLIENT_DOMAIN)
        print(f"  [Local pack]{feasibility_module.local_pack_phrase(client_in_local_pack)}")

        # Moz for pivot organic results
        pivot_das = feasibility_module.DAWindow([], 0, 0, 0)
        pivot_client_da, pivot_client_source = None, "not measured (no provider)"
        if moz_client is not None:
            pivot_urls = feasibility_module.url_window(
                p_organic, f"'{pivot_keyword}' pivot feasibility",
                logging.warning)
            if pivot_urls.window:
                pivot_moz = {}
                if pivot_urls.urls:
                    pivot_moz = moz_client.get_moz_metrics(
                        feasibility_module.with_client_url(
                            pivot_urls.urls, CLIENT_DA_URL))
                    moz_client_mod.write_metrics(
                        p_organic, pivot_moz, storage, ENRICHMENT_ENABLED)
                pivot_client_da, pivot_client_source = \
                    feasibility_module.client_da_from_batch(
                        pivot_moz, CLIENT_DOMAIN, "moz",
                        FEASIBILITY_CLIENT_DA, None,
                        logging.info, logging.warning, CLIENT_DA_SOURCE_CFG)
                # The same window as the primary pass (D-C-19).
                pivot_das = feasibility_module.competitor_da_window(
                    pivot_urls,
                    lambda u: (pivot_moz.get(u) or {}).get("da"),
                    client_domain=CLIENT_DOMAIN,
                )

        # An empty window is nothing measured, not zero authority:
        # compute_feasibility reports "Not Measured" (D2a, P1/P14).
        pivot_feas = feasibility_module.compute_feasibility(
            pivot_client_da, pivot_das)

        pivot_feas_row = {
            **pivot_feas,
            "Keyword": pivot_keyword,
            "Source_Keyword": source_keyword,
            "Query_Label": "P",
            "da_provider": "moz",
            "client_da_source": pivot_client_source,
            "Client_In_Local_Pack": client_in_local_pack,
            "pivot_status": "Pivot result",
            "suggested_keyword": None,
            "all_variants": [],
            "strategy": "",
            "original_keyword": source_keyword,
        }
        all_feasibility.append(pivot_feas_row)

        if ENRICHMENT_ENABLED:
            storage.save_feasibility_from_row(
                pivot_feas_row, run_id, "P",
                client_in_local_pack=client_in_local_pack)  # None: not checked

        status_icon = feasibility_module.status_label(
            pivot_feas["feasibility_status"], bare_icon=True)
        print(f"  [Pivot result] {status_icon} {pivot_feas['feasibility_status']} "
              f"gap={pivot_feas['gap']} avg_da={pivot_feas['avg_serp_da']}")

        time.sleep(1.2)

    # --- SITUATIONAL QUERY PROBES (Spec: seo_geo_deferred_spec_v1.md#T.5) ---
    # Run after the main loop so the probes can reuse this run's PAA
    # questions. Probe AIO citations join ai_overview_citations (labeled
    # "S"); probe rows land in their own situational_probes list — they
    # never enter organic rows, intent verdicts, volatility, or the
    # competitor handoff (T.5.3).
    all_situational_probes, _probe_citations = run_situational_probes(
        keywords, all_paa, run_id)
    if _probe_citations:
        all_ai_citations.extend(_probe_citations)

    # --- BING SECONDARY-INDEX CHECK (Spec: seo_geo_deferred_spec_v1.md#G.5) ---
    # One engine=bing visibility call per root keyword; default OFF (D-4).
    # No enrichment/classification of Bing results — visibility only.
    all_bing_rows = bing_check.run_bing_checks(
        keywords, run_id,
        enabled=BING_CHECK_ENABLED,
        num=BING_CHECK_NUM,
        location=LOCATION,
        append_location=APPEND_LOCATION_TO_QUERY,
        fetch_fn=_fetch_serp_api,
        apply_no_cache=_apply_no_cache,
        api_key=API_KEY,
        client_domain=CLIENT_DOMAIN,
        request_delay=REQUEST_DELAY_SECONDS,
    )

    # --- N-GRAM ANALYSIS (SERP Language Patterns) ---
    print("Running N-Gram Analysis (SERP Language Patterns)...")

    # Snippet collection lives in pattern_matching so the report generator can
    # reproduce it exactly from a saved JSON (CD.3). Sources: organic/featured/AIO
    # snippets, paid-ad copy, related searches + derived expansions, autocomplete.
    all_snippets = pattern_matching.collect_snippet_texts(
        overview=all_metrics,
        competitors=all_competitors,
        expansion=all_expansion,
        autocomplete=all_autocomplete,
    )

    bigrams = []
    trigrams = []

    for s in all_snippets:
        bigrams.extend(get_ngrams(s, 2))
        trigrams.extend(get_ngrams(s, 3))

    ngram_results = []
    for term, count in Counter(bigrams).most_common():
        ngram_results.append(
            {"Type": "Bigram", "Phrase": term, "Count": count})
    for term, count in Counter(trigrams).most_common():
        ngram_results.append(
            {"Type": "Trigram", "Phrase": term, "Count": count})

    # Display phrases (CD.3): a SEPARATE human-readable pass over the same
    # snippets. ngram_results above is unchanged — it feeds the Bowen trigger
    # matcher and the word cloud, which want stop words stripped.
    display_phrases = pattern_matching.get_display_phrases(
        all_snippets, keywords=keywords)
    print(f"Display phrases: {len(display_phrases)} kept "
          f"from {len(all_snippets)} snippets "
          f"(keyword-echo phrases excluded).")

    # --- STRATEGIC ANALYSIS (The Bridge) ---
    print("Generating Strategic Recommendations...")
    # The snippet corpus goes in so a fired pattern can say how much of the
    # page set carries its triggers (D6.7 / D-M-26). Without it the report has
    # to print "not quantified", which is what it did for every run before.
    strategic_recs = analyze_strategic_opportunities(
        ngram_results, keywords=keywords, texts=all_snippets)
    print(f"Generated {len(strategic_recs)} strategic recommendations.")

    # --- MERGE RANK DELTAS (Volatility) ---
    if ENRICHMENT_ENABLED:
        print("Calculating Rank Deltas...")
        for line in metrics.apply_rank_deltas(all_organic, run_id):
            print(line)

    # --- VISUALIZATION (Word Cloud) ---
    if VISUALIZATION_AVAILABLE:
        print("Generating Word Cloud...")
        frequencies = {item["Phrase"]: item["Count"] for item in ngram_results}

        if frequencies:
            wc = WordCloud(width=800, height=400,
                           background_color='white').generate_from_frequencies(frequencies)
            plt.figure(figsize=(10, 5))
            plt.imshow(wc, interpolation='bilinear')
            plt.axis("off")
            plt.title("SERP Language Patterns (Competitor Language)")
            plt.savefig("serp_language_wordcloud.png")
            plt.close()
    else:
        print("Skipping Word Cloud generation (libraries not installed).")

    # --- PREPARE DATA FOR JSON & EXCEL ---
    # Split Strategy_Expansion into Related_Searches and Derived_Expansions
    related_searches_data = [
        x for x in all_expansion if x.get("Type") == "Related Search"]
    derived_expansions_data = [
        x for x in all_expansion if x.get("Type") != "Related Search"]
    help_rows = build_help_rows()

    # P2 — a failed database cleanup goes where the run's other "what this
    # could not do" rows go, not only to the log (chunk Y13).
    cleanup_counted = db_connect.cleanup_failure_count()
    cleanup_row = db_connect.cleanup_warning_row(run_id)
    if cleanup_row:
        all_parsing_warnings.append(cleanup_row)

    full_data = {
        "overview": all_metrics,
        "organic_results": all_organic,
        "paa_questions": all_paa,
        "related_searches": related_searches_data,
        "derived_expansions": derived_expansions_data,
        "competitors_ads": all_competitors,
        "serp_language_patterns": ngram_results,
        "serp_display_phrases": display_phrases,
        # The keyword list echo suppression used. Without it a re-render falls
        # back to keyword_profiles.keys(), missing any keyword that produced no
        # profile, and can print phrases this run suppressed (CD.11.3).
        "analysed_keywords": list(keywords or []),
        "strategic_recommendations": strategic_recs,
        "local_pack_and_maps": all_local_pack,
        "ai_overview_citations": all_ai_citations,
        "serp_modules": all_serp_modules,
        "rich_features": all_rich_features,
        "parsing_warnings": all_parsing_warnings,
        "aio_logs": all_aio_logs,
        "autocomplete_suggestions": all_autocomplete,
        "help_guide": help_rows,
        "keyword_feasibility": all_feasibility,
        "situational_probes": all_situational_probes,
        "bing_visibility": all_bing_rows,
        "fetch_summary": serp_checkpoint.fetch_summary(run_fetch_summary),
    }

    # --- BUILD KEYWORD_PROFILES ---
    # Compute serp_intent, title_patterns, and mixed_intent_strategy for every
    # keyword and embed them in full_data before writing, so the audit JSON is
    # the authoritative source of these fields (not just an in-memory artifact
    # of generate_content_brief.py). Spec v2 DoD criterion #3.
    print("Building keyword_profiles and strategic_flags...")
    # D4.12 / FN.1: one builder, shared with refresh_analysis_outputs.py, so a
    # rebuild after re-classification uses the same settings as the run.
    # FN.7: a block that could not be built makes the run partial, not OK.
    missing_blocks = brief_data_extraction.attach_derived_blocks(
        full_data, CONFIG, client_domain=CLIENT_DOMAIN)
    if not missing_blocks:
        print(f"Built keyword_profiles for {len(full_data['keyword_profiles'])} keywords.")

    outputs_written = {"json": False, "xlsx": False, "md": False, "handoff": False}  # B3
    print(f"Saving JSON to {OUTPUT_JSON}...")
    try:
        with open(OUTPUT_JSON, 'w', encoding='utf-8') as f:
            json.dump(full_data, f, indent=2, ensure_ascii=False)

        # Save normalized audit trail (per requirements)
        norm_dir = "normalized"
        os.makedirs(norm_dir, exist_ok=True)
        norm_path = f"{norm_dir}/{run_id}.serp_norm.json"
        with open(norm_path, 'w', encoding='utf-8') as f:
            json.dump(full_data, f, indent=2, ensure_ascii=False)
        print(f"Saved normalized audit to {norm_path}")
        outputs_written["json"] = True
    except Exception as e:
        logging.error(f"Error saving JSON file: {e}")

    # --- COMPETITOR HANDOFF (Tool 2 contract) ---
    _at_cfg = CONFIG.get("audit_targets", {})
    _handoff_n = int(_at_cfg.get("n", 10))
    _omit_from_audit = list(_at_cfg.get("omit_from_audit", []))
    _client_brand_names = CONFIG.get("analysis_report", {}).get("client_name_patterns", [])
    _run_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _slug = _derive_output_slug(INPUT_FILE)
    _ts_short = datetime.now().strftime("%Y%m%d_%H%M")
    _handoff_path = os.path.join(
        os.path.dirname(OUTPUT_JSON),
        f"competitor_handoff_{_slug}_{_ts_short}.json",
    )
    print("Building competitor handoff for Tool 2...")
    _moz_competitor = moz_competitor_block(
        CONFIG, all_organic, CLIENT_DOMAIN, _omit_from_audit
    )
    _handoff = build_competitor_handoff(
        all_organic,
        run_id=run_id,
        run_timestamp=_run_ts,
        client_domain=CLIENT_DOMAIN,
        client_brand_names=_client_brand_names,
        n=_handoff_n,
        omit_from_audit=_omit_from_audit,
        moz_competitor=_moz_competitor,
    )
    if _handoff is not None:
        try:
            with open(_handoff_path, "w", encoding="utf-8") as _hf:
                json.dump(_handoff, _hf, indent=2, ensure_ascii=False)
            print(f"Saved competitor handoff to {_handoff_path} ({len(_handoff['targets'])} targets)")
            outputs_written["handoff"] = True
        except Exception as _he:
            logging.error(f"Error saving competitor handoff: {_he}")
    else:
        logging.error("Competitor handoff NOT written due to schema validation failure.")

    # --- INJECT SERP INTENT COLUMNS INTO OVERVIEW + BUILD DETAIL SHEET ---
    _kw_profiles = full_data.get("keyword_profiles", {})
    _serp_intent_detail_rows = []
    for _m in all_metrics:
        _kw = _m.get("Root_Keyword") or _m.get("Source_Keyword") or ""
        _p = _kw_profiles.get(_kw, {})
        _si = _p.get("serp_intent") or {}
        _tp = _p.get("title_patterns") or {}
        _pi = _si.get("primary_intent")
        _m["Primary_Intent"] = intent_verdict.intent_cell(_pi)
        _m["Intent_Confidence"] = _si.get("confidence", "")
        _m["Mixed_Intent_Strategy"] = _p.get("mixed_intent_strategy") or ""
        _ev = _si.get("evidence") or {}
        _dist = _si.get("intent_distribution") or {}
        _serp_intent_detail_rows.append({
            "Root_Keyword": _kw,
            "Run_ID": _m.get("Run_ID", ""),
            "Primary_Intent": intent_verdict.intent_cell(_pi),
            "Is_Mixed": _si.get("is_mixed", False),
            "Mixed_Components": ", ".join(_si.get("mixed_components") or []),
            "Confidence": _si.get("confidence", ""),
            "Organic_URL_Count": _ev.get("organic_url_count", 0),
            "Classified_Count": _ev.get("classified_organic_url_count", 0),
            "Informational_Count": _dist.get("informational", 0),
            "Commercial_Investigation_Count": _dist.get("commercial_investigation", 0),
            "Transactional_Count": _dist.get("transactional", 0),
            "Navigational_Count": _dist.get("navigational", 0),
            "Local_Count": _dist.get("local", 0),
            "Uncategorised_Count": _ev.get("uncategorised_organic_url_count", 0),
            "Local_Pack_Present": _ev.get("local_pack_present", False),
            "Title_Dominant_Pattern": _tp.get("dominant_pattern") or "",
        })

    print("Saving to Excel...")
    try:
        with pd.ExcelWriter(OUTPUT_FILE, engine='openpyxl') as writer:
            pd.DataFrame(all_metrics).to_excel(
                writer, sheet_name="Overview", index=False)
            pd.DataFrame(all_organic).to_excel(
                writer, sheet_name="Organic_Results", index=False)
            pd.DataFrame(all_paa).to_excel(
                writer, sheet_name="PAA_Questions", index=False)
            pd.DataFrame(related_searches_data).to_excel(
                writer, sheet_name="Related_Searches", index=False)
            pd.DataFrame(derived_expansions_data).to_excel(
                writer, sheet_name="Derived_Expansions", index=False)
            pd.DataFrame(all_competitors).to_excel(
                writer, sheet_name="Competitors_Ads", index=False)
            pd.DataFrame(ngram_results).to_excel(
                writer, sheet_name="SERP_Language_Patterns", index=False)
            pd.DataFrame(strategic_recs).to_excel(
                writer, sheet_name="Strategic_Recommendations", index=False)
            pd.DataFrame(all_local_pack).to_excel(
                writer, sheet_name="Local_Pack_and_Maps", index=False)
            pd.DataFrame(all_ai_citations).to_excel(
                writer, sheet_name="AI_Overview_Citations", index=False)
            pd.DataFrame(all_serp_modules).to_excel(
                writer, sheet_name="SERP_Modules", index=False)
            pd.DataFrame(all_rich_features).to_excel(
                writer, sheet_name="Rich_Features", index=False)
            pd.DataFrame(all_parsing_warnings).to_excel(
                writer, sheet_name="Parsing_Warnings", index=False)
            pd.DataFrame(all_aio_logs).to_excel(
                writer, sheet_name="AIO_Logs", index=False)
            pd.DataFrame(all_autocomplete).to_excel(
                writer, sheet_name="Autocomplete_Suggestions", index=False)
            # This content was a Python literal until CD.9 and could not fail.
            # It now comes through a swallowing loader, so an empty result is a
            # silent loss of pre-existing content, not a cosmetic one — say so
            # (the Glossary sibling below already does).
            if not help_rows:
                logging.warning(
                    "glossary.yml sheet_guidance produced no rows — the workbook "
                    "ships without its Help sheet content.")
            pd.DataFrame(help_rows).to_excel(
                writer, sheet_name="Help", index=False)
            # CD.9 — carry the field names' meaning with the file. Headers are
            # NOT renamed: validate_xlsx_vs_json.py checks JSON/xlsx parity
            # column by column, and formulas depend on them.
            _glossary_rows = generate_insight_report.build_glossary_rows()
            if _glossary_rows:
                pd.DataFrame(_glossary_rows).to_excel(
                    writer, sheet_name="Glossary", index=False)
            else:
                logging.warning(
                    "glossary.yml produced no rows — the workbook ships without "
                    "a Glossary sheet.")
            if all_feasibility:
                pd.DataFrame(all_feasibility).to_excel(
                    writer, sheet_name="Keyword_Feasibility", index=False)
            if all_situational_probes:
                pd.DataFrame(all_situational_probes).to_excel(
                    writer, sheet_name="Situational_Probes", index=False)
            if all_bing_rows:
                pd.DataFrame(all_bing_rows).to_excel(
                    writer, sheet_name="Bing_Visibility", index=False)
            if _serp_intent_detail_rows:
                pd.DataFrame(_serp_intent_detail_rows).to_excel(
                    writer, sheet_name="SERP_Intent_Detail", index=False)

        print(f"SUCCESS! Data saved to {OUTPUT_FILE}")
        outputs_written["xlsx"] = True
    except Exception as e:
        logging.error(f"Error saving Excel file (is it open?): {e}")

    print("Generating Markdown Report...")
    try:
        md_content = []

        # 1. Insight Report (D1/AV.1: db_path+run_ts persist ai_aio_exposure + trend on the primary market_analysis path; run_ts from OUTPUT_MD)
        md_content.append(generate_insight_report.generate_report(full_data, db_path=db_connect.database_path(), run_ts=generate_insight_report.aio_exposure.run_ts_from_filename(OUTPUT_MD)))
        md_content.append("\n---\n")

        # 2. Content Briefs (RC.8 — brief sequencing). The assembly lives in
        # generate_insight_report so the documented `--out` re-render produces
        # the same file this does; it used to live here only, and that
        # re-render silently dropped every brief (D4.13 / D-C-12).
        md_content.extend(generate_insight_report.build_content_briefs_section(
            full_data,
            preferred_intents=CONFIG.get("client", {}).get("preferred_intents")))

        with open(OUTPUT_MD, "w", encoding="utf-8") as f:
            f.write("\n".join(md_content))

        print(f"SUCCESS! Report saved to {OUTPUT_MD}")
        outputs_written["md"] = True
    except Exception as e:
        logging.error(f"Error saving Markdown report: {e}")

    print(serp_checkpoint.calls_line(serp_fetch.call_count()))

    # B3: fail the run unless every output was written; only then point
    # config.yml at the new files (run_pipeline.py and the refresh step read it).
    # D4.14: a keyword that returned no SERP data is absent from every output.
    # The run is partial, not failed: the outputs are real for the keywords
    # that did return, so they are kept — but the exit code says so and the
    # run is not stamped as a rank-delta baseline below.
    _incomplete = brief_validation.missing_serp_keywords(full_data)
    exit_code = pipeline_status.finish_run(outputs_written, {
        "json": OUTPUT_JSON, "xlsx": OUTPUT_FILE, "md": OUTPUT_MD, "handoff": _handoff_path},
        config_path=CONFIG_PATH, input_csv=INPUT_FILE, incomplete_keywords=_incomplete,
        missing_blocks=missing_blocks, failed_queries=failed_queries)

    # Stamp only once every output is on disk, so a run that aborted part-way
    # cannot become the baseline later rank deltas use (finding D-C-22).
    if storage is not None and pipeline_status.rank_baseline_ok(
            exit_code, _incomplete, missing_blocks, metrics.primary_queries(failed_queries)):
        try:
            storage.mark_run_completed(run_id)
        except Exception as e:
            logging.error(
                f"Run outputs were written but the completion stamp failed "
                f"({e}): run {run_id} will not be used as a rank-delta "
                f"baseline.")

    # The workbook cannot be amended now it is on disk, and the lines above
    # kept writing to the database (the cold review of chunk Y13).
    db_connect.report_cleanup_failures(
        printer=lambda line: (print(line), logging.warning(line)),
        counted=cleanup_counted)

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
