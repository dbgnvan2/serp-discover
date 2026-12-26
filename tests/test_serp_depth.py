"""SerpAPI depth for the page plan: what it spends and what it may touch.

Spec: page_plan_spec_v1.md (PP.9-PP.11). No real call is made.
"""
import copy
import json
import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import page_plan  # noqa: E402
import run_page_plan  # noqa: E402
import serp_depth  # noqa: E402
import serp_fetch  # noqa: E402
import serp_provider  # noqa: E402

CONFIG = {"serpapi": {"location": "Townsville", "resume_max_age_hours": 24},
          "analysis_report": {"client_domain": "client.test"}}


def _page(start, following, **extra):
    page = {"organic_results": [{"position": 1, "link": "https://client.test/x"}],
            "related_searches": [{"query": f"related {start}"}, {"query": "Known One"}],
            "related_questions": [{"question": f"Question {start}?"}], **extra}
    if following:
        page["serpapi_pagination"] = {"next": f"https://serpapi.com/search?start={following}"}
    return page


OVERVIEW = {"ai_overview": {
    "text_blocks": [{"type": "paragraph", "snippet": "[Highlight start] First. [Highlight end]"},
                    {"type": "list", "list": [{"title": "Two", "snippet": "second."}]}],
    "references": [{"title": "C", "link": "https://www.client.test/a"},
                   {"title": "O", "link": "https://other.test/b"}]}}


class FakeSerpApi:
    """Stands in for `serp_fetch.fetch_with_status`."""

    def __init__(self, fail_at=None, status=serp_fetch.STATUS_OUT_OF_FUNDS):
        self.calls, self.fail_at, self.status = [], fail_at, status

    def __call__(self, params, *, timeout_seconds):
        assert serp_provider.name() == serp_provider.SERPAPI
        self.calls.append(params)
        if len(self.calls) == self.fail_at:
            return None, self.status
        if params["engine"] == "google_ai_overview":
            return copy.deepcopy(OVERVIEW), serp_fetch.STATUS_OK
        start = params.get("start", 0)
        extra = {"ai_overview": {"page_token": "tok"}} if not start else {}
        return _page(start, start + 10, **extra), serp_fetch.STATUS_OK


REAL_SEARCHES_LEFT = serp_depth.searches_left


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    monkeypatch.setenv("SERPAPI_KEY", "test-key")
    monkeypatch.setattr(serp_provider, "_provider", serp_provider.DATAFORSEO)
    monkeypatch.setattr(serp_depth, "searches_left", lambda: 233)


@pytest.fixture
def rules():
    return page_plan.load_rules()


def _run(phrases, rules, db, monkeypatch, fake=None):
    fake = fake or FakeSerpApi()
    monkeypatch.setattr(serp_fetch, "fetch_with_status", fake)
    plan = serp_depth.estimate(phrases, CONFIG, rules, db)
    return serp_depth.run(plan, CONFIG, rules, db), fake, plan


def test_pp9_depth_calls(rules, tmp_path, monkeypatch):
    got, fake, plan = _run(["one", "two"], rules, str(tmp_path / "d.db"), monkeypatch)
    assert plan["at_most"] == 8 and got["searches_used"] == 8
    assert [(c["engine"], c.get("start")) for c in fake.calls[:4]] == [
        ("google", None), ("google_ai_overview", None), ("google", 10), ("google", 20)]
    assert {c["engine"] for c in fake.calls} == {"google", "google_ai_overview"}
    assert {c["q"] for c in fake.calls if "q" in c} == {"one", "two"}
    assert serp_provider.name() == serp_provider.DATAFORSEO


@pytest.mark.parametrize("left, limit, fetched", [(233, 40, 10), (9, 40, 2),
                                                  (3, 40, 0), (None, 8, 2)])
def test_pp9_ceiling_and_balance(rules, tmp_path, monkeypatch, left, limit, fetched):
    monkeypatch.setattr(serp_depth, "searches_left", lambda: left)
    rules["depth"]["max_searches"] = limit
    phrases = [f"p{i}" for i in range(12)]
    got, fake, _ = _run(phrases, rules, str(tmp_path / "d.db"), monkeypatch)
    assert len(fake.calls) == fetched * 4 <= limit
    assert [p["status"] for p in got["phrases"]].count("not_run") == 12 - fetched
    assert len(got["phrases"]) == 12


