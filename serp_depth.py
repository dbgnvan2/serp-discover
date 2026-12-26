"""serp_depth.py - more detail from SerpAPI for a few chosen phrases: related
searches, more questions, the AI Overview and the sites it cites.

Started by the owner, never by the pipeline. Its rows are kept apart from the
run's own, and no rank is read from them: two providers' results are not one
measurement. A phrase fetched completely is kept in the ``serp_depth`` table
and reused for ``serpapi.resume_max_age_hours``.

Spec: page_plan_spec_v1.md (PP.9-PP.11). Tests: tests/test_serp_depth.py
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import requests

import db_connect
import http_retry
import query_variants
import serp_checkpoint
import serp_fetch
import serp_provider
import timeouts
from run_feasibility import _scrub_secrets

logger = logging.getLogger(__name__)

CACHE_TABLE = "serp_depth"
ACCOUNT_URL = "https://serpapi.com/account"
STATUS_FETCHED = "fetched"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"
STATUS_NOT_RUN = "not_run"


def _get_without_key_in_errors(url, **kwargs):
    """`requests` puts the whole address, key included, in its error text, and
    the retry helper logs that text."""
    try:
        return requests.get(url, **kwargs)
    except requests.RequestException as exc:
        raise requests.ConnectionError(_scrub_secrets(exc)) from None


def searches_left() -> int | None:
    """Searches left on the SerpAPI account, or None when that is not known.
    The account request is free."""
    key = os.environ.get("SERPAPI_KEY", "").strip()
    if not key:
        return None
    response = http_retry.get_with_transient_retry(
        "SerpAPI account", ACCOUNT_URL, {}, batch_desc="searches left",
        get=_get_without_key_in_errors, params={"api_key": key}, timeout=http_retry.request_timeout())
    try:
        left = response.json().get("total_searches_left") if response is not None else None
    except (ValueError, AttributeError):
        left = None
    return left if isinstance(left, int) else None


def _params(phrase: str, config: dict) -> dict:
    cfg = config.get("serpapi") or {}
    location = cfg.get("location") or ""
    params = {
        "engine": "google",
        "q": query_variants.build_query_term(
            phrase, location, location.split(",")[0],
            bool((config.get("app") or {}).get("append_location_to_query"))),
        "location": location, "hl": cfg.get("hl", "en"), "gl": cfg.get("gl", "ca"),
        "device": cfg.get("device", "desktop"),
        "api_key": os.environ.get("SERPAPI_KEY", "").strip()}
    if cfg.get("no_cache"):
        params["no_cache"] = True
    return params


def _next_start(response: dict) -> int | None:
    link = ((response.get("serpapi_pagination") or {}).get("next")
            or (response.get("pagination") or {}).get("next") or "")
    start = parse_qs(urlsplit(link).query).get("start", [""])[0]
    return int(start) if start.isdigit() else None


def _block_text(blocks) -> str:
    """The AI Overview's text blocks as plain text, lists included."""
    parts = []
    for block in blocks or []:
        if isinstance(block, dict):
            parts += [str(block[k]) for k in ("title", "snippet") if block.get(k)]
            parts.append(_block_text(block.get("list")))
            parts.append(_block_text(block.get("text_blocks")))
    return " ".join(p for p in parts if p)


def _unique(values) -> list[str]:
    seen = {}
    for value in values:
        if value and str(value).strip():
            seen.setdefault(str(value).strip().lower(), str(value).strip())
    return list(seen.values())


def fetch_phrase(phrase: str, config: dict, pages: int, budget: int) -> dict:
    """One phrase, using at most *budget* searches. Never raises for a failed
    call; ``status`` says how much arrived and ``reason`` why it stopped."""
    params = _params(phrase, config)
    timeout = timeouts.serpapi_timeout(config)
    got, used, reason, stop, start = [], 0, None, False, None
    overview = {}

    def _call(call_params):
        nonlocal used, reason, stop
        if used >= budget:
            reason, stop = "the search limit for this pass was reached", True
            return None
        used += 1
        response, status = serp_fetch.fetch_with_status(
            call_params, timeout_seconds=timeout)
        if response is None:
            reason = serp_fetch.status_text(status)
            stop = status in (serp_fetch.STATUS_OUT_OF_FUNDS,
                              serp_fetch.STATUS_NOT_ATTEMPTED)
        return response

    with serp_provider.using(serp_provider.SERPAPI):
        first = _call(params)
        if first is not None:
            got.append(first)
            overview = first.get("ai_overview") or {}
            # Straight after page 1: the token is short-lived.
            if overview.get("page_token"):
                follow = _call({"engine": "google_ai_overview",
                                "page_token": overview["page_token"],
                                "api_key": params["api_key"]})
                overview = (follow or {}).get("ai_overview") or {}
            start = _next_start(first)
        while start and len(got) < pages and reason is None:
            page = _call({**params, "start": start})
            if page is None:
                break
            got.append(page)
            following = _next_start(page)
            start = following if following != start else None
    return {
        "phrase": phrase, "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "status": (STATUS_FAILED if not got else
                   STATUS_PARTIAL if reason else STATUS_FETCHED),
        "reason": reason, "stop": stop, "searches_used": used, "reused": False,
        "related_searches": _unique(r.get("query") for page in got
                                    for r in page.get("related_searches") or []),
        "questions": _unique(q.get("question") for page in got
                             for q in page.get("related_questions") or []),
        "ai_overview": {
            "shown": bool(got and got[0].get("ai_overview")),
            "text": _block_text(overview.get("text_blocks")),
            "sources": [{"title": s.get("title"), "link": s.get("link")}
                        for s in overview.get("references") or [] if s.get("link")]},
    }


