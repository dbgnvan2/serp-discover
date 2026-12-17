"""The two review findings left open by the finish plan (TODO.md, 2026-12-16):
the override file read relative to the working directory, and the enricher's
host check missing numeric address forms, names and redirects."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import classifiers  # noqa: E402
import http_retry  # noqa: E402
import url_enricher  # noqa: E402


class _Resp:
    def __init__(self, status=200, headers=None, chunks=None):
        self.status_code = status
        self.headers = headers if headers is not None else {"Content-Type": "text/html"}
        self._chunks = chunks or [b"<html>ok</html>"]
        self.closed = False

    def iter_content(self, chunk_size=1):
        yield from self._chunks

    def close(self):
        self.closed = True


# --- overrides file -----------------------------------------------------------

def test_overrides_load_from_any_working_directory(tmp_path, monkeypatch):
    """Run from another directory, the repo's overrides still apply."""
    monkeypatch.chdir(tmp_path)
    ec = classifiers.EntityClassifier()
    assert ec.override_file == os.path.join(
        os.path.dirname(os.path.abspath(classifiers.__file__)), "domain_overrides.yml")
    assert os.path.exists(ec.override_file)


def test_missing_overrides_file_is_announced(tmp_path, capsys):
    classifiers.EntityClassifier(override_file=str(tmp_path / "absent.yml"))
    assert "not found" in capsys.readouterr().out


# --- address forms --------------------------------------------------------------

@pytest.mark.parametrize("host", ["2130706433", "0x7f000001", "127.1", "0177.0.0.1",
                                  "[::ffff:127.0.0.1]"])
def test_numeric_forms_of_a_private_address_are_refused(host):
    assert url_enricher.refusal_reason(f"http://{host}/admin")


def test_a_name_resolving_to_a_private_address_is_refused(monkeypatch):
    monkeypatch.setattr(url_enricher, "resolve_host", lambda h: ["93.184.216.34", "10.1.2.3"])
    assert "10.1.2.3" in url_enricher.refusal_reason("https://internal.example/")


def test_a_name_that_does_not_resolve_is_not_refused(monkeypatch):
    """The GET fails at the network layer and is filed retryable, as it should be."""
    monkeypatch.setattr(url_enricher, "resolve_host", lambda h: [])
    assert url_enricher.refusal_reason("https://gone.example/") is None


# --- redirects --------------------------------------------------------------------

def _route(monkeypatch, pages, head=None):
    """Serve *pages* (url -> response) to GET; record what was requested."""
    asked = []

    def get(api, url, headers, **kw):
        assert kw.get("allow_redirects") is False
        asked.append(url)
        return pages[url]
    monkeypatch.setattr(http_retry, "get_with_transient_retry", get)

    def head_call(url, **kw):
        assert kw.get("allow_redirects") is False
        return (head or {}).get(url, _Resp())
    monkeypatch.setattr(url_enricher.requests, "head", head_call)
    return asked


def test_a_redirect_to_a_private_address_is_not_followed(monkeypatch):
    asked = _route(monkeypatch, {
        "https://a.ca/p": _Resp(302, {"Location": "http://127.0.0.1/admin"})})
    result = url_enricher.UrlEnricher().fetch_url("https://a.ca/p")
    assert asked == ["https://a.ca/p"]
    assert result["retryable"] is False and "127.0.0.1" in result["error"]


def test_a_head_redirect_to_a_private_address_stops_the_fetch(monkeypatch):
    asked = _route(monkeypatch, {}, head={
        "https://a.ca/p": _Resp(301, {"Location": "http://10.0.0.5/"})})
    result = url_enricher.UrlEnricher().fetch_url("https://a.ca/p")
    assert asked == [] and "10.0.0.5" in result["error"]


def test_a_public_redirect_is_followed_and_read(monkeypatch):
    first = _Resp(301, {"Location": "/moved"})
    asked = _route(monkeypatch, {
        "https://a.ca/p": first,
        "https://a.ca/moved": _Resp(chunks=[b"<p>here</p>"])})
    result = url_enricher.UrlEnricher().fetch_url("https://a.ca/p")
    assert asked == ["https://a.ca/p", "https://a.ca/moved"]
    assert result["content"] == b"<p>here</p>" and first.closed


def test_a_redirect_loop_is_a_permanent_failure(monkeypatch):
    _route(monkeypatch, {"https://a.ca/p": _Resp(302, {"Location": "https://a.ca/p"})})
    result = url_enricher.UrlEnricher().fetch_url("https://a.ca/p")
    assert result["retryable"] is False and "redirects" in result["error"]


def test_a_cookie_set_on_a_redirect_is_sent_on_the_next_hop(monkeypatch):
    """A consent redirect to the same URL reads once the cookie is carried."""
    import requests
    gate = _Resp(302, {"Location": "https://a.ca/p"})
    gate.cookies = requests.cookies.cookiejar_from_dict({"consent": "yes"})
    seen = []

    def get(api, url, headers, **kw):
        jar = kw.get("cookies")
        has = jar is not None and jar.get("consent") == "yes"
        seen.append(has)
        return _Resp(chunks=[b"<p>in</p>"]) if has else gate
    monkeypatch.setattr(http_retry, "get_with_transient_retry", get)
    monkeypatch.setattr(url_enricher.requests, "head", lambda url, **kw: _Resp())
    result = url_enricher.UrlEnricher().fetch_url("https://a.ca/p")
    assert seen == [False, True] and result["content"] == b"<p>in</p>"


def test_writers_and_readers_share_the_repo_overrides_path(tmp_path, monkeypatch):
    """Approvals written from another directory land in the file the pipeline reads."""
    import apply_domain_override_candidates as apply_mod
    import generate_domain_override_candidates as gen_mod
    written = []
    monkeypatch.setattr(apply_mod, "save_yaml_preserving_comments",
                        lambda path, data: written.append(path))
    monkeypatch.chdir(tmp_path)
    apply_mod.write_overrides("domain_overrides.yml", {})
    repo_file = classifiers.resolve_overrides_path()
    assert written == [repo_file]
    assert gen_mod.load_overrides("domain_overrides.yml") == \
        gen_mod.load_overrides(repo_file)
