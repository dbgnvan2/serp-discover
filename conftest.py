"""Test-session setup: no new files in output/, and no macOS chart backend.

Fail the test run if any test leaves a new file in the real output/ folder.

output/ holds the user's run results. A test that writes there mixes fixture
files into real results (ai_visibility_export_*.json did, every run, until
2026-12-13). Tests write to a temp directory instead.
"""
import os

# matplotlib's default macOS backend runs its own Cocoa event loop. A test
# that draws a chart with it (test_y4 draws visualize_volatility's) leaves it
# loaded, and a later Tk test then segfaults inside root.update(): crash
# reports show Tk's redraw calling back into Python with _macosx loaded.
# Tests only save charts, so use the windowless Agg backend. Set before any
# test module imports matplotlib.
os.environ["MPLBACKEND"] = "Agg"

import pytest  # noqa: E402

_OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")


def _listing() -> set[str]:
    try:
        return set(os.listdir(_OUTPUT_DIR))
    except FileNotFoundError:
        return set()


def pytest_sessionstart(session):
    session.config._output_before = _listing()


def pytest_sessionfinish(session, exitstatus):
    before = getattr(session.config, "_output_before", None)
    if before is None:
        return
    new = sorted(_listing() - before)
    if new:
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        message = ("Tests wrote into the real output/ folder (a pipeline run "
                   "at the same time would also cause this): " + ", ".join(new))
        if reporter:
            reporter.write_line(message, red=True)
        session.exitstatus = 1


@pytest.fixture(autouse=True)
def _av_export_into_tmp(tmp_path, monkeypatch):
    """probe_ai_visibility.main() always writes the serp-compete export to
    output/. Any test that runs main() gets it written to its own tmp_path;
    a test that passes its own directory is left as it is."""
    try:
        import probe_ai_visibility as pav
    except Exception:  # a module that cannot import is that test's failure
        return
    real_export = pav._safe_write_av_export

    def _export(db_path, out_dir, *rest, **kw):
        if out_dir == "output":
            out_dir = str(tmp_path)
        return real_export(db_path, out_dir, *rest, **kw)
    monkeypatch.setattr(pav, "_safe_write_av_export", _export)
