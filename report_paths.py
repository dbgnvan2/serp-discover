"""report_paths.py — the one folder every run report and handoff is written to.

Run outputs used to land in two places: the audit's files in `output/`, and the
brief, advisory, feasibility and GSC reports in the repo root beside the code.
`files.reports_dir` in config.yml names one folder for all of them (default
`SERP Reports`). A relative path is taken from the current directory, as
`output/` was, so the paths recorded in config.yml stay portable.

serp-compete reads the handoff and AI-visibility export from this folder
(`orchestrator.handoff_source_dir` there); change both when renaming it.
"""

import logging
import os

logger = logging.getLogger(__name__)

DEFAULT_REPORTS_DIR = "SERP Reports"
REPORTS_DIR_SOURCE = ("files", "reports_dir")

#: Rebound by `apply_reports_dir`; read through `reports_dir()`, never as a
#: default argument, which binds at import.
REPORTS_DIR = DEFAULT_REPORTS_DIR


def resolve_reports_dir(cfg: dict | None) -> str:
    """The folder *cfg* names, or the default when it names none or not a path."""
    section_name, key = REPORTS_DIR_SOURCE
    section = cfg.get(section_name) if isinstance(cfg, dict) else None
    value = section.get(key) if isinstance(section, dict) else None
    if value is None:
        return DEFAULT_REPORTS_DIR
    if not isinstance(value, str) or not value.strip():
        logger.warning("config.yml %s.%s is %r, which is not a path; using %r.",
                       section_name, key, value, DEFAULT_REPORTS_DIR)
        return DEFAULT_REPORTS_DIR
    return os.path.expanduser(value.strip())


def apply_reports_dir(cfg: dict | None) -> str:
    """Set this process's reports folder from *cfg* and return it."""
    global REPORTS_DIR
    REPORTS_DIR = resolve_reports_dir(cfg)
    return REPORTS_DIR


def reports_dir() -> str:
    """The folder this process writes reports to."""
    return REPORTS_DIR


def report_path(filename: str, directory: str | None = None) -> str:
    """*filename* inside the reports folder, creating the folder if needed."""
    folder = directory or REPORTS_DIR
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, filename)
