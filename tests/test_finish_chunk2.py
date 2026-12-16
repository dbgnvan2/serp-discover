"""finish_spec_v1.md chunk 2 (FN.11-FN.15): external calls hardened."""
import logging
import os
import subprocess
import sys

import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import enrichment  # noqa: E402
import http_retry  # noqa: E402
import moz_client  # noqa: E402
import pipeline_status  # noqa: E402
import run_feasibility  # noqa: E402
import run_pipeline  # noqa: E402
import url_enricher  # noqa: E402

KEY = "sk-test-serpapi-0123456789"


class _Resp:
    def __init__(self, payload=None, status=200, chunks=None, headers=None):
        self._payload = payload or {}
        self.status_code = status
        self.headers = headers or {"Content-Type": "text/html"}
        self._chunks = chunks or [b"<html>ok</html>"]
        self.closed = False

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")

    def iter_content(self, chunk_size=1):
        yield from self._chunks

    def close(self):
        self.closed = True


@pytest.fixture
def no_backoff(monkeypatch):
    monkeypatch.setattr(http_retry, "RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(http_retry, "RETRY_ATTEMPTS", 2)
    monkeypatch.setattr(http_retry, "SERPAPI_RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(http_retry, "SERPAPI_RETRY_ATTEMPTS", 2)


# --- FN.11 -------------------------------------------------------------------

@pytest.mark.parametrize("fetch, payload", [
    (run_feasibility._fetch_pivot_local_pack, {"local_results": [{"title": "a"}]}),
    (run_feasibility._fetch_pivot_organic_urls,
     {"organic_results": [{"link": "https://a.ca/p"}]}),
])
def test_feasibility_uses_retry(fetch, payload, monkeypatch, caplog, no_backoff):
    """A reset on the first attempt is retried, and the key never reaches the log."""
    monkeypatch.setenv("SERPAPI_KEY", KEY)
    calls = []

    def fake_get(url, **kwargs):
        calls.append(kwargs.get("params", {}).get("api_key"))
        if len(calls) == 1:
            raise requests.ConnectionError(
                f"Max retries exceeded with url: /search?api_key={KEY}&q=x")
        return _Resp(payload)
    monkeypatch.setattr(run_feasibility._requests, "get", fake_get)
    with caplog.at_level(logging.WARNING):
        result, ok = fetch("family therapy north vancouver", {})
    assert ok and len(calls) == 2
    assert result
    assert KEY not in caplog.text


def test_feasibility_gives_up_honestly(monkeypatch, no_backoff):
    monkeypatch.setenv("SERPAPI_KEY", KEY)

    def fake_get(url, **kwargs):
        raise requests.Timeout("slow")
    monkeypatch.setattr(run_feasibility._requests, "get", fake_get)
    assert run_feasibility._fetch_pivot_local_pack("x", {}) == ([], False)


def test_enricher_size_cap(monkeypatch):
    """A page over the cap is not read, and says so in its own state."""
    monkeypatch.setattr(http_retry, "PAGE_MAX_BYTES", 10)
    monkeypatch.setattr(url_enricher.requests, "head",
                        lambda *a, **k: _Resp(headers={"Content-Type": "text/html"}))
    big = _Resp(chunks=[b"x" * 8, b"x" * 8])
    monkeypatch.setattr(http_retry, "get_with_transient_retry", lambda *a, **k: big)
    result = url_enricher.UrlEnricher().fetch_url("https://a.ca/p")
    assert result["error"] == enrichment.TOO_LARGE
    assert result["retryable"] is False and big.closed
    assert enrichment.TOO_LARGE in enrichment.FAILED_FETCH_STATES
    assert "Not Read" in enrichment.status_text(enrichment.TOO_LARGE)


def test_enricher_reads_a_page_under_the_cap(monkeypatch):
    monkeypatch.setattr(http_retry, "PAGE_MAX_BYTES", 100)
    monkeypatch.setattr(url_enricher.requests, "head",
                        lambda *a, **k: _Resp(headers={"Content-Type": "text/html"}))
    monkeypatch.setattr(http_retry, "get_with_transient_retry",
                        lambda *a, **k: _Resp(chunks=[b"<p>", b"hi</p>"]))
    result = url_enricher.UrlEnricher().fetch_url("https://a.ca/p")
    assert result["content"] == b"<p>hi</p>" and "error" not in result


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://a.ca/x",
                                 "http://127.0.0.1/admin", "http://localhost/",
                                 "http://10.0.0.5/", "http:///nohost"])
def test_enricher_refuses_non_web_hosts(url, monkeypatch):
    calls = []

    def no_call(*a, **k):
        calls.append(a)
        return _Resp()
    monkeypatch.setattr(url_enricher.requests, "head", no_call)
    monkeypatch.setattr(http_retry, "get_with_transient_retry", no_call)
    result = url_enricher.UrlEnricher().fetch_url(url)
    assert calls == []
    assert result["retryable"] is False and result["error"]


def test_page_cap_is_configured():
    policy = http_retry.resolve_retry_policy({"enrichment": {"max_page_bytes": 1234}})
    assert policy["page_max_bytes"] == 1234
    assert http_retry.resolve_retry_policy({})["page_max_bytes"] > 1_000_000


