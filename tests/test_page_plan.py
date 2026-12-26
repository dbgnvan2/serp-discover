"""Page plan: which pages to improve, which to write.

Spec: page_plan_spec_v1.md (PP.1-PP.8, PP.13, PP.16). Every Search Console
figure and client page here is invented; the repository is public.
"""
import json
import os
import sys
from types import SimpleNamespace

import jsonschema
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import gsc_client  # noqa: E402
import page_plan  # noqa: E402
import run_page_plan  # noqa: E402
import site_pages  # noqa: E402

DOMAIN = "client.test"
CITIES = ["North Vancouver", "Vancouver"]
SITE = f"https://{DOMAIN}"


@pytest.fixture
def rules():
    return page_plan.load_rules()


@pytest.fixture(scope="module")
def real_top():
    with open(os.path.join(ROOT, "tests/fixtures/page_plan_top_results.json")) as f:
        top = json.load(f)["top"]
    return {k: {page_plan.normal_url(u) for u in v} for k, v in top.items()}


def _data(results, questions=(), profiles=None, own=()):
    """A run: {phrase: [links]}; *own* adds (phrase, rank, link) rows."""
    rows = [{"Root_Keyword": k, "Rank": n, "Link": url, "Is_Destination_Page": True,
             "Word_Count": 1000 + 100 * n, "Fetch_State": "enriched",
             "Schema_Types": ["FAQPage"], "Author_Present": True}
            for k, urls in results.items() for n, url in enumerate(urls, 1)]
    rows += [{"Root_Keyword": k, "Rank": r, "Link": u, "Is_Destination_Page": True}
             for k, r, u in own]
    return {"overview": [{"Root_Keyword": k, "Created_At": "2026-01-02T03:04:05"}
                         for k in results],
            "organic_results": rows, "keyword_profiles": profiles or {},
            "paa_questions": [{"Root_Keyword": k, "Question": q} for k, q in questions],
            "fetch_summary": {"search_provider": "dataforseo"}}


def _links(tag, n=10):
    return [f"https://{tag}{i}.test/page" for i in range(n)]


def _page(path, title="", text="", headings=(), **extra):
    return {"url": SITE + path, "title": title, "h1": [title] if title else [],
            "headings": list(headings), "text": text, "words": len(text.split()),
            "schema_types": [], "author_present": False, **extra}


def _site(*pages, **extra):
    return {"status": "read", "reason": None, "pages": list(pages), "aliases": {},
            "known": len(pages), "attempted": len(pages), "read": len(pages),
            "unread": [], "gone": [], **extra}


def _row(path, query, impressions, position, clicks=0):
    return {"page": SITE + path, "query": query, "impressions": impressions,
            "position": position, "clicks": clicks}


def _console(*rows):
    return {"rows": list(rows), "complete": True, "start": "2026-01-01",
            "end": "2026-03-31", "filters": "country CAN, every device"}


def _plan(data, site, rules, console=None):
    return page_plan.Plan(data, site, console or _console(), rules, DOMAIN, CITIES)


HOME = _page("/", "Family Counselling", "counselling for couples and families")
SERVICES = _page("/counselling/", "Counselling for Everyone", "couples families")


def _one(phrase, site, rules, console=None, **data):
    """The verdict for a run of one phrase."""
    plan = _plan(_data({phrase: _links("a")}, **data), site, rules, console)
    return plan.decide(plan.topics[0])


# --- PP.1 / PP.2 -------------------------------------------------------------

def test_pp1_groups_real_run(real_top, rules):
    groups, missing = page_plan.group_phrases(real_top, rules["grouping"]["shared_pages"])
    assert len(groups) == 6 and missing == []
    flat = [p for g in groups for p in g]
    assert sorted(flat) == sorted(real_top) and len(flat) == len(set(flat)) == 17
    merged = page_plan.merge_by_place(groups, page_plan.Subject(rules, CITIES))
    assert sorted(len(g) for g in merged) == [1, 1, 1, 14]


