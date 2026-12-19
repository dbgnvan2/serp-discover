"""brief_data_extraction.py — data extraction helpers for content brief generation.

Spec: serp_tool1_improvements_spec.md#I.5
"""
import json
import logging
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from urllib.parse import urlparse

from domain_utils import normalize_domain

#: The AI_Overview_Mode value that means "Google returned this overview only
#: when asked without a location" — a different question from the one the run
#: asked (finding D-C-21).
UNLOCATED_AIO_MODE = "fallback_without_location"

#: Content-type cells that record an absence of measurement rather than a
#: type. Counting them as types made "Not Measured" the plurality category of
#: every keyword once the enrichment cap applied it to ranks 6-10 (D2c review
#: finding 1). "N/A" is the field's own missing marker; "Not Measured" is
#: enrichment.NOT_MEASURED.
_UNMEASURED_CONTENT_TYPES = {"n/a", "not measured", ""}
import yaml

from intent_verdict import compute_serp_intent, load_mapping as load_intent_mapping
import keyword_demand
import enrichment
from title_patterns import compute_title_patterns, resolve_thresholds as _title_thresholds
from classifiers import classify_url_from_patterns, EntityClassifier
from play_routing import compute_recommended_play, load_play_routing
import feasibility as feasibility_module

#: metrics.NOT_COMPARABLE, repeated so this module does not import pandas.
NOT_COMPARABLE = "not comparable"


def progress(message):
    print(message, flush=True)


# Entity types treated as brand-placement (outreach) surfaces rather than
# direct competitors when they appear as AI Overview citation sources.
# Overridable via config.yml geo.outreach_entity_types (see caller).
# Spec: seo_geo_review_20260704.md T.3.
DEFAULT_OUTREACH_ENTITY_TYPES = (
    "directory",
    "media",
    "nonprofit",
    "professional_association",
    "education",
    "government",
)

SERP_VOCAB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "serp_vocab.yml")


def load_service_like_tokens(path=None):
    """Load service_like_tokens from serp_vocab.yml (editorial C.4).

    Used by the Recommended-Play engine to detect service-intent keywords.
    Returns () if the file/key is absent — a missing token list means "no
    keyword is service-like", never a crash.
    """
    path = path or SERP_VOCAB_PATH
    try:
        with open(path, "r", encoding="utf-8") as fh:
            vocab = yaml.safe_load(fh) or {}
    except (OSError, yaml.YAMLError) as exc:
        # Surface, never silently drop: a missing/malformed vocab file would
        # otherwise silently make every keyword non-service-like, disabling
        # local_pivot routing with no signal.
        logging.warning("Could not load service_like_tokens from %s: %s", path, exc)
        return ()
    return tuple(vocab.get("service_like_tokens", []) or [])


def load_local_intent_markers(path=None):
    """Load ``local_intent.markers`` from serp_vocab.yml (editorial).

    Read through ``feasibility.resolve_local_intent_markers`` so there is one
    definition of how the key is read, including its documented default. A
    missing or malformed file falls back to that default with a warning —
    never silently to "no keyword states local intent", which is how the
    local pivot came to be withheld from keywords that say "near me".
    """
    path = path or SERP_VOCAB_PATH
    try:
        with open(path, "r", encoding="utf-8") as fh:
            vocab = yaml.safe_load(fh) or {}
    except (OSError, yaml.YAMLError) as exc:
        logging.warning("Could not load local_intent.markers from %s: %s",
                        path, exc)
        return feasibility_module.DEFAULT_LOCAL_INTENT_MARKERS
    return feasibility_module.resolve_local_intent_markers(vocab)


def _domain_from_link(link):
    """Registrable host from a URL, lowercased, without a www. prefix."""
    return normalize_domain(link)


def _is_client_domain(domain, client_domain_lower):
    if not domain or not client_domain_lower:
        return False
    return domain == client_domain_lower or domain.endswith("." + client_domain_lower)

DEFAULT_CLIENT_CONTEXT = {
    "client_name": "Living Systems Counselling",
    "client_domain": "livingsystems.ca",
    "client_name_patterns": ["Living Systems"],
    "org_type": "Small nonprofit counselling organization",
    "location": "North Vancouver, BC, Canada",
    "framework_description": (
        "Bowen Family Systems Theory. Differentiation of self, emotional cutoff, "
        "triangles, and multigenerational family patterns."
    ),
    "content_focus": (
        "Counselling services and educational content grounded in Bowen Family Systems Theory."
    ),
    "additional_context": (
        "Prioritize practical recommendations a small nonprofit can execute. "
        "Avoid audiences outside counselling scope."
    ),
    "framework_terms": [
        "family systems", "bowen", "differentiation",
        "emotional cutoff", "triangles", "multigenerational",
        "nuclear family emotional", "societal emotional",
    ],
}

