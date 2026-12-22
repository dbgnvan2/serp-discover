"""Search results from DataForSEO in SerpAPI's shape.

Spec: dataforseo_serp_spec_v1.md (DS.1-DS.8, DS.10-DS.12). All HTTP is mocked;
the fixtures are real responses of 2026-12-21 with unused fields removed.
"""
import copy
import json
import logging
import os
import sqlite3

import pytest
import requests

import bing_check
import dataforseo_serp
import generate_insight_report
import http_retry
import keyword_enrich
import metrics
import run_feasibility
import serp_audit
import serp_checkpoint
import serp_fetch
import serp_provider
import storage

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
CITY = "North Vancouver,British Columbia,Canada"
CONFIG = {"serp_provider": "dataforseo", "serpapi": {"location": CITY},
          "dataforseo_serp": {"location_name": CITY, "location_code": 1001931,
                              "autocomplete_location_code": 2124}}
META = {"run_id": "r1", "created_at": "2026-12-21T10:00:00", "google_url": "u",
        "params_hash": "h"}


def _load(name):
    with open(os.path.join(FIXTURES, f"dataforseo_{name}.json"), encoding="utf-8") as f:
        return json.load(f)


def _task_error(code, message="x", cost=0):
    return {"status_code": 20000, "cost": cost,
            "tasks": [{"status_code": code, "status_message": message, "result": None}]}


class _Response:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status
        self.headers, self.ok, self.text = {}, status < 400, "x"

    def json(self):
        if isinstance(self.body, dict):
            return copy.deepcopy(self.body)
        raise ValueError("not JSON")


class _Api:
    """Answers by endpoint; ``override`` replaces every search answer."""

    def __init__(self):
        self.calls, self.override, self.links = [], None, _load("links")

    def __call__(self, url, **kwargs):
        path = url.replace(dataforseo_serp.BASE_URL, "")
        self.calls.append((path, kwargs["json"][0]))
        if path == dataforseo_serp.CONVERTER_PATH:
            return _Response(self.links)
        if isinstance(self.override, Exception):
            raise self.override
        if self.override is not None:
            return _Response(self.override)
        name = ("maps" if "/maps/" in path else
                "autocomplete" if "autocomplete" in path else "google")
        return _Response(_load(name))

    def paths(self):
        return [p for p, _ in self.calls]

    def searches(self):
        return [b for p, b in self.calls if p.startswith("serp/")]


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    fake = _Api()
    monkeypatch.setattr(requests, "post", fake)
    monkeypatch.setenv("DATAFORSEO_LOGIN", "login-secret")
    monkeypatch.setenv("DATAFORSEO_PASSWORD", "password-secret")
    monkeypatch.delenv("SERPAPI_KEY", raising=False)
    monkeypatch.setattr(http_retry, "SERPAPI_RETRY_ATTEMPTS", 3)
    monkeypatch.setattr(serp_fetch.time, "sleep", lambda s: None)
    monkeypatch.setattr(serp_fetch, "CALL_COUNT", 0)
    monkeypatch.setattr(dataforseo_serp.time, "sleep", lambda s: None)
    serp_provider.apply(CONFIG)
    serp_provider.reset_usage()
    yield fake
    serp_provider.apply(None)
    serp_provider.reset_usage()


def _fetch(q="couples therapy", engine="google", **extra):
    return serp_fetch.fetch_with_status(
        {"engine": engine, "q": q, "hl": "en", "num": 100,
         "api_key": "serpapi-secret", **extra}, timeout_seconds=5)


# --- DS.1-DS.4 mapping -------------------------------------------------------

def test_ds1_google_fixture_parses_to_rows(api):
    results, status = _fetch()
    assert status == serp_fetch.STATUS_OK
    assert len(results["organic_results"]) == 30
    assert not [r for r in results["organic_results"] if "google.com/goto" in r["link"]]
    _m, organic, questions, related, _ads, local, citations, *_ = serp_audit.parse_data(
        "couples therapy", {"google": results}, META)
    assert len(organic) == 30 and len(questions) >= 4 and len(related) == 6
    assert citations and len(local) == 3
    # A page count is not a market size, so none is offered.
    assert "search_information" not in results
    assert results["search_parameters"]["num"] == 30


def test_ds1_an_overview_without_text_is_still_an_overview():
    out = dataforseo_serp.map_google([{"type": "ai_overview", "items": None}])
    assert out["ai_overview"] == {"text_blocks": [], "references": []}


