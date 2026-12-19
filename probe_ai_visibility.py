#!/usr/bin/env python3
"""
probe_ai_visibility.py
~~~~~~~~~~~~~~~~~~~~~~
Standalone AI-engine mention probing: asks Claude and/or Gemini realistic
therapy-seeker questions (with web search / grounding enabled) and measures
whether Living Systems is mentioned in the answer text or cited in the
returned sources — tracked as a per-engine TREND in SQLite, because AI
assistant behaviour swings between model versions (single runs are
snapshots, never conclusions).

Spec: seo_geo_deferred_spec_v1.md#G.1 (decision gate D-2: engines = Claude
AND Gemini, selectable via config `ai_visibility.engines` or the
``--engines`` CLI flag; a missing GEMINI_API_KEY skips that engine with a
warning, never an abort).

Pattern: run_feasibility.py — reads config + the latest market_analysis
JSON, runs any time, no pipeline coupling. The main pipeline never imports
this module.

Usage
-----
::

    python probe_ai_visibility.py                     # cost guard only (no calls)
    python probe_ai_visibility.py --yes               # run all configured engines
    python probe_ai_visibility.py --engines claude --yes
    python probe_ai_visibility.py --json market_analysis_x.json --yes

Cost guard: the script prints the planned call count (questions x engines)
and exits WITHOUT calling any API unless ``--yes`` is passed or
``ai_visibility.assume_yes: true`` is set in config.yml (G.1.5 of the spec's
inherited design principles: paid calls are gated).
"""
from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import report_paths
import re
import sqlite3
import storage
import sys
from datetime import datetime
from urllib.parse import urlparse

import requests
import yaml

import ai_visibility_messages as av_messages
import aivi as aivi_mod
import answer_sentiment as sentiment_mod
from domain_utils import normalize_domain
import brand_match
import brand_mentions as brand_mentions_mod
import citation_table as citation_mod
import engine_recommendations as engine_recs_mod
import engine_transfer as engine_transfer_mod
import foundational_score as foundational_mod
import http_retry
import process_config
import report_llm
from http_retry import post_with_transient_retry
from pattern_matching import load_serp_vocab
from profile_questions import generate as generate_profile_questions
from profile_questions import interleave_by_persona
from profile_questions import load_client_profiles
from profile_questions import placeholder_seeds
import db_connect
from query_variants import (
    flatten_situational_templates,
    situational_template_probes,
)

try:
    from datetime import UTC as _UTC
except ImportError:  # Python < 3.11
    from datetime import timezone as _tz
    _UTC = _tz.utc

try:
    import anthropic
    ANTHROPIC_AVAILABLE = True
except ImportError:
    anthropic = None
    ANTHROPIC_AVAILABLE = False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# Kept equal to run_feasibility.DEFAULT_LOCATION; a test asserts they agree.
DEFAULT_LOCATION = "North Vancouver,British Columbia,Canada"

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VALID_ENGINES = ("claude", "gemini", "openai", "perplexity")

#: Engine defaults for this client (gate Y-D9, user-approved): Gemini + ChatGPT
#: ON (highest audience reach + Google-organic carryover); Perplexity ON (strong
#: referral-click value); Claude available-but-not-default (lowest reach for a
#: small local nonprofit). Every engine still runs only if its API key is
#: present; a missing key skips it with a logged warning, never an abort.
#: Spec: yoast_geo_upgrade_spec_v1.md#Y.2 / #Y.3 (gate Y-D9).
DEFAULT_ENGINES = ["gemini", "openai", "perplexity"]
DEFAULT_MAX_QUESTIONS = 20          # per engine (gate D-2 budget default)
#: Hard ceiling on total paid calls across questions × engines (gate Y-D4).
#: Enforced by the cost guard; over budget aborts with zero calls unless --yes.
DEFAULT_MAX_TOTAL_CALLS = 60
DEFAULT_HISTORY_RUNS = 5
#: Default client slug in client_profiles.yml (Y.5 — one client per deployment).
DEFAULT_CLIENT_SLUG = "living_systems"

# Model ids come from config (ai_visibility.claude_model / gemini_model);
# these are only the fallbacks when the config block is absent.
DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-6"
DEFAULT_CLAUDE_WEB_SEARCH_TOOL = "web_search_20260209"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
#: OpenAI web-search-enabled model + Responses endpoint (Y.2). Model id is
#: read from config (ai_visibility.openai_model); this is only the fallback.
DEFAULT_OPENAI_MODEL = "gpt-4o"
DEFAULT_OPENAI_ENDPOINT = "https://api.openai.com/v1/responses"
DEFAULT_OPENAI_WEB_SEARCH_TOOL = "web_search"
#: Perplexity Sonar search-grounded model + OpenAI-compatible chat endpoint
#: (Y.3). Sonar models return citations; model id read from config
#: (ai_visibility.perplexity_model); this is only the fallback.
DEFAULT_PERPLEXITY_MODEL = "sonar"
DEFAULT_PERPLEXITY_ENDPOINT = "https://api.perplexity.ai/chat/completions"

GEMINI_ENDPOINT_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
#: Documented default only — nothing in this module reads it. The live value
#: is editorial, in `config.yml` under `ai_visibility.timeout_seconds`, and
#: every engine asks `http_retry.llm_timeout()` for it at call time. An LLM
#: with web search routinely takes tens of seconds, which is why it is its own
#: class rather than the API timeout (P4/P25, review chunk Y5). It is the
#: figure `http_retry.DEFAULT_RETRY_POLICY["llm_timeout"]` falls back to, and
#: a guard holds the two equal.
REQUEST_TIMEOUT = 60

PROBE_TABLE = "ai_visibility_probes"

#: Mandatory report caveat (G.1.5): single-run values are snapshots.
SNAPSHOT_CAVEAT = (
    "**Caveat — single-run values are snapshots.** AI assistant answers swing "
    "between model versions and even between identical runs of the same "
    "model. A mention (or absence) in one run is not a stable fact about the "
    "engine; only the per-engine trend across runs is actionable. Do not "
    "change strategy based on a single run."
)


# ---------------------------------------------------------------------------
# Config / input helpers (run_feasibility.py pattern)
# ---------------------------------------------------------------------------

def _load_env() -> None:
    """Load the repo's ``.env`` without overriding the environment.

    `python-dotenv`, as `serp_audit.py` uses: the hand-rolled reader kept the
    quotes of `KEY="value"`, so a quoted key was sent with its quotes and
    every call was refused (finish_spec_v1.md#FN.14).
    """
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
                override=False)


def sentiment_plan_note(config, max_total_calls, probe_calls):
    """The plan line's sentence on sentiment calls (finish_spec_v1.md#FN.12).

    Sentiment spends what the probe calls leave of `max_total_calls`. When the
    probe uses all of it, sentiment is on and classifies nothing; the run used
    to say nothing, and the report then read "not measured" for every brand.
    """
    if not sentiment_mod.is_enabled((config or {}).get("sentiment") or {}):
        return av_messages.line(
            "sentiment_plan_off",
            "Sentiment classification is off (sentiment.enabled: false); "
            "no sentiment calls will be made.")
    budget = max(0, max_total_calls - probe_calls)
    if budget == 0:
        return av_messages.line(
            "sentiment_plan_zero",
            "Sentiment is on but its call budget is 0: the {probe} probe calls "
            "use the whole max_total_calls ceiling ({ceiling}), so no answer "
            "will be classified. Raise ai_visibility.max_total_calls to "
            "measure it.", probe=probe_calls, ceiling=max_total_calls)
    return av_messages.line(
        "sentiment_plan_budget",
        "Sentiment may use up to {budget} more call(s) (max_total_calls "
        "{ceiling} less {probe} probe calls).",
        budget=budget, ceiling=max_total_calls, probe=probe_calls)


#: Which key-registry provider supplies each engine's key when the
#: environment carries none. Overridable from `config.yml`
#: `ai_visibility.key_registry_providers` — WHICH of the registry's providers
#: this tool may spend is the owner's decision, not the code's.
DEFAULT_KEY_REGISTRY_PROVIDERS = {
    "ANTHROPIC_API_KEY": "anthropic",
    "OPENAI_API_KEY": "openai-serp",
    "GEMINI_API_KEY": "gemini-serp",
}

#: One record per engine variable: where its key came from, or why there is
#: none. `source` is "environment", "key_registry" or "absent".
KEY_SOURCE_ENVIRONMENT = "environment"
KEY_SOURCE_REGISTRY = "key_registry"
KEY_SOURCE_ABSENT = "absent"


def fill_keys_from_registry(av_config: dict, env=None) -> list[dict]:
    """Fill engine keys the environment does not carry from the shared registry.

    The four engines each read an environment variable, while content-brief
    generation reads the shared key registry (`~/.config/llm/keys.json`)
    through `report_llm`. On a machine where the registry holds a usable key
    and `.env` does not, the brief was written and every engine skipped with
    "KEY is not set" — the key existed and this tool could not see it. The
    registry is the one home for a key, so the probe reads it too rather than
    the owner keeping a second copy in `.env` that can go stale.

    **The environment always wins.** A key deliberately placed in `.env` for
    this tool is never overridden by a registry default.

    A provider named here must be one whose key works against the engine's
    OWN endpoint: the probes call Anthropic, Gemini, OpenAI and Perplexity
    directly and ignore a registry `base_url`, so a proxy provider's key
    would authenticate nowhere. That is why the map is config and not a
    guess from the dialect.

    Returns one record per variable rather than logging and moving on, so the
    caller can report how many engines got a key and name the reason for each
    that did not (P2 — the count and the cause, not the remainder as the
    whole). No record contains a key.
    """
    env = os.environ if env is None else env
    mapping = av_config.get("key_registry_providers")
    if not isinstance(mapping, dict) or not mapping:
        mapping = DEFAULT_KEY_REGISTRY_PROVIDERS
    records: list[dict] = []
    registry = None
    registry_failure: str | None = None
    for var, provider_name in mapping.items():
        var = str(var).strip()
        if not var:
            continue
        if (env.get(var) or "").strip():
            records.append({"env_var": var, "provider": None,
                            "source": KEY_SOURCE_ENVIRONMENT, "reason": None})
            continue
        name = str(provider_name or "").strip()
        if not name:
            records.append({
                "env_var": var, "provider": None, "source": KEY_SOURCE_ABSENT,
                "reason": ("no key-registry provider is configured for it in "
                           "ai_visibility.key_registry_providers")})
            continue
        if registry is None and registry_failure is None:
            registry = report_llm.load_registry()
            if registry is None:
                registry_failure = ("the shared key registry "
                                    "(global-api-config) was not found")
        if registry is None:
            records.append({"env_var": var, "provider": name,
                            "source": KEY_SOURCE_ABSENT,
                            "reason": registry_failure})
            continue
        try:
            provider = registry.get_provider(name)
            key = str(getattr(provider, "api_key", "") or "").strip()
        except Exception as exc:        # noqa: BLE001 - reported, never raised
            records.append({"env_var": var, "provider": name,
                            "source": KEY_SOURCE_ABSENT,
                            "reason": f"{type(exc).__name__}: {exc}"})
            continue
        if not key:
            records.append({
                "env_var": var, "provider": name, "source": KEY_SOURCE_ABSENT,
                "reason": f"registry provider '{name}' has no api_key"})
            continue
        env[var] = key
        records.append({"env_var": var, "provider": name,
                        "source": KEY_SOURCE_REGISTRY, "reason": None})
    return records


