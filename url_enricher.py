"""
url_enricher.py
Handles URL fetching, HTML parsing, and feature extraction.
"""
import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import requests
from requests.models import DEFAULT_REDIRECT_LIMIT, REDIRECT_STATI
from bs4 import BeautifulSoup
import re
import time
import json
import logging

from title_patterns import PATTERNS as _TITLE_PATTERNS

# Question-shaped heading detection reuses the shared title-pattern regexes
# so the definition of "question" is single-sourced (Spec: seo_geo_review T.2).
_QUESTION_PATTERN_NAMES = {"question", "how_to", "what_is"}
_QUESTION_REGEXES = [
    regex for name, regex in _TITLE_PATTERNS if name in _QUESTION_PATTERN_NAMES
]


def _is_question_shaped(text):
    return any(regex.search(text) for regex in _QUESTION_REGEXES)


# Byline containers: a node whose class or itemprop marks it as an author
# credit (E-E-A-T signal, Spec: seo_geo_deferred_spec_v1.md#G.3).
_AUTHOR_CLASS_RE = re.compile(r"(author|byline)", re.IGNORECASE)


def match_credential_tokens(text, tokens):
    """Return the distinct credential tokens found in *text*, vocab order.

    Spec: seo_geo_deferred_spec_v1.md#G.3 — word-boundary matching for
    single tokens (an "RP" inside another word like "harp" must not
    fire), substring matching for multi-word phrases; case-insensitive.
    Mirrors intent_classifier.py's matching approach.
    """
    text_lower = (text or "").lower()
    hits = []
    for token in tokens:
        needle = str(token).strip().lower()
        if not needle:
            continue
        if " " in needle:
            matched = needle in text_lower
        else:
            matched = re.search(
                r"\b" + re.escape(needle) + r"\b", text_lower) is not None
        if matched and token not in hits:
            hits.append(token)
    return hits


#: Host names that are this machine, whatever they resolve to.
_LOCAL_HOSTNAMES = {"localhost", "localhost.localdomain"}


def resolve_host(host):
    """The addresses *host* resolves to, or ``[]`` when it does not resolve.

    Module-level so a test can stand in for DNS. A host that does not resolve
    is not refused: the GET fails the same way and is filed as a retryable
    network failure, which is what it is.
    """
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return []
    return [info[4][0] for info in infos]


def _host_addresses(host):
    """Every address *host* stands for, without DNS when it is an address.

    `ipaddress` reads only canonical forms; `inet_aton` also reads the forms a
    socket accepts for the same address (`127.1`, `2130706433`,
    `0x7f000001`), which reached the network unrefused before.
    """
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        return [ipaddress.IPv4Address(socket.inet_aton(host))]
    except (OSError, ValueError):
        pass
    addresses = []
    for text in resolve_host(host):
        try:
            addresses.append(ipaddress.ip_address(text.split("%", 1)[0]))
        except ValueError:
            continue
    return addresses


def refusal_reason(url):
    """Why *url* is not a public web page this tool may fetch, or ``None``.

    A ranked result is a public http(s) page. A `file:` or `ftp:` URL, one
    with no host, or one naming this machine or a private address is not, and
    fetching it would read local or internal resources on the strength of a
    link in a search result (finish_spec_v1.md#FN.11). A name is resolved and
    every address it gives is checked. A name that resolves to a public
    address at this check and a private one at the fetch is not caught.
    """
    try:
        parts = urlparse(url)
        host = parts.hostname
    except ValueError as exc:
        return f"unparseable URL ({exc})"
    if parts.scheme not in ("http", "https"):
        return f"not an http(s) URL (scheme {parts.scheme or 'missing'!r})"
    if not host:
        return "URL has no host"
    if host.lower() in _LOCAL_HOSTNAMES or host.lower().endswith(".localhost"):
        return f"host {host!r} is this machine"
    for address in _host_addresses(host):
        if not address.is_global:
            return f"host {host} is a private or local address ({address})"
    return None


class RedirectRefused(Exception):
    """A redirect pointed at a URL `refusal_reason` refuses."""