def test_pp9_estimate_alone_spends_nothing(rules, tmp_path, monkeypatch, capsys):
    fake = FakeSerpApi()
    monkeypatch.setattr(serp_fetch, "fetch_with_status", fake)
    result = {"write": [{"main_phrase": "one"}], "decide": [], "improve": []}
    args = SimpleNamespace(depth=True, phrase=None, yes=False)
    assert not run_page_plan.add_depth(result, args, CONFIG, rules, str(tmp_path / "d.db"))
    assert fake.calls == [] and result["depth"] is None
    out = capsys.readouterr().out
    assert "at most 4 searches" in out and "233 are left" in out and "--yes" in out


def test_pp9_unknown_phrase_is_refused():
    result = {"write": [{"main_phrase": "one"}], "decide": [], "improve": []}
    with pytest.raises(ValueError, match="not a main phrase"):
        run_page_plan.depth_phrases(result, ["two"])


def test_pp10_depth_is_separate(rules, tmp_path, monkeypatch):
    got, _, _ = _run(["one"], rules, str(tmp_path / "d.db"), monkeypatch)
    item, = got["phrases"]
    assert not any("rank" in k or "position" in k or "organic" in k for k in item)
    data = {"related_searches": [{"Term": "known one"}], "paa_questions": []}
    text = run_page_plan.render_depth({"depth": got}, data, rules, "client.test")
    assert f"SerpAPI, {item['fetched_at'][:10]}" in text
    assert "related 0; related 10; related 20" in text and "Known One" not in text
    assert "client.test, other.test" in text and "Your site is cited." in text
    assert "First. Two second." in text


def test_pp10_no_searches_left_still_reports(rules, tmp_path, monkeypatch):
    got, fake, _ = _run(["one", "two", "three"], rules, str(tmp_path / "d.db"),
                        monkeypatch, FakeSerpApi(fail_at=6))
    assert [p["status"] for p in got["phrases"]] == ["fetched", "partial", "not_run"]
    assert len(fake.calls) == 6
    text = run_page_plan.render_depth({"depth": got}, {}, rules, "client.test")
    assert "Only part arrived" in text and "Not fetched" in text
    # Google showed an overview whose text never came: not "no AI Overview".
    assert rules["lines"]["depth_overview_empty"] in text


def test_pp11_depth_reuse(rules, tmp_path, monkeypatch):
    db = str(tmp_path / "d.db")
    _run(["one"], rules, db, monkeypatch)
    got, fake, plan = _run(["one", "two"], rules, db, monkeypatch)
    assert plan["at_most"] == 4 and {c.get("q") for c in fake.calls} == {"two", None}
    assert [p["reused"] for p in got["phrases"]] == [True, False]
    text = run_page_plan.render_depth({"depth": got}, {}, rules, "client.test")
    assert "kept from an earlier pass" in text
    monkeypatch.setitem(CONFIG["serpapi"], "resume_max_age_hours", 0)
    assert serp_depth.stored(["one"], CONFIG, db) == {}


def test_pp11_partial_result_is_not_kept(rules, tmp_path, monkeypatch):
    db = str(tmp_path / "d.db")
    _run(["one"], rules, db, monkeypatch,
         FakeSerpApi(fail_at=3, status=serp_fetch.STATUS_TRANSPORT_FAILED))
    assert serp_depth.stored(["one"], CONFIG, db) == {}


def test_kept_results_never_hold_the_key(rules, tmp_path, monkeypatch):
    got, _, _ = _run(["one"], rules, str(tmp_path / "d.db"), monkeypatch)
    assert "test-key" not in json.dumps(got)


def test_a_failed_balance_check_never_logs_the_key(monkeypatch, caplog):
    def _fail(url, **kwargs):
        raise serp_depth.requests.ConnectionError(
            f"Max retries: {url}?api_key={kwargs['params']['api_key']}")
    monkeypatch.setattr(serp_depth.requests, "get", _fail)
    monkeypatch.setattr(serp_depth.http_retry.time, "sleep", lambda s: None)
    assert REAL_SEARCHES_LEFT() is None
    assert "request failed" in caplog.text and "test-key" not in caplog.text