def log_key_sources(records: list[dict]) -> None:
    """Say which engines got a key and name the reason for each that did not."""
    filled = [r for r in records if r["source"] == KEY_SOURCE_REGISTRY]
    absent = [r for r in records if r["source"] == KEY_SOURCE_ABSENT]
    for rec in filled:
        logger.info("%s supplied by key-registry provider '%s'.",
                    rec["env_var"], rec["provider"])
    for rec in absent:
        logger.warning("%s is not set and could not be filled: %s",
                       rec["env_var"], rec["reason"])
    if absent:
        logger.warning(
            "%d of %d engine key(s) unavailable — those engines will be "
            "skipped and reported as not measured, not as a zero.",
            len(absent), len(records))


def _load_config(config_path: str | None = None) -> dict:
    """The config, with the outbound retry policy applied to this process.

    Every entry point that makes outbound calls applies it, not just
    `serp_audit.py`: a `config.yml http_retry` block that changed one script's
    behaviour and silently did nothing in the other three is worse than no
    setting at all (P5 — a class of calls is configured together, review
    chunk Y4's cold review).
    """
    # No path named means the repo's own config.yml, not the cwd's: the
    # default was the bare `"config.yml"`, so starting the tool from
    # another directory found no config and reset every policy, the
    # configured database among them (the cold review of chunk Y12).
    config_path = process_config.config_path(config_path)
    if not os.path.exists(config_path):
        process_config.apply(None)
        return {}
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    process_config.apply(config)
    return config


def _latest_analysis_json(config: dict) -> str | None:
    """Latest market_analysis_*.json: config files.output_json, else newest on disk."""
    configured = report_paths.from_config((config.get("files", {}) or {}).get("output_json"))
    if configured and os.path.exists(configured):
        return configured
    candidates = glob.glob(os.path.join(report_paths.reports_dir(), "market_analysis_*.json"))
    if not candidates:
        return None
    return max(candidates, key=os.path.getmtime)


def _derive_output_path(json_path: str) -> str:
    base = os.path.basename(json_path or "report.json")
    slug = re.sub(r"^market_analysis_", "", base)
    slug = re.sub(r"(?:_\d{8}_\d{4})?\.json$", "", slug) or "report"
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")
    return report_paths.report_path(f"ai_visibility_{slug}_{timestamp}.md")


# ---------------------------------------------------------------------------
# Engine selection (G.1.4)
# ---------------------------------------------------------------------------

def resolve_engines(cli_engines: str | None, av_config: dict) -> list[str]:
    """Resolve the engine list: --engines CLI flag overrides config.

    Unknown engine names raise SystemExit with a message listing the valid
    options (G.1.4). Spec: seo_geo_deferred_spec_v1.md#G.1, gate D-2.
    """
    if cli_engines:
        engines = [e.strip().lower() for e in cli_engines.split(",") if e.strip()]
    else:
        engines = [str(e).strip().lower() for e in (av_config.get("engines") or DEFAULT_ENGINES)]
    deduped: list[str] = []
    for engine in engines:
        if engine not in deduped:
            deduped.append(engine)
    unknown = [e for e in deduped if e not in VALID_ENGINES]
    if unknown:
        raise SystemExit(
            f"Unknown engine(s): {', '.join(unknown)}. "
            f"Valid options: {', '.join(VALID_ENGINES)}."
        )
    if not deduped:
        raise SystemExit(
            f"No engines selected. Valid options: {', '.join(VALID_ENGINES)}."
        )
    return deduped


# ---------------------------------------------------------------------------
# Engine probes (AiEngineProbe protocol: ask(question) ->
#   {"answer_text", "source_urls", "model_id"})
# ---------------------------------------------------------------------------

class ClaudeProbe:
    """Anthropic probe with the web search server tool enabled.

    Client-construction conventions follow brief_llm.py (env API key,
    model id from config — never hardcoded).
    Spec: seo_geo_deferred_spec_v1.md#G.1.
    """

    def __init__(self, model: str, web_search_tool: str = DEFAULT_CLAUDE_WEB_SEARCH_TOOL,
                 max_tokens: int = 2048, max_searches: int = 3) -> None:
        if not ANTHROPIC_AVAILABLE:
            raise RuntimeError("anthropic package not installed.")
        api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set.")
        self.model = model
        self.web_search_tool = web_search_tool
        self.max_tokens = max_tokens
        self.max_searches = max_searches
        # The SDK's own default is ten minutes per call with its own retries,
        # so without this one engine of the four was outside the configured
        # LLM wait entirely (P5, cold review of chunk Y5). Resolved per
        # request, not here, because the config may be applied after the probe
        # is constructed.
        self._api_key = api_key

    @property
    def _client(self):
        """A client carrying this process's configured LLM timeout."""
        return anthropic.Anthropic(api_key=self._api_key,
                                   timeout=http_retry.llm_timeout())

    def ask(self, question: str) -> dict:
        response = self._client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            tools=[{
                "type": self.web_search_tool,
                "name": "web_search",
                "max_uses": self.max_searches,
            }],
            messages=[{"role": "user", "content": question}],
        )
        texts: list[str] = []
        urls: list[str] = []
        for block in response.content:
            block_type = getattr(block, "type", "")
            if block_type == "text":
                text = getattr(block, "text", None)
                if text:
                    texts.append(text)
                for citation in (getattr(block, "citations", None) or []):
                    url = getattr(citation, "url", None)
                    if url:
                        urls.append(str(url))
            elif block_type == "web_search_tool_result":
                content = getattr(block, "content", None)
                # On tool errors `content` is a single error object, not a
                # list of web_search_result items — skip it.
                if isinstance(content, list):
                    for item in content:
                        url = getattr(item, "url", None)
                        if url:
                            urls.append(str(url))
        return {
            "answer_text": "\n".join(texts).strip(),
            "source_urls": list(dict.fromkeys(urls)),
            "model_id": str(getattr(response, "model", self.model)),
        }


class GeminiProbe:
    """Gemini probe via plain REST (requests + http_retry) with Google
    Search grounding enabled — no google SDK dependency.

    API key from the optional GEMINI_API_KEY env var; a missing key raises
    RuntimeError, which build_probes() converts into a logged
    skip-with-warning (gate D-2: never an abort).
    Spec: seo_geo_deferred_spec_v1.md#G.1.
    """

    def __init__(self, model: str) -> None:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set.")
        self.model = model
        self._api_key = api_key

    def ask(self, question: str) -> dict:
        url = f"{GEMINI_ENDPOINT_BASE}/{self.model}:generateContent"
        payload = {
            "contents": [{"role": "user", "parts": [{"text": question}]}],
            "tools": [{"google_search": {}}],
        }
        headers = {
            "x-goog-api-key": self._api_key,
            "Content-Type": "application/json",
        }
        response = post_with_transient_retry(
            "Gemini", url, headers, payload,
            batch_desc=f"probe question ({self.model})",
            timeout=http_retry.llm_timeout(),
            post=requests.post,
        )
        if response is None:
            raise RuntimeError("Gemini request failed at the network layer.")
        if not response.ok:
            raise RuntimeError(f"Gemini returned HTTP {response.status_code}: {response.text[:200]}")
        data = response.json()
        candidates = data.get("candidates") or []
        candidate = candidates[0] if candidates else {}
        parts = ((candidate.get("content") or {}).get("parts")) or []
        answer = "\n".join(p.get("text", "") for p in parts if p.get("text"))
        urls: list[str] = []
        grounding = candidate.get("groundingMetadata") or {}
        for chunk in (grounding.get("groundingChunks") or []):
            uri = ((chunk.get("web") or {}).get("uri")) if isinstance(chunk, dict) else None
            if uri:
                urls.append(str(uri))
        return {
            "answer_text": answer.strip(),
            "source_urls": list(dict.fromkeys(urls)),
            "model_id": str(data.get("modelVersion") or self.model),
        }


