"""dataforseo_serp.py — Google results from DataForSEO, in SerpAPI's shape.

`DataForSEOSearch` has the three things `serp_fetch` uses of SerpAPI's client:
``client(params)``, ``.timeout`` and ``.get_dict()``. The rest of the pipeline
reads the same response fields whichever service answered.

Google wraps result links as ``google.com/goto?url=<opaque>``. DataForSEO can
resolve them inside the search (``resolve_goto_urls``), but that took over two
minutes per keyword on 2026-12-21; its separate converter resolved the same
links in 3-5 seconds for $0.001, so that is what is used here. If the converter
fails, the wrappers stay and `link_recovery` falls back to the site's host.

Spec: dataforseo_serp_spec_v1.md (DS.1-DS.5)
Tests: tests/test_dataforseo_serp.py
"""
from __future__ import annotations

import logging
import os
from urllib.parse import urlparse

import requests

import http_retry
import link_recovery
import serp_provider

BASE_URL = "https://api.dataforseo.com/v3/"
CONVERTER_PATH = "appendix/goto_url_converter"
CONVERTER_BATCH = 100      # the endpoint's documented maximum
ENDPOINTS = {
    "google": "serp/google/organic/live/advanced",
    "google_maps": "serp/google/maps/live/advanced",
    "google_autocomplete": "serp/google/autocomplete/live/advanced",
}

OK = 20000
NO_RESULTS = 40102
#: No money left, or the account's own daily spending limit was reached.
FUNDS_CODES = (40200, 40203, 40210)
#: Rate limit, and search-engine-side failures a second attempt can fix.
RETRYABLE_CODES = (40101, 40103, 40202)


class DataForSEOTransientError(requests.RequestException):
    """A failure `serp_fetch` should retry."""


def supports(engine) -> bool:
    return engine in ENDPOINTS


def _auth():
    return (os.environ.get("DATAFORSEO_LOGIN", "").strip(),
            os.environ.get("DATAFORSEO_PASSWORD", "").strip())


def _refusal(code, message):
    return {"error": f"{message} (DataForSEO code {code})", "error_settled": True,
            "error_out_of_funds": code in FUNDS_CODES}


def _check(code, message):
    """None when *code* is an answer, a refusal dict when settled; raises when
    a retry can help."""
    if code in (OK, NO_RESULTS):
        return None
    if not isinstance(code, int) or code >= 50000 or code in RETRYABLE_CODES:
        raise DataForSEOTransientError(f"DataForSEO {code}: {message}")
    return _refusal(code, message)


class DataForSEOSearch:
    """One search, given SerpAPI-style params."""

    def __init__(self, params):
        self.params = dict(params)
        self.timeout = serp_provider.timeout_seconds()

    def get_dict(self):
        engine = self.params.get("engine")
        body = self._payload(engine)
        items, info, refusal = self._search(ENDPOINTS[engine], body)
        if refusal:
            return refusal
        if engine == "google":
            resolve_links(items)
            out = map_google(items)
        elif engine == "google_maps":
            out = {"local_results": map_maps(items)}
        else:
            out = {"suggestions": map_autocomplete(items)}
        out["search_metadata"] = {"status": "Success",
                                  "google_url": info.get("check_url") or "N/A"}
        # `num` is what was really asked for, not the serpapi block's figure.
        out["search_parameters"] = _present({
            "engine": engine, "q": self.params.get("q"), "num": body.get("depth")})
        return out

    def _payload(self, engine):
        cfg = serp_provider.settings()
        body = {"keyword": self.params.get("q"),
                "language_code": self.params.get("hl", "en"),
                "location_code": cfg["location_code"]}
        if engine == "google_autocomplete":
            body["location_code"] = cfg["autocomplete_location_code"]
        elif engine == "google_maps":
            body["depth"] = cfg["maps_depth"]
        else:
            body.update(
                device=self.params.get("device", "desktop"),
                depth=min(cfg["depth"], int(self.params.get("num") or cfg["depth"])),
                load_async_ai_overview=bool(cfg["load_async_ai_overview"]),
                resolve_poisoned_results=bool(cfg["resolve_poisoned_results"]))
            if cfg["people_also_ask_click_depth"]:
                body["people_also_ask_click_depth"] = cfg["people_also_ask_click_depth"]
        return body

    def _search(self, path, body):
        """``(items, result info, refusal)`` for one request."""
        try:
            response = requests.post(BASE_URL + path, auth=_auth(), json=[body],
                                     timeout=self.timeout)
        except requests.RequestException:
            serp_provider.record_request(None)
            raise
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            serp_provider.record_request(None)
            raise DataForSEOTransientError(
                f"DataForSEO answered HTTP {response.status_code} without JSON")
        serp_provider.record_request(data.get("cost"))
        refusal = _check(data.get("status_code"), data.get("status_message"))
        if refusal:
            return [], {}, refusal
        # A task can fail under a top-level success.
        task = (data.get("tasks") or [{}])[0] or {}
        refusal = _check(task.get("status_code"), task.get("status_message"))
        if refusal:
            return [], {}, refusal
        info = (task.get("result") or [{}])[0] or {}
        return info.get("items") or [], info, None