def test_ds1_unresolved_links_fall_back_to_the_host(api):
    api.links = _task_error(50000)
    results, status = _fetch()
    assert status == serp_fetch.STATUS_OK
    assert not [r for r in results["organic_results"]
                if "google.com/goto" in (r.get("link") or "")]
    assert not [p for p in results["local_results"]["places"] if "website" in p]


def test_ds1_the_converter_gets_the_long_time_limit(api, monkeypatch):
    seen = []

    def slow(url, **kwargs):
        if url.endswith(dataforseo_serp.CONVERTER_PATH):
            seen.append(kwargs["timeout"])
            raise requests.Timeout("slow")
        return api(url, **kwargs)
    monkeypatch.setattr(requests, "post", slow)
    _fetch()
    assert set(seen) == {180.0}
    assert f"plus {len(seen)} request(s) whose cost" in serp_fetch.calls_line()


def test_ds2_rank_ignores_ads(api):
    api.override = _load("google_ads")
    results, _ = _fetch()
    assert [r["position"] for r in results["organic_results"]] == list(range(1, 31))
    assert len(results["ads"]) == 6
    assert {a["block_position"] for a in results["ads"]} <= {"top", "bottom"}
    assert results["ads"][0]["block_position"] == "top"


def test_ds3_one_request_per_keyword(api, monkeypatch):
    monkeypatch.setattr(serp_audit, "AI_FALLBACK_WITHOUT_LOCATION", False)
    monkeypatch.setattr(serp_audit, "ALWAYS_FETCH_MAPS", True)
    monkeypatch.setattr(serp_checkpoint, "save_raw_json", lambda *a: None)
    results, aio_log, _meta = serp_audit.fetch_serp_data("couples therapy", "r1")
    assert aio_log["ai_overview_mode"] == "direct_in_main"
    assert len(results["google_maps"]["local_results"]) == 20
    assert api.paths() == [dataforseo_serp.ENDPOINTS["google"],
                           dataforseo_serp.CONVERTER_PATH,
                           dataforseo_serp.ENDPOINTS["google_maps"]]
    assert api.searches()[0]["location_code"] == 1001931


def test_ds4_maps_fields(api):
    results, _ = _fetch(engine="google_maps")
    first = results["local_results"][0]
    assert {"title", "type", "rating", "reviews", "address", "place_id"} <= set(first)
    assert len(results["local_results"]) == 20        # the 2 paid rows are left out


def test_ds4_autocomplete_fields(api):
    results, _ = _fetch(engine="google_autocomplete")
    assert len(results["suggestions"]) == 15
    assert all(s["value"] for s in results["suggestions"])
    assert api.searches()[0]["location_code"] == 2124


# --- DS.5, DS.6, DS.12 errors and preflight ----------------------------------

@pytest.mark.parametrize("answer, calls, status", [
    (_task_error(50000), 3, serp_fetch.STATUS_TRANSPORT_FAILED),
    (_task_error(40202), 3, serp_fetch.STATUS_TRANSPORT_FAILED),
    (requests.Timeout("slow"), 3, serp_fetch.STATUS_TRANSPORT_FAILED),
    ("<html>bad gateway</html>", 3, serp_fetch.STATUS_TRANSPORT_FAILED),
    ({"status_code": 40100, "status_message": "x"}, 1, serp_fetch.STATUS_API_ERROR_SETTLED),
    (_task_error(40501), 1, serp_fetch.STATUS_API_ERROR_SETTLED),
    (_task_error(40210), 1, serp_fetch.STATUS_OUT_OF_FUNDS),
    ({"status_code": 40200, "status_message": "x"}, 1, serp_fetch.STATUS_OUT_OF_FUNDS),
    (_task_error(40102), 1, serp_fetch.STATUS_OK),
])
def test_ds5_error_codes(api, answer, calls, status):
    api.override = answer
    results, got = _fetch()
    assert (got, len(api.calls)) == (status, calls)
    assert (results is not None) == (status == serp_fetch.STATUS_OK)
    if results is not None:
        assert results["organic_results"] == []


def _run(queries, run_id="run1", resume=None):
    """One tracked run, one Google call per query; the status texts."""
    out = []

    def run(_run_id):
        out.extend(serp_fetch.status_text(_fetch(q)[1]) for q in queries)
        return 0
    environ = {serp_checkpoint.RESUME_ENV: resume} if resume else {}
    assert serp_checkpoint.tracked_run(run_id, "k.csv", {}, run, environ=environ) == 0
    return out


