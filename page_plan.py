"""page_plan.py - group searched phrases into topics and decide, per topic,
whether to improve a page, write one, or ask the owner. No network.

Input: a saved ``market_analysis_*.json``, the client's pages
(``site_pages.py``) and Search Console page-and-search rows
(``gsc_client.get_page_query_rows``). Judgements and wording live in
``page_plan_rules.yml``.

Spec: page_plan_spec_v1.md (PP.1, PP.2, PP.5-PP.8, PP.13)
Tests: tests/test_page_plan.py
"""
from __future__ import annotations

import os
import re
import statistics
from collections import Counter, defaultdict
from urllib.parse import urlsplit

import yaml

import profile_questions

import feasibility
import intent_verdict
from pattern_matching import SERP_VOCAB

RULES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "page_plan_rules.yml")
IMPROVE, WRITE, DECIDE, SKIP = "improve", "write", "decide", "skip"
CONTENT = "content"
_QUESTION = re.compile(r"^(what|why|how|when|who|is|are|can|does|do|should)\b")


SECTIONS = (
    "grouping", "places_served", "concepts", "ignore_words",
    "general_pages", "page_kinds", "decision", "owner_questions",
    "search_console", "improve", "questions", "depth", "page_types", "lines")


def load_rules(path: str = RULES_FILE) -> dict:
    """The rules file. Unlike a wording file it has no fallback: a plan made
    with thresholds nobody chose would look like a plan (P6)."""
    with open(path, encoding="utf-8") as f:
        rules = yaml.safe_load(f)
    if not isinstance(rules, dict):
        raise ValueError(f"{path} is not a mapping")
    lost = [name for name in SECTIONS if not rules.get(name)]
    if lost:
        raise ValueError(f"{path} has no {', '.join(lost)}")
    return rules


def normal_url(url) -> str:
    """One spelling per page: no scheme, www, query, fragment or end slash."""
    parts = urlsplit(str(url or "").strip())
    host = (parts.hostname or "").removeprefix("www.")
    return host + parts.path.rstrip("/")


def page_path(url) -> str:
    return urlsplit(str(url)).path or "/"


class Subject:
    """Turns text into the set of subjects it names, using the rules' word
    lists, so a phrase and a page heading can be compared."""

    def __init__(self, rules: dict, cities=()):
        self.words, self.broad = {}, set()
        self.members = defaultdict(set)
        for name, spec in (rules.get("concepts") or {}).items():
            for word in spec["words"]:
                self.words[word.lower()] = name
                self.members[name].add(word.lower())
            if spec.get("broad"):
                self.broad.add(name)
        self.ignore = {str(w).lower() for w in SERP_VOCAB["stop_words"]}
        self.ignore |= {w.lower() for w in rules.get("ignore_words") or []}
        self.ignore |= {"s"}
        places = [*(rules.get("places_served") or []), *cities]
        near = feasibility.resolve_local_intent_markers(SERP_VOCAB)
        # Longest first, so "north vancouver" goes before "vancouver".
        self.places = sorted({p.lower() for p in [*places, *near]},
                             key=len, reverse=True)

    def strip_places(self, text: str) -> tuple[str, bool]:
        """(*text* without the places served, whether any was there)."""
        out = str(text or "").lower()
        for place in self.places:
            out = re.sub(rf"\b{re.escape(place)}\b", " ", out)
        return out, out != str(text or "").lower()

    def of(self, text: str) -> frozenset:
        found = set()
        for word in re.findall(r"[a-z0-9-]+", self.strip_places(text)[0]):
            if word in self.words:
                found.add(self.words[word])
                continue
            for part in word.split("-"):
                if part and part not in self.ignore:
                    found.add(self.words.get(part) or part)
        return frozenset(found)

    def mentions(self, subject: str, text: str) -> int:
        forms = self.members.get(subject) or {subject}
        joined = "|".join(re.escape(f) for f in forms)
        return len(re.findall(rf"\b(?:{joined})\b", text.lower()))


# --- topics (PP.1, PP.2) -----------------------------------------------------

