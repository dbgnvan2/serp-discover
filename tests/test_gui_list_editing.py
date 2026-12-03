"""Tests for gui_list_editing_spec_v1.md (GL.1-GL.8)."""
import importlib.util
import os
import shutil

import pytest
import yaml

import config_manager
import config_tab_models as ctm
import keyword_run_plan as krp
import run_control as rc
from tk_probe import tkinter_usable

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
needs_tk = pytest.mark.skipif(not tkinter_usable(), reason="no usable Tk display")


# --- keyword rows: no tkinter --------------------------------------------------

def test_gl5_keyword_rows_round_trip(tmp_path):
    for text in ("keyword,intent,why_it_matters\nalpha,info,\"a, b\"\nbeta,,\n",
                 "couples counselling,,\ncouples therapy,,\n",
                 "one\ntwo\n"):
        path = tmp_path / "keywords_x.csv"
        path.write_text(text)
        header, rows, blanks = krp.read_keyword_rows(str(path))
        krp.write_keyword_rows(str(path), header, rows)
        assert path.read_text() == text and blanks == 0
    header, rows, _ = krp.read_keyword_rows(str(tmp_path / "keywords_x.csv"))
    assert header is None and [r[0] for r in rows] == ["one", "two"]


def test_gl5_blank_lines_are_counted(tmp_path):
    path = tmp_path / "k.csv"
    path.write_text("Keyword\nalpha\n\nbeta\n,,\n")
    header, rows, blanks = krp.read_keyword_rows(str(path))
    assert header == ["Keyword"] and [r[0] for r in rows] == ["alpha", "beta"]
    assert blanks == 2


def test_gl6_keyword_edit_keeps_columns():
    rows = [["alpha", "info", "why a"], ["beta", "local", "why b"], ["gamma", "", ""]]
    edited = [("beta", 1), ("alpha fixed", 0), ("delta", None)]   # gamma removed
    assert krp.rebuild_keyword_rows(rows, edited) == [
        ["beta", "local", "why b"], ["alpha fixed", "info", "why a"], ["delta", "", ""]]
    assert krp.rebuild_keyword_rows([["a"]], [("b", None)]) == [["b"]]


def test_gl7_keyword_write_atomic(tmp_path, monkeypatch):
    path = tmp_path / "k.csv"
    path.write_text("alpha\nbeta\n")

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(krp.os, "replace", boom)
    with pytest.raises(OSError):
        krp.write_keyword_rows(str(path), None, [["gamma"]])
    assert path.read_text() == "alpha\nbeta\n"
    assert not list(tmp_path.glob("*.tmp"))


# --- ListEditor and the config.yml tab -------------------------------------------

@pytest.fixture
def root():
    import tkinter as tk
    r = tk.Tk()
    r.withdraw()
    try:
        yield r
    finally:
        r.destroy()


def _select(editor, index):
    editor.listbox.selection_clear(0, "end")
    editor.listbox.selection_set(index)


@needs_tk
def test_gl1_list_editor_operations(root):
    editor = config_manager.ListEditor(root, ["a", "b", "c"], [0, 1, 2])
    editor.entry_var.set("d")
    assert editor.add() is None
    _select(editor, 0)
    editor.entry_var.set("A2")
    assert editor.replace() is None
    _select(editor, 2)
    assert editor.remove() is None                   # c gone
    _select(editor, 2)                               # d
    assert editor.move(-1) is None
    assert editor.get() == ["A2", "d", "b"]
    assert editor.get_entries() == [("A2", 0), ("d", None), ("b", 1)]
    _select(editor, 0)
    assert editor.move(-1) is None and editor.get()[0] == "A2"   # top stays put


@needs_tk
def test_gl2_list_editor_refuses_blank_and_duplicate(root):
    editor = config_manager.ListEditor(root, ["Lonsdale"])
    editor.entry_var.set("   ")
    assert "blank" in editor.add()
    editor.entry_var.set("lonsdale")
    assert "already" in editor.add()
    assert "Select" in editor.remove()
    _select(editor, 0)
    editor.entry_var.set("LONSDALE")                  # replacing itself is allowed
    assert editor.replace() is None
    assert editor.get() == ["LONSDALE"]


