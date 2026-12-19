"""finish_spec_v1.md chunk 1: results that were wrong or silently lost."""
import inspect
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import brief_data_extraction
import pipeline_status
import query_variants
import refresh_analysis_outputs
import serp_audit
import feasibility
import intent_verdict

KW = "family of origin work"


def _run_data():
    return {
        "overview": [{"Source_Keyword": KW, "Run_ID": "r1",
                      "Created_At": "2026-12-16", "Query_Label": "A"}],
        "organic_results": [{"Source_Keyword": KW, "Query_Label": "A", "Rank": 1,
                             "Link": "https://psychologytoday.com/x",
                             "Source": "Psychology Today",
                             "Entity_Type": "directory"}],
        "analysed_keywords": [KW],
    }


# --- FN.1 (review 2026-11-14 M11) -------------------------------------------

def test_content_priorities_in_analysis_json():
    """The audit JSON carries `strategic_flags.content_priorities`.

    Three readers (A.1/A.2 priority selection, the GUI, situational probe
    order) read it from the analysis JSON, and no run ever wrote it there, so
    the "priority" options silently fell back to "all keywords".
    """
    data = _run_data()
    failed = brief_data_extraction.attach_derived_blocks(data, {})
    assert failed == []
    priorities = data["strategic_flags"]["content_priorities"]
    assert [p["keyword"] for p in priorities] == [KW]
    json.dumps(data)  # the block must survive the JSON write


def test_priority_readers_see_the_written_block(tmp_path):
    data = _run_data()
    brief_data_extraction.attach_derived_blocks(data, {})
    action = data["strategic_flags"]["content_priorities"][0]["action"]
    path = tmp_path / "market_analysis_t.json"
    path.write_text(json.dumps(data))

    order = query_variants.situational_keyword_order(["other", KW], "priority", str(path))
    assert order == [KW, "other"]
    picked = serp_audit.load_priority_keywords_from_analysis(str(path))
    assert picked == ({KW} if action in serp_audit.get_effective_ai_priority_actions()
                      else set())


def test_audit_and_refresh_both_attach_the_blocks():
    """One builder for both writers, so a refresh cannot leave stale flags."""
    assert "attach_derived_blocks(" in inspect.getsource(serp_audit)
    data = _run_data()
    data["strategic_flags"] = {"stale": True}
    refresh_analysis_outputs.rebuild_keyword_profiles(data, {})
    assert "content_priorities" in data["strategic_flags"]


# --- FN.7 ---------------------------------------------------------------------

def test_failed_derived_block_is_reported(monkeypatch):
    def boom(*a, **k):
        raise ValueError("bad profile")
    monkeypatch.setattr(brief_data_extraction, "extract_analysis_data_from_json", boom)
    data = _run_data()
    failed = brief_data_extraction.attach_derived_blocks(data, {})
    assert failed == ["keyword_profiles", "strategic_flags"]
    assert "keyword_profiles" not in data and "strategic_flags" not in data


def test_profile_build_failure_exits_nonzero(tmp_path):
    """Every output written but `keyword_profiles` missing is a partial run.

    It used to exit 0: the report and brief then ran on a JSON without the
    profiles and the run was stamped as a rank-delta baseline.
    """
    config = tmp_path / "config.yml"
    config.write_text("files: {}\n")
    written = {"json": True, "xlsx": True, "md": True, "handoff": True}
    paths = {}
    for name in written:
        p = tmp_path / f"run.{name}"
        p.write_text("x")
        paths[name] = str(p)
    code = pipeline_status.finish_run(written, paths, str(config),
                                      missing_blocks=["keyword_profiles"])
    assert code == pipeline_status.EXIT_PARTIAL
    assert pipeline_status.finish_run(written, paths, str(config)) == pipeline_status.EXIT_OK


# --- FN.2 (review 2026-11-14 M6) --------------------------------------------

import brief_validation  # noqa: E402


def _profiles():
    return {"keyword_profiles": {
        "couples counselling": {"serp_intent": {"primary_intent": "local",
                                                "confidence": "high", "is_mixed": False}},
        "family therapy": {"serp_intent": {"primary_intent": "local",
                                           "confidence": "high", "is_mixed": False}}}}


def test_missing_keyword_section_is_reported():
    report = ("**couples counselling (Local)**\nA local SERP.\n\n"
              "Family therapy is primarily informational.\n")
    issues = brief_validation.validate_llm_report(report, _profiles())
    missing = [i for i in issues if "no keyword block" in i]
    assert len(missing) == 1
    assert "1 of 2 keywords" in missing[0] and "family therapy" in missing[0]
    # It blocks and gets the one corrective retry; it is not a hard failure.
    blocking, notes = brief_validation.partition_validation_issues(missing)
    assert blocking == missing
    assert not brief_validation.has_hard_validation_failures(missing)