def top_results(data: dict, limit: int) -> dict[str, set]:
    """{phrase: the pages on its first *limit* results}, in file order."""
    top = {row["Root_Keyword"]: set() for row in data.get("overview") or []}
    for row in data.get("organic_results") or []:
        if (row.get("Link") and row.get("Is_Destination_Page", True)
                and (row.get("Rank") or 999) <= limit):
            top.setdefault(row["Root_Keyword"], set()).add(normal_url(row["Link"]))
    return top


def group_phrases(top: dict[str, set], shared_pages: int) -> tuple[list, list]:
    """([[main phrase, others...]], [phrases with no results]).

    The phrase sharing enough pages with the most others takes them; repeat on
    what is left. Ties go to file order.
    """
    left = [p for p in top if top[p]]
    groups = []
    while left:
        def _partners(phrase):
            return [q for q in left
                    if q != phrase and len(top[phrase] & top[q]) >= shared_pages]
        main = max(left, key=lambda p: len(_partners(p)))
        group = [main, *_partners(main)]
        groups.append(group)
        left = [p for p in left if p not in group]
    return groups, [p for p in top if not top[p]]


def merge_by_place(groups: list, subject: Subject) -> list:
    """Join groups whose main phrases differ only by a place the client serves."""
    merged = []
    for group in groups:
        name, placed = subject.of(group[0]), subject.strip_places(group[0])[1]
        for other in merged:
            if (name and name == subject.of(other[0])
                    and (placed or subject.strip_places(other[0])[1])):
                other.extend(group)
                break
        else:
            merged.append(list(group))
    return merged


def build_topics(data: dict, rules: dict, subject: Subject) -> tuple[list, list]:
    cfg = rules["grouping"]
    top = top_results(data, cfg["top_results"])
    groups, missing = group_phrases(top, cfg["shared_pages"])
    groups = merge_by_place(groups, subject)
    topics = []
    for group in groups:
        near = [{"main_phrase": o[0], "shared": len(top[group[0]] & top[o[0]])}
                for o in groups if o is not group]
        topics.append({
            "main_phrase": group[0], "phrases": group,
            "subject": subject.of(group[0]),
            "could_be_one_with": [n for n in near
                                  if n["shared"] >= cfg["could_be_one_page"]],
        })
    return topics, missing


def client_cities(domain: str) -> list[str]:
    """The cities in this client's profile (client_profiles.yml), or none."""
    for profile in profile_questions.load_client_profiles().values():
        if str(profile.get("domain") or "").lower() == domain.lower():
            return profile_questions._cities(profile)
    return []


def topics_in_order(data: dict, order: list, domain: str) -> list[list]:
    """*order* as topics, each led by its best phrase and placed where that
    phrase was. A phrase with no results shares nothing and stands alone."""
    rules = load_rules()
    topics, _ = build_topics(data, rules, Subject(rules, client_cities(domain)))
    group_of = {p: n for n, topic in enumerate(topics) for p in topic["phrases"]}
    grouped = {}
    for phrase in order:
        grouped.setdefault(group_of.get(phrase, phrase), []).append(phrase)
    return list(grouped.values())


# --- the client's pages ------------------------------------------------------

def page_kind(path: str, rules: dict) -> str:
    for rule in rules.get("page_kinds") or []:
        if re.search(rule["pattern"], path):
            return rule["kind"]
    return CONTENT


def join_search_console(rows: list, aliases: dict) -> list:
    """One row per page and search, an old address counted under the page it
    leads to. Position is weighted by how often each address was shown."""
    joined = {}
    for row in rows or []:
        url = row["page"].split("#")[0]
        key = (page_path(aliases.get(url, url)), row["query"])
        into = joined.setdefault(key, {"page": key[0], "search": key[1],
                                       "clicks": 0, "impressions": 0, "_w": 0.0})
        into["clicks"] += row["clicks"]
        into["impressions"] += row["impressions"]
        into["_w"] += row["position"] * row["impressions"]
    out = []
    for row in joined.values():
        weight = row.pop("_w")
        if row["impressions"]:
            row["position"] = round(weight / row["impressions"], 1)
            out.append(row)
    return sorted(out, key=lambda r: -r["impressions"])