@pytest.fixture
def settings_tab(root, tmp_path, monkeypatch):
    shutil.copy(os.path.join(REPO, "config.yml"), tmp_path / "config.yml")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ctm, "EDITORIAL_DIR", str(tmp_path))
    for fn in ("showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(config_manager.messagebox, fn, lambda *a, **k: None)
    tab = config_manager.ConfigSettingsTab(root)
    assert os.path.realpath(tab.file_path).startswith(os.path.realpath(str(tmp_path)))
    return tab


@needs_tk
def test_gl3_config_tab_uses_list_editor(settings_tab):
    widgets = settings_tab.section_widgets
    assert widgets["client"]["preferred_intents"][1] == "strlist"
    assert "neighborhoods" not in widgets["feasibility"]       # own page
    assert widgets["known_brands"][ctm.SECTION_VALUE][1] == "strlist"
    assert widgets["audit_targets"]["omit_from_audit"][1] == "strlist"   # empty list
    assert widgets["gsc"]["position_bands"][1] == "list"                 # pairs stay YAML
    assert not settings_tab.has_unsaved_changes()


@needs_tk
def test_gl4_reorder_saves_and_keeps_comments(settings_tab, tmp_path):
    page = config_manager.NeighbourhoodsPage(settings_tab.master, settings_tab)
    editor = page.editor
    assert settings_tab.section_widgets["feasibility"]["neighborhoods"][0] is editor
    before = editor.get()
    _select(editor, len(before) - 1)
    editor.move(-1)
    assert settings_tab.has_unsaved_changes()
    ok, saved, problems = ctm.save_changed_tabs([settings_tab])
    assert (ok, saved, problems) == (True, ["config.yml"], [])
    text = (tmp_path / "config.yml").read_text()
    expected = before[:-2] + [before[-1], before[-2]]
    assert yaml.safe_load(text)["feasibility"]["neighborhoods"] == expected
    original = open(os.path.join(REPO, "config.yml")).read()
    comments = [ln.strip() for ln in original.splitlines() if ln.strip().startswith("#")]
    assert all(c in text for c in comments)


# --- Edit Keywords in the launcher ---------------------------------------------

@needs_tk
def test_gl8_edit_button_state(root, tmp_path, monkeypatch):
    (tmp_path / "keywords_topic.csv").write_text("alpha,info\nbeta,local\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rc, "running_pipeline_processes", lambda *a, **k: [])
    spec = importlib.util.spec_from_file_location("serp_me", os.path.join(REPO, "serp-me.py"))
    serp_me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(serp_me)
    monkeypatch.setattr(serp_me, "get_report_model_options", lambda settings, **k: [])
    app = serp_me.SerpLauncherApp(root)
    state = lambda: str(app.edit_keywords_btn.cget("state"))

    app.keyword_file_var.set("<New / none>")
    app._refresh_edit_keywords_button()
    assert state() == "disabled"

    [display] = [d for d, p in app.keyword_file_options.items() if p]
    app.keyword_file_var.set(display)
    app._refresh_edit_keywords_button()
    assert state() == "normal"

    assert app.run_control.begin()
    app._refresh_run_buttons()
    assert state() == "disabled"
    app.run_control.finish()
    app._refresh_run_buttons()

    app.open_keyword_editor()
    window = app.keyword_editor_window
    editor = window.keyword_editor
    editor.entry_var.set("gamma")
    editor.add()
    window.save()
    assert (tmp_path / "keywords_topic.csv").read_text() == "alpha,info\nbeta,local\ngamma,\n"
    assert app.keyword_file_var.get().startswith("keywords_topic.csv (3 keywords)")
    assert state() == "normal"


# --- cold-review fixes (no tkinter) ----------------------------------------------

def test_review_short_row_moved_to_top_still_loads(tmp_path):
    """A one-column row (as apply_keyword_plan appends) moved first broke pandas."""
    import keyword_input
    path = tmp_path / "k.csv"
    path.write_text("a,,\nb,,\nc\n")
    header, rows, _ = krp.read_keyword_rows(str(path))
    edited = [("c", 2), ("a", 0), ("b", 1)]
    krp.write_keyword_rows(str(path), header, krp.rebuild_keyword_rows(rows, edited, header))
    assert keyword_input.load_keywords(str(path)) == ["c", "a", "b"]


def test_review_bom_header_is_kept_as_header(tmp_path):
    path = tmp_path / "k.csv"
    path.write_bytes(b"\xef\xbb\xbfkeyword\nx\ny\n")
    header, rows, _ = krp.read_keyword_rows(str(path))
    assert header == ["keyword"] and [r[0] for r in rows] == ["x", "y"]
    krp.write_keyword_rows(str(path), header, rows)
    assert path.read_bytes() == b"\xef\xbb\xbfkeyword\nx\ny\n"


def test_review_save_refuses_during_run_or_after_file_changed():
    """Source check: the window, not only its button, guards the write."""
    src = open(os.path.join(REPO, "serp-me.py"), encoding="utf-8").read()
    save = src[src.index("        def save():"):src.index("        def cancel():")]
    assert "self.run_control.running or self._external_runs()" in save
    assert "changed = f.read() != read_bytes" in save
    assert "open_window.winfo_exists()" in src
    assert "and not self.external_runs" in src


# --- 2026-12-03 follow-ups ------------------------------------------------------

def test_read_keywords_takes_the_first_column(tmp_path):
    path = tmp_path / "k.csv"
    path.write_text("keyword,intent,why\ncouples counselling,,\ncouples therapy,local,x\n")
    assert krp.read_keywords(str(path)) == ["couples counselling", "couples therapy"]


def test_adding_keywords_before_a_run_keeps_other_columns(tmp_path):
    path = tmp_path / "keywords_topic.csv"
    path.write_text("keyword,intent\nalpha,info\n")
    plan = krp.plan_keyword_run(str(path), ["beta", "alpha"], str(tmp_path))
    assert plan["added_keywords"] == ["beta"]
    assert krp.apply_keyword_plan(plan) is True
    assert path.read_text() == "keyword,intent\nalpha,info\nbeta,\n"


def test_launcher_has_one_keyword_reader():
    src = open(os.path.join(REPO, "serp-me.py"), encoding="utf-8").read()
    reader = src[src.index("    def read_keyword_file(self, path):"):]
    reader = reader[:reader.index("\n    def ")]
    assert "keyword_run_plan.read_keywords(" in reader and "open(" not in reader


def test_edit_configuration_is_not_in_the_checkbox_row():
    """The mode checkboxes filled the row and pushed the button out of sight."""
    src = open(os.path.join(REPO, "serp-me.py"), encoding="utf-8").read()
    assert 'ttk.Button(action_frame, text="Edit Configuration"' in src
    assert 'btn_frame, text="Edit Configuration"' not in src


@needs_tk
def test_button_rows_fit_the_default_window(root, tmp_path, monkeypatch):
    """Every launcher button is visible at the default 800-pixel width."""
    from tkinter import ttk
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(rc, "running_pipeline_processes", lambda *a, **k: [])
    spec = importlib.util.spec_from_file_location("serp_me", os.path.join(REPO, "serp-me.py"))
    serp_me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(serp_me)
    monkeypatch.setattr(serp_me, "get_report_model_options", lambda settings, **k: [])
    serp_me.SerpLauncherApp(root)
    root.update_idletasks()
    for frame in root.winfo_children():
        if isinstance(frame, ttk.Frame) and any(
                isinstance(c, ttk.Button) for c in frame.winfo_children()):
            assert frame.winfo_reqwidth() <= 800 - 40, [
                c.cget("text") for c in frame.winfo_children() if hasattr(c, "cget")]


# --- the config editor could not be found (2026-12-03) --------------------------

def test_settings_page_is_first_and_named():
    src = open(os.path.join(REPO, "config_manager.py"), encoding="utf-8").read()
    window = src[src.index("class ConfigManagerWindow:"):]
    assert window.index("ConfigSettingsTab(container)") < window.index("ClientProfileTab(container)")
    assert "ttk.Notebook" not in window              # no tab strip to overflow
    assert config_manager.PAGE_TITLES["config.yml"] == "Settings"
    assert 'footer_frame.pack(side="bottom"' in window


@needs_tk
def test_neighbourhoods_reachable_from_the_window(root, tmp_path, monkeypatch):
    for name in ("config.yml", "client_profiles.yml", "domain_overrides.yml",
                 "classification_rules.json", "intent_mapping.yml", "strategic_patterns.yml",
                 "brief_pattern_routing.yml", "intent_classifier_triggers.yml",
                 "url_pattern_rules.yml") + tuple(f for f, *_ in ctm.EDITORIAL_SOURCE_FILES):
        shutil.copy(os.path.join(REPO, name), tmp_path / name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ctm, "EDITORIAL_DIR", str(tmp_path))
    win = config_manager.ConfigManagerWindow(root)
    try:
        assert win.page_titles[0] == "Settings (config.yml)"
        assert win.page_list.get(0) == "Settings (config.yml)"
        assert win.page_titles[1] == "Neighbourhoods (config.yml)"
        assert len(win.page_titles) == len(win.pages) == len(win.tabs) + 1
        settings = win.tabs[0]
        assert settings.section_widgets["feasibility"]["neighborhoods"][1] == "strlist"
        win.window.geometry("1000x700")
        win.window.update_idletasks()
        settings.show_section("feasibility")
        assert settings._canvas.yview()[0] > 0
        win.show_page(3)
        assert win.page_list.curselection() == (3,)
    finally:
        win.window.destroy()


@needs_tk
def test_neighbourhoods_page(settings_tab, tmp_path):
    """Own page, saved by the Settings tab; Discard puts the file's order back."""
    page = config_manager.NeighbourhoodsPage(settings_tab.master, settings_tab)
    before = page.editor.get()
    _select(page.editor, 1)
    page.editor.move(-1)
    assert settings_tab.has_unsaved_changes()
    settings_tab.revert_to_disk()
    assert page.editor.get() == before
    assert settings_tab.section_widgets["feasibility"]["neighborhoods"][0] is page.editor
    assert not settings_tab.has_unsaved_changes()


def test_neighbourhoods_page_is_listed_second():
    src = open(os.path.join(REPO, "config_manager.py"), encoding="utf-8").read()
    assert "self.pages = [self.tabs[0], neighbourhoods] + self.tabs[1:]" in src
    assert config_manager.SEPARATE_PAGE_FIELDS[("feasibility", "neighborhoods")] == "Neighbourhoods"