def test_ds6_refusal_reason_reported(api):
    api.override = _task_error(40501, "Invalid Field: 'location_code'.")
    assert "Invalid Field" in _run(["a"])[0]


def test_ds6_stops_when_out_of_funds(api):
    api.override = _task_error(40210, "Insufficient Funds.")
    first, second = _run(["a", "b"])
    assert "DataForSEO account is out of searches or funds" in first
    assert "Insufficient Funds" in first and "not attempted" in second
    assert len(api.calls) == 1
    api.override = None                    # the next run starts clean
    assert _run(["a"], run_id="run2") == [serp_fetch.STATUS_TEXT["ok"]]


def test_ds6_serpapi_out_of_searches_stops_too(api, monkeypatch):
    serp_provider.apply(None)
    calls = []

    class _Empty:
        def __init__(self, params):
            calls.append(params["q"])

        def get_dict(self):
            return {"error": "Your account has run out of searches."}
    monkeypatch.setattr(serp_fetch, "GoogleSearch", _Empty)
    monkeypatch.setattr(serp_fetch, "SERPAPI_AVAILABLE", True)
    first, second = _run(["a", "b"])
    assert "SerpAPI account is out of" in first and "not attempted" in second
    assert calls == ["a"]


@pytest.mark.parametrize("change, named", [
    ({"serp_provider": "bing"}, "serp_provider"),
    ({"dataforseo_serp": {"location_name": CITY}}, "dataforseo_serp.location_code"),
    ({"serpapi": {"location": "Burnaby"}}, "location_name"),
])
def test_ds12_preflight(api, change, named):
    cfg = {**CONFIG, **change}
    serp_provider.apply(cfg)
    assert named in serp_provider.preflight(cfg, serpapi_installed=False, serpapi_key=None)
    assert api.calls == []


def test_ds12_credentials(api, monkeypatch):
    check = {"serpapi_installed": False, "serpapi_key": None}
    assert serp_provider.preflight(CONFIG, **check) is None    # no SerpAPI key needed
    monkeypatch.delenv("DATAFORSEO_PASSWORD")
    assert "DATAFORSEO_PASSWORD" in serp_provider.preflight(CONFIG, **check)


def test_ds12_shipped_config_is_ready_to_switch(monkeypatch):
    import yaml
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "config.yml"), encoding="utf-8") as f:
        cfg = {**yaml.safe_load(f), "serp_provider": "dataforseo"}
    monkeypatch.setenv("DATAFORSEO_LOGIN", "a")
    monkeypatch.setenv("DATAFORSEO_PASSWORD", "b")
    serp_provider.apply(cfg)
    try:
        assert serp_provider.preflight(cfg, serpapi_installed=True, serpapi_key="k") is None
    finally:
        serp_provider.apply(None)


# --- DS.7, DS.8, DS.11 resume, history, cost ---------------------------------

def test_ds7_resume_separates_providers(api):
    _run(["a"])
    made = len(api.calls)
    _run(["a"], run_id="run2", resume="run1")
    assert len(api.calls) == made                              # reused
    params = {"engine": "google", "q": "a", "api_key": "k"}
    ours = serp_checkpoint.call_key(serp_provider.request_params(params))
    serp_provider.apply(None)
    assert serp_provider.request_params(params) is params      # SerpAPI's key is unchanged
    assert serp_checkpoint.call_key(params) != ours


def test_ds7_resume_retries_links_the_converter_missed(api):
    good, api.links = api.links, _task_error(50000)
    _run(["a"])
    assert api.paths().count(dataforseo_serp.CONVERTER_PATH) == http_retry.RETRY_ATTEMPTS
    api.links, found, searches = good, [], len(api.searches())

    def run(_run_id):
        found.extend(_fetch("a")[0]["organic_results"])
        return 0
    serp_checkpoint.tracked_run("run2", "k.csv", {}, run,
                                environ={serp_checkpoint.RESUME_ENV: "run1"})
    assert len(api.searches()) == searches                     # not paid for again
    assert any(r["link"].count("/") > 3 for r in found)        # pages, not only sites