# --- link resolution ---------------------------------------------------------

def _is_goto(value) -> bool:
    return (isinstance(value, str) and link_recovery.is_google_redirect(value)
            and urlparse(value).path.rstrip("/") == "/goto")


def _walk_urls(node, visit):
    """Call ``visit(container, key, value)`` for every string in *node*."""
    pairs = (node.items() if isinstance(node, dict)
             else enumerate(node) if isinstance(node, list) else ())
    for key, value in list(pairs):
        if isinstance(value, str):
            visit(node, key, value)
        else:
            _walk_urls(value, visit)


def resolve_links(items) -> None:
    """Replace every wrapped link in *items* with its destination, in place.

    The search is already paid for, so a converter failure is logged and the
    wrappers are left for `link_recovery`; it never fails the search.
    """
    found = {}
    _walk_urls(items, lambda _n, _k, v: found.setdefault(v) if _is_goto(v) else None)
    wrapped = list(found)
    if not wrapped:
        return
    resolved = {}
    for start in range(0, len(wrapped), CONVERTER_BATCH):
        resolved.update(_convert(wrapped[start:start + CONVERTER_BATCH]))

    def put(node, key, value):
        if value in resolved:
            node[key] = resolved[value]
    _walk_urls(items, put)
    level = logging.INFO if len(resolved) == len(wrapped) else logging.WARNING
    logging.log(level, "DataForSEO resolved %d of %d wrapped Google links.",
                len(resolved), len(wrapped))


def _convert(urls) -> dict:
    """``{wrapped: destination}`` for those the converter could resolve.

    Uses the search's own time limit: on 2026-12-21 the converter took from 3
    seconds to over 30, and the shared 30-second limit lost a whole keyword's
    page addresses.
    """
    def post(url, **kwargs):
        try:
            return requests.post(url, auth=_auth(), **kwargs)
        except requests.RequestException:
            serp_provider.record_request(None)      # each attempt may be charged
            raise
    response = http_retry.post_with_transient_retry(
        "DataForSEO link converter", BASE_URL + CONVERTER_PATH, None,
        [{"goto_urls": urls}], f"{len(urls)} links",
        timeout=serp_provider.timeout_seconds(), post=post)
    if response is None:
        return {}               # already logged, attempt by attempt
    try:
        data = response.json()
        serp_provider.record_request(data.get("cost"))
        task = (data.get("tasks") or [{}])[0] or {}
        if task.get("status_code") != OK:
            logging.warning("DataForSEO link converter failed: %s",
                            task.get("status_message") or data.get("status_message")
                            or "no answer")
            return {}
        return {row["goto"]: row["url"] for row in task.get("result") or []
                if row.get("goto") and row.get("url")}
    except (ValueError, AttributeError, TypeError, KeyError) as exc:
        logging.warning("DataForSEO link converter answer was unreadable: %s", exc)
        return {}


# --- mapping to SerpAPI's field names ----------------------------------------

def _of(items, kind):
    return [i for i in items if i.get("type") == kind]


def _present(row) -> dict:
    return {k: v for k, v in row.items() if v is not None}


def _links(rows):
    return [_present({"title": r.get("title"), "link": r.get("url"),
                      "source": r.get("source") or r.get("domain"),
                      "date": r.get("timestamp") or r.get("date")})
            for r in rows or [] if isinstance(r, dict)]


def _rating(item):
    rating = item.get("rating") or {}
    return rating.get("value"), rating.get("votes_count")


