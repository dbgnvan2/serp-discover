"""Test-session setup: no new files in the reports folder, and no macOS chart backend.

Also: no test can reach a paid service, and each starts on SerpAPI.

Fail the test run if any test leaves a new file in the real reports folder
(`SERP Reports/`, `report_paths.DEFAULT_REPORTS_DIR`).

It holds the user's run results. A test that writes there mixes fixture
files into real results (ai_visibility_export_*.json did, every run, until
2026-12-13). Tests write to a temp directory instead.
"""
import os
import socket

# matplotlib's default macOS backend runs its own Cocoa event loop. A test
# that draws a chart with it (test_y4 draws visualize_volatility's) leaves it
# loaded, and a later Tk test then segfaults inside root.update(): crash
# reports show Tk's redraw calling back into Python with _macosx loaded.
# Tests only save charts, so use the windowless Agg backend. Set before any
# test module imports matplotlib.
os.environ["MPLBACKEND"] = "Agg"

import pytest  # noqa: E402

import report_paths  # noqa: E402
import serp_provider  # noqa: E402
import yaml  # noqa: E402

_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))


def _configured_reports_dir() -> str:
    """The folder config.yml names (`files.reports_dir`), so the guard
    watches the folder real runs write to, not only the default."""
    try:
        with open(os.path.join(_REPO_ROOT, "config.yml"), encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
    except (OSError, yaml.YAMLError):
        cfg = None
    return os.path.join(_REPO_ROOT, report_paths.resolve_reports_dir(cfg))


_OUTPUT_DIR = _configured_reports_dir()


def _listing() -> set[str]:
    try:
        return set(os.listdir(_OUTPUT_DIR))
    except FileNotFoundError:
        return set()


def pytest_sessionstart(session):
    session.config._output_before = _listing()


PAID_HOSTS = ("dataforseo.com", "serpapi.com", "moz.com", "anthropic.com",
              "openai.com", "perplexity.ai", "googleapis.com")
_real_getaddrinfo = socket.getaddrinfo


def _no_paid_hosts(host, *args, **kwargs):
    """Every external call in the suite is mocked. One that is not would spend
    money: changing the default provider sent a real search on 2026-12-26.
    Not an OSError, which the retry code would take for a network fault."""
    name = host.decode() if isinstance(host, bytes) else str(host or "")
    if any(name == paid or name.endswith("." + paid) for paid in PAID_HOSTS):
        raise RuntimeError(f"A test tried to reach {name}; mock the call.")
    return _real_getaddrinfo(host, *args, **kwargs)


# Set at import, so it also covers calls made while tests are collected.
socket.getaddrinfo = _no_paid_hosts


@pytest.fixture(autouse=True)
def _provider_not_from_config():
    """Importing `serp_audit` applies the owner's config.yml, so which provider
    a test exercised depended on a setting. Each starts on SerpAPI; a test of
    DataForSEO selects it."""
    before = serp_provider._provider, serp_provider._settings, serp_provider._timeout
    serp_provider.apply(None)
    yield
    serp_provider._provider, serp_provider._settings, serp_provider._timeout = before


def skip_ceiling_breach(skipped: int, ceiling: str | None) -> str | None:
    """The message when more tests skipped than ``SERP_MAX_SKIPPED`` allows.

    Spec: finish_spec_v1.md#FN.24. A test that starts skipping proves nothing
    while the run stays green, which is how ~60 tests went unrun for months.
    CI records the expected figure; unset means no ceiling (local runs).
    """
    if not ceiling:
        return None
    if skipped > int(ceiling):
        return (f"{skipped} tests skipped, above the recorded ceiling of "
                f"{ceiling} (SERP_MAX_SKIPPED). Find what stopped running, or "
                f"raise the figure in .github/workflows/tests.yml with the reason.")
    return None


def pytest_sessionfinish(session, exitstatus):
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        breach = skip_ceiling_breach(len(reporter.stats.get("skipped", [])),
                                     os.environ.get("SERP_MAX_SKIPPED"))
        if breach:
            reporter.write_line(breach, red=True)
            session.exitstatus = 1
    before = getattr(session.config, "_output_before", None)
    if before is None:
        return
    new = sorted(_listing() - before)
    if new:
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        message = ("Tests wrote into the real reports folder (a pipeline run "
                   "at the same time would also cause this): " + ", ".join(new))
        if reporter:
            reporter.write_line(message, red=True)
        session.exitstatus = 1


@pytest.fixture(autouse=True)
def _restore_reports_dir():
    """A test that runs a config loader (process_config.apply) rebinds
    report_paths.REPORTS_DIR; put it back so later tests write where the
    session guard above is watching."""
    saved = report_paths.REPORTS_DIR
    yield
    report_paths.REPORTS_DIR = saved


@pytest.fixture(autouse=True)
def _av_export_into_tmp(tmp_path, monkeypatch):
    """probe_ai_visibility.main() always writes the serp-compete export to
    the reports folder. Any test that runs main() gets it written to its own tmp_path;
    a test that passes its own directory is left as it is."""
    try:
        import probe_ai_visibility as pav
    except Exception:  # a module that cannot import is that test's failure
        return
    real_export = pav._safe_write_av_export

    def _export(db_path, out_dir, *rest, **kw):
        if out_dir == report_paths.reports_dir():
            out_dir = str(tmp_path)
        return real_export(db_path, out_dir, *rest, **kw)
    monkeypatch.setattr(pav, "_safe_write_av_export", _export)


@pytest.fixture(autouse=True)
def _no_dns_in_tests(monkeypatch):
    """The enricher resolves each page's host before fetching it. Tests stand
    a public address in for DNS so they never wait on a resolver; a test of
    the check itself patches `url_enricher.resolve_host` again."""
    try:
        import url_enricher
    except Exception:  # a module that cannot import is that test's failure
        return
    monkeypatch.setattr(url_enricher, "resolve_host",
                        lambda host: ["93.184.216.34"])