def test_ds7_no_credentials_written(api, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    _run(["a"])
    api.override = requests.ConnectionError("down")
    _run(["b"], run_id="run2")
    text = caplog.text + "".join(
        p.read_text() for p in (tmp_path / "raw").rglob("*") if p.is_file())
    for secret in ("login-secret", "password-secret", "serpapi-secret"):
        assert secret not in text


def test_ds8_no_delta_across_providers(tmp_path, monkeypatch):
    db = str(tmp_path / "h.db")
    monkeypatch.setattr(metrics, "_db_path", lambda: db)
    store = storage.SerpStorage(db)

    def add(run_id, rank, config):
        serp_provider.apply(config)
        try:
            store.save_run(run_id, "h")
        finally:
            serp_provider.apply(None)
        store.mark_run_completed(run_id)
        with sqlite3.connect(db) as conn:
            conn.execute(
                "INSERT INTO serp_results (run_id, keyword_text, url, rank, result_type,"
                " query_label, sent_query) VALUES (?, 'k', 'https://a.ca', ?, 'organic', 'A', 'k')",
                (run_id, rank))
    add("r1", 5, None)
    with sqlite3.connect(db) as conn:      # a run stored before the column existed
        conn.execute("UPDATE runs SET search_provider = NULL")
    add("r2", 3, CONFIG)
    deltas, reason = metrics.get_rank_deltas("r2", with_reason=True)
    assert deltas == {} and "different search provider" in reason
    assert "different search provider" in metrics.get_volatility_metrics("r2")["msg"]
    add("r3", 2, None)                     # compared with r1, not with r2
    assert list(metrics.get_rank_deltas("r3").values()) == [3]


def test_ds8_chart_separates_providers(tmp_path, monkeypatch):
    import visualize_volatility as vv
    db = str(tmp_path / "h.db")
    monkeypatch.setattr(vv, "_db_path", lambda: db)
    storage.SerpStorage(db)
    with sqlite3.connect(db) as conn:
        for run, day, provider, rank in (("r1", "2026-12-01", None, 3),
                                         ("r2", "2026-12-02", "dataforseo", 9)):
            conn.execute("INSERT INTO runs (run_id, run_date, completed_at, search_provider)"
                         " VALUES (?, ?, ?, ?)", (run, day, day, provider))
            conn.execute("INSERT INTO serp_results (run_id, keyword_text, domain, rank,"
                         " result_type, query_label) VALUES (?, 'k', 'a.ca', ?, 'organic', 'A')",
                         (run, rank))
    labels = []
    monkeypatch.setattr(vv.plt, "plot", lambda *a, **k: labels.append(k.get("label")))
    for name in ("show", "savefig"):
        monkeypatch.setattr(vv.plt, name, lambda *a, **k: None)
    vv.plot_history("k")
    assert sorted(labels) == ["a.ca (DataForSEO)", "a.ca (SerpAPI)"]


def test_ds8_report_names_the_provider():
    data = {"overview": [{"Run_ID": "r1", "Created_At": "2026-12-21"}],
            "fetch_summary": {"search_provider": "dataforseo"}}
    report = generate_insight_report.generate_report(data)
    text = report if isinstance(report, str) else "\n".join(report)
    assert "**Search data:** DataForSEO" in text


def test_ds11_cost_reported(api):
    _fetch()
    line = serp_fetch.calls_line()
    assert "Total DataForSEO Calls: 1" in line
    assert "2 requests including link look-ups; cost $0.0101" in line
    serp_provider.reset_usage()
    api.override = requests.Timeout("slow")
    _fetch()
    assert "cost not reported" in serp_fetch.calls_line()
    assert "$" not in serp_fetch.calls_line()


# --- DS.10 the callers outside the audit -------------------------------------

def test_ds10_feasibility_uses_provider(api):
    rows, ok = run_feasibility._fetch_pivot_local_pack("couples therapy", CONFIG)
    assert ok and len(rows) == 20
    window, ok = run_feasibility._fetch_pivot_organic_urls("couples therapy", CONFIG)
    assert ok and window.urls and window.unresolved == 0
    assert api.searches()[1]["depth"] == 10
    api.override = _task_error(40501)
    assert run_feasibility._fetch_pivot_local_pack("x", CONFIG) == ([], False)


def test_ds10_enrich_uses_provider(api):
    out = keyword_enrich.expand_autocomplete(["couples therapy"], CONFIG)
    assert out["couples therapy"]["status"] == serp_fetch.STATUS_OK
    assert len(out["couples therapy"]["suggestions"]) == 15


def test_bing_is_reported_as_not_run(api, capsys):
    rows = bing_check.run_bing_checks(
        ["a"], "r1", enabled=True, num=20, location=CITY, append_location=False,
        fetch_fn=serp_audit._fetch_serp_api, apply_no_cache=lambda p: p,
        api_key=None, client_domain="livingsystems.ca")
    assert [r["Checked"] for r in rows] == [False] and api.calls == []
    assert "not run" in capsys.readouterr().out