def test_pp1_places_join_only_the_same_subject(rules):
    subject = page_plan.Subject(rules, CITIES)
    groups = [["couples counselling"], ["marriage therapist north vancouver"],
              ["couples counselling toronto"], ["premarital counselling vancouver"]]
    assert page_plan.merge_by_place(groups, subject) == [
        ["couples counselling", "marriage therapist north vancouver"],
        ["couples counselling toronto"], ["premarital counselling vancouver"]]


def test_pp2_threshold_and_missing(rules):
    data = _data({"alpha": _links("a"), "beta": _links("a", 4) + _links("b", 6),
                  "gamma": []})
    subject = page_plan.Subject(rules, CITIES)
    topics, missing = page_plan.build_topics(data, rules, subject)
    assert [t["phrases"] for t in topics] == [["alpha", "beta"]]
    assert missing == ["gamma"]
    rules["grouping"]["shared_pages"] = 5
    topics, _ = page_plan.build_topics(data, rules, subject)
    assert [t["phrases"] for t in topics] == [["alpha"], ["beta"]]
    assert topics[0]["could_be_one_with"] == [{"main_phrase": "beta", "shared": 4}]


def test_pp2_a_rules_file_with_a_lost_section_is_refused(tmp_path):
    path = tmp_path / "rules.yml"
    path.write_text("grouping: {shared_pages: 4}\n")
    with pytest.raises(ValueError, match="has no .*lines"):
        page_plan.load_rules(str(path))


# --- PP.12: section 1 of the market report ------------------------------------

def test_pp12_section1_topics():
    import generate_insight_report as gir
    intent = {"serp_intent": {}, "recommended_play": {}}
    profiles = {"alpha": {**intent, "paa_questions": ["Why alpha?"]},
                "beta": {**intent, "paa_questions": ["Why beta?", "Why alpha?"]},
                "gamma": intent, "unread": intent}
    data = _data({"alpha": _links("a"), "beta": _links("a", 4) + _links("b", 6),
                  "gamma": _links("c"), "unread": []}, profiles=profiles)
    text = "\n".join(gir._render_content_plan(data, ["beta", "gamma", "alpha", "unread"]))
    # The best phrase leads its topic, in the order section 0 set.
    assert [line for line in text.splitlines() if line.startswith("### ")] == [
        "### Option 1 — beta", "### Option 2 — gamma", "### Option 3 — unread"]
    assert "4 searches were analysed" in text and "there are 3 pages" in text
    assert text.count("**Also covers:**") == 1 and "**Also covers:** `alpha`" in text
    assert text.count("Why alpha?") == 1 and "Why beta?" in text


# --- PP.3: the client's pages ------------------------------------------------

class FakeEnricher(site_pages.UrlEnricher):
    def __init__(self, answers):
        super().__init__()
        self.answers, self.asked = answers, []

    def fetch_url(self, url):
        self.asked.append(url)
        got = self.answers.get(url)
        if got is None:
            return {"url": url, "status_code": None, "error": "network", "retryable": True}
        if isinstance(got, int):
            return {"url": url, "status_code": got, "content": b"", "is_pdf": False}
        body, final = got if isinstance(got, tuple) else (got, url)
        return {"url": url, "final_url": final, "status_code": 200, "headers": {},
                "content": body.encode(), "is_pdf": False}