def load_yaml_config(config_path):
    if not os.path.exists(config_path):
        return {}
    try:
        progress(f"[1/7] Loading config from {config_path}...")
        with open(config_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception as e:
        print(f"Error loading config YAML ({config_path}): {e}")
        sys.exit(1)


def load_client_context_from_config(config):
    section = config.get("analysis_report", {}) if isinstance(config, dict) else {}

    context = {
        "client_name": section.get("client_name", DEFAULT_CLIENT_CONTEXT["client_name"]),
        "client_domain": section.get("client_domain", DEFAULT_CLIENT_CONTEXT["client_domain"]),
        "client_name_patterns": section.get(
            "client_name_patterns",
            DEFAULT_CLIENT_CONTEXT["client_name_patterns"]
        ),
        "org_type": section.get("org_type", DEFAULT_CLIENT_CONTEXT["org_type"]),
        "location": section.get(
            "location",
            config.get("serpapi", {}).get("location", DEFAULT_CLIENT_CONTEXT["location"])
        ),
        "framework_description": section.get(
            "framework_description", DEFAULT_CLIENT_CONTEXT["framework_description"]
        ),
        "content_focus": section.get("content_focus", DEFAULT_CLIENT_CONTEXT["content_focus"]),
        "additional_context": section.get(
            "additional_context", DEFAULT_CLIENT_CONTEXT["additional_context"]
        ),
        "framework_terms": section.get(
            "framework_terms", DEFAULT_CLIENT_CONTEXT["framework_terms"]
        ),
    }
    if isinstance(context["client_name_patterns"], str):
        context["client_name_patterns"] = [
            p.strip() for p in context["client_name_patterns"].split(",") if p.strip()
        ]
    return context


def _extract_domain(url):
    # `.replace("www.", "")` used to strip the sequence anywhere in the host
    # (D-C-08); domain_utils is the one definition.
    return normalize_domain(url)


def _safe_int(v, default=0):
    if v is None:
        return default
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    try:
        return int(str(v).strip())
    except Exception:
        return default


def _top_sources_for_keyword(organic_rows, source_keyword, max_n=5):
    ctr = Counter()
    for row in organic_rows:
        if row.get("Source_Keyword") != source_keyword:
            continue
        if row.get("Query_Label") != "A":
            continue
        src = row.get("Source")
        if src:
            ctr[src] += 1
    return ctr.most_common(max_n)


def _normalize_text(value):
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _classify_entity_distribution(distribution):
    counts = Counter({
        entity: _safe_int(count)
        for entity, count in (distribution or {}).items()
        if _safe_int(count) > 0
    })
    if not counts:
        return None, "unclassified"

    ranked = counts.most_common()
    top_entity, top_count = ranked[0]
    second_count = ranked[1][1] if len(ranked) > 1 else 0
    classified_total = sum(counts.values())
    top_pct = top_count / classified_total if classified_total else 0.0

    if top_pct >= 0.60:
        return top_entity, f"dominated_by_{top_entity}"

    tied_or_close = [
        entity for entity, count in ranked
        if (top_count - count) <= 2
    ]
    if len(tied_or_close) >= 2:
        return top_entity, f"mixed_{'_'.join(sorted(tied_or_close))}"

    return top_entity, f"{top_entity}_plurality"


def _entity_label_reason_text(entity_label, dominant_type):
    label = str(entity_label or "")
    if label.startswith("dominated_by_"):
        return f"Dominated by {label.removeprefix('dominated_by_')} entities."
    if label.endswith("_plurality"):
        return f"{label.removesuffix('_plurality').replace('_', ' ')} plurality."
    if label.startswith("mixed_"):
        return f"Mixed or contested across {label.removeprefix('mixed_').replace('_', ', ')}."
    if dominant_type:
        return f"Leading entity type: {dominant_type}."
    return "Mixed entity distribution."


def _client_match_patterns(client_name_patterns):
    patterns = []
    for pattern in client_name_patterns or []:
        normalized = _normalize_text(pattern)
        if len(normalized.split()) >= 2:
            patterns.append(normalized)
    return patterns


def _contains_phrase(text, phrase):
    return phrase and phrase in _normalize_text(text)


def _extract_excerpt(text, phrase, radius=80):
    normalized_text = str(text or "")
    idx = _normalize_text(normalized_text).find(phrase)
    if idx == -1:
        return None
    start = max(0, idx - radius)
    end = min(len(normalized_text), idx + len(phrase) + radius)
    return normalized_text[start:end].strip()


def _parse_trigger_words(trigger_text):
    if isinstance(trigger_text, list):
        cleaned = []
        for item in trigger_text:
            if item is None:
                continue
            text = str(item).strip().lower()
            if text:
                cleaned.append(text)
        return cleaned
    return [part.strip().lower() for part in str(trigger_text or "").split(",") if part.strip()]


def _count_terms_in_texts(terms, texts):
    counts = {}
    for term in terms:
        total = 0
        pattern = re.compile(rf"\b{re.escape(term)}\b", flags=re.IGNORECASE)
        for text in texts:
            total += len(pattern.findall(str(text or "")))
        if total:
            counts[term] = total
    return counts


# Review chunk Y1: both predicates now have ONE implementation, in
# `keyword_demand`. `brief_validation` had its own pair, and four copies of
# "is the demand measured" is four chances to lose the distinction between an
# unmeasured market and a small one (P1). These names stay as thin aliases
# because the audit path and the tests call them.
_demand_assessment = keyword_demand.assessment
_demand_too_small = keyword_demand.too_small


def _compute_strategic_flags(
    root_keywords,
    keyword_profiles,
    client_position,
    total_results_by_kw,
    paa_analysis,
    preferred_intents=None,
    min_volume_for_investment=None,
):
    """Compute strategic priority flags per keyword.

    Spec v2 Gap 4: when a SERP has mixed intent (serp_intent.is_mixed = True),
    set keyword_profiles[kw]['mixed_intent_strategy'] to one of:
      - "compete_on_dominant": dominant intent matches the client's existing
        intent presence (the client already ranks for this intent elsewhere).
      - "backdoor": dominant intent is uncompetable, but a non-dominant intent
        on this SERP appears in client.preferred_intents — there's a way in via
        a different content type.
      - "avoid": neither path applies.
    Non-mixed keywords get null.
    """
    preferred_intents = set(preferred_intents or [])

    # Client's existing intent presence: intents of keywords where the client
    # is currently visible. This is the client's "content-asset history" in
    # intent terms — what they've already proven they can rank for.
    client_intent_presence = set()
    for kw, profile in keyword_profiles.items():
        if profile.get("client_visible"):
            si = profile.get("serp_intent") or {}
            primary = si.get("primary_intent")
            if primary and primary not in ("uncategorised", "mixed"):
                client_intent_presence.add(primary)

    flags = {}

    client_organic = client_position.get("organic", [])
    summary = client_position.get("summary", {})
    declining = [
        item for item in client_organic
        if item.get("stability") == "declining"
    ]
    visible_kws = summary.get("keywords_with_any_visibility", [])

    if declining:
        worst = min(declining, key=lambda x: x.get("rank_delta") or 0)
        flags["defensive_urgency"] = "high"
        flags["defensive_detail"] = (
            f"Client's content '{worst.get('title', 'unknown')}' "
            f"dropped {abs(worst.get('rank_delta', 0))} positions "
            f"to rank #{worst.get('rank', '?')} for "
            f"'{worst.get('source_keyword', 'unknown')}'. "
            f"This page provides {summary.get('total_aio_citations', 0)} of the "
            f"client's AIO citations. If organic rank continues declining, "
            f"AIO citation loss is probable."
        )
    elif client_organic:
        flags["defensive_urgency"] = "low"
        flags["defensive_detail"] = "All client positions are stable or improving."
    else:
        flags["defensive_urgency"] = "none"
        flags["defensive_detail"] = "Client has no organic positions to defend."

    total_kws = len(root_keywords)
    visible_count = len(visible_kws)
    if visible_count == 0:
        flags["visibility_concentration"] = "absent"
        flags["concentration_detail"] = (
            f"Client has zero visibility across all {total_kws} tracked keywords."
        )
    elif visible_count == 1:
        flags["visibility_concentration"] = "critical"
        flags["concentration_detail"] = (
            f"Client visible for 1 of {total_kws} tracked keywords "
            f"('{visible_kws[0]}'). 100% of organic and AIO visibility depends on a single keyword cluster."
        )
    elif visible_count <= total_kws * 0.3:
        flags["visibility_concentration"] = "high"
        flags["concentration_detail"] = (
            f"Client visible for {visible_count} of {total_kws} tracked keywords."
        )
    else:
        flags["visibility_concentration"] = "distributed"
        flags["concentration_detail"] = (
            f"Client visible for {visible_count} of {total_kws} tracked keywords."
        )

    opportunity_scale = {}
    for kw in root_keywords:
        profile = keyword_profiles.get(kw, {})
        total_results = profile.get("total_results", total_results_by_kw.get(kw, 0))
        client_rank = profile.get("client_rank")
        client_delta = profile.get("client_rank_delta")
        not_comparable = profile.get("client_rank_stability") == "not_comparable"
        client_visible = profile.get("client_visible", False)
        entity_dominant = profile.get("entity_dominant_type")
        entity_label = profile.get("entity_label")
        demand_too_small, demand_basis = _demand_assessment(
            profile, min_volume_for_investment)

        if client_visible and client_delta is not None and client_delta < 0:
            action = "defend"
            reason = (
                f"Client ranks #{client_rank}, declined {abs(client_delta)} positions. "
                f"Protect existing visibility before expanding elsewhere."
            )
        elif client_visible:
            trend_text = (
                "not comparable (the previous run searched different text)"
                if not_comparable else
                "stable" if client_delta == 0 else
                "new (no history)" if client_delta is None else
                "improving"
            )
            action = "strengthen"
            reason = (
                f"Client ranks #{client_rank}. Position is {trend_text}. "
                f"Expand content depth to improve rank."
            )
        elif demand_too_small:
            # D-M-12 / D4.7. This read `total_results < 200`: Google's estimate
            # of how many PAGES exist for the query, not how many people search
            # it, so "market too small" did not follow from it — and
            # `_safe_int(…, 0)` made a MISSING estimate a measured zero, so a
            # keyword whose count Google did not return was told its market was
            # too small. A demand conclusion now comes only from a demand
            # figure: Moz's monthly volume, and only when Moz has a record.
            moz = profile.get("moz") or {}
            action = "skip"
            reason = (
                f"Monthly search volume {moz.get('volume')} is below the "
                f"{min_volume_for_investment} this client treats as worth "
                f"dedicated content (`moz.keyword_metrics."
                f"min_volume_for_investment`)."
            )
        elif entity_label in {"dominated_by_legal", "legal_plurality"}:
            action = "enter_cautiously"
            reason = (
                "Legal entities lead this SERP. Entry requires differentiated content "
                "that avoids competing on legal topics directly."
            )
        else:
            action = "enter"
            scale = (f"{total_results:,} total results"
                     if profile.get("total_results_measured")
                     else "Google reported no result-count estimate")
            reason = (
                f"{scale}. Client has no current visibility. "
                f"{_entity_label_reason_text(entity_label, entity_dominant)}"
            )

        # Spec v2 Gap 4: mixed-intent strategy.
        # Computed only for keywords whose serp_intent.is_mixed == True.
        mixed_intent_strategy = None
        si = profile.get("serp_intent") or {}
        if si.get("is_mixed"):
            # D-M-11 / D4.6. Two faults were here:
            #
            # 1. The gate was `dominant in client_intent_presence` — the set of
            #    intents the client ALREADY RANKS FOR. So a dominant intent the
            #    client serves was called a "backdoor" (defined as "the
            #    dominant intent is uncompetable"), and a client with no
            #    rankings yet — the case this tool exists for — could never get
            #    `compete_on_dominant`, because that set is empty.
            # 2. `max()` over a dict resolves a tie by insertion order, i.e. by
            #    SERP row order, so the same 5/5 page got two different
            #    strategies depending on which result Google returned first.
            #
            # What the client CAN serve is `client.preferred_intents`; where
            # they already rank only breaks a tie between equally dominant
            # preferred intents.
            distribution = si.get("intent_distribution") or {}
            scored = {intent: share for intent, share in distribution.items()
                      if share and share > 0}
            top_share = max(scored.values()) if scored else 0
            dominant_intents = sorted(
                intent for intent, share in scored.items() if share == top_share)
            non_dominant_intents = {
                intent for intent in scored if intent not in dominant_intents}

            preferred_dominant = [i for i in dominant_intents
                                  if i in preferred_intents]
            if preferred_dominant:
                mixed_intent_strategy = "compete_on_dominant"
            elif preferred_intents & non_dominant_intents:
                mixed_intent_strategy = "backdoor"
            else:
                mixed_intent_strategy = "avoid"

            # The tie is reported, not hidden: a reader told to "compete on the
            # dominant intent" needs to know two intents tied for dominance.
            # Presence picks which one to lead with, and only that.
            lead = None
            if preferred_dominant:
                already_ranking = [i for i in preferred_dominant
                                   if i in client_intent_presence]
                lead = (already_ranking or preferred_dominant)[0]

            # Persist back onto the keyword profile so downstream consumers
            # (LLM payload, validators, advisory briefing) can reference it.
            profile["mixed_intent_strategy"] = mixed_intent_strategy
            profile["mixed_intent_dominant"] = dominant_intents
            profile["mixed_intent_dominant_tied"] = len(dominant_intents) > 1
            profile["mixed_intent_lead"] = lead
        else:
            profile["mixed_intent_strategy"] = None
            profile["mixed_intent_dominant"] = []
            profile["mixed_intent_dominant_tied"] = False
            profile["mixed_intent_lead"] = None

        opportunity_scale[kw] = {
            "total_results": total_results,
            "total_results_measured": bool(profile.get("total_results_measured")),
            # Whether the demand question was answered at all, and on what.
            # "enter" used to be indistinguishable from "demand never
            # assessed" (D4b cold review, finding 4).
            "demand_assessed": demand_basis == "measured",
            "demand_basis": demand_basis,
            "client_rank": client_rank,
            "client_trend": (
                "not_comparable" if not_comparable
                else "declining" if client_delta is not None and client_delta < 0
                else "improving" if client_delta is not None and client_delta > 0
                else "stable" if client_delta == 0
                else "new" if client_visible
                else None
            ),
            "action": action,
            "reason": reason,
            "mixed_intent_strategy": mixed_intent_strategy,
        }

    flags["opportunity_scale"] = opportunity_scale

    priority_order = {"defend": 0, "strengthen": 1, "enter": 2, "enter_cautiously": 3, "skip": 4}
    priorities = []
    for kw in root_keywords:
        opp = opportunity_scale[kw]
        priorities.append({
            "action": opp["action"],
            "keyword": kw,
            "total_results": opp["total_results"],
            "total_results_measured": opp["total_results_measured"],
            "reason": opp["reason"],
        })

    # The tie-break uses the figure only when it is an index estimate. It was
    # breaking ties on 98 versus 100 — the size of the page each request asked
    # for — which ordered the content plan by an artifact of the fetch
    # (2026-11-19). With no estimate the order falls back to the action group,
    # then to the keyword order the caller gave.
    priorities.sort(key=lambda x: (
        priority_order.get(x["action"], 99),
        -(x["total_results"] if x["total_results_measured"] else 0)))
    flags["content_priorities"] = priorities

    cross = paa_analysis.get("cross_cluster", [])
    if cross:
        top_cross = cross[0]
        flags["top_cross_cluster_paa"] = {
            "question": top_cross["question"],
            "cluster_count": top_cross["cluster_count"],
            "combined_total_results": top_cross["combined_total_results"],
            # How many of its keywords contributed an index estimate. 0 means
            # the total is not a market size and must not be stated as one.
            "combined_total_results_keywords": top_cross.get(
                "combined_total_results_keywords", 0),
        }
    else:
        flags["top_cross_cluster_paa"] = None

    # GEO alerts (Spec: seo_geo_review T.4): the client holds a top-10
    # organic position but the AI Overview cites other sources. That page
    # is a reformat-for-extraction candidate before any new content.
    geo_alerts = []
    for kw in root_keywords:
        divergence = (keyword_profiles.get(kw, {}) or {}).get("aio_divergence") or {}
        if divergence.get("client_ranks_but_not_cited"):
            geo_alerts.append({
                "keyword": kw,
                "detail": (
                    "Client ranks in the organic top-10 but the AI Overview "
                    "cites other sources — prioritise answer-extraction "
                    "reformatting of the ranking page."
                ),
            })
    flags["geo_alerts"] = geo_alerts

    return flags


def _classify_paa_intent(paa_rows):
    """Group PAA questions by Intent_Tag written by serp_audit.py.

    Returns a dict with keys ``"External Locus"``, ``"Systemic"``, and
    ``"General"``, each containing a list of question strings.  Questions
    without an ``Intent_Tag`` fall into ``"General"``.
    """
    buckets = {"External Locus": [], "Systemic": [], "General": []}
    seen = set()
    for row in paa_rows:
        question = str(row.get("Question") or "").strip()
        if not question or question in seen:
            continue
        seen.add(question)
        tag = str(row.get("Intent_Tag") or "").strip()
        if tag in buckets:
            buckets[tag].append(question)
        else:
            buckets["General"].append(question)
    return buckets


#: Fetch states meaning "we never read this page's body", with the
#: plain-English reason each one is. A state missing from here falls to the
#: `elif state: read += 1` branch below and is counted as a page that WAS
#: read, so the brief would be told its signals were measured over more pages
#: than they were; `fetch_retryable` and `not_destination_page` were both
#: missing once, so the set is DERIVED from `enrichment.UNREAD_STATES` rather
#: than listed and a new state cannot be added in one place only. The words
#: come from `serp_vocab.yml` (`fetch_status.reasons`) through
#: `enrichment.reason_text`, which is their one home — this dict carried its
#: own copy of them until 2026-11-19.
_UNREAD_FETCH_STATES = {state: enrichment.reason_text(state)
                        for state in enrichment.UNREAD_STATES}


def _build_fetch_coverage(kw_rows):
    """Count which of a keyword's top-10 organic pages were actually read.

    P2 / D-C-20: every signal below (schema, extractability, E-E-A-T,
    freshness) is measured only on pages whose body was fetched. A page
    the fetch never read contributes no signal, and that is a gap in the
    measurement, not a finding about the page. This block is the
    denominator those counts are read against.

    Returns ``rows`` (top-10 rows considered), ``read``, ``unread``,
    ``by_state`` ({state: count} for unread rows) and ``reason_absent``,
    the sentence to print when a signal block has no data at all.
    """
    rows = kw_rows[:10]
    unread = Counter()
    read = 0
    for row in rows:
        state = str(row.get("fetch_state") or "")
        if state in _UNREAD_FETCH_STATES:
            unread[state] += 1
        elif state:
            read += 1
    unread_total = sum(unread.values())
    if unread_total:
        reasons = ", ".join(
            f"{count} because {_UNREAD_FETCH_STATES[state]}"
            for state, count in unread.most_common()
        )
        reason_absent = (
            f"{unread_total} of {len(rows)} top-10 pages were not read "
            f"({reasons}); no page that was read carried this signal"
        )
    else:
        reason_absent = (
            "no page carried this signal: the analysis JSON predates "
            "its capture, or page enrichment was switched off"
        )
    return {
        "rows": len(rows),
        "read": read,
        "unread": unread_total,
        "by_state": dict(unread.most_common()),
        "reason_absent": reason_absent,
    }


def _with_fetch_coverage(signals, coverage):
    """Attach the fetch coverage to one signal block.

    When the block has no data, its ``reason`` names what happened
    instead of calling a transient block a permanent absence (P1).
    """
    signals["fetch_coverage"] = coverage
    if not signals.get("data_available"):
        signals["reason"] = coverage["reason_absent"]
    return signals


def _build_schema_signals(kw_rows, client_domain_lower=""):
    """Summarise structured-data signals from enriched top-10 organic rows.

    Feeds the brief's FAQ / Answer-Extraction Plan and schema-gap lines.
    Spec: seo_geo_review_20260704.md T.1/G.2.

    Returns a dict with:
    - ``data_available``: False when no row carries schema enrichment
      data. ``_with_fetch_coverage`` then writes a ``reason`` saying
      which it was — pages the fetch never read, or a capture that
      never ran. All other fields are zero/empty in that case.
    - ``enriched_count``: rows that were enriched with schema data.
    - ``schema_type_counts``: {schema.org @type: page count} across rows.
    - ``faq_page_count``: rows with an FAQ block (FAQPage schema or FAQ
      heading heuristic).
    - ``pages_with_schema``: [{rank, source, schema_types, faq_present}]
      for rows carrying at least one schema type, rank order.
    - ``client_page``: the client's OWN enriched row, or ``None`` when the
      client is in no enriched top-10 (as ``_build_extractability`` already
      carries it). D-M-04: ``foundational_score.compute_structure`` read
      ``schema_type_counts`` — an aggregate over the whole top-10 — so a
      client with no measured page scored 66.67 on its competitors' markup.
      Spec: D3.13.
    """
    signals = {
        "data_available": False,
        "enriched_count": 0,
        "schema_type_counts": {},
        "faq_page_count": 0,
        "pages_with_schema": [],
        "client_page": None,
    }
    type_counts = Counter()
    for row in kw_rows[:10]:
        if "schema_types" not in row and "faq_present" not in row:
            continue
        signals["data_available"] = True
        signals["enriched_count"] += 1
        schema_types = row.get("schema_types") or []
        for schema_type in set(schema_types):
            type_counts[str(schema_type)] += 1
        if row.get("faq_present"):
            signals["faq_page_count"] += 1
        page = {
            "rank": row.get("rank"),
            "source": row.get("source"),
            "schema_types": sorted(str(t) for t in set(schema_types)),
            "faq_present": bool(row.get("faq_present")),
        }
        if schema_types:
            signals["pages_with_schema"].append(page)
        if signals["client_page"] is None and _is_client_domain(
                row.get("domain") or "", client_domain_lower):
            signals["client_page"] = page
    signals["schema_type_counts"] = dict(type_counts.most_common())
    return signals


def _normalize_question(text):
    return re.sub(r"[^a-z0-9 ]+", "", str(text or "").lower()).strip()


def _build_extractability(kw_rows, cited_domains, paa_questions,
                          client_domain_lower):
    """Answer-extractability audit of enriched top-10 organic pages.

    Spec: seo_geo_review_20260704.md T.2 — AI answer engines select pages
    they can lift a complete answer from: question-shaped headings in the
    searcher's words, answer at the top, FAQ block present. This compares
    those signals on pages the AI Overview cites vs pages that merely rank,
    and shows where the client's own page sits.

    Returns data_available=False when no row carries extractability
    data; the caller's ``fetch_coverage`` / ``reason`` say why.
    """
    normalized_paa = [_normalize_question(q) for q in (paa_questions or [])]
    normalized_paa = [q for q in normalized_paa if q]

    pages = []
    for row in kw_rows[:10]:
        if "question_heading_count" not in row:
            continue
        headings = [_normalize_question(h) for h in row.get("question_headings") or []]
        paa_matches = sum(
            1 for h in headings if h and any(
                h in q or q in h for q in normalized_paa
            )
        )
        domain = row.get("domain") or ""
        pages.append({
            "rank": row.get("rank"),
            "source": row.get("source"),
            "question_heading_count": row.get("question_heading_count", 0),
            "headings_matching_paa": paa_matches,
            "intro_text_length": row.get("intro_text_length", 0),
            "faq_present": bool(row.get("faq_present")),
            "is_cited_in_aio": domain in cited_domains,
            "is_client": _is_client_domain(domain, client_domain_lower),
        })

    if not pages:
        return {"data_available": False, "pages": [],
                "cited_avg_question_headings": None,
                "uncited_avg_question_headings": None,
                "client_page": None}

    def _avg(rows):
        return (
            round(sum(r["question_heading_count"] for r in rows) / len(rows), 1)
            if rows else None
        )

    cited_pages = [p for p in pages if p["is_cited_in_aio"]]
    uncited_pages = [p for p in pages if not p["is_cited_in_aio"]]
    client_pages = [p for p in pages if p["is_client"]]
    return {
        "data_available": True,
        "pages": pages,
        "cited_avg_question_headings": _avg(cited_pages),
        "uncited_avg_question_headings": _avg(uncited_pages),
        "client_page": client_pages[0] if client_pages else None,
    }


def _build_eeat_signals(kw_rows, client_domain_lower):
    """E-E-A-T author-signal audit of the enriched top-10 organic pages.

    Spec: seo_geo_deferred_spec_v1.md#G.3 — therapy is YMYL; both Google
    and AI engines weight visible author credentials on health content.
    Lets the brief say "N of M enriched pages carry credentialed bylines;
    the client's page shows none/some".

    Returns data_available=False when no row carries author-signal
    data; the caller's ``fetch_coverage`` / ``reason`` say why.
    """
    pages = []
    for row in kw_rows[:10]:
        if "author_present" not in row:
            continue
        pages.append({
            "rank": row.get("rank"),
            "source": row.get("source"),
            "author_present": bool(row.get("author_present")),
            "credential_hits": row.get("credential_hits") or [],
            "review_marker_present": bool(row.get("review_marker_present")),
            "is_client": _is_client_domain(
                row.get("domain") or "", client_domain_lower),
        })

    if not pages:
        return {"data_available": False, "pages": [],
                "credentialed_page_count": 0, "client_page": None}

    client_pages = [p for p in pages if p["is_client"]]
    return {
        "data_available": True,
        "pages": pages,
        "credentialed_page_count": sum(
            1 for p in pages if p["credential_hits"]),
        "client_page": client_pages[0] if client_pages else None,
    }


def _parse_iso_datetime(value):
    """Parse an ISO-ish timestamp into a naive UTC datetime, or None.

    Trims a trailing ``Z``; unparseable strings return None (counted as
    undated), never raise. Spec: seo_geo_deferred_spec_v1.md#G.6.
    """
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1]
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _build_freshness(kw_rows, run_created_at, client_domain_lower):
    """Content freshness/decay audit of the enriched top-10 organic pages.

    Spec: seo_geo_deferred_spec_v1.md#G.6 — AI answer surfaces and Google
    both prefer fresh YMYL content. Page ages are computed against the
    run's Created_At (NOT wall-clock) so re-extracting an old analysis
    JSON yields stable numbers.

    Returns data_available=False when no row carries freshness data;
    the caller's ``fetch_coverage`` / ``reason`` say why. Undated
    pages are reported honestly via dated_page_count — an absent date is
    never treated as age 0.
    """
    run_dt = _parse_iso_datetime(run_created_at)

    pages = []
    for row in kw_rows[:10]:
        if "published_time" not in row and "modified_time" not in row:
            continue
        published = row.get("published_time")
        modified = row.get("modified_time")
        # Age from the most recent signal: modified when parseable,
        # else published. Undated (neither parseable) -> age_days None.
        page_dt = _parse_iso_datetime(modified) or _parse_iso_datetime(published)
        age_days = None
        if page_dt is not None and run_dt is not None:
            age_days = (run_dt - page_dt).days
        pages.append({
            "rank": row.get("rank"),
            "source": row.get("source"),
            "published_time": published,
            "modified_time": modified,
            "age_days": age_days,
            "is_client": _is_client_domain(row.get("domain") or "", client_domain_lower),
        })

    if not pages:
        return {"data_available": False, "pages": [],
                "median_age_days": None, "dated_page_count": 0,
                "client_page": None}

    ages = sorted(p["age_days"] for p in pages if p["age_days"] is not None)
    if ages:
        mid = len(ages) // 2
        if len(ages) % 2:
            median_age = ages[mid]
        else:
            median_age = round((ages[mid - 1] + ages[mid]) / 2, 1)
    else:
        median_age = None

    client_pages = [p for p in pages if p["is_client"]]
    return {
        "data_available": True,
        "pages": pages,
        "median_age_days": median_age,
        "dated_page_count": len(ages),
        "client_page": client_pages[0] if client_pages else None,
    }