def follow_redirects(send, url):
    """``send(url)`` for *url* and each redirect after it, checking every hop.

    *send* makes one request without following redirects and returns the
    response (or ``None``). Redirects are followed here so each `Location` is
    checked before it is requested; `requests` would follow them unchecked.
    Cookies set by one hop are sent with the next, as `requests` does: a site
    that redirects to itself with a consent cookie would otherwise loop
    (cold review, 2026-12-16). Raises `RedirectRefused` for a refused hop and
    `TooManyRedirects` past the limit `requests` itself uses.
    """
    jar = requests.cookies.RequestsCookieJar()
    for _ in range(DEFAULT_REDIRECT_LIMIT + 1):
        response = send(url, jar)
        if response is None or response.status_code not in REDIRECT_STATI:
            return response
        location = response.headers.get("Location")
        if not location:
            return response
        cookies = getattr(response, "cookies", None)
        if cookies:
            jar.update(cookies)
        response.close()
        try:
            # Headers arrive decoded as latin-1; a UTF-8 Location is re-read
            # the way `requests.Session.get_redirect_target` does.
            location = location.encode("latin1").decode("utf8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
        url = urljoin(url, location)
        refused = refusal_reason(url)
        if refused:
            raise RedirectRefused(f"redirected to {url}: {refused}")
    raise requests.exceptions.TooManyRedirects(
        f"more than {DEFAULT_REDIRECT_LIMIT} redirects")


def read_capped(response, max_bytes):
    """The body of a streamed *response*, or ``None`` when it exceeds *max_bytes*.

    A declared Content-Length over the cap is refused before any body is read;
    otherwise reading stops at the first chunk that passes it. The response is
    closed either way when refused.
    """
    try:
        declared = int(response.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        declared = 0
    if declared > max_bytes:
        response.close()
        return None
    body = bytearray()
    for chunk in response.iter_content(chunk_size=65536):
        body.extend(chunk)
        if len(body) > max_bytes:
            response.close()
            return None
    return bytes(body)


class UrlEnricher:
    def _fetch_timeout(self):
        """This enricher's per-request timeout, never ``None``."""
        if self.timeout is not None:
            return self.timeout
        import http_retry

        return http_retry.page_fetch_timeout()

    def __init__(self, user_agent="MarketIntelligenceBot/1.0", timeout=None,
                 eeat_vocab=None, eeat_scan_chars=8000):
        self.headers = {'User-Agent': user_agent}
        # `None` means "whatever this process is configured with"
        # (`config.yml enrichment.timeout_seconds`), resolved per
        # call by `_fetch_timeout` rather than here: the config may be applied
        # after the enricher is constructed, and a timeout of `None` reaches
        # `requests` as "wait forever" (review chunk Y5).
        self.timeout = timeout
        # E-E-A-T vocabulary is editorial and lives in serp_vocab.yml
        # (eeat_signals section); injectable for tests.
        if eeat_vocab is None:
            from pattern_matching import SERP_VOCAB
            eeat_vocab = SERP_VOCAB["eeat_signals"]
        self._credential_tokens = list(eeat_vocab.get("credential_tokens") or [])
        self._review_markers = [
            str(m).lower() for m in (eeat_vocab.get("review_markers") or [])
        ]
        # How many leading body-text chars are scanned for credentials and
        # review markers (config.yml enrichment.eeat_scan_chars).
        self.eeat_scan_chars = int(eeat_scan_chars)

    def fetch_url(self, url):
        """Fetch *url* and return what was read, or why it was not.

        HEAD first (to skip downloading a PDF body), then GET.

        Returns a dict. On success it carries `status_code`, `headers`,
        `content` and `is_pdf`. When the page was not read it carries `error`
        and `retryable`, because the two outcomes are different facts:

        - `retryable: True` — every attempt failed at the network layer: a
          timeout, a connection reset, a resolver that did not answer. The
          page may well read on the next run, and `http_retry` has already
          retried with backoff.
        - `retryable: False` — no request could be made at all: a URL that
          cannot be turned into a request, or a redirect loop
          (`http_retry.PERMANENT_REQUEST_ERRORS`). Retrying changes nothing.

        Before review chunk Y2 this returned `None` for both and the row read
        "Unreachable" either way (P1), and the GET had no retry at all while
        every other outbound call in the tool had one (P5). The split between
        the two came from the cold review of that chunk: retrying a malformed
        URL spent `attempts × timeout` to reach the same answer and then told
        the reader to try again.
        """
        import enrichment
        import http_retry

        refused = refusal_reason(url)
        if refused:
            logging.warning(f"Not fetching {url}: {refused}")
            return {'url': url, 'status_code': None, 'headers': {},
                    'content': None, 'is_pdf': False,
                    'error': refused, 'retryable': False}
        try:
            # HEAD is best-effort: many servers block it, and a failure here
            # costs nothing because the GET below is the real attempt. It is
            # deliberately not retried.
            try:
                head_resp = follow_redirects(
                    lambda u, jar: requests.head(
                        u, headers=self.headers, cookies=jar,
                        timeout=self._fetch_timeout(), allow_redirects=False),
                    url)
                content_type = head_resp.headers.get(
                    'Content-Type', '').lower()

                # If PDF, don't download body
                if 'application/pdf' in content_type:
                    return {
                        'url': url,
                        'status_code': head_resp.status_code,
                        'headers': dict(head_resp.headers),
                        'content': None,
                        'is_pdf': True
                    }
            except requests.RequestException:
                pass  # Fallback to GET if HEAD fails (some servers block HEAD)

            # Looked up on the module at call time so the configured policy
            # (and a test's stand-in) is the one used.
            response = follow_redirects(
                lambda u, jar: http_retry.get_with_transient_retry(
                    "page fetch", u, self.headers,
                    batch_desc=u, timeout=self._fetch_timeout(),
                    stream=True, allow_redirects=False, cookies=jar),
                url)
            if response is None:
                # Every attempt failed at the network layer. `http_retry` has
                # already logged each one.
                return {'url': url, 'status_code': None, 'headers': {},
                        'content': None, 'is_pdf': False,
                        'error': 'network', 'retryable': True}
            if response.status_code >= enrichment.ERROR_STATUS_FLOOR:
                # An error page is filed as blocked on its status alone; its
                # body is never read, so a large one is not "too large".
                response.close()
                return {'url': url, 'status_code': response.status_code,
                        'headers': dict(response.headers), 'content': b"",
                        'is_pdf': False}
            cap = http_retry.page_max_bytes()
            try:
                content = read_capped(response, cap)
            except requests.RequestException as exc:
                # With `stream=True` the body is read after the retry loop has
                # returned, so a reset or read timeout here is the same network
                # failure the loop retries, not a defect (cold review of FN.11).
                logging.warning(f"Reading {url} failed mid-body: {exc}")
                return {'url': url, 'status_code': None, 'headers': {},
                        'content': None, 'is_pdf': False,
                        'error': 'network', 'retryable': True}
            finally:
                response.close()
            if content is None:
                logging.warning(
                    f"Not reading {url}: the page is larger than "
                    f"enrichment.max_page_bytes ({cap:,} bytes).")
                return {'url': url, 'status_code': response.status_code,
                        'headers': dict(response.headers), 'content': None,
                        'is_pdf': False, 'error': enrichment.TOO_LARGE,
                        'retryable': False}
            return {
                'url': url,
                'final_url': getattr(response, 'url', None) or url,  # after redirects (PP.3)
                'status_code': response.status_code,
                'headers': dict(response.headers),
                'content': content,
                'is_pdf': False
            }
        except RedirectRefused as e:
            logging.warning(f"Not fetching {url}: {e}")
            return {'url': url, 'status_code': None, 'headers': {},
                    'content': None, 'is_pdf': False,
                    'error': str(e), 'retryable': False}
        except http_retry.PERMANENT_REQUEST_ERRORS as e:
            # A URL requests cannot even form a request for, or a redirect
            # loop. `http_retry` re-raises these rather than retrying.
            logging.warning(f"Cannot request {url}: {e}")
            return {'url': url, 'status_code': None, 'headers': {},
                    'content': None, 'is_pdf': False,
                    'error': str(e) or e.__class__.__name__,
                    'retryable': False}
        except Exception as e:
            # A defect in this path, not an answer about the page. Reported as
            # not retryable, and the message names the class so `error` is
            # never the empty string an `enrich_row` gate would read as "no
            # error" (cold review of chunk Y2).
            logging.warning(f"Error fetching {url}: {e}")
            return {'url': url, 'status_code': None, 'headers': {},
                    'content': None, 'is_pdf': False,
                    'error': str(e) or e.__class__.__name__,
                    'retryable': False}

    def extract_features(self, fetch_result):
        """
        Parses HTML content and extracts features.
        """
        if not fetch_result:
            return {}

        if fetch_result.get('is_pdf'):
            return {
                'soup': None,
                'word_count_est': 0,
                'h1_count': 0,
                'h2_count': 0,
                'title_length': 0,
                'meta_desc_length': 0,
                'schema_types': [],
                'faq_present': False,
                'question_heading_count': 0,
                'question_headings': [],
                'intro_text_length': 0,
                'published_time': None,
                'modified_time': None,
                'author_present': False,
                'credential_hits': [],
                'review_marker_present': False
            }

        if not fetch_result.get('content'):
            return {}

        try:
            soup = BeautifulSoup(fetch_result['content'], 'html.parser')
        except Exception:
            return {}

        # Basic Text Stats
        text = soup.get_text(" ", strip=True)
        word_count = len(text.split())

        # Headings
        h1_count = len(soup.find_all('h1'))
        h2_count = len(soup.find_all('h2'))

        # Answer-extractability signals (Spec: seo_geo_review_20260704.md
        # T.2): AI answer engines favor pages whose section headings are the
        # question in the searcher's words and whose answer starts
        # immediately. Question-shape detection reuses the title_patterns
        # regexes (question / how_to / what_is) so "what counts as a
        # question" has one definition in the codebase.
        question_headings = []
        for heading in soup.find_all(['h2', 'h3']):
            heading_text = heading.get_text(" ", strip=True)
            if heading_text and _is_question_shaped(heading_text):
                question_headings.append(heading_text)
        # Length of body text before the first H2 — a long intro means any
        # answer is buried below warm-up prose.
        first_h2 = soup.find('h2')
        if first_h2 is not None:
            intro_text_length = sum(
                len(p.get_text(" ", strip=True))
                for p in first_h2.find_all_previous('p')
            )
        else:
            intro_text_length = len(text)

        # Meta
        title = soup.title.string.strip() if soup.title and soup.title.string else ""
        meta_desc_tag = soup.find('meta', attrs={'name': 'description'})
        meta_desc = meta_desc_tag['content'].strip(
        ) if meta_desc_tag and meta_desc_tag.get('content') else ""

        # Schema Extraction — parse each JSON-LD block once, then feed the
        # parsed data to type extraction and date extraction.
        schema_types = set()
        json_ld_blocks = []
        scripts = soup.find_all('script', type='application/ld+json')
        for script in scripts:
            if script.string:
                try:
                    data = json.loads(script.string)
                except json.JSONDecodeError:
                    continue
                json_ld_blocks.append(data)
                self._extract_schema_types(data, schema_types)

        # Content freshness (Spec: seo_geo_deferred_spec_v1.md#G.6):
        # best-effort published/modified timestamps, raw ISO strings or
        # None. Priority per field: article:* meta tags, then JSON-LD
        # datePublished/dateModified, then the first <time datetime=...>
        # (published only). No NLP date guessing from body text.
        published_time, modified_time = self._extract_dates(
            soup, json_ld_blocks)

        # E-E-A-T author signals (Spec: seo_geo_deferred_spec_v1.md#G.3):
        # therapy is YMYL, and visible author credentials are weighted by
        # both Google and AI answer engines.
        author_present, credential_hits, review_marker_present = \
            self._extract_author_signals(soup, text, json_ld_blocks)

        # FAQ Heuristic
        faq_present = False
        if "FAQPage" in schema_types:
            faq_present = True
        else:
            # Simple heuristic: look for "Frequently Asked Questions" text
            if "frequently asked questions" in text.lower():
                faq_present = True

        return {
            'soup': soup,  # Return soup for classifier usage
            'word_count_est': word_count,
            'h1_count': h1_count,
            'h2_count': h2_count,
            'title_length': len(title),
            'meta_desc_length': len(meta_desc),
            'schema_types': list(schema_types),
            'faq_present': faq_present,
            'question_heading_count': len(question_headings),
            'question_headings': question_headings[:10],
            'intro_text_length': intro_text_length,
            'published_time': published_time,
            'modified_time': modified_time,
            'author_present': author_present,
            'credential_hits': credential_hits,
            'review_marker_present': review_marker_present
        }

    def _extract_author_signals(self, soup, text, json_ld_blocks):
        """Return (author_present, credential_hits, review_marker_present).

        Spec: seo_geo_deferred_spec_v1.md#G.3. author_present fires on a
        JSON-LD author/Person, a rel=author link, or a class/itemprop
        author byline node. credential_hits are the distinct credential
        tokens found in the first eeat_scan_chars of body text or in
        JSON-LD author fields.
        """
        author_texts = []
        author_present = False
        for data in json_ld_blocks:
            if self._collect_jsonld_authors(data, author_texts):
                author_present = True

        if not author_present:
            for link in soup.find_all('a'):
                rel = link.get('rel') or []
                if any(str(r).lower() == 'author' for r in rel):
                    author_present = True
                    break

        if not author_present:
            if soup.find(attrs={'itemprop': 'author'}) is not None:
                author_present = True
            elif soup.find(class_=_AUTHOR_CLASS_RE) is not None:
                author_present = True

        scan_text = text[:self.eeat_scan_chars]
        credential_corpus = scan_text + " " + " ".join(author_texts)
        credential_hits = match_credential_tokens(
            credential_corpus, self._credential_tokens)
        scan_lower = scan_text.lower()
        review_marker_present = any(
            marker in scan_lower for marker in self._review_markers)
        return author_present, credential_hits, review_marker_present

    def _collect_jsonld_authors(self, data, out_texts):
        """Walk parsed JSON-LD; collect author/Person text, return found flag."""
        found = False
        if isinstance(data, dict):
            declared_type = data.get('@type')
            types = declared_type if isinstance(declared_type, list) else [declared_type]
            if 'Person' in types:
                found = True
                self._collect_string_leaves(data, out_texts)
            if 'author' in data:
                found = True
                self._collect_string_leaves(data['author'], out_texts)
            for value in data.values():
                found = self._collect_jsonld_authors(value, out_texts) or found
        elif isinstance(data, list):
            for item in data:
                found = self._collect_jsonld_authors(item, out_texts) or found
        return found

    def _collect_string_leaves(self, data, out_texts):
        if isinstance(data, str):
            if data.strip():
                out_texts.append(data.strip())
        elif isinstance(data, dict):
            for value in data.values():
                self._collect_string_leaves(value, out_texts)
        elif isinstance(data, list):
            for item in data:
                self._collect_string_leaves(item, out_texts)

    def _extract_dates(self, soup, json_ld_blocks):
        """Return (published_time, modified_time) as raw strings or None.

        Spec: seo_geo_deferred_spec_v1.md#G.6. Sources, in priority order
        per field: ``article:published_time`` / ``article:modified_time``
        meta tags, JSON-LD ``datePublished`` / ``dateModified``, then the
        first ``<time datetime=...>`` element (published_time only).
        Values are returned verbatim; parsing/validation happens
        downstream in brief_data_extraction (unparseable -> undated).
        """
        published = None
        modified = None

        for prop, current in (("article:published_time", "published"),
                              ("article:modified_time", "modified")):
            tag = soup.find('meta', attrs={'property': prop})
            content = (tag.get('content') or "").strip() if tag else ""
            if content:
                if current == "published":
                    published = content
                else:
                    modified = content

        if published is None or modified is None:
            dates = {}
            for data in json_ld_blocks:
                self._extract_schema_dates(data, dates)
            if published is None:
                published = dates.get("datePublished")
            if modified is None:
                modified = dates.get("dateModified")

        if published is None:
            time_tag = soup.find('time', attrs={'datetime': True})
            if time_tag:
                datetime_attr = (time_tag.get('datetime') or "").strip()
                if datetime_attr:
                    published = datetime_attr

        return published, modified

    def _extract_schema_dates(self, data, dates):
        """Walk parsed JSON-LD collecting the first datePublished/dateModified."""
        if isinstance(data, dict):
            for key in ("datePublished", "dateModified"):
                value = data.get(key)
                if key not in dates and isinstance(value, str) and value.strip():
                    dates[key] = value.strip()
            for v in data.values():
                self._extract_schema_dates(v, dates)
        elif isinstance(data, list):
            for item in data:
                self._extract_schema_dates(item, dates)

    def _extract_schema_types(self, data, type_set):
        if isinstance(data, dict):
            if '@type' in data:
                t = data['@type']
                if isinstance(t, list):
                    type_set.update(t)
                else:
                    type_set.add(t)
            # Recurse
            for v in data.values():
                self._extract_schema_types(v, type_set)
        elif isinstance(data, list):
            for item in data:
                self._extract_schema_types(item, type_set)