def test_every_section_present_adds_no_issue():
    report = ("**couples counselling (Local)**\nA local SERP.\n\n"
              "**family therapy (Local)**\nAlso local.\n")
    issues = brief_validation.validate_llm_report(report, _profiles())
    assert not [i for i in issues if "no keyword block" in i]


# --- FN.3 (review 2026-11-14 M12) -------------------------------------------

import importlib.util  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_domain_review_uses_selected_topic(tmp_path, monkeypatch):
    """With two topics on disk, the review acts on the selected one.

    config.yml records the last run (topic `other`); the window has `couples`
    selected. No Tk window is created: the object is built without __init__.
    """
    monkeypatch.syspath_prepend(REPO)
    spec = importlib.util.spec_from_file_location("serp_me", os.path.join(REPO, "serp-me.py"))
    serp_me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(serp_me)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(serp_me.report_paths, "REPO_ROOT", str(tmp_path))
    (tmp_path / "SERP Reports").mkdir()
    (tmp_path / "config.yml").write_text(
        "files:\n  output_json: SERP Reports/market_analysis_other_20261201_0900.json\n"
        "  output_xlsx: SERP Reports/market_analysis_other_20261201_0900.xlsx\n")
    for name in ("market_analysis_other_20261201_0900.json",
                 "market_analysis_couples_20261130_0900.json",
                 "market_analysis_couples_20261130_0900.xlsx"):
        (tmp_path / "SERP Reports" / name).write_text("{}")
    (tmp_path / "keywords_couples.csv").write_text("couples counselling\n")
    monkeypatch.setattr(serp_me, "load_config_paths",
                        lambda: {"json": "SERP Reports/market_analysis_other_20261201_0900.json",
                                 "xlsx": "SERP Reports/market_analysis_other_20261201_0900.xlsx",
                                 "overrides": "domain_overrides.yml",
                                 "candidates_report": "domain_override_candidates.md"})

    app = object.__new__(serp_me.SerpLauncherApp)
    app._selected_keyword_path = lambda: str(tmp_path / "keywords_couples.csv")
    app.load_config = lambda: {}
    paths = app._selected_analysis_paths()
    assert os.path.basename(paths["json"]) == "market_analysis_couples_20261130_0900.json"
    assert os.path.basename(paths["xlsx"]) == "market_analysis_couples_20261130_0900.xlsx"
    assert paths["overrides"] == "domain_overrides.yml"
    assert app.domain_review_paths is paths

    app._selected_keyword_path = lambda: None
    import pytest
    with pytest.raises(ValueError):
        app._selected_analysis_paths()


# --- FN.4 probe half --------------------------------------------------------

import probe_ai_visibility as pav  # noqa: E402


class _Probe:
    def __init__(self, fail=False):
        self.fail = fail

    def ask(self, q):
        if self.fail:
            raise KeyboardInterrupt  # a stop mid-engine: not caught per call
        return {"answer_text": "An answer.", "source_urls": [], "model_id": "m"}


def test_probe_saves_per_engine():
    """The first engine's rows are handed over before the second engine runs."""
    saved = []
    probes = {"gemini": _Probe(), "claude": _Probe(fail=True)}
    import pytest
    with pytest.raises(KeyboardInterrupt):
        pav.run_engine_probes(
            probes, [{"query": "q1"}, {"query": "q2"}], "", [], "", [], "ts",
            on_engine_done=lambda engine, rows: saved.append((engine, len(rows))))
    assert saved == [("gemini", 2)]


# --- FN.5 --------------------------------------------------------------------

def test_overview_unmeasured_intent_is_blank():
    assert intent_verdict.intent_cell(None) == ""
    assert intent_verdict.intent_cell("local") == "local"


# --- FN.6 --------------------------------------------------------------------

import brief_rendering  # noqa: E402
import moz_keywords  # noqa: E402
from moz_jsonrpc import MozRpcError  # noqa: E402


def test_moz_quota_spent_is_not_not_fetched(monkeypatch, tmp_path):
    """A 403 reads "quota spent"; a failed fetch reads "error"; only "off" is not_fetched."""
    def refuse(method, data):
        raise MozRpcError("insufficient-quota", status=403)
    monkeypatch.setattr(moz_keywords, "moz_call", refuse)
    client = object.__new__(moz_keywords.MozKeywordClient)
    client._engine, client._locale, client._device = "google", "en-CA", "desktop"
    block = client._fetch_one("couples counselling")
    assert block["status"] == moz_keywords.STATUS_SKIPPED_QUOTA
    assert "quota is spent" in block["reason"]

    def broken(config):
        raise RuntimeError("no token")
    monkeypatch.setattr(moz_keywords.MozKeywordClient, "from_config", broken)
    data = _run_data()
    out = brief_rendering._fetch_moz_keyword_metrics(data, {"moz": {}})
    assert out == {KW: {"data_available": False, "status": "error",
                        "reason": "Moz fetch failed: no token"}}
    off = brief_rendering._fetch_moz_keyword_metrics(data, {"moz": {"enabled": False}})
    assert off == {}