def map_google(items) -> dict:
    """SerpAPI-shaped Google results.

    ``total_results`` is left out: for a city search DataForSEO's figure was
    75-117, a count of the pages fetched and not a market size. No pagination
    link or AI Overview token is returned, so no follow-up call is made.
    """
    out = {"organic_results": [_present({
        "position": i.get("rank_group"),     # excludes ads and other blocks
        "title": i.get("title"), "link": i.get("url"),
        "displayed_link": i.get("breadcrumb"),
        "snippet": i.get("description"),
        "source": i.get("website_name") or i.get("domain"),
        "date": i.get("timestamp")}) for i in _of(items, "organic")]}
    blocks = {
        "ads": _map_ads(items),
        "related_questions": _map_questions(items),
        "related_searches": [{"query": q} for b in _of(items, "related_searches")
                             for q in b.get("items") or []],
        "inline_people_also_search_for": [
            {"title": q} for b in _of(items, "people_also_search")
            for q in b.get("items") or []],
        "discussions_and_forums": [r for b in _of(items, "discussions_and_forums")
                                   for r in _links(b.get("items"))],
        "inline_videos": [r for b in _of(items, "video") for r in _links(b.get("items"))],
        "top_stories": [r for b in _of(items, "top_stories")
                        for r in _links(b.get("items"))],
        "shopping_results": [r for b in _of(items, "shopping")
                             for r in _links(b.get("items"))],
    }
    out.update({k: v for k, v in blocks.items() if v})
    places = [_map_place(i) for i in _of(items, "local_pack")]
    if places:
        out["local_results"] = {"places": places}
    for i in _of(items, "ai_overview")[:1]:
        out["ai_overview"] = _map_overview(i)
    for i in _of(items, "knowledge_graph")[:1]:
        out["knowledge_graph"] = _present({
            "title": i.get("title"), "type": i.get("subtitle"),
            "description": i.get("description"), "website": i.get("url")})
    for i in _of(items, "featured_snippet")[:1]:
        out["answer_box"] = _present({"title": i.get("title"), "link": i.get("url"),
                                      "snippet": i.get("description")})
    return out


def _map_ads(items):
    first_organic = {}
    for i in _of(items, "organic"):
        page, rank = i.get("page"), i.get("rank_absolute") or 0
        first_organic[page] = min(rank, first_organic.get(page, rank))
    ads = []
    for i in _of(items, "paid"):
        above = (i.get("rank_absolute") or 0) < first_organic.get(i.get("page"), 0)
        ads.append(_present({
            "position": i.get("rank_group"), "title": i.get("title"),
            "description": i.get("description"), "link": i.get("url"),
            "displayed_link": i.get("breadcrumb"), "source": i.get("website_name"),
            "block_position": "top" if above else "bottom",
            "sitelinks": _links(i.get("links")) or None}))
    return ads


def _map_questions(items):
    out = []
    for block in _of(items, "people_also_ask"):
        for q in block.get("items") or []:
            answer = (q.get("expanded_element") or [{}])[0] or {}
            row = {"question": q.get("title")}
            if "ai_overview" in str(answer.get("type")):
                # Google loads this answer separately and DataForSEO returned
                # none of its text on 2026-12-21; the type is still a fact.
                overview = _map_overview(answer)
                row["type"] = "ai_overview"
                if overview["text_blocks"]:
                    row.update(overview)
            else:
                row.update(snippet=answer.get("description"),
                           title=answer.get("title"), link=answer.get("url"))
            out.append(_present(row))
    return out


def _map_overview(item):
    """Both keys are always present, so an overview whose text did not load is
    still recorded as an overview."""
    blocks, references, seen = [], [], set()
    parts = item.get("items") or []
    for part in parts:
        text = part.get("text") or part.get("description")
        if text:
            blocks.append({"type": "paragraph", "snippet": text, "text": text})
    for ref in (item.get("references") or []) + [
            r for part in parts for r in part.get("references") or []]:
        key = (ref.get("url"), ref.get("title"))
        if key in seen:
            continue
        seen.add(key)
        references.append(_present({
            "title": ref.get("title"), "link": ref.get("url"),
            "snippet": ref.get("text"),
            "source": ref.get("source") or ref.get("domain")}))
    return {"text_blocks": blocks, "references": references}


def _map_place(item):
    """One local-pack entry. The street address is only in the description's
    first line, before a "·"; text without a digit there is not an address."""
    rating, reviews = _rating(item)
    first = str(item.get("description") or "").split("\n")[0].split(" · ")[0].strip()
    website = item.get("url")
    return _present({
        "title": item.get("title"), "rating": rating, "reviews": reviews,
        "phone": item.get("phone"), "place_id": item.get("cid"),
        "address": first if first[:1].isdigit() else None,
        # An unresolved wrapper is not a website.
        "website": None if link_recovery.is_google_redirect(website) else website})


def map_maps(items):
    out = []
    for i in _of(items, "maps_search"):
        rating, reviews = _rating(i)
        out.append(_present({
            "position": i.get("rank_group"), "title": i.get("title"),
            "type": i.get("category"), "rating": rating, "reviews": reviews,
            "address": i.get("address"), "phone": i.get("phone"),
            "website": i.get("url"), "place_id": i.get("place_id")}))
    return out


def map_autocomplete(items):
    return [_present({"value": i.get("suggestion"), "relevance": i.get("relevance"),
                      "type": i.get("suggestion_type")})
            for i in _of(items, "autocomplete") if i.get("suggestion")]
