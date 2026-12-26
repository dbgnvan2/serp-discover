"""site_pages.py - what is on the client's own website: which pages exist
(sitemap plus Search Console) and what each says.

Pages are read with the same reader the ranked pages use
(``url_enricher.UrlEnricher``), so size caps, retries, redirect checks and
question-heading detection are the same on both sides of a comparison.
A page that was read is kept in the ``site_pages`` table; a failure is not, so
the next run asks again (P1).

Spec: page_plan_spec_v1.md (PP.3). Tests: tests/test_page_plan.py
"""
from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ElementTree
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import db_connect
from url_enricher import UrlEnricher

logger = logging.getLogger(__name__)

CACHE_TABLE = "site_pages"
SITEMAP_PATHS = ("/sitemap_index.xml", "/sitemap.xml")
MAX_SITEMAPS = 50
WORKERS = 4
_NOT_A_PAGE = re.compile(r"\.(pdf|jpe?g|png|gif|webp|svg|mp3|mp4|kml|xml|zip)$", re.I)


def _on_site(url: str, domain: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    return parts.scheme in ("http", "https") and host == domain


def _read_sitemap(enricher, url: str) -> tuple[str, list[str]] | None:
    """(kind of file, its addresses), or None when it could not be read."""
    got = enricher.fetch_url(url)
    if got.get("error") or got.get("status_code") != 200 or not got.get("content"):
        logger.warning("Sitemap %s not read: %s", url,
                       got.get("error") or f"HTTP {got.get('status_code')}")
        return None
    try:
        root = ElementTree.fromstring(got["content"])
    except ElementTree.ParseError as exc:
        logger.warning("Sitemap %s is not valid XML: %s", url, exc)
        return None
    kind = root.tag.rsplit("}", 1)[-1]
    # Only <loc> directly under each entry: image entries carry their own.
    found = [child.text.strip() for entry in root for child in entry
             if child.tag.rsplit("}", 1)[-1] == "loc"
             and "sitemap-image" not in child.tag and child.text]
    return kind, found


def sitemap_urls(enricher, domain: str) -> tuple[list[str], str | None]:
    """(page addresses, reason it failed or None).

    One unreadable part fails the whole reading: a page listed only there would
    otherwise be reported as not existing.
    """
    for path in SITEMAP_PATHS:
        first = _read_sitemap(enricher, f"https://{domain}{path}")
        if first:
            break
    else:
        return [], "no sitemap could be read"
    kind, found = first
    if kind != "sitemapindex":
        pages = found
    else:
        pages, parts = [], [u for u in found if _on_site(u, domain)]
        if len(parts) > MAX_SITEMAPS:
            return [], f"the site has {len(parts)} sitemaps; the limit is {MAX_SITEMAPS}"
        for part in parts:
            got = _read_sitemap(enricher, part)
            if got is None:
                return [], f"part of the sitemap could not be read: {part}"
            pages.extend(got[1])
    pages = [u for u in dict.fromkeys(pages)
             if _on_site(u, domain) and not _NOT_A_PAGE.search(urlsplit(u).path)]
    return pages, None if pages else "the sitemap lists no pages"


def describe(enricher, got: dict) -> dict:
    """What a page says, from one fetch. Menus and footers are not its text."""
    features = enricher.extract_features(got)
    soup = features.get("soup")
    if soup is None:
        return {}
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
        # A post's own heading can sit in <header>; keep it.
        if tag.name == "header" and tag.find("h1"):
            continue
        tag.decompose()
    text = soup.get_text(" ", strip=True)

    def _heads(*names):
        return [h.get_text(" ", strip=True) for h in soup.find_all(names)]

    return {"title": title, "h1": _heads("h1"), "headings": _heads("h2", "h3"),
            "text": text, "words": len(text.split()),
            "schema_types": sorted(features.get("schema_types") or []),
            "author_present": bool(features.get("author_present"))}


def _init_table(conn) -> None:
    conn.execute(f"CREATE TABLE IF NOT EXISTS {CACHE_TABLE} ("
                 "url TEXT PRIMARY KEY, fetched_at TEXT, data TEXT)")


def _cached(db_path, urls, max_age_days) -> dict:
    oldest = (datetime.now() - timedelta(days=max_age_days)).isoformat()
    with db_connect.connection(db_path) as conn:
        _init_table(conn)
        rows = conn.execute(f"SELECT url, data FROM {CACHE_TABLE} "
                            "WHERE fetched_at >= ?", (oldest,)).fetchall()
    wanted = set(urls)
    return {url: json.loads(data) for url, data in rows if url in wanted}


def _store(db_path, fresh: dict) -> None:
    now = datetime.now().isoformat()
    with db_connect.connection(db_path) as conn:
        _init_table(conn)
        conn.executemany(
            f"INSERT OR REPLACE INTO {CACHE_TABLE} VALUES (?, ?, ?)",
            [(url, now, json.dumps(page)) for url, page in fresh.items()])


def read_site(domain: str, extra_urls=(), *, db_path: str, max_age_days: float,
              max_pages: int, enricher=None) -> dict:
    """The client's pages.

    ``status`` is ``read`` or ``failed``; ``failed`` means the list of pages is
    not known, so nothing may be called missing. *extra_urls* are addresses
    Search Console knows. ``aliases`` maps an address to the one it leads to.
    """
    domain = domain.lower().removeprefix("www.")
    enricher = enricher or UrlEnricher()
    listed, reason = sitemap_urls(enricher, domain)
    known = list(dict.fromkeys(
        [*listed, *(u.split("#")[0] for u in extra_urls
                    if _on_site(u, domain) and not _NOT_A_PAGE.search(urlsplit(u).path))]))
    urls = known[:max_pages]
    done = _cached(db_path, urls, max_age_days)
    fresh, unread, gone = {}, [], []

    def _fetch(url):
        got = enricher.fetch_url(url)
        if got.get("status_code") in (404, 410):
            gone.append(url)        # settled: no page there, not an unread one
            return url, None
        if got.get("error") or got.get("status_code") != 200 or got.get("is_pdf"):
            return url, None
        page = describe(enricher, got)
        page["url"] = got.get("final_url") or url
        return url, page if page.get("text") else None

    with ThreadPoolExecutor(WORKERS) as pool:
        for url, page in pool.map(_fetch, [u for u in urls if u not in done]):
            if page is not None:
                fresh[url] = page
            elif url not in gone:
                unread.append(url)
    if fresh:
        _store(db_path, fresh)
    done.update(fresh)
    pages, aliases = {}, {}
    for url in urls:
        page = done.get(url)
        if page and _on_site(page["url"], domain):
            pages.setdefault(page["url"], page)
            if page["url"] != url:
                aliases[url] = page["url"]
    if len(known) > len(urls):
        logger.warning("Read %d of %d addresses (max_site_pages).", len(urls), len(known))
    return {"status": "failed" if reason else "read", "reason": reason,
            "pages": list(pages.values()), "aliases": aliases,
            "known": len(known), "attempted": len(urls),
            "read": len(done), "unread": unread, "gone": gone}