def _build_aio_citation_surfaces(
    citation_domains_by_kw,
    client_domain_lower,
    entity_of_domain,
    outreach_entity_types,
):
    """Global analysis of WHERE AI Overview citations point.

    Spec: seo_geo_review_20260704.md T.3 — most AI citations point at
    third-party surfaces (directories, media, forums), so the citation mix
    is an outreach plan, not just a competitor list.

    Returns:
    - total_citations / unique_domains
    - by_entity_type: {entity_type: citation count}
    - third_party_sources: non-client cited domains, citations desc —
      {domain, entity_type, citations, keywords, example_link}
    - outreach_candidates: the subset of third_party_sources whose entity
      type is in outreach_entity_types (surfaces where a brand can seek
      placement, as opposed to competitor counselling sites).
    """
    per_domain = {}
    for kw, domains in citation_domains_by_kw.items():
        for domain, info in domains.items():
            entry = per_domain.setdefault(domain, {
                "domain": domain,
                "entity_type": entity_of_domain.get(domain, "N/A"),
                "citations": 0,
                "keywords": [],
                "example_link": info.get("example_link"),
            })
            entry["citations"] += info.get("count", 0)
            if kw and kw not in entry["keywords"]:
                entry["keywords"].append(kw)

    by_entity = Counter()
    third_party = []
    for domain, entry in per_domain.items():
        by_entity[entry["entity_type"]] += entry["citations"]
        if not _is_client_domain(domain, client_domain_lower):
            third_party.append(entry)
    third_party.sort(key=lambda e: (-e["citations"], e["domain"]))

    outreach_set = set(outreach_entity_types)
    return {
        "total_citations": sum(by_entity.values()),
        "unique_domains": len(per_domain),
        "by_entity_type": dict(by_entity.most_common()),
        "third_party_sources": third_party[:25],
        "outreach_candidates": [
            e for e in third_party if e["entity_type"] in outreach_set
        ][:15],
    }


def _build_aio_divergence(cited_domains, top10_domains, client_domain_lower,
                          client_cited):
    """Per-keyword rank-vs-citation divergence.

    Spec: seo_geo_review_20260704.md T.4 — Google rank and AI citation are
    separate scores. Surfaces domains the AI Overview cites that do NOT rank
    top-10, top-10 rankers the AIO ignores, and the single most actionable
    GEO alert: the client ranks top-10 but is not cited.

    cited_domains: {domain: {count, example_link}} for this keyword's AIO.
    top10_domains: {domain: best_rank} from label-A organic rows, rank <= 10.
    """
    if not cited_domains:
        return {
            "has_aio_citations": False,
            "cited_not_ranking_top10": [],
            "ranking_top10_not_cited": [],
            "client_in_top10": any(
                _is_client_domain(d, client_domain_lower) for d in top10_domains
            ),
            "client_ranks_but_not_cited": False,
        }

    cited_not_ranking = [
        {"domain": domain, "citations": info.get("count", 0)}
        for domain, info in sorted(
            cited_domains.items(), key=lambda kv: (-kv[1].get("count", 0), kv[0])
        )
        if domain not in top10_domains
    ]
    ranking_not_cited = [
        {"domain": domain, "rank": rank}
        for domain, rank in sorted(top10_domains.items(), key=lambda kv: kv[1])
        if domain not in cited_domains
    ]
    client_in_top10 = any(
        _is_client_domain(d, client_domain_lower) for d in top10_domains
    )
    return {
        "has_aio_citations": True,
        "cited_not_ranking_top10": cited_not_ranking,
        "ranking_top10_not_cited": ranking_not_cited,
        "client_in_top10": client_in_top10,
        "client_ranks_but_not_cited": bool(client_in_top10 and not client_cited),
    }


