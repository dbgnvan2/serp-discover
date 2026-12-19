"""files.reports_dir: one folder for every run report (report_paths.py)."""
import os

import process_config
import report_paths


def test_default_when_config_names_none():
    assert report_paths.resolve_reports_dir(None) == "SERP Reports"
    assert report_paths.resolve_reports_dir({"files": {}}) == "SERP Reports"


def test_configured_folder_is_used_and_bad_values_fall_back():
    assert report_paths.resolve_reports_dir({"files": {"reports_dir": " runs "}}) == "runs"
    assert report_paths.resolve_reports_dir({"files": {"reports_dir": ""}}) == "SERP Reports"
    assert report_paths.resolve_reports_dir({"files": {"reports_dir": 5}}) == "SERP Reports"


def test_process_config_apply_sets_the_folder_and_none_resets_it():
    try:
        process_config.apply({"files": {"reports_dir": "elsewhere"}})
        assert report_paths.reports_dir() == "elsewhere"
        process_config.apply(None)
        assert report_paths.reports_dir() == "SERP Reports"
    finally:
        process_config.apply(None)


def test_report_path_creates_the_folder(tmp_path):
    folder = str(tmp_path / "SERP Reports")
    path = report_paths.report_path("x.md", folder)
    assert path == os.path.join(folder, "x.md")
    assert os.path.isdir(folder)