# --- FN.8 --------------------------------------------------------------------

def test_local_pack_not_checked_state():
    site = [{"Website": "https://livingsystems.ca/x"}]
    other = [{"Website": "https://other.ca"}]
    assert feasibility.local_pack_presence({}, [], "livingsystems.ca") is None
    assert feasibility.local_pack_presence({"google_maps": {"local_results": []}}, [],
                                          "livingsystems.ca") is False
    assert feasibility.local_pack_presence({}, other, "livingsystems.ca") is False
    assert feasibility.local_pack_presence({}, site, "livingsystems.ca") is True


# --- FN.9 --------------------------------------------------------------------

import metrics  # noqa: E402


def test_rank_delta_exclusion_reported():
    """A keyword whose search text changed is "not_comparable", never "new"."""
    assert brief_data_extraction.NOT_COMPARABLE == metrics.NOT_COMPARABLE
    data = _run_data()
    row = data["organic_results"][0]
    row["Link"] = "https://livingsystems.ca/couples"
    row["Rank_Delta"] = metrics.NOT_COMPARABLE
    out = brief_data_extraction.extract_analysis_data_from_json(data, "livingsystems.ca")
    organic = out["client_position"]["organic"]
    assert organic[0]["stability"] == "not_comparable"
    assert organic[0]["rank_delta"] is None
    prof = out["keyword_profiles"][KW]
    assert prof["client_rank_stability"] == "not_comparable"
    pri = out["strategic_flags"]["content_priorities"][0]
    assert "not comparable" in pri["reason"]


def test_rank_deltas_return_the_partial_note(monkeypatch):
    import pandas as pd
    curr = pd.DataFrame({"keyword_text": ["a", "b"], "url": ["u", "u"],
                         "rank": [1, 2], "sent_query": ["a", "b new"]})
    prev = pd.DataFrame({"keyword_text": ["a", "b"], "url": ["u", "u"],
                         "rank": [3, 2], "sent_query": ["a", "b old"]})
    monkeypatch.setattr(metrics.os.path, "exists", lambda p: True)

    class _Conn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(metrics.storage, "migrated_connection", lambda p: _Conn())
    frames = iter([pd.DataFrame({"run_id": ["r1", "r2"], "run_date": ["1", "2"]}),
                   curr, prev])
    monkeypatch.setattr(metrics.pd, "read_sql", lambda *a, **k: next(frames))
    monkeypatch.setattr(metrics, "_previous_completed_run", lambda df, d: ("r1", 0))
    deltas, reason, not_compared = metrics.get_rank_deltas("r2", with_excluded=True)
    assert deltas == {("a", "u"): 2}
    assert not_compared == ["b"]
    assert "1 of 2 keywords not compared" in reason


# --- Cold review of chunk 1 ---------------------------------------------------

def test_unchecked_pivot_pack_is_stored_not_cast():
    """None reaches storage as NULL; int(None) aborted the audit after paid fetches."""
    assert "int(client_in_local_pack)" not in inspect.getsource(serp_audit)


def test_heading_without_bracket_is_a_keyword_block():
    """The prompt asks for `**keyword**` when no index figure is measured."""
    report = "**couples counselling**\nA local SERP.\n\n**family therapy**\nAlso local.\n"
    issues = brief_validation.validate_llm_report(report, _profiles())
    assert not [i for i in issues if "no keyword block" in i]


def test_failed_refresh_keeps_the_old_blocks(monkeypatch):
    import pytest

    def boom(*a, **k):
        raise ValueError("bad profile")
    monkeypatch.setattr(brief_data_extraction, "extract_analysis_data_from_json", boom)
    data = _run_data()
    data["keyword_profiles"] = {KW: {"old": True}}
    data["strategic_flags"] = {"old": True}
    with pytest.raises(ValueError, match="bad profile"):
        refresh_analysis_outputs.rebuild_keyword_profiles(data, {})
    assert data["keyword_profiles"] == {KW: {"old": True}}
    assert data["strategic_flags"] == {"old": True}