def _sitemap(*urls, tag="urlset"):
    entry = "sitemap" if tag == "sitemapindex" else "url"
    return (f'<{tag} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<{entry}><loc>{u}</loc></{entry}>" for u in urls) + f"</{tag}>")


def _html(title):
    return (f"<html><head><title>{title}</title></head><body><nav>Therapy menu</nav>"
            f"<h1>{title}</h1><h2>Part</h2><p>Body text</p></body></html>")


def _read(answers, tmp_path, extra=(), **kw):
    enricher = FakeEnricher(answers)
    site = site_pages.read_site(DOMAIN, extra, db_path=str(tmp_path / "s.db"),
                                max_age_days=7, max_pages=kw.get("max_pages", 50),
                                enricher=enricher)
    return site, enricher


INDEX = f"{SITE}/sitemap_index.xml"


def test_pp3_union_of_sitemap_and_search_console(tmp_path):
    answers = {INDEX: _sitemap(f"{SITE}/a.xml", tag="sitemapindex"),
               f"{SITE}/a.xml": _sitemap(f"{SITE}/one/", "https://other.test/x"),
               f"{SITE}/one/": _html("One"), f"{SITE}/two/": _html("Two"),
               f"{SITE}/old/": (_html("One"), f"{SITE}/one/"), f"{SITE}/dead/": 404}
    extra = [f"{SITE}/two/#part", f"{SITE}/old/", f"{SITE}/dead/", f"{SITE}/busy/"]
    site, _ = _read(answers, tmp_path, extra)
    assert site["status"] == "read"
    assert {p["url"] for p in site["pages"]} == {f"{SITE}/one/", f"{SITE}/two/"}
    assert site["aliases"] == {f"{SITE}/old/": f"{SITE}/one/"}
    assert site["unread"] == [f"{SITE}/busy/"] and site["gone"] == [f"{SITE}/dead/"]
    assert "menu" not in site["pages"][0]["text"]
    # Second run: pages come from the store, and the failure is asked again.
    site, enricher = _read(answers, tmp_path, extra)
    assert f"{SITE}/one/" not in enricher.asked and f"{SITE}/busy/" in enricher.asked
    assert site["aliases"] == {f"{SITE}/old/": f"{SITE}/one/"}


def test_pp3_failed_sitemap_is_not_write(tmp_path, rules):
    answers = {INDEX: _sitemap(f"{SITE}/a.xml", f"{SITE}/b.xml", tag="sitemapindex"),
               f"{SITE}/a.xml": _sitemap(f"{SITE}/one/"), f"{SITE}/one/": _html("One")}
    site, _ = _read(answers, tmp_path)
    assert site["status"] == "failed" and "b.xml" in site["reason"]
    plan = _plan(_data({"grief counselling": _links("a")}), site, rules).build()
    assert plan["write"] == [] and len(plan["decide"]) == 1


def test_pp3_page_cap_is_reported(tmp_path, rules):
    answers = {INDEX: _sitemap(*(f"{SITE}/p{i}/" for i in range(5)))}
    answers |= {f"{SITE}/p{i}/": _html(f"P{i}") for i in range(5)}
    site, _ = _read(answers, tmp_path, max_pages=3)
    assert (site["known"], site["attempted"], site["read"]) == (5, 3, 3)


# --- PP.4: Search Console rows by page ---------------------------------------

def _answer(rows, ok=True):
    return SimpleNamespace(ok=ok, status_code=200 if ok else 403, text="",
                           json=lambda: {"rows": rows})


def _gsc(monkeypatch, tmp_path, answers):
    sent = []

    def _post(name, url, headers, payload, **kw):
        sent.append(payload)
        return answers.pop(0)
    monkeypatch.setattr(gsc_client, "_post_with_transient_retry", _post)
    client = gsc_client.GscClient(SITE + "/", db_path=str(tmp_path / "g.db"),
                                  token_provider=lambda: "t")
    return client, sent


def _gsc_row(page, query):
    return {"keys": [page, query], "clicks": 1, "impressions": 9, "position": 3.5}


def test_pp4_gsc_page_rows(monkeypatch, tmp_path):
    client, sent = _gsc(monkeypatch, tmp_path, [
        _answer([_gsc_row("/A", "Same"), _gsc_row("/b", "same")]),
        _answer([_gsc_row("/c", "other")]), _answer([])])
    rows, complete = client.get_page_query_rows("2026-01-01", "2026-02-01")
    assert complete and [(r["page"], r["query"]) for r in rows] == [
        ("/A", "same"), ("/b", "same"), ("/c", "other")]
    assert sent[0]["dimensions"] == ["page", "query"]
    assert [p["startRow"] for p in sent] == [0, 2, 3]


@pytest.mark.parametrize("failure", [None, _answer([], ok=False)])
def test_pp4_part_failure_is_incomplete(monkeypatch, tmp_path, failure):
    client, _ = _gsc(monkeypatch, tmp_path, [_answer([_gsc_row("/a", "q")]), failure])
    rows, complete = client.get_page_query_rows("2026-01-01", "2026-02-01")
    assert len(rows) == 1 and complete is False


# --- PP.5: the decision table, in order --------------------------------------

PHRASE = "grief counselling"
ABOUT = _page("/grief-counselling/", "Grief Counselling", "grief")


def test_pp5_decision_table(rules):
    off = {PHRASE: {"serp_intent": {"evidence": {
        "organic_url_count": 10, "off_topic_organic_url_count": 10}}}}
    assert _one(PHRASE, _site(HOME, ABOUT), rules, profiles=off)["result"] == "skip"
    got = _one(PHRASE, _site(HOME, ABOUT), rules)
    assert (got["result"], got["page"]) == ("improve", "/grief-counselling/")
    second = _page("/grief-therapy/", "Grief Therapy")
    got = _one(PHRASE, _site(HOME, ABOUT, second), rules)
    assert got["result"] == "decide" and "/grief-therapy/" in got["reason"]
    assert _one(PHRASE, _site(HOME, SERVICES), rules)["result"] == "write"


@pytest.mark.parametrize("case", ["ranks", "shown", "discusses"])
def test_pp5_related_page_is_the_owners_decision(rules, case):
    other = _page("/loss/", "On Loss", "grief " * (5 if case == "discusses" else 1))
    console = _console(_row("/loss/", "grief counselling cost",
                            10 if case == "shown" else 9, 12.0))
    own = [(PHRASE, 25, SITE + "/loss/")] if case == "ranks" else []
    got = _one(PHRASE, _site(HOME, other), rules, console, own=own)
    assert (got["result"], got["page"]) == ("decide", "/loss/")
    assert _one(PHRASE, _site(HOME, _page("/loss/", "On Loss", "grief")), rules,
                _console(_row("/loss/", "grief counselling cost", 9, 12.0)),
                own=[(PHRASE, 31, SITE + "/loss/")])["result"] == "write"


def test_pp5_general_and_podcast_pages_are_never_the_page(rules):
    """The two false matches the trial found: a service page that names every
    subject, and a podcast episode titled with the topic."""
    general = _page("/counselling/", "Grief Counselling and Therapy", "grief " * 50)
    podcast = _page("/s3-ep7-grief/", "Grief Counselling with A Guest", "grief " * 50)
    console = _console(_row("/counselling/", PHRASE, 500, 9.0))
    got = _one(PHRASE, _site(HOME, general, podcast), rules, console,
               own=[(PHRASE, 12, SITE + "/counselling/")])
    assert got["result"] == "write"


def test_pp5_one_shared_word_is_not_a_match(rules):
    page = _page("/family-trust/", "Counselling and Our Charitable Trust Fund")
    phrase = "couples counselling for trust issues"
    assert _one(phrase, _site(HOME, page), rules)["result"] == "write"


def test_pp5_owner_question(rules):
    got = _one("premarital counselling", _site(HOME), rules)
    assert got["result"] == "decide" and "Do you offer" in got["reason"]


# --- PP.6 - PP.8 -------------------------------------------------------------

def test_pp6_improve_item(rules):
    page = _page("/grief-counselling/", "Grief Counselling", "short text",
                 ["What is grief?"])
    console = _console(_row("/grief-counselling/", PHRASE, 40, 11.0, 2),
                       _row("/grief-counselling/", "how long does grief counselling take", 20, 14.0))
    plan = _plan(_data({PHRASE: _links("a")}), _site(HOME, page), rules, console).build()
    item, = plan["improve"]
    assert item["page"] == "/grief-counselling/" and item["impressions"] == 60
    assert item["searches"][0]["position"] == 11.0
    text = " ".join(item["changes"])
    assert "how long does grief counselling take" in text
    assert "The page has 2 words" in text and "FAQPage" in text and "No author" in text
    report = run_page_plan._improve(item, 1, rules["lines"])
    assert any("shown 40, 2 clicks" in line for line in report)


def test_pp6_says_when_nothing_was_found(rules):
    page = _page("/sleep/", "Sleep", "sleep")
    plan = _plan(_data({PHRASE: _links("a")}), _site(HOME, page), rules,
                 _console(_row("/sleep/", "sleep", 90, 8.0))).build()
    assert plan["improve"][0]["changes"] == []
    assert rules["lines"]["change_none"] in "\n".join(
        run_page_plan._improve(plan["improve"][0], 1, rules["lines"]))


def test_pp6_a_missing_word_the_stop_list_holds_is_still_reported(rules):
    """"therapy" is in the vocabulary's stop words; the live trial lost it."""
    plan = _plan(_data({PHRASE: _links("a")}), _site(HOME), rules,
                 _console(_row("/", "family therapy", 90, 21.0))).build()
    assert any("never uses" in c and "therapy" in c for c in plan["improve"][0]["changes"])


def test_pp7_write_item(rules):
    questions = [(PHRASE, "How long does grief last?"), (PHRASE, "What is the 5 5 5 rule in grief?"),
                 ("grief therapy", "How long does grief last?")]
    data = _data({PHRASE: _links("a"), "grief therapy": _links("a"),
                  "counselling": _links("z")}, questions)
    podcast = _page("/s1e02-grief/", "Grief with A Guest")
    plan = _plan(data, _site(HOME, SERVICES, podcast), rules,
                 _console(_row("/", "grief counselling near me", 7, 40.0))).build()
    item = plan["write"][0]
    assert item["phrases"] == [PHRASE, "grief therapy"]
    assert item["questions"] == ["How long does grief last?"] and item["questions_left_out"] == 1
    assert item["link_from"] == ["/counselling/", "/"]
    assert item["link_from_new"] == ["counselling"]
    assert item["closest_page"] == "/s1e02-grief/"
    assert "article" in item["page_type"] and "service" in plan["write"][1]["page_type"]
    assert item["length"] == {"count": 10, "low": 1100, "high": 2000, "middle": 1550}
    text = "\n".join(run_page_plan._write(item, 1, rules["lines"], 10))
    assert "at 40.0 (shown 7)" in text and "Covers 2 phrases" in text


def test_pp8_gsc_only(rules):
    article = _page("/calm/", "Calm", "calm")
    training = _page("/training/group/", "Group")
    console = _console(
        _row("/calm/", "staying calm", 30, 5.0), _row("/calm/", "too few", 29, 9.0),
        _row("/calm/", "too high", 90, 4.9), _row("/calm/", "too low", 90, 30.1),
        _row("/calm/", "helping", 90, 9.0), _row("/calm/", "living systems", 90, 9.0),
        _row("/calm/", "6045551234", 90, 9.0),
        _row("/training/group/", "group work", 50, 17.0),
        _row("/", "staying calm", 10, 9.0),
        _row("/calm/", "internal family systems", 80, 22.0))
    plan = _plan(_data({PHRASE: _links("a")}), _site(HOME, article, training),
                 rules, console).build()
    item, = plan["improve"]
    assert [s["search"] for s in item["searches"]] == ["staying calm"]
    assert plan["dropped_searches"] == {"excluded": 1, "brand": 1, "numbers": 1}
    assert [d["search"] for d in plan["decide_searches"]] == [
        "internal family systems", "group work"]


def test_pp8_old_address_counts_under_the_new_one(rules):
    site = _site(_page("/calm/", "Calm", "calm"), aliases={SITE + "/old/": SITE + "/calm/"})
    console = _console(_row("/calm/", "staying calm", 20, 6.0),
                       _row("/old/", "staying calm", 20, 10.0))
    plan = _plan(_data({PHRASE: _links("a")}), site, rules, console).build()
    row, = plan["improve"][0]["searches"]
    assert (row["impressions"], row["position"]) == (40, 8.0)


def test_pp8_a_search_belongs_to_one_topic(rules):
    data = _data({"couples counselling": _links("a"),
                  "couples communication therapy": _links("b")})
    plan = _plan(data, _site(HOME), rules,
                 _console(_row("/", "couples communication counselling", 12, 20.0)))
    assert [len(t["searches"]) for t in plan.topics] == [0, 1]


# --- PP.13 / PP.16 -----------------------------------------------------------

def _result(rules, console, site=None):
    data = _data({PHRASE: _links("a"), "empty": []}, [(PHRASE, "How long does grief last?")])
    return run_page_plan.build(
        data, {"analysis_report": {"client_domain": DOMAIN}}, rules, console,
        site or _site(HOME, SERVICES), "market_analysis_grief_20260102_0304.json")


def test_pp13_no_gsc(rules):
    result = _result(rules, {"rows": None, "reason": "no key"})
    assert len(result["write"]) == 1 and result["improve"] == []
    report = run_page_plan.render(result, rules)
    assert "not read (no key)" in report and "naming you" not in report


def test_pp13_fetch_without_credentials(monkeypatch, rules, tmp_path):
    monkeypatch.delenv("GSC_CREDENTIALS_PATH", raising=False)
    got = run_page_plan.fetch_search_console({"gsc": {"enabled": True}}, rules,
                                             str(tmp_path / "x.db"))
    assert got["rows"] is None and "GSC_CREDENTIALS_PATH" in got["reason"]


def test_pp16_schema(rules):
    with open(os.path.join(ROOT, "page_plan_schema.json")) as f:
        schema = json.load(f)
    page = _page("/calm/", "Calm", "calm")
    console = _console(_row("/calm/", "staying calm", 30, 5.0, 1),
                       _row("/", "internal family systems", 90, 9.0),
                       _row("/", PHRASE, 12, 33.0))
    result = json.loads(json.dumps(_result(rules, console, _site(HOME, page))))
    jsonschema.validate(result, schema)
    assert result["improve"] and result["write"] and result["decide_searches"]


def test_report_states_its_sources_and_gaps(rules):
    site = _site(HOME, status="failed", reason="no sitemap could be read",
                 unread=[SITE + "/x/"], known=500, attempted=400)
    console = {**_console(), "complete": False}
    report = run_page_plan.render(_result(rules, console, site), rules)
    for part in ("DataForSEO, 2026-01-02", "INCOMPLETE", "could not be read (no sitemap",
                 "/x/", "first 400 of 500", "not in the plan: empty"):
        assert part in report, part


# --- PP.15 -------------------------------------------------------------------

def test_pp15_default_provider(monkeypatch):
    import serp_provider
    import yaml
    with open(os.path.join(ROOT, "config.yml"), encoding="utf-8") as f:
        config = yaml.safe_load(f)
    monkeypatch.setenv("DATAFORSEO_LOGIN", "x")
    monkeypatch.setenv("DATAFORSEO_PASSWORD", "x")
    try:
        serp_provider.apply(config)
        assert serp_provider.name() == serp_provider.DATAFORSEO
        # A run needs no SerpAPI key.
        assert serp_provider.preflight(config, serpapi_installed=False,
                                       serpapi_key=None) is None
    finally:
        serp_provider.apply(None)
    with open(os.path.join(ROOT, "docs/config_reference.md"), encoding="utf-8") as f:
        assert "`serp_provider` (ships as `dataforseo`" in f.read()


def test_no_test_can_reach_a_paid_service():
    import socket
    for host in ("api.dataforseo.com", "serpapi.com"):
        with pytest.raises(RuntimeError, match="mock the call"):
            socket.getaddrinfo(host, 443)