def test_pipeline_step_timeout(monkeypatch, capsys):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
    monkeypatch.setattr(run_pipeline.subprocess, "run", fake_run)
    with pytest.raises(SystemExit) as exc:
        run_pipeline.run_command(["x"], "Step 9", timeout=5)
    assert exc.value.code == pipeline_status.EXIT_FAILED
    assert seen["timeout"] == 5
    assert "timed out after 5" in capsys.readouterr().out
    assert run_pipeline.step_timeout({"pipeline": {"step_timeout_seconds": 90}}) == 90
    assert run_pipeline.step_timeout({}) == run_pipeline.DEFAULT_STEP_TIMEOUT_SECONDS


# --- FN.12 -------------------------------------------------------------------

def test_zero_sentiment_budget_stated():
    import probe_ai_visibility as probe
    off = probe.sentiment_plan_note({"sentiment": {"enabled": False}}, 120, 120)
    assert "off" in off
    zero = probe.sentiment_plan_note({"sentiment": {"enabled": True}}, 120, 120)
    assert "budget is 0" in zero and "120" in zero
    some = probe.sentiment_plan_note({"sentiment": {"enabled": True}}, 150, 120)
    assert "30" in some


# --- FN.13 -------------------------------------------------------------------

def test_moz_cache_key_includes_scope():
    assert moz_client._cache_key("https://a.ca/p") == "a.ca/p"           # url scope: legacy key
    assert moz_client._cache_key("https://a.ca/p", "url") == "a.ca/p"
    assert moz_client._cache_key("https://a.ca/p", "domain") != "a.ca/p"
    assert (moz_client._cache_key("https://a.ca/p", "domain")
            != moz_client._cache_key("https://a.ca/p", "subdomain"))


# --- FN.14 -------------------------------------------------------------------

@pytest.mark.parametrize("module", ["probe_ai_visibility", "run_gsc_analysis"])
def test_env_quotes_stripped(module, tmp_path, monkeypatch):
    import importlib
    mod = importlib.import_module(module)
    env = tmp_path / ".env"
    env.write_text('FN14_A="quoted value"\nFN14_B=\'single\'\nexport FN14_C=plain\n')
    monkeypatch.delenv("FN14_A", raising=False)
    monkeypatch.delenv("FN14_B", raising=False)
    monkeypatch.delenv("FN14_C", raising=False)
    monkeypatch.setattr(mod, "__file__", str(tmp_path / "x.py"))
    mod._load_env()
    assert os.environ["FN14_A"] == "quoted value"
    assert os.environ["FN14_B"] == "single"
    assert os.environ["FN14_C"] == "plain"
    for k in ("FN14_A", "FN14_B", "FN14_C"):
        monkeypatch.delenv(k)


def test_env_does_not_override_the_environment(tmp_path, monkeypatch):
    import probe_ai_visibility as probe
    (tmp_path / ".env").write_text("FN14_D=from_file\n")
    monkeypatch.setenv("FN14_D", "from_env")
    monkeypatch.setattr(probe, "__file__", str(tmp_path / "x.py"))
    probe._load_env()
    assert os.environ["FN14_D"] == "from_env"


# --- FN.15 -------------------------------------------------------------------

def test_save_demand_logs_traceback():
    import inspect
    import run_gsc_analysis
    src = inspect.getsource(run_gsc_analysis)
    i = src.index('"gsc_demand persistence failed: %s"')
    assert "exc_info=True" in src[i:i + 80]


# --- Cold review of chunk 2 ----------------------------------------------------

class _BrokenBody(_Resp):
    def iter_content(self, chunk_size=1):
        yield b"<html>"
        raise requests.ConnectionError("Read timed out.")


def test_mid_body_network_error_is_retryable(monkeypatch):
    monkeypatch.setattr(url_enricher.requests, "head",
                        lambda *a, **k: _Resp(headers={"Content-Type": "text/html"}))
    body = _BrokenBody()
    monkeypatch.setattr(http_retry, "get_with_transient_retry", lambda *a, **k: body)
    result = url_enricher.UrlEnricher().fetch_url("https://a.ca/p")
    assert result["retryable"] is True and body.closed


def test_large_error_page_is_blocked_not_too_large(monkeypatch):
    monkeypatch.setattr(http_retry, "PAGE_MAX_BYTES", 10)
    monkeypatch.setattr(url_enricher.requests, "head",
                        lambda *a, **k: _Resp(headers={"Content-Type": "text/html"}))
    page = _Resp(status=403, chunks=[b"x" * 50])
    monkeypatch.setattr(http_retry, "get_with_transient_retry", lambda *a, **k: page)
    result = url_enricher.UrlEnricher().fetch_url("https://a.ca/p")
    assert result["status_code"] == 403 and "error" not in result and page.closed


def test_pivot_checks_use_the_serpapi_budget(monkeypatch):
    monkeypatch.setenv("SERPAPI_KEY", KEY)
    monkeypatch.setattr(http_retry, "SERPAPI_RETRY_ATTEMPTS", 4)
    monkeypatch.setattr(http_retry, "SERPAPI_RETRY_BACKOFF_SECONDS", 0)
    calls = []

    def fake_get(url, **kwargs):
        calls.append(1)
        raise requests.ConnectionError("reset")
    monkeypatch.setattr(run_feasibility._requests, "get", fake_get)
    run_feasibility._fetch_pivot_local_pack("x", {})
    assert len(calls) == 4