def test_dropped_query_makes_the_run_partial(tmp_path):
    config = tmp_path / "config.yml"
    config.write_text("files: {}\n")
    written = {"json": True, "xlsx": True, "md": True, "handoff": True}
    paths = {}
    for name in written:
        p = tmp_path / f"run.{name}"
        p.write_text("x")
        paths[name] = str(p)
    fetch_fail = [{"query": "a", "reason": "no SERP data"}]
    dropped = [{"query": "a", "reason": "processing error: KeyError: x"}]
    assert pipeline_status.finish_run(written, paths, str(config)) == pipeline_status.EXIT_OK
    assert pipeline_status.finish_run(written, paths, str(config),
                                      failed_queries=fetch_fail) == pipeline_status.EXIT_PARTIAL
    assert pipeline_status.finish_run(written, paths, str(config),
                                      failed_queries=dropped) == pipeline_status.EXIT_PARTIAL


def test_bold_mention_in_prose_is_not_a_keyword_block():
    """Review 2: an inline bold mention captured prose and charged its intent wording."""
    import re
    rx = brief_validation._KEYWORD_SECTION_RE.format(kw=re.escape(KW))
    report = (f"Overall **{KW}** is primarily informational.\n### Section 2\n"
              f"**{KW}**\nA local SERP.\n**Entity mix:** directories\n\n"
              f"**Synthesis**\n{KW} is primarily informational.\n")
    block = re.search(rx, report, re.I | re.S).group(1)
    assert "A local SERP." in block and "**Entity mix:**" in block
    assert "informational" not in block


# --- Third review: heading forms, synthesis lead-in, variant failures ----------

import pytest  # noqa: E402

HEADINGS = [f"**{KW}**", f"**{KW}** — 1,200 total indexed results", f"**{KW}**:",
            f"#### **{KW}**", f"- **{KW}**", f"**{KW} (1,200 total indexed results)**"]


@pytest.mark.parametrize("heading", HEADINGS)
def test_model_heading_forms_are_found(heading):
    import re
    report = f"### Section 2\r\n{heading}\r\nA local SERP.\r\n\r\n**Synthesis:** x is mixed.\r\n"
    text = brief_validation._unix_lines(report)
    m = re.search(brief_validation._KEYWORD_SECTION_RE.format(kw=re.escape(KW)), text, re.I | re.S)
    assert m and "A local SERP." in m.group(1)
    assert "mixed" not in m.group(1)


def test_variant_failure_does_not_block_the_baseline():
    import metrics
    fails = [{"query": "a", "query_label": "B"}, {"query": "b", "query_label": "A"}]
    assert [f["query"] for f in metrics.primary_queries(fails)] == ["b"]


# --- Fourth review: Section-1 keyword list; variant failure exit code ----------

def test_section_one_keyword_list_is_not_the_block():
    report = (f"## Section 1\n- **{KW}** — 1,200 total indexed results\n\n"
              f"Of these, {KW} is a mixed-intent SERP.\n"
              f"## Section 2\n**{KW}**\nA local SERP.\n\n**Synthesis**\nDone.\n## Section 3\n")
    block = brief_validation._keyword_block(report, KW)
    assert block and "A local SERP." in block.group(1)
    assert "mixed" not in block.group(1)


def test_variant_failure_is_partial_but_may_be_the_baseline():
    ps = pipeline_status
    assert ps.rank_baseline_ok(ps.EXIT_OK, [], [], [])
    assert ps.rank_baseline_ok(ps.EXIT_PARTIAL, [], [], [])          # variants only
    assert not ps.rank_baseline_ok(ps.EXIT_PARTIAL, [], [], [{"query": "a"}])
    assert not ps.rank_baseline_ok(ps.EXIT_PARTIAL, ["kw"], [], [])
    assert not ps.rank_baseline_ok(ps.EXIT_PARTIAL, [], ["strategic_flags"], [])
    assert not ps.rank_baseline_ok(ps.EXIT_FAILED, [], [], [])


# --- Fifth review: plain Markdown keyword headings; baseline message ---------

def test_plain_markdown_keyword_heading_is_a_block():
    report = (f"## Section 2\n### {KW} (11,400,000 total results)\nA local SERP.\n"
              f"### other keyword\nx\n## Section 3\n")
    block = brief_validation._keyword_block(report, KW)
    assert block and block.group(1).strip() == "A local SERP."


def test_baseline_message_matches_the_decision(capsys, caplog):
    ps = pipeline_status
    assert ps.rank_baseline_ok(ps.EXIT_PARTIAL, [], [], [])
    assert "still a rank-delta baseline" in capsys.readouterr().out
    assert not ps.rank_baseline_ok(ps.EXIT_PARTIAL, [], [], [{"query": "a"}])
    assert "will not be used as a rank-delta baseline" in caplog.text