_WORD_COUNT_BUCKETS = ("1-3", "4-5", "6+")


def _word_count_bucket(word_count):
    if word_count >= 6:
        return "6+"
    if word_count >= 4:
        return "4-5"
    return "1-3"


def _build_aio_trigger_analysis(overview_rows, probe_rows):
    """AI Overview trigger rate by query word count, run-wide.

    Spec: seo_geo_deferred_spec_v1.md#T.5 (T.5.4) — measures, on the
    client's own market, the claim that 6+-word situation-style queries
    trigger AI answers far more often than short keywords (the 23%-vs-77%
    figure from the source transcript). Computed across ALL queries in the
    run: every executed query in the overview (labels A / A.1 / A.2 / …)
    plus the "S"-label situational probes.

    Word counts use the logical query text (Executed_Query), not the
    location-suffixed string sent to Google — the forced-local suffix is a
    tool artifact, not part of how the searcher phrased the query. AIO
    presence is the main-response flag (Has_Main_AI_Overview for overview
    rows; probes never make fallback or token follow-up calls).

    Returns data_available=False for old analysis JSONs with no query
    rows; probe_results is empty when probes did not run.
    """
    entries = []
    for row in overview_rows or []:
        query = str(row.get("Executed_Query") or row.get("Source_Keyword") or "").strip()
        if not query:
            continue
        entries.append((len(query.split()), bool(row.get("Has_Main_AI_Overview"))))

    probe_results = []
    for row in probe_rows or []:
        query = str(row.get("Executed_Query") or "").strip()
        if not query:
            continue
        word_count = _safe_int(row.get("Word_Count"), len(query.split()))
        has_aio = bool(row.get("Has_AI_Overview"))
        entries.append((word_count, has_aio))
        probe_results.append({
            "query": query,
            "source_keyword": row.get("Source_Keyword"),
            "word_count": word_count,
            "has_aio": has_aio,
            "client_cited": bool(row.get("Client_Cited")),
            # A probe whose citations could not be resolved to a host has not
            # established "not cited"; the count travels with the flag so a
            # reader is not handed a measurement that was never taken (P1).
            "citations_unresolved": _safe_int(row.get("Citations_Unresolved"), 0),
        })

    buckets = {
        bucket: {"queries": 0, "aio_present": 0, "rate": None}
        for bucket in _WORD_COUNT_BUCKETS
    }
    for word_count, has_aio in entries:
        bucket = buckets[_word_count_bucket(word_count)]
        bucket["queries"] += 1
        if has_aio:
            bucket["aio_present"] += 1
    for bucket in buckets.values():
        if bucket["queries"]:
            bucket["rate"] = round(bucket["aio_present"] / bucket["queries"], 2)

    return {
        "data_available": bool(entries),
        "by_word_count_bucket": buckets,
        "probe_count": len(probe_results),
        "probe_results": probe_results,
    }


def _build_bing_visibility(bing_rows, root_keywords):
    """Per-keyword Bing visibility block plus a run-level summary.

    Spec: seo_geo_deferred_spec_v1.md#G.5 — ChatGPT search grounds
    substantially on Bing; this makes the client's Bing standing a
    measured fact instead of a blind spot. Old analysis JSONs (or runs
    with bing_check disabled) have no rows: every keyword reports
    checked=False and data_available is False — the report must then say
    the check was disabled, never guess.

    Returns:
    - data_available: True when at least one keyword was actually checked
    - by_keyword: {kw: {checked, client_rank, client_url, top3_domains}}
    - summary: {keywords_checked, client_visible_count}
    """
    by_keyword = {}
    for row in bing_rows or []:
        kw = row.get("Source_Keyword")
        if not kw:
            continue
        by_keyword[kw] = {
            "checked": bool(row.get("Checked")),
            "client_rank": row.get("Client_Rank"),
            "client_url": row.get("Client_URL"),
            "top3_domains": row.get("Top3_Domains") or [],
        }
    for kw in root_keywords:
        by_keyword.setdefault(kw, {
            "checked": False, "client_rank": None,
            "client_url": None, "top3_domains": [],
        })

    checked = [entry for entry in by_keyword.values() if entry["checked"]]
    return {
        "data_available": bool(checked),
        "by_keyword": by_keyword,
        "summary": {
            "keywords_checked": len(checked),
            "client_visible_count": sum(
                1 for entry in checked if entry["client_rank"] is not None),
        },
    }


def find_latest_gsc_sidecar(directory=None):
    """Newest ``gsc_analysis_*.json`` sidecar written by run_gsc_analysis.py.

    Returns (path, data) or (None, None). Reads only a local JSON file —
    no gsc_client import, no network — so the pipeline stays decoupled
    from the GSC integration (G.4.4).
    Spec: seo_geo_deferred_spec_v1.md#G.4.
    """
    import glob as _glob
    if directory is None:
        import report_paths
        directory = report_paths.reports_dir()
    candidates = _glob.glob(os.path.join(directory, "gsc_analysis_*.json"))
    if not candidates:
        return None, None
    path = max(candidates, key=os.path.getmtime)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return path, json.load(f)
    except (OSError, ValueError) as exc:
        progress(f"[warn] Could not read GSC sidecar {path}: {exc}")
        return None, None


def _build_gsc_summary(sidecar):
    """Compact ``gsc_summary`` payload block from a run_gsc_analysis sidecar.

    Only attached when config gsc.feed_strategic_flags is true and a
    sidecar exists (see brief_rendering.list_recommendations). GSC numbers
    are the client's PRIVATE first-party data: the prompt restricts them
    to client-position statements, never market-level claims.
    Spec: seo_geo_deferred_spec_v1.md#G.4.
    """
    if not sidecar:
        return None
    top_queries = sorted(
        [r for r in sidecar.get("per_query", []) if r.get("found")],
        key=lambda r: -(r.get("impressions") or 0),
    )[:10]
    return {
        "generated_at": sidecar.get("generated_at"),
        "source_analysis": sidecar.get("source_analysis"),
        "lookback_days": sidecar.get("lookback_days"),
        "date_range": sidecar.get("date_range"),
        "queries_checked": sidecar.get("queries_checked"),
        "queries_with_data": sidecar.get("queries_with_data"),
        # D2b.6 — without these, "queries_with_data: 0" reads to the LLM as
        # "no search traffic" when the fetch simply failed. Absent in an
        # older sidecar means unknown, not complete.
        "fetch_complete": sidecar.get("fetch_complete"),
        "queries_not_reached": len(sidecar.get("queries_not_reached") or []),
        "sponge": sidecar.get("sponge"),
        "reformat_candidates": (sidecar.get("reformat_candidates") or [])[:10],
        "top_queries": [
            {
                "query": r.get("query"),
                "query_label": r.get("query_label"),
                "clicks": r.get("clicks"),
                "impressions": r.get("impressions"),
                "ctr": r.get("ctr"),
                "position": r.get("position"),
                "has_ai_overview": r.get("has_ai_overview"),
            }
            for r in top_queries
        ],
    }


def index_feasibility_by_keyword(feasibility_rows):
    """Map keyword -> its primary feasibility row (pivot rows excluded).

    Kept as a name here because callers and tests import it from this module;
    the one implementation lives in ``feasibility`` so the report renderers
    index the rows the same way (finding D-C-19).
    """
    return feasibility_module.index_feasibility_by_keyword(feasibility_rows)


def attach_recommended_plays(keyword_profiles, feasibility_rows,
                             service_like_tokens=None, routing=None,
                             local_intent_markers=None):
    """Compute recommended_play for every profile, from `feasibility_rows`.

    Purpose: One definition of "route the plays", so every producer of
             keyword_profiles reaches the same verdict from the same inputs.
    Spec:    report_content_direction_spec.md#CD.8
    Tests:   tests/test_play_feasibility_ordering.py::test_cd8_*

    This exists as a named function because it has to be called twice on the
    real pipeline, at two different times:

      1. serp_audit.py builds keyword_profiles while writing the audit JSON.
         When feasibility ran inside that same pass, the rows are present and
         the verdict is final.
      2. run_feasibility.py computes Domain Authority separately, afterwards,
         and writes keyword_feasibility back into the same JSON. Before CD.8 it
         stopped there, leaving every play routed on the empty feasibility it
         saw in step 1 — so a report could carry "Ranking is unlikely (high DA
         gap)" directly above a measured High Feasibility and a -14 gap. The
         verdict was not merely low-confidence, it was the opposite verdict:
         re-routing the 2026-08-26 run with its own DA data turns both keywords
         from extraction_play (confidence low) into rank_play (confidence high).

    Returns the number of profiles whose play id changed, so callers can report
    the correction rather than silently rewriting a verdict (P6).
    """
    if routing is None:
        routing = load_play_routing()
    if service_like_tokens is None:
        service_like_tokens = load_service_like_tokens()
    if local_intent_markers is None:
        local_intent_markers = load_local_intent_markers()

    by_kw = index_feasibility_by_keyword(feasibility_rows)
    changed = 0
    for kw, profile in (keyword_profiles or {}).items():
        previous = (profile.get("recommended_play") or {}).get("play")
        profile["recommended_play"] = compute_recommended_play(
            profile,
            feasibility_row=by_kw.get(kw),
            keyword=kw,
            service_like_tokens=service_like_tokens,
            routing=routing,
            local_intent_markers=local_intent_markers,
        )
        if (profile["recommended_play"] or {}).get("play") != previous:
            changed += 1
    return changed


def _build_feasibility_summary(feasibility_rows):
    """Compact summary of keyword feasibility data for the LLM payload.

    Returns a dict with:
    - ``low_feasibility``: list of {keyword, gap, suggested_pivot} for
      Low Feasibility primary keywords (query_label != "P").
    - ``moderate_feasibility``: list of keyword strings.
    - ``high_feasibility``: list of keyword strings.
    - ``not_measured``: list of {keyword, coverage} for primary keywords with
      no feasibility verdict.
    - ``coverage``: {"with_verdict": int, "attempted": int} over the primary
      keywords.
    - ``pivot_serp_results``: list of {keyword, suggested_pivot, client_in_local_pack}
      for pivot keywords (query_label == "P") where pivot data was fetched.

    The three verdict buckets used to be the whole summary, so a keyword with
    no Domain Authority coverage was absent from the prompt with no count:
    the LLM saw two low-feasibility keywords out of ten and wrote as though
    the run had analysed two keywords (P2, finding F8). The unmeasured ones
    are listed with their coverage, and the count travels with them.
    """
    primary = [r for r in feasibility_rows if r.get("Query_Label") != "P" and r.get("query_label") != "P"]
    pivots  = [r for r in feasibility_rows if r.get("Query_Label") == "P" or r.get("query_label") == "P"]

    low, moderate, high, not_measured = [], [], [], []
    for row in primary:
        status = row.get("feasibility_status", "")
        kw = row.get("Keyword") or row.get("keyword_text") or ""
        gap = row.get("gap")
        suggested = row.get("suggested_keyword", "")
        if status == "Low Feasibility":
            low.append({"keyword": kw, "gap": gap, "suggested_pivot": suggested})
        elif status == "Moderate Feasibility":
            moderate.append(kw)
        elif status == "High Feasibility":
            high.append(kw)
        else:
            not_measured.append({
                "keyword": kw,
                "coverage": feasibility_module.coverage_phrase(
                    row.get("da_count"), row.get("da_missing")),
                "reason": row.get("no_measurement_reason") or "",
            })

    pivot_results = []
    for row in pivots:
        source = row.get("Source_Keyword") or row.get("source_keyword") or ""
        kw = row.get("Keyword") or row.get("keyword_text") or ""
        in_pack = row.get("Client_In_Local_Pack") if row.get("Client_In_Local_Pack") is not None else row.get("client_in_local_pack")
        pivot_results.append({
            "source_keyword": source,
            "pivot_keyword": kw,
            "client_in_local_pack": bool(in_pack) if in_pack is not None else None,
        })

    return {
        "low_feasibility": low,
        "moderate_feasibility": moderate,
        "high_feasibility": high,
        "not_measured": not_measured,
        "coverage": {
            "with_verdict": len(low) + len(moderate) + len(high),
            "attempted": len(primary),
        },
        "pivot_serp_results": pivot_results,
    }