class Plan:
    """Everything one page plan is decided from, and the decisions."""

    def __init__(self, data: dict, site: dict, search_console: dict,
                 rules: dict, client_domain: str, cities=()):
        self.data, self.site, self.rules = data, site, rules
        self.lines = rules["lines"]
        self.subject = Subject(rules, cities)
        self.domain = client_domain.lower().removeprefix("www.")
        self.general = list(rules.get("general_pages") or [])
        self.pages = {page_path(p["url"]): p for p in site.get("pages") or []}
        self.console_ok = search_console.get("rows") is not None
        self.console = join_search_console(search_console.get("rows"),
                                           site.get("aliases") or {})
        self.topics, self.not_grouped = build_topics(data, rules, self.subject)
        self._assign_searches()

    def _line(self, name: str, **values) -> str:
        return self.lines[name].format(**values)

    def _kind(self, path: str) -> str:
        return page_kind(path, self.rules)

    def _kind_words(self, path: str) -> str:
        if path in self.general:
            return "general page"
        kind = self._kind(path)
        return "article or page" if kind == CONTENT else kind

    def _assign_searches(self) -> None:
        """Give each search to the most specific topic whose whole subject it
        names, so one search is never counted in two topics."""
        for topic in self.topics:
            topic["searches"] = []
        for row in self.console:
            named = self.subject.of(row["search"])
            fits = [t for t in self.topics
                    if t["subject"] and t["subject"] <= named]
            if fits:
                max(fits, key=lambda t: len(t["subject"]))["searches"].append(row)

    # --- one topic (PP.5) ----------------------------------------------------

    def _off_topic_share(self, topic: dict) -> float:
        profile = (self.data.get("keyword_profiles") or {}).get(
            topic["main_phrase"]) or {}
        evidence = (profile.get("serp_intent") or {}).get("evidence") or {}
        total = evidence.get("organic_url_count") or 0
        return (evidence.get("off_topic_organic_url_count") or 0) / total if total else 0.0

    def _heading_subject(self, page: dict) -> frozenset:
        return self.subject.of(" ".join(
            [page.get("title") or "", *(page.get("h1") or []),
             page_path(page["url"]).replace("/", " ")]))

    def _about(self, topic: dict) -> list[str]:
        return [path for path, page in self.pages.items()
                if topic["subject"] and path not in self.general
                and self._kind(path) == CONTENT
                and topic["subject"] <= self._heading_subject(page)]

    def _own_ranking(self, topic: dict):
        rows = [r for r in self.data.get("organic_results") or []
                if r["Root_Keyword"] in topic["phrases"]
                and (r.get("Rank") or 999) <= self.rules["decision"]["max_rank"]
                and (normal_url(r.get("Link")).split("/")[0] == self.domain)]
        rows = [r for r in rows if self._path_of(r["Link"]) not in self.general]
        return min(rows, key=lambda r: r["Rank"]) if rows else None

    def _path_of(self, url: str) -> str:
        """The page *url* leads to today; an old address resolves to the new."""
        target = (self.site.get("aliases") or {}).get(url.split("#")[0], url)
        return page_path(target)

    def _discusses(self, topic: dict):
        """(page, word, mentions) for the page that says most about what makes
        this topic distinct, or None."""
        best = None
        for word in sorted(topic["subject"] - self.subject.broad):
            for path, page in self.pages.items():
                if path in self.general or self._kind(path) != CONTENT:
                    continue
                count = self.subject.mentions(word, page.get("text") or "")
                if (count >= self.rules["decision"]["min_mentions_related_page"]
                        and (best is None or count > best[2])):
                    best = (path, word, count)
        return best

    def _related(self, topic: dict):
        ranked = self._own_ranking(topic)
        if ranked:
            path = self._path_of(ranked["Link"])
            return path, self._line("related_ranks", page=path,
                                    kind=self._kind_words(path),
                                    rank=ranked["Rank"],
                                    phrase=ranked["Root_Keyword"])
        shown = Counter()
        for row in topic["searches"]:
            if row["page"] not in self.general:
                shown[row["page"]] += row["impressions"]
        if shown:
            path, count = shown.most_common(1)[0]
            if count >= self.rules["decision"]["min_impressions_related_page"]:
                return path, self._line("related_shown", page=path,
                                        kind=self._kind_words(path),
                                        impressions=count)
        found = self._discusses(topic)
        if found:
            return found[0], self._line("related_discusses", page=found[0],
                                        word=found[1], mentions=found[2])
        return None

    def _owner_question(self, text: str) -> str | None:
        for rule in self.rules.get("owner_questions") or []:
            if rule["match"].lower() in text.lower():
                return rule["ask"]
        return None

    def decide(self, topic: dict) -> dict:
        """The first matching row of the spec's decision table."""
        share = self._off_topic_share(topic)
        if share >= intent_verdict.off_topic_min_share():
            return {"result": SKIP, "page": None,
                    "reason": self._line("off_topic", share=f"{share:.0%}")}
        about = self._about(topic)
        if len(about) == 1:
            return {"result": IMPROVE, "page": about[0],
                    "reason": self._line("existing_page", page=about[0])}
        if about:
            return {"result": DECIDE, "page": None, "reason": self._line(
                "several_pages", count=len(about),
                pages=", ".join(f"`{p}`" for p in about))}
        if self.site.get("status") != "read":
            return {"result": DECIDE, "page": None,
                    "reason": self._line("site_unknown")}
        ask = self._owner_question(topic["main_phrase"])
        if ask:
            return {"result": DECIDE, "page": None, "reason": ask}
        related = self._related(topic)
        if related:
            return {"result": DECIDE, "page": related[0], "reason": related[1]}
        return {"result": WRITE, "page": None, "reason": self._line("no_page")}

    # --- what the results show (PP.6, PP.7) ----------------------------------

    def _ranking_pages(self, topic: dict) -> list[dict]:
        """The other sites' pages in the top results, each once."""
        limit, seen = self.rules["grouping"]["top_results"], {}
        for row in self.data.get("organic_results") or []:
            url = normal_url(row.get("Link"))
            if (row["Root_Keyword"] in topic["phrases"]
                    and row.get("Is_Destination_Page", True)
                    and (row.get("Rank") or 999) <= limit
                    and url.split("/")[0] != self.domain):
                seen.setdefault(url, row)
        return list(seen.values())

    def questions(self, topic: dict) -> tuple[list[str], int]:
        """(questions people also ask, how many were left out by the rules)."""
        cfg = self.rules["questions"]
        counts, first = Counter(), {}
        for row in self.data.get("paa_questions") or []:
            if row["Root_Keyword"] in topic["phrases"] and row.get("Question"):
                key = self.subject.of(row["Question"])
                counts[key] += 1
                first.setdefault(key, row["Question"])
        ordered = [first[k] for k, _ in counts.most_common()]
        kept = [q for q in ordered
                if not any(x.lower() in f" {q.lower()} " for x in cfg["exclude"])]
        return kept[:cfg["max_per_topic"]], len(ordered) - len(kept)

    def _page_type(self, topic: dict) -> str:
        """A phrase with nothing distinct beyond the service is a service page."""
        distinct = topic["subject"] - self.subject.broad
        return self.rules["page_types"]["article" if distinct else "service"]

    def _length(self, topic: dict) -> dict | None:
        read = [r for r in self._ranking_pages(topic)
                if str(r.get("Word_Count")).isdigit() and int(r["Word_Count"]) >= 100]
        words = sorted(int(r["Word_Count"]) for r in read)
        return {"count": len(words), "low": words[0], "high": words[-1],
                "middle": round(statistics.median(words))} if words else None

    def _closest(self, topic: dict) -> str | None:
        """The page to look at before agreeing that none exists. Podcasts and
        training count here: they are worth linking, not worth being the page."""
        distinct = topic["subject"] - self.subject.broad or topic["subject"]
        scored = []
        for path, page in self.pages.items():
            if path in self.general or self._kind(path) in ("team page", "site page"):
                continue
            named = len(distinct & self._heading_subject(page))
            count = sum(self.subject.mentions(w, page.get("text") or "")
                        for w in distinct)
            if named or count:
                scored.append((named, count, path))
        return max(scored)[2] if scored else None

    def _missing_words(self, page: dict, search: str) -> tuple[list, list]:
        """(words of *search* missing from title and heading, missing entirely)."""
        head, text = self._heading_subject(page), page.get("text") or ""
        heading_text = " ".join([page.get("title") or "", *(page.get("h1") or [])])
        not_in_head, absent = [], []
        for word in re.findall(r"[a-z]+", self.subject.strip_places(search)[0]):
            # The vocabulary's stop words include "therapy"; a listed concept
            # word always counts.
            if word in self.subject.ignore and word not in self.subject.words:
                continue
            pattern = rf"\b{re.escape(word)}"
            if not re.search(pattern, f"{heading_text} {text}", re.I):
                absent.append(word)
            elif (not re.search(pattern, heading_text, re.I)
                  and not self.subject.of(word) <= head):
                not_in_head.append(word)
        return not_in_head, absent

    def changes(self, path: str, searches: list, topic: dict | None = None) -> list[str]:
        """What the page lacks, from what was read and nothing else."""
        page = self.pages.get(path)
        if page is None:
            return []
        out, headings = [], [*(page.get("h1") or []), *(page.get("headings") or [])]
        heading_subjects = [self.subject.of(h) for h in headings]
        words = [s["search"] for s in searches
                 if not _QUESTION.match(s["search"])]
        if topic:
            words = [topic["main_phrase"], *words]
        head, absent = [], []
        for search in words[:3]:
            for into, found in zip((head, absent), self._missing_words(page, search)):
                into.extend(w for w in found if w not in into)
        head = [w for w in head if w not in absent]
        if head:
            out.append(self._line("change_words", words=", ".join(f'"{w}"' for w in head)))
        if absent:
            out.append(self._line("change_absent", words=", ".join(f'"{w}"' for w in absent)))
        for row in searches:
            asked = self.subject.of(row["search"])
            if (_QUESTION.match(row["search"]) and asked
                    and not any(asked <= h for h in heading_subjects)):
                out.append(self._line("change_question", search=row["search"],
                                      impressions=row["impressions"]))
        if topic:
            out.extend(self._against_ranking_pages(page, topic))
        return out

    def _against_ranking_pages(self, page: dict, topic: dict) -> list[str]:
        out, length = [], self._length(topic)
        if length and (page.get("words") or 0) < length["low"]:
            out.append(self._line("change_length", words=page.get("words") or 0,
                                  **length))
        ranking = self._ranking_pages(topic)
        read = [r for r in ranking if r.get("Fetch_State") == "enriched"]
        if read:
            types = Counter(t for r in read for t in set(r.get("Schema_Types") or []))
            common = sorted(t for t, n in types.items()
                            if n * 2 >= len(read)
                            and t not in set(page.get("schema_types") or []))
            if common:
                out.append(self._line("change_schema", types=", ".join(common)))
            authors = sum(bool(r.get("Author_Present")) for r in read)
            if authors * 2 >= len(read) and not page.get("author_present"):
                out.append(self._line("change_author", count=authors, read=len(read)))
        out.append(self._line("compared", read=len(read), total=len(ranking)))
        return out

    # --- improvements from Search Console alone (PP.8) -----------------------

    def console_improvements(self) -> tuple[list, list, dict]:
        """(pages to improve, searches for the owner to settle, counts dropped)."""
        cfg = self.rules["improve"]
        in_topics = {(s["page"], s["search"]) for t in self.topics
                     for s in t["searches"]}
        dropped = Counter()
        best, also = {}, defaultdict(list)
        for row in self.console:              # most shown first
            if (row["impressions"] < cfg["min_impressions"]
                    or (row["page"], row["search"]) in in_topics
                    or not cfg["min_position"] <= row["position"] <= cfg["max_position"]):
                continue
            search = row["search"]
            if not re.search(r"[a-z]", search):
                dropped["numbers"] += 1
            elif any(b in search for b in cfg["brand_searches"]):
                dropped["brand"] += 1
            elif any(re.search(rf"\b{re.escape(x)}\b", search)
                     for x in cfg["exclude_searches"]):
                dropped["excluded"] += 1
            elif search in best:
                also[best[search]["page"]].append(row["page"])
            else:
                best[search] = row
        by_page, asks = defaultdict(list), []
        for search, row in best.items():
            ask = self._owner_question(search)
            kind = self._kind(row["page"])
            if ask:
                asks.append({"search": search, "page": row["page"], "reason": ask, **{
                    k: row[k] for k in ("position", "impressions", "clicks")}})
            elif kind != CONTENT:
                asks.append({"search": search, "page": row["page"], "reason": self._line(
                    "wrong_kind", search=search, position=row["position"],
                    impressions=row["impressions"], page=row["page"], kind=kind), **{
                    k: row[k] for k in ("position", "impressions", "clicks")}})
            else:
                by_page[row["page"]].append(row)
        items = []
        for path, rows in by_page.items():
            items.append({
                "page": path, "topic": None,
                "title": (self.pages.get(path) or {}).get("title"),
                "searches": rows[:cfg["max_searches_per_page"]],
                "searches_total": len(rows),
                "impressions": sum(r["impressions"] for r in rows),
                "changes": self.changes(path, rows),
                "page_read": path in self.pages,
                "also_shown": sorted(set(also[path]) - {path}),
            })
        items.sort(key=lambda i: -i["impressions"])
        counts = {k: dropped[k] for k in ("excluded", "brand", "numbers")}
        return items, asks, counts

    # --- the whole plan ------------------------------------------------------

    def _improve_topic(self, topic: dict, path: str) -> dict:
        rows = [r for r in topic["searches"] if r["page"] == path]
        return {"page": path, "topic": topic["main_phrase"],
                "title": self.pages[path].get("title"),
                "searches": rows[:self.rules["improve"]["max_searches_per_page"]],
                "searches_total": len(rows),
                "impressions": sum(r["impressions"] for r in rows),
                "changes": self.changes(path, rows, topic),
                "page_read": True, "also_shown": []}

    def _write_topic(self, topic: dict) -> dict:
        questions, left_out = self.questions(topic)
        closest = self._closest(topic)
        general = [r for r in topic["searches"] if r["page"] in self.general]
        return {
            "main_phrase": topic["main_phrase"], "phrases": topic["phrases"],
            "page_type": self._page_type(topic),
            "questions": questions, "questions_left_out": left_out,
            "length": self._length(topic),
            "link_from": [p for p in self.general if p in self.pages][:2],
            "closest_page": closest,
            "closest_kind": self._kind_words(closest) if closest else None,
            "general_searches": general[:3],
            "impressions": sum(r["impressions"] for r in topic["searches"]),
            "could_be_one_with": topic["could_be_one_with"],
            "average_da": self._average_da(topic["main_phrase"]),
        }

    def _average_da(self, phrase: str):
        for row in self.data.get("keyword_feasibility") or []:
            if (row.get("Keyword") or row.get("Root_Keyword")) == phrase:
                return row.get("avg_serp_da")
        return None

    def build(self) -> dict:
        improve, write, decide, skip = [], [], [], []
        for topic in self.topics:
            verdict = self.decide(topic)
            base = {"main_phrase": topic["main_phrase"], "phrases": topic["phrases"],
                    "reason": verdict["reason"], "page": verdict["page"]}
            if verdict["result"] == IMPROVE:
                improve.append({**self._improve_topic(topic, verdict["page"]),
                                "reason": verdict["reason"]})
            elif verdict["result"] == WRITE:
                write.append({**self._write_topic(topic), "reason": verdict["reason"]})
            elif verdict["result"] == DECIDE:
                decide.append(base)
            else:
                skip.append(base)
        extra, asks, dropped = self.console_improvements()
        named = {i["page"] for i in improve}
        improve.extend(i for i in extra if i["page"] not in named)
        for item in extra:
            for topic_item in improve:
                if topic_item["page"] == item["page"] and topic_item is not item:
                    topic_item["searches"] += item["searches"]
                    topic_item["searches_total"] += item["searches_total"]
                    topic_item["impressions"] += item["impressions"]
        improve.sort(key=lambda i: -i["impressions"])
        write.sort(key=lambda w: (-len(w["phrases"]), -w["impressions"]))
        subjects = {w["main_phrase"]: self.subject.of(w["main_phrase"]) for w in write}
        for item in write:       # a narrower page is linked from the broader new one
            mine = subjects[item["main_phrase"]]
            item["link_from_new"] = [m for m, s in subjects.items() if s and s < mine]
        return {"improve": improve, "write": write, "decide": decide,
                "decide_searches": asks, "skip": skip,
                "not_grouped": self.not_grouped, "dropped_searches": dropped,
                "topics": len(self.topics)}
