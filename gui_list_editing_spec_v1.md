# GUI list and keyword editing — spec and plan v1

Drafted 2026-12-03. Approved 2026-12-03.

## Problem

1. **Lists in `config.yml` are hard to edit.** The Configuration Manager's
   `config.yml` tab draws every list (for example `feasibility.neighborhoods`)
   as a three-line YAML text box. To reorder the neighbourhoods you have to
   retype `- ` lines in the right place, the box shows only three of seven
   entries, and a typo in the YAML is only caught on save.
2. **Keyword files cannot be edited in the GUI.** The main window can pick a
   keyword file or create one from a comma-separated list, and can append to
   an existing one. It cannot remove, fix or reorder a keyword. The
   individual-keywords file has two typos (`life transisitionn therapy`,
   `register clinical counsellor`) that can only be fixed in a text editor.

## Reading of the request

"The YAML list" is read as every list of plain text values that the
`config.yml` tab draws as its own field: 18 lists today, including
`feasibility.neighborhoods`, `known_brands`, `client.preferred_intents` and
`report_llm.model_exclude`. Not covered:

- `gsc.position_bands` (a list of pairs, not text) stays a YAML box.
- Lists nested two levels down (`moz.site_metrics.link_count_fields`) sit
  inside a section the tab already draws as one YAML box; they stay there.
- The editorial YAML files (`serp_vocab.yml` and the rest) keep their
  source editor. They nest freely, and their lists sit among comments that
  a form would lose.

## Design

### A. List editor for `config.yml` (ConfigSettingsTab)

One reusable widget, `ListEditor` (new, in `config_manager.py` beside the
other widgets):

- a list box showing one entry per line, tall enough for 8 rows, scrolling
  past that;
- an entry box with **Add** (appends), **Replace** (overwrites the selected
  entry), **Remove**, **Move up**, **Move down**;
- `get()` returns the list in its shown order; blank entries are refused
  with a message rather than saved;
- duplicates (case-insensitive) are refused with a message.

`ConfigSettingsTab._render_field` uses it for a list whose items are all
strings, including an empty list. `_render_yaml_value` uses it for a
top-level list of strings (`known_brands`). Saving goes through the
existing `save_yaml_preserving_comments`, so comments in `config.yml`
survive. The existing validators run unchanged.

### B. Keyword file editor (main window, `serp-me.py`)

An **Edit Keywords…** button beside the Keyword File box. It opens a window
for the selected file (disabled while `<New / none>` is selected or a run is
active):

- the same `ListEditor`, one keyword per row;
- **Save** writes the file; **Cancel** closes with an unsaved-changes prompt;
- extra columns are kept. Some files have more than one column
  (`keyword,intent,why_it_matters`, or `couples counselling,,`). The editor
  edits only the first column. A renamed keyword keeps its row's other
  cells; a new keyword gets empty cells; a removed keyword drops its row;
- a header row, if present, is kept as the first line and not shown as a
  keyword (same header test `keyword_input.load_keywords` uses);
- the write is atomic (temp file + `os.replace`), as `apply_keyword_plan`
  does today;
- after saving, the Keyword File list refreshes and keeps the selection.

The file reading and writing lives in `keyword_run_plan.py` (new functions
`read_keyword_rows` / `write_keyword_rows`), so it is tested without tkinter.

## Acceptance criteria

| ID | Criterion | Test |
|---|---|---|
| GL.1 | `ListEditor` adds, replaces, removes and moves entries; `get()` returns the shown order. | `tests/test_gui_list_editing.py::test_gl1_list_editor_operations` |
| GL.2 | `ListEditor` refuses a blank entry and a case-insensitive duplicate, and says why. | `…::test_gl2_list_editor_refuses_blank_and_duplicate` |
| GL.3 | The `config.yml` tab draws a list-of-strings field (including an empty one and top-level `known_brands`) with `ListEditor`; a list of non-strings (`gsc.position_bands`) stays a YAML box. | `…::test_gl3_config_tab_uses_list_editor` |
| GL.4 | Reordering `feasibility.neighborhoods` in the tab and saving writes the new order and keeps the file's comments. | `…::test_gl4_reorder_saves_and_keeps_comments` |
| GL.5 | `read_keyword_rows` / `write_keyword_rows` round-trip a file with a header, extra columns and blank cells unchanged. | `…::test_gl5_keyword_rows_round_trip` |
| GL.6 | Renaming, removing, adding and reordering keywords keeps each surviving row's other columns; a new row gets empty cells. | `…::test_gl6_keyword_edit_keeps_columns` |
| GL.7 | The keyword write is atomic: a failure mid-write leaves the original file. | `…::test_gl7_keyword_write_atomic` |
| GL.8 | **Edit Keywords…** is disabled for `<New / none>` and during a run; after Save the selection is kept. | `…::test_gl8_edit_button_state` (GUI test, runs in the venv) |
| GL.9 | `docs/USER_MANUAL.md` and `docs/gui_steps.md` describe both editors. | Read by hand |

## Implementation order

1. GL.5–7: row read/write in `keyword_run_plan.py`. Tests first.
2. GL.1–2: `ListEditor` widget.
3. GL.3–4: use it in the `config.yml` tab.
4. GL.8: Edit Keywords window in `serp-me.py`.
5. GL.9: docs. Full suite. Tier Full for step 1 (writes the input file every
   run reads), Light for the widget code; one cold learning-qa pass over
   step 1. Manual check: open the GUI, reorder the neighbourhoods, fix the two
   typos in the individual-keywords file.

## Data format change

None. Keyword CSVs keep their columns and header; `config.yml` keeps its
keys and comments.

## Risks

- `config.yml` is saved through the round-trip writer. A list the editor
  writes back is a plain block list; a list written in flow style
  (`[a, b]`) would come back in block style. No list in `config.yml` uses
  flow style today.
- A keyword file open in another program (Numbers, Excel) while it is saved
  here will be overwritten by whichever saves last.

## Adjacent issues found, not fixed

- `serp-me.py` `read_keyword_file` and `keyword_run_plan.read_keywords` read
  the whole line as the keyword, so `couples counselling,,` is shown and
  merged as `couples counselling,,`, while the run itself
  (`keyword_input.load_keywords`) reads only the first column. Two readers
  disagree. The new `read_keyword_rows` reads the first column; switching
  the two old readers to it would be a separate change.
- `serp-me.py` `read_keyword_file` and `keyword_run_plan.read_keywords` are
  two copies of the same reader.