def _build_moz_intent(serp_intent, moz_block, mapping):
    """Attach Moz's intent scores next to the repo's verdict.

    Purpose: report agreement or divergence per keyword without overriding
             the repo's rule-based classification.
    Spec:    moz_api_upgrade_spec_v1.md#T.3
    Tests:   test_moz_intent.py::TestBriefWiring

    A mixed-intent keyword has no single repo verdict to compare, so the
    repo intent is passed as None and the cross-check reports "not
    comparable" rather than inventing a disagreement.
    """
    if moz_block is None:
        return {"data_available": False, "status": "not_fetched"}
    profile = serp_intent or {}
    repo_intent = None if profile.get("is_mixed") else profile.get("primary_intent")
    try:
        from moz_keywords import crosscheck_intent
    except ImportError:
        return dict(moz_block)
    return crosscheck_intent(repo_intent, moz_block, mapping)


#: What `Total_Results` means when nothing records what the request asked for.
#: Judging the figure needs the page size, and a run written before
#: `Results_Requested` existed carries no record of it. The configured
#: `serpapi.num` is the caller's best evidence; with neither, the figure cannot
#: be judged at all, and a market scale that cannot be checked is one the brief
#: must not state.
TOTAL_RESULTS_BASIS_RECORDED = "results_requested_recorded"
TOTAL_RESULTS_BASIS_CONFIG = "serpapi_num_from_config"
TOTAL_RESULTS_BASIS_UNKNOWN = "request_size_unknown"


def _total_results_is_credible(overview_row, results_requested_default=None):
    """Whether this row's `Total_Results` can be an index estimate at all.

    Google has largely stopped publishing the "About N results" estimate. What
    comes back instead is the count of results on the page that was fetched —
    98 to 100 for all ten queries of the 2026-11-19 run, which asked for 100.
    A figure no larger than the request therefore says nothing about the size
    of a market, and this one was being printed as each keyword's scale.

    Returns ``(credible, basis)``. ``basis`` names what the judgement rested
    on, so a consumer can tell a figure checked against the run's own recorded
    request from one checked against a config file that may have changed since.
    """
    requested = _safe_int((overview_row or {}).get("Results_Requested"), None)
    basis = TOTAL_RESULTS_BASIS_RECORDED
    if requested is None:
        requested = _safe_int(results_requested_default, None)
        basis = TOTAL_RESULTS_BASIS_CONFIG
    if requested is None or requested <= 0:
        # Nothing says how big the page was, so nothing can vouch for the
        # figure. Withholding it is not a claim that the market is small; it
        # is the absence of a claim, which is what the brief had wrong.
        return False, TOTAL_RESULTS_BASIS_UNKNOWN

    value = _safe_int((overview_row or {}).get("Total_Results"), None)
    if value is None:
        return False, basis
    return value > requested, basis


