"""report_paths.py — the one folder every run report and handoff is written to.

Run outputs used to land in two places: the audit's files in `output/`, and the
brief, advisory, feasibility and GSC reports in the repo root beside the code.
`files.reports_dir` in config.yml names one folder for all of them (default
`SERP Reports`). A relative path resolves against the repo root, like
`database.path`, so a tool started from another directory still writes where
serp-compete looks. Paths recorded in config.yml are stored relative to the
repo root (`to_config`) and read back with `from_config`, so the file stays
the same on every machine.

serp-compete reads this key from config.yml (its `config_io.discover_reports_dir`)
and takes the handoff and AI-visibility export from the same folder.
"""

import logging
import os

logger = logging.getLogger(__name__)

DEFAULT_REPORTS_DIR = "SERP Reports"
REPORTS_DIR_SOURCE = ("files", "reports_dir")
#: Where config.yml lives; a relative folder or recorded path resolves here.
REPO_ROOT = os.path.dirname(os.path.abspath(__file__))


def from_config(path):
    """A path read from config.yml, made absolute against the repo root."""
    if not path:
        return path
    path = os.path.expanduser(path)
    return path if os.path.isabs(path) else os.path.normpath(os.path.join(REPO_ROOT, path))


def to_config(path: str) -> str:
    """*path* as config.yml records it: relative to the repo root when inside it."""
    absolute = os.path.abspath(path)
    try:
        relative = os.path.relpath(absolute, REPO_ROOT)
    except ValueError:  # another drive (Windows)
        return absolute
    return absolute if relative.startswith(os.pardir) else relative


def resolve_reports_dir(cfg: dict | None) -> str:
    """The absolute folder *cfg* names, or the default when it names none or not a path."""
    section_name, key = REPORTS_DIR_SOURCE
    section = cfg.get(section_name) if isinstance(cfg, dict) else None
    value = section.get(key) if isinstance(section, dict) else None
    if value is None:
        value = DEFAULT_REPORTS_DIR
    elif not isinstance(value, str) or not value.strip():
        logger.warning("config.yml %s.%s is %r, which is not a path; using %r.",
                       section_name, key, value, DEFAULT_REPORTS_DIR)
        value = DEFAULT_REPORTS_DIR
    return from_config(value.strip())


#: Rebound by `apply_reports_dir`; read through `reports_dir()`, never as a
#: default argument, which binds at import.
REPORTS_DIR = resolve_reports_dir(None)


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
