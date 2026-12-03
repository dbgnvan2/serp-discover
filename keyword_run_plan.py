"""keyword_run_plan.py — decide what a run will do to the keyword file, then do it.

No tkinter. The launcher makes a plan first (nothing is written), runs every
check that can still cancel the run, and applies the plan immediately before
the process starts. A cancelled run therefore changes no file.

Spec: docs/plan_checkpoint_resume_and_m3_2026-11-14.md (M1, M4, M5)
Tests: tests/test_keyword_run_plan.py
"""

import csv
import os
import re

from keyword_input import DEFAULT_HEADER_TOKENS

INPUT_CSV_ENV = "SERP_INPUT_CSV"


def keyword_slug(keyword):
    slug = keyword.strip().lower().replace(" ", "_")
    slug = re.sub(r"[^a-z0-9_]", "", slug)
    slug = re.sub(r"_+", "_", slug).strip("_")
    return slug or "custom"


def read_keywords(path, header_tokens=None):
    """The keywords in a keyword CSV: the first column, without a header row.

    The same reading the run makes (`keyword_input.load_keywords`). This used
    to take the whole line, so `couples counselling,,` was listed and merged
    with its commas while the run searched `couples counselling`.
    """
    if not os.path.exists(path):
        return []
    _header, rows, _blank = read_keyword_rows(path, header_tokens)
    return [r[0].strip() for r in rows if r and r[0].strip()]


def _merge(existing, new):
    seen = {value.lower() for value in existing}
    merged, added = list(existing), []
    for keyword in new:
        if keyword.lower() not in seen:
            seen.add(keyword.lower())
            merged.append(keyword)
            added.append(keyword)
    return merged, added


def plan_keyword_run(selected_path, new_keywords, folder):
    """What the run would use and write. Reads files; writes nothing.

    Returns a dict:
      keyword_file    path the run will read
      keywords        its contents once the plan is applied
      added_keywords  keywords the plan adds to an existing file
      write           whether applying the plan changes the file
      existing_count  set only when a new-keywords run would land on a file
                      that already exists with other contents; the caller must
                      ask before going on (M4). None otherwise.
    """
    if not selected_path and not new_keywords:
        raise ValueError("Please select an existing keyword file or enter new keywords.")

    if selected_path and not new_keywords:
        return {"keyword_file": selected_path, "keywords": read_keywords(selected_path),
                "added_keywords": [], "write": False, "existing_count": None}

    if selected_path:
        existing = read_keywords(selected_path)
        merged, added = _merge(existing, new_keywords)
        return {"keyword_file": selected_path, "keywords": merged, "added_keywords": added,
                "write": bool(added), "existing_count": None}

    path = os.path.join(folder, f"keywords_{keyword_slug(new_keywords[0])}.csv")
    if not os.path.exists(path):
        return {"keyword_file": path, "keywords": list(new_keywords), "added_keywords": [],
                "write": True, "existing_count": None}
    existing = read_keywords(path)
    merged, added = _merge(existing, new_keywords)
    if sorted(k.lower() for k in existing) == sorted({k.lower() for k in new_keywords}):
        return {"keyword_file": path, "keywords": existing, "added_keywords": [],
                "write": False, "existing_count": None}
    # Different contents: the run would use the file's keywords as well as the
    # new ones, so the caller asks first, even when nothing needs adding.
    return {"keyword_file": path, "keywords": merged, "added_keywords": added,
            "write": bool(added), "existing_count": len(existing)}


def apply_keyword_plan(plan):
    """Write the keyword file if the plan changes it. Returns True when written."""
    if not plan["write"]:
        return False
    path = plan["keyword_file"]
    if os.path.exists(path):
        # Append rows; the file's other columns and header stay as they were.
        header, rows, _blank = read_keyword_rows(path)
        edited = [(r[0], i) for i, r in enumerate(rows)]
        edited += [(k, None) for k in plan["added_keywords"]]
        write_keyword_rows(path, header, rebuild_keyword_rows(rows, edited, header))
    else:
        write_keyword_rows(path, None, [[k] for k in plan["keywords"]])
    return True


def read_keyword_rows(path, header_tokens=None):
    """A keyword CSV as rows, for the GUI keyword editor.

    Purpose: read every row with all its columns, so an edit can keep them.
    Spec:    gui_list_editing_spec_v1.md#GL.5
    Tests:   tests/test_gui_list_editing.py::test_gl5_keyword_rows_round_trip

    Returns `(header, rows, blank_lines)`. `header` is the first row when its
    first cell is a header token (the test `keyword_input.load_keywords`
    uses), else None. `rows` are lists of cells; the keyword is cell 0.
    Blank lines are not rows; `blank_lines` counts them so the caller can
    say they will be dropped on save.
    """
    tokens = tuple(t.lower() for t in (header_tokens or DEFAULT_HEADER_TOKENS))
    # utf-8-sig: an Excel "CSV UTF-8" export starts with a BOM, which pandas
    # strips; read as plain utf-8 the header cell would be "\ufeffkeyword",
    # fail the header test, and be edited as a keyword.
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        raw = list(csv.reader(f))
    rows = [r for r in raw if any(cell.strip() for cell in r)]
    blank_lines = len(raw) - len(rows)
    header = None
    if rows and rows[0][0].strip().lower() in tokens:
        header = rows.pop(0)
    return header, rows, blank_lines


def rebuild_keyword_rows(rows, edited, header=None):
    """The rows a keyword edit produces.

    Purpose: apply renames, removals, additions and reordering to keyword rows.
    Spec:    gui_list_editing_spec_v1.md#GL.6
    Tests:   tests/test_gui_list_editing.py::test_gl6_keyword_edit_keeps_columns

    `edited` is `[(keyword, source_index), ...]` in the new order, where
    `source_index` is the row in `rows` the keyword came from, or None for a
    new keyword. A kept or renamed keyword keeps its row's other cells; a new
    one gets empty cells up to the file's widest row; a row no entry points
    at is removed.
    """
    width = max([len(r) for r in rows] + [len(header or []), 1])
    out = []
    for keyword, source in edited:
        row = [keyword.strip()] + (list(rows[source][1:]) if source is not None else [])
        # Every row padded to the widest: pandas (header=None) takes the
        # column count from the first line and refuses the file when a later
        # line is wider, so moving a short row to the top broke every run.
        out.append(row + [""] * (width - len(row)))
    return out


def write_keyword_rows(path, header, rows):
    """Write keyword rows atomically: a failed write leaves the old file.

    Purpose: save the GUI keyword editor's result.
    Spec:    gui_list_editing_spec_v1.md#GL.7
    Tests:   tests/test_gui_list_editing.py::test_gl7_keyword_write_atomic
    """
    tmp = path + ".tmp"
    encoding = "utf-8"
    try:
        with open(path, "rb") as f:
            if f.read(3) == b"\xef\xbb\xbf":
                encoding = "utf-8-sig"      # keep the BOM the file had
    except OSError:
        pass
    try:
        with open(tmp, "w", encoding=encoding, newline="") as f:
            writer = csv.writer(f, lineterminator="\n")
            if header is not None:
                writer.writerow(header)
            writer.writerows(rows)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