def extract_analysis_data_from_json(
    data,
    client_domain,
    client_name_patterns=None,
    framework_terms=None,
    known_brands=None,
    serp_intent_thresholds=None,
    intent_mapping=None,
    preferred_intents=None,
    outreach_entity_types=None,
    play_routing=None,
    service_like_tokens=None,
    moz_keyword_metrics=None,
    moz_intent_metrics=None,
    moz_intent_mapping=None,
    min_volume_for_investment=None,
    title_pattern_thresholds=None,
    results_requested_default=None,
):
    """Build a compact, pre-verified analysis object from market_analysis_v2.json.

    outreach_entity_types: entity types treated as outreach surfaces in the
        AIO citation analysis (Spec: seo_geo_review T.3). Defaults to
        DEFAULT_OUTREACH_ENTITY_TYPES; overridable via config.yml
        geo.outreach_entity_types.

    New (spec v2):
        known_brands: list of competitor brand domain/name strings — drives
            domain_role classification in serp_intent and brand_only detection
            in title_patterns. If None, [].
        serp_intent_thresholds: dict overriding intent_verdict.DEFAULT_THRESHOLDS.
            If None, defaults from intent_verdict are used.
        intent_mapping: pre-loaded mapping dict (from load_intent_mapping()).
            If None, loaded once from intent_mapping.yml at the project root.
    """
    # Normalised, like every row domain it is compared against. `www.x.ca`
    # in config.yml used to make every client match fail silently (D2c
    # review finding 5).
    client_domain_lower = normalize_domain(client_domain)
    client_name_patterns = client_name_patterns or []
    framework_terms = framework_terms or DEFAULT_CLIENT_CONTEXT["framework_terms"]
    client_phrase_patterns = _client_match_patterns(client_name_patterns)
    known_brands = list(known_brands or [])
    preferred_intents = list(preferred_intents or [])
    outreach_entity_types = list(outreach_entity_types or DEFAULT_OUTREACH_ENTITY_TYPES)

    # Load intent mapping once. Cached at the call site if the caller supplies
    # one; otherwise loaded fresh here. Failure to load is a HARD error — the
    # rest of the pipeline assumes serp_intent is computable.
    if intent_mapping is None:
        intent_mapping = load_intent_mapping()

    # Recommended-Play routing table + service-token vocabulary. Loaded once
    # here (like intent_mapping) unless the caller supplies them. A malformed
    # play_routing.yml is a HARD error — fail loudly rather than silently
    # skipping the verdict for every keyword.
    if play_routing is None:
        play_routing = load_play_routing()
    if service_like_tokens is None:
        service_like_tokens = load_service_like_tokens()

    # For title_patterns brand_only detection, combine the client's own brand
    # patterns with the operator-supplied known_brands so client URLs that
    # surface as bare-brand titles are classified correctly.
    title_brand_aliases = list(client_name_patterns) + known_brands

    overview = data.get("overview", [])
    organic = data.get("organic_results", [])
    citations = data.get("ai_overview_citations", [])
    paa_rows = data.get("paa_questions", [])
    autocomplete = data.get("autocomplete_suggestions", [])
    related = data.get("related_searches", [])
    modules = data.get("serp_modules", [])
    local_pack = data.get("local_pack_and_maps", [])
    bigrams_trigrams = data.get("serp_language_patterns", [])
    recs = data.get("strategic_recommendations", [])
    ads = data.get("competitors_ads", [])
    # "S"-label situational probe rows (Spec: seo_geo_deferred_spec_v1.md
    # #T.5). Absent from old analysis JSONs / disabled runs — empty list.
    situational_probes = data.get("situational_probes", [])
    # Bing visibility rows (Spec: seo_geo_deferred_spec_v1.md#G.5).
    # Absent from old analysis JSONs / disabled runs — empty list.
    bing_rows = data.get("bing_visibility", [])

    if overview:
        first = overview[0]
        metadata = {
            "run_id": first.get("Run_ID"),
            "created_at": str(first.get("Created_At") or "unknown"),
            "google_url_sample": first.get("Google_URL"),
        }
    else:
        metadata = {"run_id": "unknown", "created_at": "unknown", "google_url_sample": None}

    root_keywords = sorted({r.get("Source_Keyword") for r in overview if r.get("Source_Keyword")})

    total_results_by_kw = {}
    total_results_measured = {}
    total_results_basis = {}
    queries = []
    overview_by_kw = defaultdict(list)
    for r in overview:
        source_kw = r.get("Source_Keyword")
        if not source_kw:
            continue
        overview_by_kw[source_kw].append(r)
        if r.get("Query_Label") == "A" or source_kw not in total_results_by_kw:
            total_results_by_kw[source_kw] = _safe_int(r.get("Total_Results"), 0)
            # D4.7: the map stays an int (it feeds sums and sorts), but whether
            # Google reported a figure at all is recorded separately. "0 total
            # results" is a claim that no pages exist; "Google did not say" is
            # a different fact, and the report must not print the first when it
            # has the second.
            # "Measured" means the figure PARSED, not merely that the key was
            # present: `""`, `"N/A"` and `"unknown"` are all non-None and all
            # become 0 in the map, so `is not None` let the report print
            # "0 total results" as a fact (D4b cold review, finding 6).
            _sentinel = object()
            _parsed = _safe_int(r.get("Total_Results"), _sentinel) is not _sentinel
            # …and it has to be an INDEX ESTIMATE, not the count of the page we
            # asked for. Google has largely stopped publishing the "About N
            # results" estimate: on the 2026-11-19 run, with num=100, it
            # returned 98-100 for every one of the ten queries. A figure no
            # larger than the request cannot describe a market, and this one
            # was being printed in every keyword heading as its scale, was
            # summed across clusters, broke the tie in content priority
            # ordering, and made the prompt's "note if total_results < 500"
            # fire for every keyword on every run (2026-11-19).
            credible, basis = _total_results_is_credible(
                r, results_requested_default)
            total_results_measured[source_kw] = _parsed and credible
            total_results_basis[source_kw] = basis
        aio_text = str(r.get("AI_Overview") or "")
        client_mentioned = any(_contains_phrase(aio_text, phrase) for phrase in client_phrase_patterns)
        queries.append({
            "source_keyword": source_kw,
            "query_label": r.get("Query_Label"),
            "executed_query": r.get("Executed_Query"),
            "total_results": _safe_int(r.get("Total_Results"), 0),
            # Judged on this row, since each query made its own request.
            "total_results_measured": (
                _safe_int(r.get("Total_Results"), None) is not None
                and _total_results_is_credible(r, results_requested_default)[0]),
            "serp_features": r.get("SERP_Features"),
            "has_ai_overview": bool(r.get("Has_Main_AI_Overview")),
            # An overview only the un-located fallback probe returned is not
            # one a searcher in this market sees (D2c.13, finding D-C-21).
            "has_ai_overview_unlocated": bool(
                r.get("Has_Unlocated_AI_Overview")),
            "ai_overview_mode": r.get("AI_Overview_Mode"),
            "client_mentioned_in_aio_text": client_mentioned,
            "rank_1": {
                "title": r.get("Rank_1_Title"),
                "source": _extract_domain(r.get("Rank_1_Link")),
            },
            "rank_2": {
                "title": r.get("Rank_2_Title"),
                "source": _extract_domain(r.get("Rank_2_Link")),
            },
            "rank_3": {
                "title": r.get("Rank_3_Title"),
                "source": _extract_domain(r.get("Rank_3_Link")),
            },
        })

    organic_rows_by_kw = defaultdict(list)
    entity_by_kw = defaultdict(Counter)
    entity_ranks_seen = defaultdict(set)
    entity_rank_repeats = Counter()
    # A SERP written to the snapshot more than once: the same (rank, link) under
    # the same keyword. Measured on this project's own runs — one keyword had
    # 29 label-A rows, 3 per rank, all with one Run_ID — so label scoping alone
    # left the denominator inflated (D4b cold review, finding 3).
    entity_seen_results = defaultdict(set)
    entity_duplicate_rows = Counter()
    entity_breakdown_with_na = defaultdict(Counter)
    content_counter = Counter()
    content_breakdown_by_kw = defaultdict(Counter)
    source_counter = Counter()
    rank_deltas = []
    total_organic_rows = 0
    entity_na = 0
    content_unmeasured = 0
    client_organic = []
    top_sources_by_kw_counter = defaultdict(lambda: defaultdict(lambda: {"appearances": 0, "best_rank": 999, "entity_types": Counter()}))
    # {keyword: {domain: best_rank}} for label-A top-10 rows — feeds the
    # rank-vs-citation divergence analysis (Spec: seo_geo_review T.4).
    organic_top10_domains_by_kw = defaultdict(dict)

    for row in organic:
        source_kw = row.get("Source_Keyword")
        label = row.get("Query_Label")
        if not source_kw:
            continue
        total_organic_rows += 1
        rank = _safe_int(row.get("Rank"), 999)
        src = row.get("Source")
        entity = row.get("Entity_Type") or "N/A"
        content_type = row.get("Content_Type") or "N/A"
        snippet = str(row.get("Snippet") or "")
        title = str(row.get("Title") or "")
        link = str(row.get("Link") or "")

        if src:
            source_counter[src] += 1
        entity_breakdown_with_na[source_kw][entity] += 1
        # D-M-13 / D4.9: the entity distribution is scoped to the SAME rows the
        # intent verdict uses — label A. It counted every label, so a
        # "top entity-type share" for a keyword could be computed over the
        # primary SERP plus its alternative-query and probe rows, while the
        # intent verdict beside it was computed over the label-A top 10. Two
        # shares of one SERP that cannot both be shares of it.
        if label == "A":
            result_key = (rank, link.strip().lower())
            if result_key in entity_seen_results[source_kw]:
                # The identical result, counted once. Dropped, not silent:
                # the count travels on the profile and is logged (P2).
                entity_duplicate_rows[source_kw] += 1
            else:
                entity_seen_results[source_kw].add(result_key)
                if entity != "N/A":
                    entity_by_kw[source_kw][entity] += 1
                else:
                    entity_na += 1
                if rank in entity_ranks_seen[source_kw]:
                    # A repeated rank that survived the de-duplication is a
                    # DIFFERENT result at the same rank: a genuine second
                    # fetch, so the denominator is not one SERP's.
                    entity_rank_repeats[source_kw] += 1
                entity_ranks_seen[source_kw].add(rank)
        elif entity == "N/A":
            entity_na += 1
        if content_type.strip().lower() not in _UNMEASURED_CONTENT_TYPES:
            content_counter[content_type] += 1
            content_breakdown_by_kw[source_kw][content_type] += 1
        else:
            content_unmeasured += 1

        if label == "A":
            # Fix 5b: apply URL pattern fallback for rows with no content
            # classification (N/A or unknown from SerpAPI raw data).
            effective_ct = content_type
            if effective_ct in ("N/A", "unknown", "other"):
                pattern_ct = classify_url_from_patterns(link, entity)
                if pattern_ct:
                    effective_ct = pattern_ct
            row_profile = {
                "rank": rank,
                "title": title,
                "source": src,
                "entity_type": entity,
                "content_type": effective_ct,
                # Whether the ranked page itself was read. `intent_mapping.yml`
                # infers intent from the host only where this says "no", so a
                # page that was read and came back untypable keeps its drop.
                "page_read": enrichment.page_read_state(row.get("Fetch_State")),
                # D-M-04: every row carries its host, not only the rows that
                # happened to be extractability-enriched. The schema signals
                # need it to tell the client's own page from a competitor's.
                "domain": _domain_from_link(link),
            }
            # Schema/FAQ enrichment signals (Spec: seo_geo_review T.1/G.2).
            # Only enriched rows carry these; older analysis JSONs have
            # neither key, which _build_schema_signals treats as
            # "no schema data captured".
            if "Schema_Types" in row or "FAQ_Present" in row:
                row_profile["schema_types"] = row.get("Schema_Types") or []
                row_profile["faq_present"] = bool(row.get("FAQ_Present"))
            # Answer-extractability signals (Spec: seo_geo_review T.2).
            if "Question_Heading_Count" in row:
                row_profile["question_heading_count"] = _safe_int(
                    row.get("Question_Heading_Count"), 0)
                row_profile["question_headings"] = row.get("Question_Headings") or []
                row_profile["intro_text_length"] = _safe_int(
                    row.get("Intro_Text_Length"), 0)
            # Content freshness signals (Spec: seo_geo_deferred_spec_v1.md
            # #G.6). Older analysis JSONs carry neither key, which
            # _build_freshness treats as "no freshness data captured".
            if "Published_Time" in row or "Modified_Time" in row:
                row_profile["published_time"] = row.get("Published_Time")
                row_profile["modified_time"] = row.get("Modified_Time")
            # E-E-A-T author signals (Spec: seo_geo_deferred_spec_v1.md
            # #G.3). Older analysis JSONs carry no Author_Present key,
            # which _build_eeat_signals treats as "no data captured".
            # D-C-20: which pages were actually read. A blocked page's
            # absent signals are a gap in the fetch, not a fact about the
            # page, so the coverage travels with the signal counts below.
            if "Fetch_State" in row:
                row_profile["fetch_state"] = str(row.get("Fetch_State") or "")
            if "Author_Present" in row:
                row_profile["author_present"] = bool(row.get("Author_Present"))
                row_profile["credential_hits"] = row.get("Credential_Hits") or []
                row_profile["review_marker_present"] = bool(
                    row.get("Review_Marker_Present"))
            organic_rows_by_kw[source_kw].append(row_profile)
            if src:
                entry = top_sources_by_kw_counter[source_kw][src]
                entry["appearances"] += 1
                entry["best_rank"] = min(entry["best_rank"], rank)
                entry["entity_types"][entity] += 1
            if rank <= 10:
                dom = _domain_from_link(link)
                if dom:
                    best = organic_top10_domains_by_kw[source_kw].get(dom)
                    if best is None or rank < best:
                        organic_top10_domains_by_kw[source_kw][dom] = rank

        if client_domain_lower and client_domain_lower in link.lower():
            delta_raw = row.get("Rank_Delta")
            not_comparable = delta_raw == NOT_COMPARABLE
            delta = (None if not_comparable or delta_raw in (None, "", "N/A")
                     else _safe_int(delta_raw, 0))
            client_organic.append({
                "source_keyword": source_kw,
                "query_label": label,
                "rank": rank,
                "title": title,
                "link": link,
                "rank_delta": delta,
                # FN.9: the two runs sent different search text, so the
                # rank was measured but cannot be compared; not "new".
                "stability": (
                    "not_comparable" if not_comparable else
                    "new" if delta is None else
                    "stable" if delta == 0 else
                    "improving" if delta > 0 else
                    "declining"
                ),
            })

        delta_raw = row.get("Rank_Delta")
        if delta_raw not in (None, "", "N/A", NOT_COMPARABLE):
            delta = _safe_int(delta_raw, 0)
            if delta != 0:
                rank_deltas.append({
                    "source_keyword": source_kw,
                    "query_label": label,
                    "rank": rank,
                    "delta": delta,
                    "source": src,
                    "title": title,
                })

    aio_source_counter = Counter()
    aio_by_kw = defaultdict(Counter)
    client_aio_citations = []
    # {keyword: {domain: {count, example_link}}} — domain-level citation
    # records for surface/divergence analysis (Spec: seo_geo_review T.3/T.4).
    aio_citation_domains_by_kw = defaultdict(dict)
    #: Keywords whose overview came from the un-located fallback probe. Their
    #: citations are evidence about the topic, not about this market, so they
    #: are counted apart rather than mixed in (D2c review finding 2).
    unlocated_citation_count = 0
    unlocated_keywords = sorted({
        str(row.get("Source_Keyword"))
        for row in citations
        if row.get("AI_Overview_Mode") == UNLOCATED_AIO_MODE
        and row.get("Source_Keyword")})
    for row in citations:
        if row.get("AI_Overview_Mode") == UNLOCATED_AIO_MODE:
            unlocated_citation_count += 1
            continue
        src = row.get("Source")
        source_kw = row.get("Source_Keyword")
        link = str(row.get("Link") or "")
        title = row.get("Title")
        if src:
            aio_source_counter[src] += 1
            aio_by_kw[source_kw][src] += 1
        cited_domain = _domain_from_link(link)
        if cited_domain:
            rec = aio_citation_domains_by_kw[source_kw].setdefault(
                cited_domain, {"count": 0, "example_link": link or None}
            )
            rec["count"] += 1
        if client_domain_lower and client_domain_lower in link.lower():
            client_aio_citations.append({
                "source_keyword": source_kw,
                "query_label": row.get("Query_Label"),
                "title": title,
                "link": link,
            })

    # Entity-classify every unique cited domain (domain-level rules only, no
    # HTML) so the citation mix can be read as a surface map.
    _aio_entity_classifier = EntityClassifier()
    aio_entity_of_domain = {}
    for domains in aio_citation_domains_by_kw.values():
        for cited_domain in domains:
            if cited_domain not in aio_entity_of_domain:
                etype, _conf, _ev = _aio_entity_classifier.classify(cited_domain, None)
                aio_entity_of_domain[cited_domain] = etype or "N/A"
    aio_citation_surfaces = _build_aio_citation_surfaces(
        aio_citation_domains_by_kw,
        client_domain_lower,
        aio_entity_of_domain,
        outreach_entity_types,
    )

    # Google-surfaced discussion/forum threads per keyword (Spec:
    # seo_geo_review T.6) — named threads for the outreach plan.
    forum_threads_by_kw = defaultdict(list)
    for row in data.get("derived_expansions", []):
        if row.get("Type") != "Discussion/Forum":
            continue
        thread_link = str(row.get("Link") or "")
        forum_threads_by_kw[row.get("Source_Keyword")].append({
            "title": row.get("Term"),
            "link": thread_link,
            "domain": _domain_from_link(thread_link),
            "forum": row.get("Forum"),
            "date": row.get("Date"),
        })

    paa_unique = {}
    for row in paa_rows:
        question = row.get("Question")
        if not question:
            continue
        source_kw = row.get("Source_Keyword")
        record = paa_unique.setdefault(question, {
            "category": row.get("Category"),
            "score": _safe_int(row.get("Score"), 0),
            "source_keywords": [],
        })
        if source_kw and source_kw not in record["source_keywords"]:
            record["source_keywords"].append(source_kw)

    paa_cross_cluster = []
    paa_single_cluster = []
    for question, info in paa_unique.items():
        kws = sorted(info["source_keywords"])
        entry = {
            "question": question,
            "source_keywords": kws,
            "cluster_count": len(kws),
            # Summed over the keywords whose figure is an index estimate,
            # with the count of contributors beside it: adding page-size
            # numbers produced a total that looked like a market and ordered
            # these questions by it (P2 — say what was excluded).
            "combined_total_results": sum(
                total_results_by_kw.get(kw, 0) for kw in kws
                if total_results_measured.get(kw)),
            "combined_total_results_keywords": sum(
                1 for kw in kws if total_results_measured.get(kw)),
            "category": info.get("category"),
        }
        if len(kws) >= 2:
            paa_cross_cluster.append(entry)
        else:
            paa_single_cluster.append(entry)
    paa_cross_cluster.sort(key=lambda item: (-item["cluster_count"], -item["combined_total_results"], item["question"]))
    paa_single_cluster.sort(key=lambda item: (-item["combined_total_results"], item["question"]))
    paa_analysis = {
        "cross_cluster": paa_cross_cluster,
        "single_cluster": paa_single_cluster,
        "summary": {
            "total_unique_questions": len(paa_unique),
            "cross_cluster_count": len(paa_cross_cluster),
            "single_cluster_count": len(paa_single_cluster),
        },
    }

    paa_by_intent = _classify_paa_intent(paa_rows)

    feasibility_rows = data.get("keyword_feasibility", [])
    feasibility_summary = _build_feasibility_summary(feasibility_rows) if feasibility_rows else None

    autocomplete_by_kw = defaultdict(list)
    autocomplete_texts = []
    for row in autocomplete:
        source_kw = row.get("Source_Keyword")
        suggestion = row.get("Suggestion")
        if source_kw and suggestion:
            autocomplete_by_kw[source_kw].append({
                "suggestion": suggestion,
                "relevance": row.get("Relevance"),
            })
            autocomplete_texts.append(str(suggestion))

    related_by_kw = defaultdict(list)
    related_texts = []
    for row in related:
        source_kw = row.get("Source_Keyword")
        term = row.get("Term")
        if source_kw and term and term not in related_by_kw[source_kw]:
            related_by_kw[source_kw].append(term)
            related_texts.append(str(term))

    bigrams = []
    trigrams = []
    for row in bigrams_trigrams:
        item = {"phrase": row.get("Phrase"), "count": _safe_int(row.get("Count"), 0)}
        if row.get("Type") == "Bigram":
            bigrams.append(item)
        elif row.get("Type") == "Trigram":
            trigrams.append(item)

    client_language_mentions = []
    for item in (bigrams + trigrams):
        phrase_l = _normalize_text(item.get("phrase"))
        if any(phrase in phrase_l for phrase in client_phrase_patterns):
            client_language_mentions.append(item)

    modules_by_kw = defaultdict(list)
    for row in modules:
        if row.get("Query_Label") == "A" and row.get("Present"):
            modules_by_kw[row.get("Source_Keyword")].append({
                "module": row.get("Module"),
                "order": _safe_int(row.get("Order"), 999),
            })

    serp_has_local = set()
    for kw in root_keywords:
        for mod in modules_by_kw.get(kw, []):
            if mod.get("module") in ("local_results", "local_map", "local_pack"):
                serp_has_local.add(kw)
                break

    local_pack_summary = {}
    client_local = []
    local_rows_by_kw = defaultdict(list)
    for row in local_pack:
        if row.get("Query_Label") != "A":
            continue
        source_kw = row.get("Source_Keyword")
        if source_kw:
            local_rows_by_kw[source_kw].append(row)

    for kw in root_keywords:
        rows = local_rows_by_kw.get(kw, [])
        if rows:
            category_counter = Counter(str(r.get("Category") or "Unknown") for r in rows)
            ratings = [float(r.get("Rating")) for r in rows if r.get("Rating") not in (None, "", "N/A")]
            client_present = False
            for row in rows:
                website = str(row.get("Website") or "")
                if client_domain_lower and client_domain_lower in website.lower():
                    client_present = True
                    client_local.append({
                        "source_keyword": kw,
                        "rank": row.get("Rank"),
                        "name": row.get("Name"),
                        "category": row.get("Category"),
                    })
            local_pack_summary[kw] = {
                "total_businesses": len(rows),
                "top_categories": category_counter.most_common(5),
                "avg_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
                "client_present": client_present,
                "on_serp": kw in serp_has_local,
            }
    local_pack_summary["serp_local_pack_confirmed"] = sorted(serp_has_local)
    local_pack_summary["serp_local_pack_absent"] = sorted(kw for kw in root_keywords if kw not in serp_has_local)

    market_language = {
        "top_20_bigrams": sorted(bigrams, key=lambda x: -x["count"])[:20],
        "top_10_trigrams": sorted(trigrams, key=lambda x: -x["count"])[:10],
        "client_mentions": client_language_mentions,
        "bowen_theory_terms": [],
    }

    aio_analysis = {}
    for kw in root_keywords:
        a_query = next((q for q in overview_by_kw.get(kw, []) if q.get("Query_Label") == "A"), None)
        aio_text = str((a_query or {}).get("AI_Overview") or "")
        opening_excerpt = aio_text[:400] if aio_text else None
        client_excerpt = None
        client_mentioned = False
        for phrase in client_phrase_patterns:
            if _contains_phrase(aio_text, phrase):
                client_mentioned = True
                client_excerpt = _extract_excerpt(aio_text, phrase)
                break
        top_sources = [source for source, _count in aio_by_kw.get(kw, Counter()).most_common(10)]
        sources_named = [source for source in top_sources if _contains_phrase(aio_text, _normalize_text(source))]
        key_phrases = []
        for item in (market_language["top_20_bigrams"] + market_language["top_10_trigrams"]):
            phrase = item["phrase"]
            if _contains_phrase(aio_text, _normalize_text(phrase)):
                key_phrases.append(phrase)
        unlocated = bool((a_query or {}).get("Has_Unlocated_AI_Overview"))
        if unlocated:
            # The words exist; they are just not the answer a searcher here
            # is shown. Reporting the excerpt and the client mention as this
            # market's would contradict has_aio: False on the same row.
            client_mentioned, client_excerpt = False, None
            sources_named, key_phrases = [], []
        aio_analysis[kw] = {
            "has_aio": bool((a_query or {}).get("Has_Main_AI_Overview")),
            "has_aio_unlocated": unlocated,
            "aio_length_chars": len(aio_text),
            "sources_named_in_text": sources_named[:10],
            "client_mentioned": client_mentioned,
            "client_excerpt": client_excerpt,
            "key_phrases": key_phrases[:12],
            "opening_excerpt": opening_excerpt,
        }

    # Framework language subset is computed after AIO/language extraction to keep zeros explicit.
    term_counts = []
    for term in framework_terms:
        total = 0
        for item in (bigrams + trigrams):
            if term in _normalize_text(item.get("phrase")):
                total += _safe_int(item.get("count"), 0)
        term_counts.append({"phrase": term, "count": total})
    market_language["bowen_theory_terms"] = term_counts

    tool_recommendations_verified = []
    all_trigger_words = set()
    organic_titles = [row.get("Title") for row in organic]
    organic_snippets = [row.get("Snippet") for row in organic]
    aio_texts = [row.get("AI_Overview") for row in overview]
    paa_texts = [row.get("Question") for row in paa_rows]
    for row in recs:
        triggers = _parse_trigger_words(row.get("Triggers"))
        all_trigger_words.update(triggers)
        found = {
            "in_paa_questions": _count_terms_in_texts(triggers, paa_texts),
            "in_organic_titles": _count_terms_in_texts(triggers, organic_titles),
            "in_organic_snippets": _count_terms_in_texts(triggers, organic_snippets),
            "in_aio_text": _count_terms_in_texts(triggers, aio_texts),
            "in_autocomplete": _count_terms_in_texts(triggers, autocomplete_texts),
            "in_related_searches": _count_terms_in_texts(triggers, related_texts),
        }
        source_totals = {
            name: sum(bucket.values())
            for name, bucket in found.items()
        }
        primary_source = max(source_totals.items(), key=lambda item: item[1])[0] if any(source_totals.values()) else "none"
        tool_recommendations_verified.append({
            "pattern_name": row.get("Pattern_Name"),
            "trigger_words_searched_for": triggers,
            "triggers_found": found,
            "content_angle": row.get("Content_Angle"),
            "status_quo_message": row.get("Status_Quo_Message"),
            "reframe": row.get("Bowen_Bridge_Reframe"),
            "verdict_inputs": {
                "any_paa_evidence": bool(found["in_paa_questions"]),
                "any_autocomplete_evidence": bool(found["in_autocomplete"]),
                "total_trigger_occurrences": sum(source_totals.values()),
                "primary_evidence_source": primary_source,
            },
        })

    autocomplete_summary = {
        "total_suggestions": len(autocomplete),
        "by_keyword": {kw: len(rows) for kw, rows in autocomplete_by_kw.items()},
        "trigger_word_hits": {
            trigger: sorted({
                row["suggestion"]
                for rows in autocomplete_by_kw.values()
                for row in rows
                if re.search(rf"\b{re.escape(trigger)}\b", str(row["suggestion"]), flags=re.IGNORECASE)
            })
            for trigger in sorted(all_trigger_words)
        },
    }

    competitive_landscape = {}
    keyword_profiles = {}
    for kw in root_keywords:
        kw_rows = sorted(organic_rows_by_kw.get(kw, []), key=lambda x: x["rank"])
        fetch_coverage = _build_fetch_coverage(kw_rows)
        # P2 / D4.9: an entity share whose denominator is more than one page
        # must not pass as a top-10 share in silence.
        _kept = sum(entity_by_kw.get(kw, {}).values())
        _dupes = entity_duplicate_rows.get(kw, 0)
        if _dupes:
            logging.warning(
                "entity_distribution for %r: kept %d of %d label-A rows — %d "
                "were the same result written more than once.",
                kw, _kept, _kept + _dupes, _dupes)
        if entity_rank_repeats.get(kw):
            logging.warning(
                "entity_distribution for %r covers %d rows with %d ranks held "
                "by more than one result: more than one fetch is present, so "
                "this share is not one SERP's.",
                kw, _kept, entity_rank_repeats[kw])
        top_sources = []
        for source, info in sorted(
            top_sources_by_kw_counter.get(kw, {}).items(),
            key=lambda item: (-item[1]["appearances"], item[1]["best_rank"], item[0])
        )[:5]:
            entity_type = info["entity_types"].most_common(1)[0][0] if info["entity_types"] else "N/A"
            top_sources.append({
                "source": source,
                "appearances": info["appearances"],
                "entity_type": entity_type,
                "best_rank": info["best_rank"],
            })
        competitive_landscape[kw] = {
            "total_organic_results": len(kw_rows),
            "entity_breakdown": dict(entity_breakdown_with_na.get(kw, {})),
            "top_sources": top_sources,
            "content_type_breakdown": dict(content_breakdown_by_kw.get(kw, {})),
        }

        paa_for_kw = sorted([
            question for question, info in paa_unique.items()
            if kw in info["source_keywords"]
        ])
        local_summary = local_pack_summary.get(kw, {})
        kw_client_org = [item for item in client_organic if item["source_keyword"] == kw and item["query_label"] == "A"]
        kw_client_aio = [item for item in client_aio_citations if item["source_keyword"] == kw]
        modules_list = [
            f"{item['module']}:{item['order']}"
            for item in sorted(modules_by_kw.get(kw, []), key=lambda x: x["order"])
        ]
        dominant_type, entity_label = _classify_entity_distribution(entity_by_kw.get(kw, {}))

        # SERP intent verdict — top-10 organic only (spec Fix 1 denominator rule).
        # row_profile carries 'source' (domain) not the full link; substring
        # matching on 'source' still works for client/competitor detection.
        kw_has_local_pack = kw in serp_has_local
        kw_local_pack_count = local_pack_summary.get(kw, {}).get("total_businesses", 0)
        serp_intent = compute_serp_intent(
            organic_rows=kw_rows[:10],
            has_local_pack=kw_has_local_pack,
            client_domain=client_domain_lower,
            known_brand_domains=known_brands,
            local_pack_member_count=kw_local_pack_count,
            mapping=intent_mapping,
            thresholds=serp_intent_thresholds,
        )

        # Title pattern extraction (the configured number of titles, in rank
        # order). The count and the dominance threshold are editorial and come
        # from `config.yml title_patterns`; they were Python constants while
        # every threshold family beside them was config (review chunk Y1).
        _top_n, _dominant = (title_pattern_thresholds
                             or _title_thresholds(None))
        kw_titles = [r.get("title", "") for r in kw_rows[:_top_n]]
        title_patterns = compute_title_patterns(
            kw_titles, brand_aliases=title_brand_aliases,
            top_n=_top_n, dominant_threshold=_dominant)

        keyword_profiles[kw] = {
            # Moz demand/competition metrics, pre-computed and passed in by the
            # caller (Spec: moz_api_upgrade_spec_v1.md#T.2). Always present:
            # when Moz has no record the block says so rather than reporting
            # zeros, so the LLM can never read "volume 0" as "no demand".
            "moz": (moz_keyword_metrics or {}).get(kw) or {
                "data_available": False, "status": "not_fetched",
            },
            # Moz's independent intent read, compared with — never
            # substituted for — the repo's own intent_mapping.yml verdict
            # (Spec: moz_api_upgrade_spec_v1.md#T.3).
            "moz_intent": _build_moz_intent(
                serp_intent, (moz_intent_metrics or {}).get(kw), moz_intent_mapping
            ),
            "total_results": total_results_by_kw.get(kw, 0),
            # False when Google returned no estimate, when what it returned
            # did not parse, or when the figure was no larger than the page
            # the request asked for — in which case it is that page's own
            # result count and not a market size (2026-11-19). `_basis` names
            # what the size judgement rested on.
            "total_results_measured": total_results_measured.get(kw, False),
            "total_results_basis": total_results_basis.get(kw),
            "serp_modules": modules_list,
            "has_ai_overview": aio_analysis.get(kw, {}).get("has_aio", False),
            "has_local_pack": kw_has_local_pack,
            "has_discussions_forums": any("discussions" in item["module"] or "forums" in item["module"] for item in modules_by_kw.get(kw, [])),
            "entity_distribution": dict(entity_by_kw.get(kw, {})),
            # D4.9: every share states its own denominator, and says when the
            # rows are more than one page's worth.
            "entity_distribution_rows": sum(entity_by_kw.get(kw, {}).values()),
            "entity_distribution_rank_repeats": entity_rank_repeats.get(kw, 0),
            "entity_distribution_duplicate_rows": entity_duplicate_rows.get(kw, 0),
            # False when a rank is held by more than one DISTINCT result, i.e.
            # the rows are more than one SERP's and the share is not a top-10
            # share. Measured on this project's own runs: the snapshot carries
            # no field that says which fetch a row came from, so the rows
            # cannot be split — the share is reported with its real
            # denominator and marked (D4b cold review, finding 3).
            "entity_distribution_single_serp":
                not entity_rank_repeats.get(kw, 0),
            "entity_dominant_type": dominant_type,
            "entity_label": entity_label,
            "top5_organic": kw_rows[:5],
            "aio_citation_count": sum(aio_by_kw.get(kw, Counter()).values()),
            "aio_top_sources": aio_by_kw.get(kw, Counter()).most_common(5),
            "paa_questions": paa_for_kw,
            "paa_count": len(paa_for_kw),
            "autocomplete_top10": [item["suggestion"] for item in autocomplete_by_kw.get(kw, [])[:10]],
            "related_searches": related_by_kw.get(kw, [])[:10],
            "local_pack_count": local_summary.get("total_businesses", 0),
            "client_visible": bool(kw_client_org or kw_client_aio or local_summary.get("client_present")),
            "client_rank": kw_client_org[0]["rank"] if kw_client_org else None,
            "client_rank_delta": kw_client_org[0]["rank_delta"] if kw_client_org else None,
            "client_rank_stability": kw_client_org[0]["stability"] if kw_client_org else None,
            "client_aio_cited": bool(kw_client_aio),
            "serp_intent": serp_intent,
            "title_patterns": title_patterns,
            "schema_signals": _with_fetch_coverage(
                _build_schema_signals(kw_rows, client_domain_lower),
                fetch_coverage),
            "aio_divergence": _build_aio_divergence(
                aio_citation_domains_by_kw.get(kw, {}),
                organic_top10_domains_by_kw.get(kw, {}),
                client_domain_lower,
                client_cited=bool(kw_client_aio),
            ),
            "extractability": _with_fetch_coverage(
                _build_extractability(
                    kw_rows,
                    aio_citation_domains_by_kw.get(kw, {}),
                    paa_for_kw,
                    client_domain_lower,
                ), fetch_coverage),
            "freshness": _with_fetch_coverage(
                _build_freshness(
                    kw_rows,
                    metadata.get("created_at"),
                    client_domain_lower,
                ), fetch_coverage),
            "eeat_signals": _with_fetch_coverage(
                _build_eeat_signals(kw_rows, client_domain_lower),
                fetch_coverage),
        }

    client_aio_text_mentions = []
    for kw, analysis in aio_analysis.items():
        if analysis.get("client_mentioned"):
            client_aio_text_mentions.append({
                "source_keyword": kw,
                "query_label": "A",
                "excerpt": analysis.get("client_excerpt") or analysis.get("opening_excerpt"),
            })

    client_position = {
        "organic": [],
        "aio_citations": [],
        "aio_text_mentions": client_aio_text_mentions,
        "local_pack": client_local,
        "language_pattern_mentions": client_language_mentions,
    }
    for item in client_organic:
        competitors_above = []
        for row in organic_rows_by_kw.get(item["source_keyword"], []):
            if row["rank"] < item["rank"]:
                competitors_above.append({
                    "rank": row["rank"],
                    "source": row["source"],
                    "entity_type": row["entity_type"],
                })
        enriched = dict(item)
        enriched["competitors_above"] = competitors_above
        client_position["organic"].append(enriched)
    for item in client_aio_citations:
        kw = item["source_keyword"]
        item_copy = dict(item)
        item_copy["also_mentioned_in_aio_text"] = any(m["source_keyword"] == kw for m in client_aio_text_mentions)
        item_copy["aio_text_excerpt"] = aio_analysis.get(kw, {}).get("client_excerpt")
        client_position["aio_citations"].append(item_copy)

    visible_keywords = sorted({
        item["source_keyword"] for item in client_position["organic"]
    } | {
        item["source_keyword"] for item in client_position["aio_citations"]
    } | {
        item["source_keyword"] for item in client_position["aio_text_mentions"]
    } | {
        item["source_keyword"] for item in client_position["local_pack"]
    })
    deltas = [item["rank_delta"] for item in client_position["organic"] if item["rank_delta"] is not None]
    client_position["summary"] = {
        "total_organic_appearances": len({(item["source_keyword"], item["query_label"]) for item in client_position["organic"]}),
        "total_aio_citations": len(client_position["aio_citations"]),
        "total_aio_text_mentions": len(client_position["aio_text_mentions"]),
        "total_local_pack": len(client_position["local_pack"]),
        "keywords_with_any_visibility": visible_keywords,
        "keywords_with_zero_visibility": [kw for kw in root_keywords if kw not in visible_keywords],
        "has_declining_positions": any((delta or 0) < 0 for delta in deltas),
        "worst_delta": min(deltas) if deltas else None,
    }

    strategic_flags = _compute_strategic_flags(
        root_keywords=root_keywords,
        keyword_profiles=keyword_profiles,
        client_position=client_position,
        total_results_by_kw=total_results_by_kw,
        paa_analysis=paa_analysis,
        preferred_intents=preferred_intents,
        min_volume_for_investment=min_volume_for_investment,
    )

    # Recommended-Play verdict per keyword. Computed AFTER strategic_flags so
    # each profile already carries mixed_intent_strategy. Deterministic Python
    # only normalises signals; play_routing.yml makes the call.
    # Spec: seo_geo_review_20260704.md (T.4 rank-vs-citation divergence).
    attach_recommended_plays(
        keyword_profiles, feasibility_rows,
        service_like_tokens=service_like_tokens, routing=play_routing)

    ads_out = []
    for row in ads:
        ads_out.append({
            "keyword": row.get("Source_Keyword") or row.get("Root_Keyword"),
            "advertiser": row.get("Name"),
            "position": row.get("Rank"),
            "link": row.get("Link"),
        })

    return {
        "metadata": metadata,
        "root_keywords": root_keywords,
        "queries": queries,
        "organic_summary": {
            "total_rows": total_organic_rows,
            "entity_classified_count": total_organic_rows - entity_na,
            "entity_unclassified_count": entity_na,
            # The coverage travels with the figures: a content-type
            # distribution over 5 of 10 rows is not a distribution over 10
            # (P2, the D2a rule).
            "content_type_measured_count": total_organic_rows - content_unmeasured,
            "content_type_unmeasured_count": content_unmeasured,
        },
        "source_frequency_top30": source_counter.most_common(30),
        "content_type_distribution": content_counter.most_common(10),
        "rank_deltas_top20": sorted(rank_deltas, key=lambda x: -abs(x["delta"]))[:20],
        "paa_analysis": paa_analysis,
        "paa_by_intent": paa_by_intent,
        "feasibility_summary": feasibility_summary,
        # D4.16: the per-keyword rows, not just the summary. The brief
        # validator checks the avg_serp_da and gap a brief restates against
        # them; without the rows those two checks silently matched nothing.
        "keyword_feasibility": feasibility_rows,
        "tool_recommendations_verified": tool_recommendations_verified,
        "client_position": client_position,
        "keyword_profiles": keyword_profiles,
        "competitive_landscape": competitive_landscape,
        "aio_analysis": aio_analysis,
        "aio_citations_top25": aio_source_counter.most_common(25),
        "aio_total_citations": sum(aio_source_counter.values()),
        "aio_unique_sources": len(aio_source_counter),
        "aio_citation_surfaces": aio_citation_surfaces,
        # P2 — what was left out, and why, travels with what was counted.
        "aio_citations_excluded_unlocated": {
            "count": unlocated_citation_count,
            "keywords": unlocated_keywords,
            "reason": ("these citations come from an AI Overview Google "
                       "returned only when asked without a location, so they "
                       "are evidence about the topic, not about this market"),
        },
        "aio_trigger_analysis": _build_aio_trigger_analysis(overview, situational_probes),
        "bing_visibility": _build_bing_visibility(bing_rows, root_keywords),
        "forum_threads_by_keyword": dict(forum_threads_by_kw),
        "autocomplete_by_keyword": dict(autocomplete_by_kw),
        "related_searches_by_keyword": dict(related_by_kw),
        "autocomplete_summary": autocomplete_summary,
        "local_pack_summary": local_pack_summary,
        "market_language": market_language,
        "competitor_ads": ads_out,
        "strategic_flags": strategic_flags,
    }