class ChatGPTProbe:
    """OpenAI / ChatGPT probe via the Responses API with the web_search server
    tool enabled — plain REST (requests + http_retry), no openai SDK.

    Answers reflect live retrieval; source URLs are taken from the
    ``url_citation`` annotations on the assistant message and, when present,
    the ``web_search_call`` item's ``action.sources`` list. Client-construction
    conventions follow ClaudeProbe (env API key, model id from config — never
    hardcoded). A missing OPENAI_API_KEY raises RuntimeError, which
    build_probes() converts into a logged skip-with-warning (gate Y-D2/Y-D9:
    never an abort).

    API surface confirmed 2026-07 against OpenAI's live docs: the Responses
    endpoint (``POST /v1/responses``) exposes web search via the ``web_search``
    tool and returns inline citations as ``url_citation`` annotations (each
    carrying ``url`` and ``title``). The endpoint and tool name are
    parameterised in config so the parser tracks the current surface without a
    code change.
    Spec: yoast_geo_upgrade_spec_v1.md#Y.2.
    """

    def __init__(self, model: str, endpoint: str = DEFAULT_OPENAI_ENDPOINT,
                 web_search_tool: str = DEFAULT_OPENAI_WEB_SEARCH_TOOL,
                 max_output_tokens: int = 2048) -> None:
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set.")
        self.model = model
        self.endpoint = endpoint
        self.web_search_tool = web_search_tool
        self.max_output_tokens = max_output_tokens
        self._api_key = api_key

    def ask(self, question: str) -> dict:
        payload = {
            "model": self.model,
            "input": question,
            "tools": [{"type": self.web_search_tool}],
            "max_output_tokens": self.max_output_tokens,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        response = post_with_transient_retry(
            "OpenAI", self.endpoint, headers, payload,
            batch_desc=f"probe question ({self.model})",
            timeout=http_retry.llm_timeout(),
            post=requests.post,
        )
        if response is None:
            raise RuntimeError("OpenAI request failed at the network layer.")
        if not response.ok:
            raise RuntimeError(
                f"OpenAI returned HTTP {response.status_code}: {response.text[:200]}")
        data = response.json()
        texts: list[str] = []
        urls: list[str] = []
        for item in data.get("output") or []:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type == "message":
                for block in item.get("content") or []:
                    if not isinstance(block, dict):
                        continue
                    text = block.get("text")
                    if text:
                        texts.append(text)
                    for ann in block.get("annotations") or []:
                        if not isinstance(ann, dict):
                            continue
                        if ann.get("type") == "url_citation":
                            url = ann.get("url")
                            if url:
                                urls.append(str(url))
            elif item_type == "web_search_call":
                # The complete list of consulted sources (superset of the
                # inline citations) when the account exposes it.
                action = item.get("action") or {}
                for src in action.get("sources") or []:
                    url = src.get("url") if isinstance(src, dict) else None
                    if url:
                        urls.append(str(url))
        # Fallback for the flat convenience field some responses include.
        if not texts and data.get("output_text"):
            texts.append(str(data["output_text"]))
        return {
            "answer_text": "\n".join(texts).strip(),
            "source_urls": list(dict.fromkeys(urls)),
            "model_id": str(data.get("model") or self.model),
        }


class PerplexityProbe:
    """Perplexity probe via the OpenAI-compatible chat/completions endpoint
    with a Sonar (search-grounded) model — plain REST (requests + http_retry).

    Sonar models return explicit citations, making Perplexity a high-signal
    target for the ``cited`` metric. Citations are mapped into ``source_urls``:
    the response's top-level ``search_results`` (objects with ``url``) are
    preferred, with the flat ``citations`` list (URL strings) merged in.
    Model id from config (ai_visibility.perplexity_model); API key from
    PERPLEXITY_API_KEY; a missing key raises RuntimeError → logged
    skip-with-warning (gate Y-D3/Y-D9).

    API surface confirmed 2026-07 against Perplexity's live docs: the
    OpenAI-compatible ``POST /chat/completions`` endpoint returns the answer in
    ``choices[0].message.content`` plus a top-level ``search_results`` array and
    a ``citations`` array of URLs. Endpoint parameterised in config.
    Spec: yoast_geo_upgrade_spec_v1.md#Y.3.
    """

    def __init__(self, model: str, endpoint: str = DEFAULT_PERPLEXITY_ENDPOINT,
                 max_tokens: int = 2048) -> None:
        api_key = os.getenv("PERPLEXITY_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("PERPLEXITY_API_KEY is not set.")
        self.model = model
        self.endpoint = endpoint
        self.max_tokens = max_tokens
        self._api_key = api_key

    def ask(self, question: str) -> dict:
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": question}],
            "max_tokens": self.max_tokens,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        response = post_with_transient_retry(
            "Perplexity", self.endpoint, headers, payload,
            batch_desc=f"probe question ({self.model})",
            timeout=http_retry.llm_timeout(),
            post=requests.post,
        )
        if response is None:
            raise RuntimeError("Perplexity request failed at the network layer.")
        if not response.ok:
            raise RuntimeError(
                f"Perplexity returned HTTP {response.status_code}: {response.text[:200]}")
        data = response.json()
        choices = data.get("choices") or []
        message = (choices[0].get("message") or {}) if choices else {}
        answer = str(message.get("content") or "")
        urls: list[str] = []
        # Structured search_results (preferred — carries title + url).
        for result in data.get("search_results") or []:
            url = result.get("url") if isinstance(result, dict) else None
            if url:
                urls.append(str(url))
        # Flat citations list (URL strings) — merge in, de-duplicated below.
        for citation in data.get("citations") or []:
            if isinstance(citation, str) and citation:
                urls.append(citation)
            elif isinstance(citation, dict) and citation.get("url"):
                urls.append(str(citation["url"]))
        return {
            "answer_text": answer.strip(),
            "source_urls": list(dict.fromkeys(urls)),
            "model_id": str(data.get("model") or self.model),
        }


def build_probes(engines: list[str], av_config: dict) -> tuple[dict, list[dict]]:
    """Construct one probe per selected engine.

    Returns (probes, skipped). A missing API key (or missing anthropic
    package) skips that engine with a logged warning — never an abort
    (G.1.4, gate D-2).
    """
    probes: dict[str, object] = {}
    skipped: list[dict] = []
    for engine in engines:
        try:
            if engine == "claude":
                probes[engine] = ClaudeProbe(
                    model=av_config.get("claude_model", DEFAULT_CLAUDE_MODEL),
                    web_search_tool=av_config.get(
                        "claude_web_search_tool", DEFAULT_CLAUDE_WEB_SEARCH_TOOL),
                )
            elif engine == "gemini":
                probes[engine] = GeminiProbe(
                    model=av_config.get("gemini_model", DEFAULT_GEMINI_MODEL),
                )
            elif engine == "openai":
                probes[engine] = ChatGPTProbe(
                    model=av_config.get("openai_model", DEFAULT_OPENAI_MODEL),
                    endpoint=av_config.get(
                        "openai_endpoint", DEFAULT_OPENAI_ENDPOINT),
                    web_search_tool=av_config.get(
                        "openai_web_search_tool", DEFAULT_OPENAI_WEB_SEARCH_TOOL),
                )
            elif engine == "perplexity":
                probes[engine] = PerplexityProbe(
                    model=av_config.get(
                        "perplexity_model", DEFAULT_PERPLEXITY_MODEL),
                    endpoint=av_config.get(
                        "perplexity_endpoint", DEFAULT_PERPLEXITY_ENDPOINT),
                )
        except RuntimeError as exc:
            logger.warning("Skipping engine '%s': %s", engine, exc)
            skipped.append({"engine": engine, "reason": str(exc)})
    return probes, skipped


# ---------------------------------------------------------------------------
# Question set (T.5 output preferred; see spec G.1 required change 2)
# ---------------------------------------------------------------------------

def _root_keywords(data: dict) -> list[str]:
    ordered: list[str] = []
    for row in data.get("overview") or []:
        if row.get("Query_Label") != "A":
            continue
        kw = str(row.get("Source_Keyword") or "").strip()
        if kw and kw not in ordered:
            ordered.append(kw)
    if not ordered:
        for row in data.get("organic_results") or []:
            if row.get("Query_Label") != "A":
                continue
            kw = str(row.get("Source_Keyword") or "").strip()
            if kw and kw not in ordered:
                ordered.append(kw)
    return ordered


def build_question_set(data: dict, templates: list[str], city: str,
                       max_questions: int, min_words: int = 6,
                       profile_questions: list[dict] | None = None) -> list[dict]:
    """Build the probe question list, capped at *max_questions* (per engine).

    Priority order (Y.5 precedence, extending G.1 / T.5):
    **profile questions (Y.1) → T.5 situational probes → 6+-word PAA →
    serp_vocab.yml situational_templates** filled per root keyword. Profile
    questions are the highest-priority source and are AUGMENTATIVE (gate
    Y-D1): when a client profile is present its persona-shaped questions are
    probed first; when absent (``profile_questions`` empty or ``None``) the
    precedence collapses to the original G.1 behaviour exactly.

    Each returned dict carries ``query``, ``source``
    (``profile|situational|paa|template``), and ``persona`` (the profile
    persona label for profile-sourced rows, else ``None``). The ``source``
    label is stored per row so the report can show where each probe came from.

    Spec: yoast_geo_upgrade_spec_v1.md#Y.5 (Y.5.1 profile-first precedence +
    row tagging; regression: no profile ⇒ current G.1 precedence).
    """
    questions: list[dict] = []
    seen: set[str] = set()

    def _add(query: str, source: str, persona: str | None = None) -> None:
        query = (query or "").strip()
        key = query.lower()
        if query and key not in seen and len(questions) < max_questions:
            seen.add(key)
            questions.append({"query": query, "source": source,
                              "persona": persona})

    # Highest priority: profile-seeded persona questions (Y.1). Each carries
    # its persona label; source tag is the short "profile".
    # D-M-18: interleaved across personas first, so the `max_questions` cap
    # below takes one question from each persona before a second from any —
    # a prefix of the generated order asked persona 1 only.
    for item in interleave_by_persona(profile_questions or []):
        _add(str(item.get("question") or ""), "profile",
             persona=item.get("persona"))
    if not questions:
        for row in data.get("situational_probes") or []:
            _add(str(row.get("Executed_Query") or ""), "situational")
    if not questions:
        for row in data.get("paa_questions") or []:
            question = str(row.get("Question") or "").strip()
            if len(question.split()) >= min_words:
                _add(question, "paa")
    if not questions:
        for kw in _root_keywords(data):
            for query in situational_template_probes(kw, templates, city):
                _add(query, "template")
    return questions


# ---------------------------------------------------------------------------
# Detection (G.1.1)
# ---------------------------------------------------------------------------

def _domain_from_url(url: str) -> str:
    """One definition of which host a URL is (review chunk Y1)."""
    try:
        return normalize_domain(url)
    except Exception:
        return ""


def _matches_domain(domain: str, target: str) -> bool:
    return bool(domain) and (domain == target or domain.endswith("." + target))


def detect_visibility(answer_text: str, source_urls: list[str],
                      client_name_patterns: list[str], client_domain: str,
                      competitor_domains: list[str],
                      negative_terms: list[str] | None = None) -> dict:
    """Engine-agnostic detection applied to each answer (G.1.1).

    - mentioned: any client name pattern appears in the answer text on a
      **word boundary** (case-insensitive), and no *negative_terms* phrase
      appears. D-M-14: a bare substring test counted "living systems theory"
      — the academic subject this client teaches about — as a mention of
      Living Systems Counselling, and matched a brand token inside a longer
      word. *negative_terms* is editorial (``config.yml
      ai_visibility.negative_terms``) and the veto is applied per *match*,
      not per answer, so one paragraph about the subject does not erase a
      real mention in the next (``brand_match.matches_patterns`` — the one
      matcher all three call sites now share). Spec: D3.12.
    - cited: the client domain appears in any returned source URL.
    - competitors_cited: competitor domains (known_brands + top competitor
      domains from the latest analysis JSON) found in the source URLs.
    Spec: seo_geo_deferred_spec_v1.md#G.1.
    """
    mentioned = brand_match.matches_patterns(
        answer_text, client_name_patterns, negative_terms)

    client_lower = normalize_domain(client_domain)
    cited = False
    competitor_hits: set[str] = set()
    # Canonicalised like the client host above and like the URL hosts they are
    # compared against: `_matches_domain` is equality-or-dot-suffix, so a
    # `known_brands` entry somebody typed as `www.psychologytoday.com` or
    # `m.yelp.com` could never match a canonical host and the citation count
    # was short with nothing saying so (P2/P5, cold review of chunk Y1). A
    # non-domain entry (a brand name) keeps its lower-cased word form, because
    # the loop below matches those as substrings.
    competitors = []
    unusable = 0
    for c in (competitor_domains or []):
        raw = str(c).strip()
        if not raw:
            continue
        if "." in raw:
            canonical = normalize_domain(raw)
            if not canonical:
                unusable += 1
                continue
            competitors.append(canonical)
        else:
            competitors.append(raw.lower())
    if unusable:
        logger.warning(
            "AI visibility: %d of %d competitor entries are not readable as a "
            "host or a brand name and were not matched against the citations.",
            unusable, len(competitor_domains or []))
    for url in source_urls or []:
        domain = _domain_from_url(url)
        if not domain:
            continue
        if client_lower and _matches_domain(domain, client_lower):
            cited = True
        for competitor in competitors:
            if "." in competitor:
                if _matches_domain(domain, competitor):
                    competitor_hits.add(competitor)
            elif competitor in domain:
                competitor_hits.add(competitor)
    return {
        "mentioned": bool(mentioned),
        "cited": cited,
        "competitors_cited": sorted(competitor_hits),
    }


def top_competitor_domains(data: dict, client_domain: str, limit: int = 15) -> list[str]:
    """Most frequent top-10 organic domains across root keywords, minus the client."""
    client_lower = normalize_domain(client_domain)
    counts: dict[str, int] = {}
    for row in data.get("organic_results") or []:
        if row.get("Query_Label") != "A":
            continue
        try:
            rank = int(row.get("Rank") or 999)
        except (TypeError, ValueError):
            rank = 999
        if rank > 10:
            continue
        domain = _domain_from_url(row.get("Link") or row.get("URL") or "")
        if not domain or (client_lower and _matches_domain(domain, client_lower)):
            continue
        counts[domain] = counts.get(domain, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [domain for domain, _count in ranked[:limit]]


# ---------------------------------------------------------------------------
# Persistence (G.1.2) — storage.py conventions: parameterized SQL, UTC
# timestamps, CREATE TABLE IF NOT EXISTS (idempotent).
# ---------------------------------------------------------------------------

#: Columns added by Y.5 / D5 via idempotent ALTER TABLE (storage.py convention).
#: A pre-existing DB is upgraded once; old rows read back as NULL (principle 3).
#: ``raw_answer`` (D5/AV.5.1) is added here too so pre-D5 DBs migrate on first use.
_PROBE_MIGRATION_COLUMNS = (("persona", "TEXT"), ("source", "TEXT"),
                            ("raw_answer", "TEXT"), ("status", "TEXT"),
                            ("failure_reason", "TEXT"))

#: D5/AV.5.1 — cap on the stored full answer text when store_raw_answer is on.
#: The full LLM answer is unbounded and may carry PII, so retention is opt-in
#: (config.yml ai_visibility.store_raw_answer, default off) and length-capped.
DEFAULT_RAW_ANSWER_MAX_CHARS = 10000
#: Appended when a stored raw answer is clipped, so an auditor can tell a
#: genuinely-short answer from a silently-truncated one (P9). Kept inside the cap.
_TRUNC_MARKER = " …[truncated]"


def _coerce_raw_cap(value) -> int:
    """Coerce ai_visibility.raw_answer_max_chars to a non-negative int with a
    fallback + warning — never a bare int() that could crash persistence AFTER the
    paid probes ran (the config-fallback convention, cf. aivi.resolve_weights)."""
    try:
        cap = int(value)
    except (TypeError, ValueError):
        logger.warning("ai_visibility.raw_answer_max_chars non-numeric — using %d.",
                       DEFAULT_RAW_ANSWER_MAX_CHARS)
        return DEFAULT_RAW_ANSWER_MAX_CHARS
    return cap if cap >= 0 else DEFAULT_RAW_ANSWER_MAX_CHARS


def init_probe_table(db_path: str) -> None:
    with db_connect.connection(db_path) as conn:
        conn.execute(f'''CREATE TABLE IF NOT EXISTS {PROBE_TABLE} (
            run_ts                  TEXT,
            engine                  TEXT,
            model                   TEXT,
            question                TEXT,
            mentioned               INTEGER,
            cited                   INTEGER,
            competitor_domains_json TEXT,
            answer_excerpt          TEXT,
            persona                 TEXT,
            source                  TEXT,
            raw_answer              TEXT,
            status                  TEXT,
            failure_reason          TEXT
        )''')
        # Migration for DBs created before Y.5: add persona/source columns.
        # Through `storage._add_missing_columns`, which ALTERs only the
        # genuinely absent columns and lets every other OperationalError out:
        # the `except sqlite3.OperationalError: pass` this used to carry
        # counted a locked or missing table as a finished migration, and the
        # row then read "not recorded" (P1/P6, cold review of chunk Y5).
        storage._add_missing_columns(conn, PROBE_TABLE,
                                     _PROBE_MIGRATION_COLUMNS)
        conn.commit()


def save_probe_rows(db_path: str, rows: list[dict], *,
                    store_raw_answer: bool = False,
                    raw_answer_max_chars: int = DEFAULT_RAW_ANSWER_MAX_CHARS) -> None:
    """Persist probe rows. D5/AV.5.1: when ``store_raw_answer`` is on (config-gated,
    default off) the FULL answer text is additionally persisted in ``raw_answer``,
    capped at ``raw_answer_max_chars`` for size/PII safety; off → ``raw_answer``
    stays NULL and only the 400-char ``answer_excerpt`` is kept."""
    init_probe_table(db_path)
    cap = _coerce_raw_cap(raw_answer_max_chars)

    def _verdict(row: dict, key: str):
        value = row.get(key)
        return None if value is None else int(bool(value))

    def _raw(row: dict):
        if not store_raw_answer:
            return None
        text = row.get("answer_text") or ""
        if len(text) > cap:                          # P9: signal the clip, keep a
            room = max(0, cap - len(_TRUNC_MARKER))  # hard cap incl. the marker
            return text[:room] + _TRUNC_MARKER
        return text

    with db_connect.connection(db_path) as conn:
        conn.executemany(
            f"""INSERT INTO {PROBE_TABLE}
                (run_ts, engine, model, question, mentioned, cited,
                 competitor_domains_json, answer_excerpt, persona, source,
                 raw_answer, status, failure_reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    row["run_ts"], row["engine"], row["model"], row["question"],
                    # D-C-11: a failed call has no verdict. NULL, not 0 — a 0
                    # here is what let a blocked engine read as "never
                    # mentioned" for the whole run.
                    _verdict(row, "mentioned"), _verdict(row, "cited"),
                    json.dumps(row.get("competitors_cited", [])),
                    (row.get("answer_excerpt") or "")[:400],
                    row.get("persona"), row.get("source"), _raw(row),
                    row.get("status") or _PROBE_STATUS_DEFAULT,
                    row.get("failure_reason"),
                )
                for row in rows
            ],
        )
        conn.commit()


def get_engine_trend(db_path: str, engine: str, limit: int = DEFAULT_HISTORY_RUNS) -> list[dict]:
    """Per-run aggregates for one engine, oldest→newest (G.1.2)."""
    init_probe_table(db_path)
    with db_connect.connection(db_path) as conn:
        rows = conn.execute(
            f"""SELECT run_ts, MAX(model), COUNT(*),
                       SUM(CASE WHEN status IS NULL OR status = '{STATUS_ANSWERED}'
                                THEN 1 ELSE 0 END),
                       SUM(CASE WHEN mentioned THEN 1 ELSE 0 END),
                       SUM(CASE WHEN cited THEN 1 ELSE 0 END)
                FROM {PROBE_TABLE}
                WHERE engine = ?
                GROUP BY run_ts
                ORDER BY run_ts DESC
                LIMIT ?""",
            (engine, limit),
        ).fetchall()
    # D-C-11: the rates are over the answers, and `attempted` says how many
    # questions it took to get them. A run where every call failed stays in
    # the trend with answered 0 and no rate, rather than vanishing (P2).
    trend = [
        {
            "run_ts": run_ts,
            "model": model,
            "attempted": attempted,
            "questions": answered,
            "failed": attempted - (answered or 0),
            "mentioned": mentioned or 0,
            "cited": cited or 0,
            "mention_rate": round((mentioned or 0) / answered, 2) if answered else None,
            "citation_rate": round((cited or 0) / answered, 2) if answered else None,
        }
        for run_ts, model, attempted, answered, mentioned, cited in rows
    ]
    trend.reverse()
    return trend


# ---------------------------------------------------------------------------
# Run + report (G.1.5)
# ---------------------------------------------------------------------------

#: A probe row's outcome. D-C-11: a call that raised, or came back with no
#: text and no sources, produced no answer — it is not an answer in which the
#: client was absent. Only ANSWERED rows carry a mention/cite verdict, and
#: every rate is computed over them, never over the questions planned.
STATUS_ANSWERED = "answered"
STATUS_FAILED = "failed"

#: Rows written before this chunk carry no `status`; they were only ever
#: written on a successful call, so an absent status reads as answered.
_PROBE_STATUS_DEFAULT = STATUS_ANSWERED


def answered_rows(rows: list[dict]) -> list[dict]:
    """The rows that carry a real answer, and therefore a real verdict."""
    return [r for r in (rows or [])
            if (r.get("status") or _PROBE_STATUS_DEFAULT) == STATUS_ANSWERED]


def engine_call_counts(rows: list[dict], engines: list[str],
                       questions_planned: int | None = None) -> dict[str, dict]:
    """Per engine: how many questions were planned, answered and failed.

    D-C-11: the report reads "answered N of M (K failed)" from this, so a
    half-failed engine cannot look like a fully-measured one.

    *questions_planned* is the per-engine question count. When it is not known
    ``planned`` is ``None`` rather than a guess (cold-review F5, P9): the row
    total across engines is not one engine's plan, and a denominator nobody
    measured must not be presented as one.
    """
    counts: dict[str, dict] = {}
    for engine in engines or []:
        engine_rows = [r for r in (rows or []) if r.get("engine") == engine]
        answered = len(answered_rows(engine_rows))
        counts[engine] = {
            "planned": (None if questions_planned is None
                        else int(questions_planned)),
            "attempted": len(engine_rows),
            "answered": answered,
            "failed": len(engine_rows) - answered,
        }
    return counts


def run_engine_probes(probes: dict, questions: list[dict], geo_context: str,
                      client_name_patterns: list[str], client_domain: str,
                      competitor_domains: list[str], run_ts: str,
                      negative_terms: list[str] | None = None,
                      on_engine_done=None) -> list[dict]:
    """Ask every question on every engine; returns flat result rows.

    ``on_engine_done(engine, rows)`` is called with each engine's rows as soon
    as that engine finishes, so ``main`` stores them then: a crash or a stop
    during a later engine no longer loses answers already paid for
    (finish_spec_v1.md#FN.4, review 2026-11-14 M9).

    A call that raises, or returns neither text nor sources, is recorded with
    ``status: "failed"`` and no mention/cite verdict (D-C-11). It used to be
    dropped (so the question left the denominator) or, for an empty answer,
    recorded as `mentioned=False` — a failure stored as a measured absence.
    """
    rows: list[dict] = []
    for engine, probe in probes.items():
        engine_start = len(rows)
        for index, item in enumerate(questions, start=1):
            question = item["query"]
            full_question = f"{geo_context} {question}".strip() if geo_context else question
            print(f"  [{engine} {index}/{len(questions)}] {question}")

            def _failed(reason: str, model: str = "") -> dict:
                return {
                    "run_ts": run_ts,
                    "engine": engine,
                    "model": model,
                    "question": question,
                    "status": STATUS_FAILED,
                    "failure_reason": reason,
                    "mentioned": None,
                    "cited": None,
                    "competitors_cited": [],
                    "answer_excerpt": "",
                    "persona": item.get("persona"),
                    "source": item.get("source"),
                    "answer_text": "",
                    "source_urls": [],
                }

            try:
                answer = probe.ask(full_question)
            except Exception as exc:
                logger.warning("%s probe failed for %r: %s", engine, question, exc)
                rows.append(_failed(str(exc)))
                continue
            answer_text = answer.get("answer_text") or ""
            source_urls = answer.get("source_urls") or []
            if not answer_text.strip() and not source_urls:
                # The call returned, but with nothing in it: a blocked or
                # truncated response, not an answer that omitted the client.
                logger.warning("%s returned an empty answer for %r", engine, question)
                rows.append(_failed("empty answer (no text, no sources)",
                                    model=answer.get("model_id", "")))
                continue
            detection = detect_visibility(
                answer_text, source_urls,
                client_name_patterns, client_domain, competitor_domains,
                negative_terms=negative_terms,
            )
            rows.append({
                "run_ts": run_ts,
                "engine": engine,
                "model": answer.get("model_id", ""),
                "question": question,
                "status": STATUS_ANSWERED,
                "failure_reason": None,
                "mentioned": detection["mentioned"],
                "cited": detection["cited"],
                "competitors_cited": detection["competitors_cited"],
                "answer_excerpt": (answer.get("answer_text") or "")[:400],
                # Y.5: carry the probe's provenance onto the stored row.
                "persona": item.get("persona"),
                "source": item.get("source"),
                # Y.6–Y.9: retain the full answer text + source URLs in memory
                # (NOT persisted to the probe table) so the read-side enrichment
                # modules can extract brands, citations, and sentiment.
                "answer_text": answer.get("answer_text") or "",
                "source_urls": answer.get("source_urls") or [],
            })
        if on_engine_done is not None:
            on_engine_done(engine, rows[engine_start:])
    return rows


def _rate(count: int, total: int) -> str:
    if not total:
        return "—"
    return f"{count}/{total} ({count / total:.0%})"


# ---------------------------------------------------------------------------
# Phase D read-side enrichment (Y.6–Y.9): leaderboard, citations, sentiment,
# AIVI — computed from the answers already fetched, persisted per engine.
# ---------------------------------------------------------------------------

def _brand_domain_map(known_brands: list[str], client_domain: str,
                      client_name: str) -> dict[str, str]:
    """Map lower-cased domains (and the client's) to display brand names for
    Y.8 citation brand attribution. Domains in known_brands map to themselves."""
    mapping: dict[str, str] = {}
    for brand in known_brands or []:
        b = str(brand).strip()
        if "." in b:  # looks like a domain
            # Canonical, like the client entry below and like the hosts this
            # map is looked up by: a `www.`-spelled entry never matched
            # (cold review of chunk Y1).
            key = normalize_domain(b)
            if not key:
                logger.warning(
                    "known_brands: %r is not readable as a host; citations "
                    "will not be attributed to it.", b)
                continue
            mapping[key] = b
    if client_domain:
        mapping[normalize_domain(client_domain)] = client_name or client_domain
    return mapping


def run_report_enrichment(rows: list[dict], engines: list[str], config: dict,
                          analysis_data: dict, run_ts: str, topic: str,
                          db_path: str, source_json: str | None,
                          out_dir: str = ".",
                          brand_llm_runner=None,
                          sentiment_llm_runner=None,
                          sentiment_call_budget: int | None = None,
                          skipped: list[dict] | None = None,
                          questions_planned: int | None = None) -> dict:
    """Compute + persist the Y.6–Y.9 metrics from the fetched answers.

    Returns a dict the report renderer consumes::

        {"leaderboards": {engine: leaderboard},
         "citations": {engine: table},
         "sentiment": {"enabled": bool, "rows": [...], "calls": int,
                       "client_brand": str, "top_competitor": str|None,
                       "tied_top_competitors": [str, ...]},
         "aivi": {"per_engine": {engine: result}, "all_engine_avg": float|None,
                  "trends": {engine: [...]}},
         "candidates_file": str|None}

    All LLM runners are injectable and default OFF (brand LLM off unless
    ``brand_mentions.llm_extraction``; sentiment off unless ``sentiment.enabled``)
    so a plain run makes zero extra calls (principle 4). Old analysis JSONs
    without new fields flow through without crashing or fabricating zeros
    (principle 3).
    """
    # D-C-05 / D-M-03: an engine that answered nothing was not measured. It
    # gets no metrics, no persisted row and no place in any average — a 0 here
    # is what ranked the engine the tool could not reach as the best
    # opportunity. `rows` may still hold its failed calls, so the split is on
    # the answered rows, not on the engine list.
    all_rows = list(rows or [])
    rows = answered_rows(all_rows)
    engine_counts = engine_call_counts(all_rows, engines, questions_planned)
    measured_engines = [e for e in engines if engine_counts.get(e, {}).get("answered")]
    skip_reasons = {s_["engine"]: s_.get("reason")
                    for s_ in (skipped or []) if s_.get("engine")}
    unmeasured = []
    for engine in engines:
        if engine in measured_engines:
            continue
        counts = engine_counts.get(engine, {})
        if skip_reasons.get(engine):
            reason = av_messages.line("reason_skipped", "skipped — {reason}",
                                      reason=skip_reasons[engine])
        elif counts.get("failed"):
            reason = av_messages.line(
                "reason_all_failed",
                "0 of {attempted} calls returned an answer ({failed} failed)",
                attempted=counts["attempted"], failed=counts["failed"])
        else:
            reason = av_messages.line("reason_no_questions",
                                      "no questions were asked")
        unmeasured.append({"engine": engine, "reason": reason, **counts})
    all_engines = list(engines)
    engines = measured_engines

    analysis_cfg = config.get("analysis_report", {}) or {}
    known_brands = list(config.get("known_brands", []) or [])
    client_domain = analysis_cfg.get("client_domain", "") or ""
    client_name = analysis_cfg.get("client_name", "Client")
    client_patterns = analysis_cfg.get("client_name_patterns", []) or []

    bm_cfg = config.get("brand_mentions", {}) or {}
    llm_extraction = bool(bm_cfg.get("llm_extraction", False))
    bm_model = bm_cfg.get("llm_model", "")

    # Seed the gazetteer with the client's own name patterns so the client can
    # appear on the leaderboard and receive a rank (Y.7 — "client's own rank
    # computed"); without this the client is only ever "not mentioned".
    av_cfg = config.get("ai_visibility", {}) or {}
    negative_terms = av_cfg.get("negative_terms") or []
    gazetteer = brand_mentions_mod.build_gazetteer(
        list(client_patterns) + list(known_brands), analysis_data,
        generic_source_stoplist=av_cfg.get("generic_source_stoplist") or [])
    brand_domains = _brand_domain_map(known_brands, client_domain, client_name)

    leaderboards: dict[str, dict] = {}
    citations: dict[str, list] = {}
    all_unknown: list[str] = []
    unknown_seen: set[str] = set()

    for engine in engines:
        engine_rows = [r for r in rows if r["engine"] == engine]
        answers = [
            {"engine": engine, "answer_text": r.get("answer_text", ""),
             "source_urls": r.get("source_urls", [])}
            for r in engine_rows
        ]
        # Y.7 leaderboard (gazetteer always; LLM only if enabled).
        leaderboard = brand_mentions_mod.build_leaderboard(
            answers, gazetteer, client_patterns, llm_extraction, bm_model,
            llm_runner=brand_llm_runner, negative_terms=negative_terms)
        leaderboards[engine] = leaderboard
        if leaderboard.get("rows"):
            brand_mentions_mod.save_brand_mentions(db_path, run_ts, engine, leaderboard)
        for name in leaderboard.get("unknown_candidates", []):
            key = name.strip().lower()
            if key and key not in unknown_seen:
                unknown_seen.add(key)
                all_unknown.append(name)

        # Y.8 citation table.
        brand_names = [r["brand"] for r in leaderboard.get("rows", [])]
        table = citation_mod.build_citation_table(
            answers, client_domain, brand_domains, brand_names)
        citations[engine] = table
        if table:
            citation_mod.save_citations(db_path, run_ts, engine, table)

    candidates_file = brand_mentions_mod.write_candidates_file(
        all_unknown, topic, run_ts, source_json, out_dir=out_dir)

    # Y.9 sentiment (gated; zero calls when disabled).
    sent_cfg = config.get("sentiment", {}) or {}
    sent_enabled = sentiment_mod.is_enabled(sent_cfg)
    sent_model = sent_cfg.get("llm_model", "")
    sent_rows: list[dict] = []
    sent_calls = 0
    top_competitor = None
    # Top competitor = highest-ranked non-client brand across all engines.
    combined: dict[str, int] = {}
    for lb in leaderboards.values():
        for r in lb.get("rows", []):
            if not r["is_client"]:
                combined[r["brand"]] = combined.get(r["brand"], 0) + r["mention_count"]
    tied_top_competitors: list[str] = []
    if combined:
        # D-M-14 again (cold-review finding 8): `max(sorted(...))` returns the
        # LAST alphabetically-maximal key, so a tie for top competitor was
        # decided by the name — and this pick decides which competitor gets
        # paid sentiment classifications and is named in the report as *the*
        # benchmark. The tie is now stated, not hidden.
        best = max(combined.values())
        tied_top_competitors = sorted(
            b for b, count in combined.items() if count == best)
        top_competitor = tied_top_competitors[0]
        if len(tied_top_competitors) > 1:
            logger.info(
                "ai_visibility: %d brands tied on %d mentions for top "
                "competitor (%s); %r benchmarked.",
                len(tied_top_competitors), best,
                ", ".join(tied_top_competitors), top_competitor)
    if sent_enabled:
        targets = {client_name: client_patterns}
        if top_competitor:
            targets[top_competitor] = [top_competitor]
        answers_all = [
            {"engine": r["engine"], "answer_text": r.get("answer_text", "")}
            for r in rows
        ]
        sent_rows, sent_calls = sentiment_mod.collect_sentiment(
            answers_all, targets, sent_model, llm_runner=sentiment_llm_runner,
            call_budget=sentiment_call_budget, negative_terms=negative_terms)
        if sent_rows:
            sentiment_mod.save_sentiment(db_path, run_ts, sent_rows)

    # Y.6 AIVI per engine + all-engine average.
    aivi_weights = aivi_mod.resolve_weights(config.get("aivi", {}) or {})
    sentiment_axis = None
    if sent_enabled:
        sentiment_axis = sentiment_mod.sentiment_axis(sent_rows, client_name)
    per_engine: dict[str, dict] = {}
    for engine in engines:
        engine_rows = [r for r in rows if r["engine"] == engine]
        total = len(engine_rows)
        mentions_axis = (100.0 * sum(1 for r in engine_rows if r["mentioned"]) / total) if total else 0.0
        lb = leaderboards.get(engine, {})
        ranking_axis = brand_mentions_mod.client_ranking_axis(
            lb.get("client_rank"), len(lb.get("rows", [])),
            lb.get("client_tied_with"))
        citations_axis = citation_mod.citations_axis(citations.get(engine, []))
        per_engine[engine] = aivi_mod.compute_aivi(
            {"mentions": mentions_axis, "ranking": ranking_axis,
             "citations": citations_axis, "sentiment": sentiment_axis},
            aivi_weights)
        aivi_mod.save_aivi(db_path, run_ts, engine, per_engine[engine])
    # The trend is history: an engine not measured THIS run keeps the runs it
    # was measured on, so a gap reads as a gap and not as a disappearance.
    aivi_trends = {
        engine: aivi_mod.get_aivi_trend(db_path, engine)
        for engine in all_engines
    }

    # -----------------------------------------------------------------------
    # Phase E — engine strategy (Y.10–Y.12). Pure aggregation of the signals
    # already computed above; no new engine calls.
    # -----------------------------------------------------------------------
    # Y.12 foundational (transferable) readiness score — engine-agnostic, from
    # existing keyword_profiles / schema recs / Y.7 leaderboard.
    try:
        from brief_prompts import load_schema_recommendations
        schema_recs = load_schema_recommendations()
    except Exception as exc:  # never abort the report on an editorial-file issue
        logger.warning("Could not load schema_recommendations.yml: %s", exc)
        schema_recs = []
    foundational_weights = foundational_mod.resolve_weights(
        config.get("foundational", {}) or {})
    foundational_result = foundational_mod.compute_foundational_score(
        analysis_data, schema_recs, leaderboards, foundational_weights,
        client_name_patterns=client_patterns)
    foundational_mod.save_foundational_score(db_path, run_ts, foundational_result)
    foundational_trend = foundational_mod.get_foundational_trend(db_path)

    # Y.10 engine profiles + per-engine recommendations + prioritisation.
    engine_profiles = engine_recs_mod.load_engine_profiles()
    per_engine_results = {}
    per_engine_aivi_scores = {}
    for engine in engines:
        aivi_res = per_engine.get(engine, {})
        lb = leaderboards.get(engine, {})
        cats = sorted({r["category"] for r in citations.get(engine, []) if r.get("category")})
        per_engine_results[engine] = {
            "aivi": aivi_res.get("aivi"),
            "client_rank": lb.get("client_rank"),
            "citation_categories": cats,
        }
        per_engine_aivi_scores[engine] = aivi_res.get("aivi")
    priority_weights = engine_recs_mod.resolve_priority_weights(
        config.get("engine_prioritization", {}) or {})
    engine_recommendations = engine_recs_mod.engine_recommendations(
        engines, engine_profiles, per_engine_results)
    engine_prioritization = engine_recs_mod.prioritize_engines(
        engines, engine_profiles, per_engine_aivi_scores, priority_weights)
    # D-C-05: the engines that could not be ranked are named, not dropped.
    engine_not_measured = engine_recs_mod.unmeasured_engines(
        all_engines, engine_profiles,
        {**per_engine_aivi_scores,
         **{e["engine"]: None for e in unmeasured}})

    # Y.11 cross-engine transfer (needs ≥2 engines; single engine → not measurable).
    mention_by_engine = {}
    cited_by_engine = {}
    for engine in engines:
        engine_rows = [r for r in rows if r["engine"] == engine]
        mention_by_engine[engine] = any(r["mentioned"] for r in engine_rows)
        cited_by_engine[engine] = any(r["cited"] for r in engine_rows)
    client_rank_by_engine = {
        engine: leaderboards.get(engine, {}).get("client_rank") for engine in engines
    }
    transfer_result = engine_transfer_mod.compute_transfer(
        engines, mention_by_engine, cited_by_engine, citations,
        client_rank_by_engine, engines_enabled=all_engines,
        engines_unmeasured=unmeasured)
    engine_transfer_mod.save_transfer(db_path, run_ts, transfer_result)

    return {
        "leaderboards": leaderboards,
        "citations": citations,
        # Editorial, from config: the classifier categories in which a
        # citation carrying no brand is a rival the gazetteer is missing.
        "brand_relevant_categories": (
            (config.get("ai_visibility") or {})
            .get("brand_relevant_categories") or []),
        "sentiment": {
            "enabled": sent_enabled, "rows": sent_rows, "calls": sent_calls,
            "client_brand": client_name, "top_competitor": top_competitor,
            "tied_top_competitors": tied_top_competitors,
        },
        "aivi": {
            "per_engine": per_engine,
            "all_engine_avg": aivi_mod.all_engine_average(per_engine),
            # P2: the average states the engines it is over, so a mean of one
            # measured engine cannot read as a mean of four.
            "all_engine_avg_n": len([r for r in per_engine.values()
                                     if r.get("aivi") is not None]),
            "engines_measured": list(measured_engines),
            "engines_unmeasured": unmeasured,
            "trends": aivi_trends,
        },
        "engine_counts": engine_counts,
        "foundational": {
            "result": foundational_result,
            "trend": foundational_trend,
        },
        "engine_strategy": {
            "recommendations": engine_recommendations,
            "prioritization": engine_prioritization,
            "not_measured": engine_not_measured,
        },
        "transfer": transfer_result,
        "candidates_file": candidates_file,
    }


def generate_report(source_json: str, run_ts: str, engines: list[str],
                    rows: list[dict], trends: dict, skipped: list[dict],
                    geo_context: str, client_name: str,
                    enrichment: dict | None = None) -> str:
    """Render the ai_visibility markdown report (G.1.5).

    Includes per-engine mention/citation rates for this run, the per-engine
    trend table over previous runs, the model ids used, and the mandatory
    snapshot caveat — always present, with or without history.
    """
    lines: list[str] = []
    lines.append("# AI Engine Visibility Probe")
    lines.append(f"**Client:** {client_name} | **Run:** {run_ts}")
    lines.append(f"**Source analysis:** `{os.path.basename(source_json or '—')}`")
    lines.append(f"**Geo context prefix:** \"{geo_context}\"\n")
    lines.append(SNAPSHOT_CAVEAT)
    lines.append("")

    # D-C-11: "Answered" states how many of the questions asked came back, so
    # a half-blocked engine cannot read as a fully-measured one, and the two
    # rates are over the answers rather than over the questions planned.
    lines.append("## This run — per engine")
    lines.append("| Engine | Model | Answered | Mentioned | Cited |")
    lines.append("|--------|-------|----------|-----------|-------|")
    notes: list[str] = []
    for engine in engines:
        engine_rows = [r for r in rows if r["engine"] == engine]
        good = answered_rows(engine_rows)
        failed = len(engine_rows) - len(good)
        if not good:
            skip_reason = next((s["reason"] for s in skipped if s["engine"] == engine), None)
            if skip_reason:
                reason = av_messages.line("reason_skipped", "skipped — {reason}",
                                          reason=skip_reason)
            elif failed:
                reason = av_messages.line(
                    "reason_all_failed",
                    "0 of {attempted} calls returned an answer ({failed} failed)",
                    attempted=len(engine_rows), failed=failed)
            else:
                reason = av_messages.line("reason_no_questions",
                                          "no questions were asked")
            note = (reason if reason.startswith("skipped")
                    else av_messages.line("engine_not_measured",
                                          "not measured — {reason}", reason=reason))
            cell = av_messages.status_text("not_measured", "cell")
            lines.append(f"| {engine} | — | 0 | {cell} | {cell} |")
            notes.append(av_messages.line("engine_note", "*{engine}: {reason}*",
                                          engine=engine, reason=note))
            continue
        model = good[0]["model"]
        total = len(good)
        answered_cell = (f"{total} of {len(engine_rows)} ({failed} failed)"
                         if failed else str(total))
        mentioned = sum(1 for r in good if r["mentioned"])
        cited = sum(1 for r in good if r["cited"])
        lines.append(
            f"| {engine} | {model} | {answered_cell} "
            f"| {_rate(mentioned, total)} | {_rate(cited, total)} |"
        )
    lines.extend(notes)
    lines.append("")

    lines.append("## Trend — previous runs per engine")
    for engine in engines:
        lines.append(f"\n### {engine}")
        trend = trends.get(engine) or []
        if not trend:
            lines.append("*No history yet — this is the first recorded run for this engine.*")
            continue
        lines.append("| Run | Model | Answered | Mention rate | Citation rate |")
        lines.append("|-----|-------|----------|--------------|---------------|")
        for entry in trend:
            cell = av_messages.status_text("not_measured", "cell")
            mention = (f"{entry['mention_rate']:.0%}"
                       if entry["mention_rate"] is not None else cell)
            citation = (f"{entry['citation_rate']:.0%}"
                        if entry["citation_rate"] is not None else cell)
            failed = entry.get("failed") or 0
            answered = (f"{entry['questions']} of {entry.get('attempted')} "
                        f"({failed} failed)" if failed else str(entry["questions"]))
            lines.append(
                f"| {entry['run_ts']} | {entry['model']} | {answered} "
                f"| {mention} | {citation} |"
            )
    lines.append("")

    hits = [r for r in answered_rows(rows) if r["mentioned"] or r["cited"]]
    lines.append("## Questions where the client appeared")
    if hits:
        for row in hits:
            flags = []
            if row["mentioned"]:
                flags.append("mentioned")
            if row["cited"]:
                flags.append("cited")
            lines.append(f"- **{row['question']}** ({row['engine']}: {', '.join(flags)})")
    else:
        lines.append("*The client was not mentioned or cited in any answer this run.*")
    lines.append("")

    competitor_counts: dict[str, int] = {}
    for row in rows:
        for competitor in row.get("competitors_cited", []):
            competitor_counts[competitor] = competitor_counts.get(competitor, 0) + 1
    lines.append("## Competitors cited in answers")
    if competitor_counts:
        for competitor, count in sorted(competitor_counts.items(), key=lambda item: -item[1]):
            lines.append(f"- {competitor}: {count} answer(s)")
    else:
        lines.append("*No tracked competitor domains appeared in the returned sources.*")
    lines.append("")

    lines.extend(_share_of_voice_section(engines, rows))

    if enrichment:
        lines.extend(_enrichment_sections(engines, enrichment))

    return "\n".join(lines)


def _not_measured_block(engine: str, reason: str, kind: str,
                        heading: str) -> list[str]:
    """The per-engine heading for an engine that returned no answer at all.

    Cold-review F2 (P1/P6): the leaderboard and citation renderers both fall
    to their empty branch for an unmeasured engine and state "no brands were
    named" / "no sources were returned" — a measured negative about an engine
    that produced nothing to name a brand in. Wording:
    ``ai_visibility_messages.yml``.
    """
    fallback = ("*Not measured — {reason}. No answers were returned this run, "
                "so there is nothing to report here. This is not a finding "
                "about the AI's answers.*")
    return [
        f"### {engine} — {heading}",
        av_messages.line(f"{kind}_not_measured", fallback,
                         reason=reason or av_messages.status_text("not_measured")),
        "",
    ]


def _enrichment_sections(engines: list[str], enrichment: dict) -> list[str]:
    """Render the Y.6–Y.12 report sections.

    Order: the FOUNDATIONAL readiness score (Y.12) leads as the cross-platform
    priority, ahead of per-engine AIVI (Y.6); then leaderboard, citations,
    sentiment (Y.7–Y.9); then per-engine recommendations + prioritisation (Y.10)
    and the cross-engine transfer section (Y.11)."""
    out: list[str] = []

    # Y.12 — foundational (transferable) readiness FIRST (Spec Y.12.2).
    foundational_block = enrichment.get("foundational", {}) or {}
    if foundational_block.get("result"):
        out.extend(foundational_mod.render_foundational_section(
            foundational_block.get("result", {}) or {},
            foundational_block.get("trend", []) or []))

    aivi_block = enrichment.get("aivi", {}) or {}
    # Cold-review F1 (P2): the coverage reaches the artifact, not just the
    # returned dict — a mean over one of four engines must not read as a mean
    # over four, and the engines it is NOT over are named.
    unmeasured = list(aivi_block.get("engines_unmeasured") or [])
    unmeasured_reason = {e.get("engine"): e.get("reason") for e in unmeasured}
    out.extend(aivi_mod.render_aivi_section(
        aivi_block.get("per_engine", {}) or {},
        aivi_block.get("all_engine_avg"),
        aivi_block.get("trends", {}) or {},
        engines_measured=aivi_block.get("all_engine_avg_n"),
        engines_enabled=len(engines),
        engines_unmeasured=unmeasured))

    out.append("## Competitor mention leaderboard")
    out.append(
        "Brands the AI *named* in its answers (not only cited domains), ranked "
        "by how many answers named them. This is the dominant AI-answer "
        "signal — which rivals the AI recommends in the client's place."
    )
    out.append("")
    leaderboards = enrichment.get("leaderboards", {}) or {}
    for engine in engines:
        if engine in unmeasured_reason:
            out.extend(_not_measured_block(
                engine, unmeasured_reason[engine], "leaderboard",
                "competitor mention leaderboard"))
            continue
        out.extend(brand_mentions_mod.render_leaderboard_section(
            engine, leaderboards.get(engine, {}) or {}))
    candidates_file = enrichment.get("candidates_file")
    if candidates_file:
        out.append(
            f"*LLM-surfaced brand candidates not yet in `known_brands` were "
            f"written to `{os.path.basename(candidates_file)}` for review.*")
        out.append("")

    out.append("## Citations")
    out.append(
        "Every source URL the engines returned, categorised via the existing "
        "content/entity classifier and attributed to a brand — an outreach "
        "target list of the sources the AI trusts for this topic. Tracking "
        "params are retained (they identify the surfacing engine)."
    )
    out.append("")
    citations = enrichment.get("citations", {}) or {}
    for engine in engines:
        if engine in unmeasured_reason:
            out.extend(_not_measured_block(
                engine, unmeasured_reason[engine], "citations", "citations"))
            continue
        out.extend(citation_mod.render_citation_section(
            engine, citations.get(engine, []) or [],
            brand_relevant_categories=enrichment.get(
                "brand_relevant_categories")))

    sent = enrichment.get("sentiment", {}) or {}
    out.extend(sentiment_mod.render_sentiment_section(
        sent.get("rows"), sent.get("enabled", False),
        sent.get("client_brand", "Client"), sent.get("top_competitor"),
        tied_top_competitors=sent.get("tied_top_competitors")))
    # D5/AV.5.2 — own-brand negative-sentiment alert (gated on sentiment.enabled).
    out.extend(sentiment_mod.render_negative_sentiment_alert(
        sent.get("rows"), sent.get("enabled", False),
        sent.get("client_brand", "Client")))

    # Y.10 — per-engine recommendations + platform prioritisation.
    strategy = enrichment.get("engine_strategy", {}) or {}
    out.extend(engine_recs_mod.render_engine_recommendations_section(
        strategy.get("recommendations", []) or [],
        strategy.get("prioritization", []) or [],
        strategy.get("not_measured", []) or []))

    # Y.11 — cross-engine transfer.
    transfer = enrichment.get("transfer", {}) or {}
    if transfer:
        out.extend(engine_transfer_mod.render_transfer_section(transfer))
    return out


def _share_of_voice_section(engines: list[str], rows: list[dict]) -> list[str]:
    """Render the cross-engine share-of-voice section (Y.5.3).

    Per engine: the client mention rate and citation rate (over that engine's
    answers this run) alongside the top competitor domains cited (reusing the
    existing ``competitors_cited`` detection). Then a per-persona breakdown of
    the client mention rate. Every value carries its run count and the section
    reiterates the snapshot caveat — visibility is comparative, and knowing
    which competitors the AI cites instead of the client is the actionable
    signal. Spec: yoast_geo_upgrade_spec_v1.md#Y.5.
    """
    out: list[str] = []
    out.append("## Cross-engine share of voice")
    out.append(
        "Visibility is comparative: the point is not only *whether* the "
        "client appears but *relative to whom*. Below, per engine, is the "
        "client's mention and citation rate this run alongside the competitor "
        "domains the engine cited instead — knowing which rivals the AI cites "
        "in the client's place is the actionable signal. All rates carry the "
        "run count; single-run values are snapshots (see the caveat above), "
        "so read the per-engine trend, not one number."
    )
    out.append("")
    out.append("| Engine | Answers | Client mention rate | Client citation rate "
               "| Top competitor domains cited |")
    out.append("|--------|---------|---------------------|----------------------"
               "|------------------------------|")
    for engine in engines:
        # D-C-11: only answered rows carry a verdict, so the rates are over
        # them and an engine with none reads "not measured", never 0%.
        engine_rows = answered_rows([r for r in rows if r["engine"] == engine])
        total = len(engine_rows)
        if not total:
            cell = av_messages.status_text("not_measured", "cell")
            out.append(f"| {engine} | 0 | {cell} | {cell} | — |")
            continue
        mentioned = sum(1 for r in engine_rows if r["mentioned"])
        cited = sum(1 for r in engine_rows if r["cited"])
        comp_counts: dict[str, int] = {}
        for r in engine_rows:
            for competitor in r.get("competitors_cited", []):
                comp_counts[competitor] = comp_counts.get(competitor, 0) + 1
        if comp_counts:
            top = sorted(comp_counts.items(), key=lambda item: (-item[1], item[0]))[:5]
            comp_cell = ", ".join(f"{dom} ({n})" for dom, n in top)
        else:
            comp_cell = "none"
        out.append(
            f"| {engine} | {total} | {_rate(mentioned, total)} "
            f"| {_rate(cited, total)} | {comp_cell} |"
        )
    out.append("")

    # Per-persona breakdown of the client mention rate. Only profile-sourced
    # rows carry a persona; if none do, state that plainly (principle 3).
    out.append("### Client mention rate by persona")
    persona_rows: dict[str, list[dict]] = {}
    for r in answered_rows(rows):
        persona = r.get("persona")
        if persona:
            persona_rows.setdefault(persona, []).append(r)
    if persona_rows:
        out.append("| Persona | Answers | Client mention rate |")
        out.append("|---------|---------|---------------------|")
        for persona in sorted(persona_rows):
            prows = persona_rows[persona]
            total = len(prows)
            mentioned = sum(1 for r in prows if r["mentioned"])
            out.append(f"| {persona} | {total} | {_rate(mentioned, total)} |")
    else:
        out.append(
            "*No persona-tagged questions this run — no client profile was "
            "wired in, so profile-seeded persona probing was skipped. The "
            "per-persona breakdown appears once a client profile is present.*"
        )
    out.append("")
    return out


# ---------------------------------------------------------------------------
# serp-compete AV export (post-run hook)
# ---------------------------------------------------------------------------

def _safe_write_av_export(db_path: str, out_dir: str, client_slug: str,
                          client_name: str | None, run_ts: str | None) -> str | None:
    """Write the serp-compete AV export from stored rows — never raises (P15).

    A paid probe run must not abort because the downstream serp-compete export
    hit a problem, so every failure (including ImportError) is caught and logged.
    Returns the export path, or None on failure.

    Spec:  discover AV-EXPORT (serp-compete C1 dependency).
    Tests: tests/test_ai_visibility_export.py::test_hook_guard_never_aborts_run
    """
    try:
        from ai_visibility_export import export_latest
        return export_latest(db_path, out_dir=out_dir, client_slug=client_slug,
                             client_name=client_name, run_ts=run_ts)
    except Exception as exc:  # never abort a paid run on an export problem (P15)
        logger.warning("AV export skipped: %s", exc)
        return None


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    _load_env()
    parser = argparse.ArgumentParser(
        description="Probe AI engines (Claude/Gemini/OpenAI/Perplexity) for client mentions and citations."
    )
    parser.add_argument("--json", default=None,
                        help="Path to market_analysis_*.json (default: latest)")
    parser.add_argument("--engines", default=None,
                        help="Comma-separated engine list (overrides config), e.g. --engines claude")
    parser.add_argument("--yes", action="store_true",
                        help="Confirm the paid API spend (cost guard)")
    parser.add_argument("--max-questions", type=int, default=None,
                        help="Override ai_visibility.max_questions (per-engine cap)")
    parser.add_argument("--db", default=None,
                        help="SQLite database path (default: the configured "
                             "database.path)")
    parser.add_argument("--out", default=None, help="Output markdown path")
    parser.add_argument("--config", default=None, help="Config path")
    args = parser.parse_args(argv)

    config = _load_config(args.config)
    # After the loader, so `database.path` is in force (review chunk Y12).
    db_path = args.db if args.db else db_connect.database_path()
    av_config = config.get("ai_visibility", {}) or {}
    # After the config, because the provider map lives in it, and before
    # build_probes, because each engine reads its variable at construction.
    log_key_sources(fill_keys_from_registry(av_config))
    engines = resolve_engines(args.engines, av_config)

    json_path = args.json or _latest_analysis_json(config)
    if not json_path or not os.path.exists(json_path):
        logger.error("No market_analysis_*.json found — run the pipeline first or pass --json.")
        return 1
    logger.info("Loading market analysis: %s", json_path)
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    vocab = load_serp_vocab()
    serpapi_location = (config.get("serpapi", {}) or {}).get(
        "location", DEFAULT_LOCATION)
    city = serpapi_location.split(",")[0].strip()
    max_questions = args.max_questions or int(av_config.get("max_questions", DEFAULT_MAX_QUESTIONS))
    # situational_templates is a persona-keyed map (Y.4). No client profile is
    # wired into the probe until Phase B (Y.5), so expand ALL persona blocks
    # here (backward-compatible superset). Spec: yoast_geo_upgrade_spec_v1.md#Y.4.
    situational_templates = flatten_situational_templates(
        vocab.get("situational_templates", []))

    # Y.5: profile-seeded persona questions become the highest-priority probe
    # source (gate Y-D1: augment, never replace). Absent/malformed profile ⇒
    # empty list ⇒ the precedence collapses to the original G.1 behaviour.
    client_slug = str(av_config.get("client_slug", DEFAULT_CLIENT_SLUG))
    profiles = load_client_profiles()
    profile = profiles.get(client_slug)
    if profile:
        profile_qs = generate_profile_questions(profile)
        logger.info(
            "Client profile '%s' loaded: %d persona-seeded questions.",
            client_slug, len(profile_qs))
        dropped = placeholder_seeds(profile)
        if dropped:
            logger.warning(
                "%d seed question(s) not asked because they contain a "
                "placeholder (move them under templates): %s",
                len(dropped),
                "; ".join(f"{label}: {seed!r}" for label, seed in dropped))
    else:
        profile_qs = []
        logger.info(
            "No client profile for slug '%s' — profile questions skipped; "
            "falling back to keyword-derived probes.", client_slug)

    questions = build_question_set(
        data, situational_templates, city, max_questions,
        profile_questions=profile_qs)
    if not questions:
        logger.error("No probe questions could be built from %s.", json_path)
        return 1

    # Y-D4 hard ceiling on total paid calls across questions × engines. When
    # the plan exceeds max_total_calls the question set is truncated so the
    # ceiling is never breached, and the plan line states both figures.
    max_total_calls = int(av_config.get("max_total_calls", DEFAULT_MAX_TOTAL_CALLS))
    ceiling_applied = False
    generated_total = len(profile_qs or []) or len(questions)
    if max_total_calls > 0 and len(questions) * len(engines) > max_total_calls:
        allowed = max_total_calls // max(len(engines), 1)
        # D-M-18: round-robin before the slice, so the ceiling costs every
        # persona a question rather than costing the last personas all of
        # theirs. A prefix of the generated order is not a sample of it.
        questions = interleave_by_persona(questions)[:allowed]
        ceiling_applied = True

    total_calls = len(questions) * len(engines)
    plan = (
        f"AI visibility probe plan: {len(questions)} questions x {len(engines)} engines "
        f"({', '.join(engines)}) = {total_calls} paid API calls "
        f"(cap {max_questions} questions per engine; "
        f"max_total_calls ceiling {max_total_calls})."
    )
    if ceiling_applied:
        plan += (
            f" Question set truncated to {len(questions)} to stay within the "
            f"{max_total_calls}-call ceiling."
        )
    # D3.9: what the run is asking, out of what was generated, and which
    # personas the caps left with nothing — so a persona with no mention rate
    # is not read as a finding about that persona.
    if profile_qs:
        asked_personas = {str(q.get("persona") or "").strip()
                          for q in questions}
        plan += (f" Asking {len(questions)} of {generated_total} generated "
                 f"questions.")
        silent = [label for label in dict.fromkeys(
            str(q.get("persona") or "").strip() for q in profile_qs)
            if label and label not in asked_personas]
        if silent:
            plan += (" No question was asked for: " + ", ".join(silent)
                     + " — these personas have no measured mention rate this "
                     "run, which is a cap, not a finding about them.")
    plan += " " + sentiment_plan_note(config, max_total_calls, total_calls)
    print(plan)
    if not (args.yes or av_config.get("assume_yes", False)):
        print(
            "Cost guard: no API calls were made. Re-run with --yes "
            "(or set ai_visibility.assume_yes: true in config.yml) to confirm the spend."
        )
        return 0

    probes, skipped = build_probes(engines, av_config)
    if not probes:
        logger.error("No engines available (all skipped) — nothing to run.")
        return 1

    analysis_cfg = config.get("analysis_report", {}) or {}
    client_name_patterns = analysis_cfg.get("client_name_patterns", []) or []
    client_domain = analysis_cfg.get("client_domain", "") or ""
    competitor_domains = list(config.get("known_brands", []) or []) + top_competitor_domains(
        data, client_domain)
    geo_context = av_config.get(
        "geo_context", f"I'm in {analysis_cfg.get('location', 'North Vancouver, BC')}.")

    run_ts = datetime.now(_UTC).isoformat()
    def _save_engine(engine, engine_rows):
        # FN.4: each engine's rows are stored when that engine finishes.
        if engine_rows:
            save_probe_rows(
                db_path, engine_rows,
                store_raw_answer=bool(av_config.get("store_raw_answer", False)),
                raw_answer_max_chars=av_config.get(
                    "raw_answer_max_chars", DEFAULT_RAW_ANSWER_MAX_CHARS),
            )
            print(f"  Saved {len(engine_rows)} {engine} row(s).")

    rows = run_engine_probes(
        probes, questions, geo_context,
        client_name_patterns, client_domain, competitor_domains, run_ts,
        negative_terms=av_config.get("negative_terms") or [],
        on_engine_done=_save_engine)
    history_runs = int(av_config.get("history_runs", DEFAULT_HISTORY_RUNS))
    trends = {
        engine: get_engine_trend(db_path, engine, limit=history_runs)
        for engine in engines
    }

    # Phase D read-side enrichment (Y.6–Y.9): leaderboard, citations, sentiment,
    # AIVI — from the answers already fetched. Sentiment counts against the same
    # max_total_calls ceiling; brand-LLM + sentiment default OFF (zero calls).
    topic = re.sub(r"^ai_visibility_|\.md$", "",
                   os.path.basename(_derive_output_path(json_path)))
    topic = re.sub(r"_\d{8}_\d{4}$", "", topic) or "report"
    sentiment_budget = None
    if sentiment_mod.is_enabled(config.get("sentiment", {}) or {}):
        sentiment_budget = max(0, max_total_calls - total_calls)
    enrichment = run_report_enrichment(
        rows, engines, config, data, run_ts, topic, db_path, json_path,
        out_dir=os.path.dirname(os.path.abspath(args.out)) if args.out else ".",
        sentiment_call_budget=sentiment_budget,
        skipped=skipped, questions_planned=len(questions))

    report = generate_report(
        json_path, run_ts, engines, rows, trends, skipped, geo_context,
        analysis_cfg.get("client_name", "Client"), enrichment=enrichment)
    out_path = args.out or _derive_output_path(json_path)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(report)

    # AV-EXPORT: refresh the serp-compete consumption file from this run's stored
    # brand_mentions/ai_citations (pure read, no re-probe). The export is a
    # Compete-bound artifact like competitor_handoff_*.json, so it always lands in
    # the reports folder regardless of where the human --out report goes. Guarded so an
    # export failure can never abort a paid probe run. Spec: discover AV-EXPORT.
    av_path = _safe_write_av_export(
        db_path, report_paths.reports_dir(), client_slug, analysis_cfg.get("client_name"), run_ts)
    if av_path:
        print(f"AI_VISIBILITY_EXPORT_OUT={av_path}")

    executed = len(rows)
    print(f"AI visibility probes: {executed} answers recorded across {len(probes)} engine(s).")
    logger.info("Report written: %s", out_path)
    print(f"AI_VISIBILITY_OUT={out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