def _connect(db_path):
    return db_connect.connection(db_path)


def stored(phrases, config: dict, db_path: str) -> dict:
    """{phrase: its kept result} for those still inside the reuse window."""
    hours = serp_checkpoint.resume_max_age_hours(config)
    oldest = (datetime.now() - timedelta(hours=hours)).isoformat()
    with _connect(db_path) as conn:
        conn.execute(f"CREATE TABLE IF NOT EXISTS {CACHE_TABLE} (phrase TEXT, "
                     "location TEXT, fetched_at TEXT, data TEXT, "
                     "PRIMARY KEY (phrase, location))")
        rows = conn.execute(
            f"SELECT phrase, data FROM {CACHE_TABLE} WHERE fetched_at >= ? "
            "AND location = ?", (oldest, _location(config))).fetchall()
    return {p: {**json.loads(d), "reused": True, "searches_used": 0}
            for p, d in rows if p in set(phrases)} if hours else {}


def _location(config: dict) -> str:
    return (config.get("serpapi") or {}).get("location") or ""


def _keep(result: dict, config: dict, db_path: str) -> None:
    with _connect(db_path) as conn:
        conn.execute(f"INSERT OR REPLACE INTO {CACHE_TABLE} VALUES (?, ?, ?, ?)",
                     (result["phrase"], _location(config), result["fetched_at"],
                      json.dumps(result)))


def estimate(phrases, config: dict, rules: dict, db_path: str) -> dict:
    """What a pass would cost, before anything is spent. The only network use
    is the free account request."""
    kept = stored(phrases, config, db_path)
    each = rules["depth"]["pages"] + 1        # result pages plus the AI Overview
    if not os.environ.get("SERPAPI_KEY", "").strip():
        raise ValueError("SERPAPI_KEY is not set, so SerpAPI cannot be asked.")
    left = searches_left()
    limit = rules["depth"]["max_searches"]
    allowed = limit if left is None else min(limit, left)
    wanted = [p for p in phrases if p not in kept]
    fits = wanted[:allowed // each]
    return {"kept": kept, "fetch": fits, "over_limit": wanted[len(fits):],
            "at_most": len(fits) * each, "searches_left": left, "limit": limit}


def run(plan: dict, config: dict, rules: dict, db_path: str) -> dict:
    """Fetch what *plan* (from `estimate`) allows; keep each complete phrase."""
    results, used, stopped = list(plan["kept"].values()), 0, None
    for phrase in plan["fetch"]:
        logger.info("Asking SerpAPI about '%s'", phrase)
        if stopped:
            results.append({"phrase": phrase, "status": STATUS_NOT_RUN,
                            "reason": stopped, "searches_used": 0})
            continue
        # `serp_fetch` logs every whole response at INFO.
        logging.disable(logging.INFO)
        try:
            result = fetch_phrase(phrase, config, rules["depth"]["pages"],
                                  plan["at_most"] - used)
        finally:
            logging.disable(logging.NOTSET)
        used += result["searches_used"]
        if result.pop("stop"):
            stopped = result["reason"]
        if result["status"] == STATUS_FETCHED:
            _keep(result, config, db_path)
        results.append(result)
    results += [{"phrase": p, "status": STATUS_NOT_RUN, "searches_used": 0,
                 "reason": "over the search limit or the searches left"}
                for p in plan["over_limit"]]
    return {"provider": serp_provider.label(serp_provider.SERPAPI),
            "searches_left_before": plan["searches_left"],
            "searches_used": used, "phrases": results}