def attach_derived_blocks(data, config, client_domain=None, raise_errors=False):
    """Write ``keyword_profiles`` and ``strategic_flags`` into ``data``.

    Spec: finish_spec_v1.md#FN.1 (review 2026-11-14 M11), #FN.7

    Both writers of an analysis JSON (``serp_audit`` and
    ``refresh_analysis_outputs``) call this, so the two blocks are always
    built from one extraction and never drift. ``strategic_flags`` was
    computed only inside the brief step, while three readers looked for its
    ``content_priorities`` in the JSON and found nothing.

    Returns the names of the blocks that could not be built; ``data`` is then
    left as it was, so a refresh keeps the blocks it already had. With
    ``raise_errors`` the original exception propagates instead.
    """
    try:
        extracted = _extract_for_profiles(data, config, client_domain)
    except Exception:
        if raise_errors:
            raise
        logging.exception("keyword_profiles / strategic_flags build failed")
        return ["keyword_profiles", "strategic_flags"]
    data["keyword_profiles"] = extracted.get("keyword_profiles", {}) or {}
    data["strategic_flags"] = extracted.get("strategic_flags", {}) or {}
    return []


def build_keyword_profiles(data, config, client_domain=None):
    """The ``keyword_profiles`` block for one analysis JSON.

    Spec: review_2026-11-04 D4.12 (D-C-09)

    One code path for both callers: ``serp_audit`` builds the profiles at the
    end of a run, and ``refresh_analysis_outputs`` rebuilds them after the
    organic rows have been re-classified. Two call sites each assembling their
    own kwargs is how a rebuild came to be built from different settings than
    the run it was rebuilding.
    """
    return _extract_for_profiles(data, config, client_domain).get(
        "keyword_profiles", {}) or {}


def _extract_for_profiles(data, config, client_domain=None):
    """One extraction with the run's settings, shared by both builders above."""
    cfg = config or {}
    report_cfg = cfg.get("analysis_report", {}) or {}
    if client_domain is None:
        client_domain = (
            (cfg.get("client", {}) or {}).get("domain")
            or report_cfg.get("client_domain", ""))
    extracted = extract_analysis_data_from_json(
        data,
        client_domain=client_domain,
        client_name_patterns=report_cfg.get("client_name_patterns", []),
        known_brands=cfg.get("known_brands", []),
        preferred_intents=(cfg.get("client", {}) or {}).get("preferred_intents", []),
        min_volume_for_investment=(
            (cfg.get("moz", {}) or {}).get("keyword_metrics", {})
            .get("min_volume_for_investment")),
        # Only used for runs written before `Results_Requested` was recorded.
        results_requested_default=(cfg.get("serpapi", {}) or {}).get("num"),
        title_pattern_thresholds=_title_thresholds(cfg),
    )
    return extracted
