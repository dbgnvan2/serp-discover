"""files.reports_dir: one folder for every run report (report_paths.py)."""
import os

import process_config
import report_paths

ROOT = report_paths.REPO_ROOT
DEFAULT = os.path.join(ROOT, "SERP Reports")


def test_default_resolves_against_the_repo_root_not_the_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert report_paths.resolve_reports_dir(None) == DEFAULT
    assert report_paths.resolve_reports_dir({"files": {}}) == DEFAULT


def test_configured_folder_is_used_and_bad_values_fall_back(tmp_path):
    assert report_paths.resolve_reports_dir({"files": {"reports_dir": " runs "}}) == os.path.join(ROOT, "runs")
    assert report_paths.resolve_reports_dir({"files": {"reports_dir": str(tmp_path)}}) == str(tmp_path)
    assert report_paths.resolve_reports_dir({"files": {"reports_dir": ""}}) == DEFAULT
    assert report_paths.resolve_reports_dir({"files": {"reports_dir": 5}}) == DEFAULT


def test_process_config_apply_sets_the_folder_and_none_resets_it():
    try:
        process_config.apply({"files": {"reports_dir": "elsewhere"}})
        assert report_paths.reports_dir() == os.path.join(ROOT, "elsewhere")
        process_config.apply(None)
        assert report_paths.reports_dir() == DEFAULT
    finally:
        process_config.apply(None)


def test_config_paths_round_trip_relative_to_the_repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    inside = os.path.join(DEFAULT, "market_analysis_x.json")
    assert report_paths.to_config(inside) == os.path.join("SERP Reports", "market_analysis_x.json")
    assert report_paths.from_config(report_paths.to_config(inside)) == inside
    outside = str(tmp_path / "a.json")
    assert report_paths.to_config(outside) == outside
    assert report_paths.from_config(None) is None


def test_report_path_creates_the_folder(tmp_path):
    folder = str(tmp_path / "SERP Reports")
    path = report_paths.report_path("x.md", folder)
    assert path == os.path.join(folder, "x.md")
    assert os.path.isdir(folder)
