"""
Acceptance tests for Fix M1 — markdown rendering of pre-computed SERP intent fields.

Spec: serp_tool1_completion_spec.md M1 acceptance criteria.
Fixture: tests/fixtures/market_analysis_couples_therapy_20260501_1517.json

Note: tests placed in repo root (not tests/) to match this project's test discovery
convention (pytest test_*.py). All existing tests live in the root directory.
"""
import json
import os
import re
import unittest

import generate_insight_report
import generate_content_brief as gcb

FIXTURE_PATH = os.path.join(
    os.path.dirname(__file__),
    "tests", "fixtures",
    "market_analysis_couples_therapy_20260501_1517.json",
)


def _load_fixture():
    with open(FIXTURE_PATH, encoding="utf-8") as f:
        return json.load(f)


@unittest.skipUnless(os.path.exists(FIXTURE_PATH), "fixture JSON not present")
class TestInsightReportSerpIntentSection(unittest.TestCase):
    """M1.A — Section 5b. Per-Keyword SERP Intent in market_analysis MD."""

    @classmethod
    def setUpClass(cls):
        data = _load_fixture()
        cls.report = generate_insight_report.generate_report(data)

    def test_section_5b_header_exists(self):
        self.assertIn("## 5b. Per-Keyword SERP Intent", self.report,
                      "Section ## 5b. Per-Keyword SERP Intent must be present")

    def test_section_5b_appears_exactly_once(self):
        count = len(re.findall(r"5b\. Per-Keyword SERP Intent", self.report))
        self.assertEqual(count, 1)

    def test_section_5b_between_section_5_and_section_6(self):
        pos_5 = self.report.find("## 5. SERP Composition")
        pos_5b = self.report.find("## 5b. Per-Keyword SERP Intent")
        pos_6 = self.report.find("## 6. Market Volatility")
        if pos_5 == -1:
            # Section 5 absent when no metrics DB available — skip position check
            self.assertGreater(pos_5b, 0)
            return
        self.assertGreater(pos_5b, pos_5, "5b must come after Section 5")
        if pos_6 != -1:
            self.assertLess(pos_5b, pos_6, "5b must come before Section 6")

    def test_all_six_keyword_blocks_present(self):
        keywords = [
            "How much is couples therapy in Vancouver?",
            "What type of therapist is best for couples therapy?",
            "couples counselling",
            "effective couples therapy?",
            "how does couples counselling work",
            "success rate of couples therapy?",
        ]
        for kw in keywords:
            self.assertIn(kw, self.report, f"Keyword block missing: {kw}")

    def test_couples_counselling_has_mixed_intent_components(self):
        idx = self.report.find("### couples counselling")
        self.assertGreater(idx, 0)
        block = self.report[idx:idx + 600]
        self.assertIn("Mixed-intent components", block)

    def test_couples_counselling_has_strategy_backdoor(self):
        idx = self.report.find("### couples counselling")
        self.assertGreater(idx, 0)
        block = self.report[idx:idx + 600]
        self.assertIn("backdoor", block)

    def test_cost_keyword_has_no_mixed_intent_line(self):
        # "How much is couples therapy in Vancouver?" is not mixed-intent
        idx = self.report.find("### How much is couples therapy in Vancouver?")
        self.assertGreater(idx, 0)
        # Find end of this keyword block (next ### or ##)
        rest = self.report[idx + 10:]
        next_header = re.search(r"\n(##|###) ", rest)
        block = rest[:next_header.start()] if next_header else rest[:600]
        self.assertNotIn("Mixed-intent components", block)

    def test_therapist_keyword_has_local_pack_present(self):
        idx = self.report.find("### What type of therapist is best for couples therapy?")
        self.assertGreater(idx, 0)
        block = self.report[idx:idx + 600]
        self.assertIn("**Local pack present:** yes", block)

    def test_no_old_feasibility_5b_header(self):
        self.assertNotIn("## 5b. Keyword Feasibility", self.report,
                         "Feasibility must now be Section 5c, not 5b")


@unittest.skipUnless(os.path.exists(FIXTURE_PATH), "fixture JSON not present")
class TestInsightReportMixedIntentNote(unittest.TestCase):
    """M1.B — Mixed-Intent Strategic Note callout in Section 4."""

    @classmethod
    def setUpClass(cls):
        data = _load_fixture()
        cls.report = generate_insight_report.generate_report(data)

    def test_mixed_intent_note_callout_present(self):
        self.assertIn("⚖️ Mixed-Intent Strategic Note: couples counselling", self.report)

    def test_backdoor_string_in_report(self):
        self.assertIn("backdoor", self.report)

    def test_note_appears_in_section_4(self):
        pos_4 = self.report.find("## 4. Strategic Recommendations")
        pos_note = self.report.find("Mixed-Intent Strategic Note: couples counselling")
        pos_5 = self.report.find("## 5.")
        self.assertGreater(pos_note, pos_4,
                           "Mixed-Intent Note must appear after Section 4 header")
        if pos_5 != -1:
            self.assertLess(pos_note, pos_5,
                            "Mixed-Intent Note must appear before Section 5")

    def test_only_mixed_keywords_get_callout(self):
        # "success rate of couples therapy?" is pure informational — should have no callout
        self.assertNotIn(
            "Mixed-Intent Strategic Note: success rate of couples therapy?", self.report
        )


@unittest.skipUnless(os.path.exists(FIXTURE_PATH), "fixture JSON not present")
class TestBriefSerpIntentContext(unittest.TestCase):
    """M1.C — ## 1a. SERP Intent Context in each content brief."""

    @classmethod
    def setUpClass(cls):
        data = _load_fixture()
        cls.data = data
        cls.recs = data.get("strategic_recommendations", [])
        cls.briefs = [gcb.generate_brief(data, rec_index=i) for i in range(len(cls.recs))]

    def test_four_briefs_exist(self):
        self.assertEqual(len(self.briefs), 3)

    def test_all_briefs_have_1a_section(self):
        for i, brief in enumerate(self.briefs):
            self.assertIn(
                "## 1a. SERP Intent Context", brief,
                f"Brief {i + 1} is missing ## 1a. SERP Intent Context"
            )

    def test_1a_appears_before_section_1(self):
        for i, brief in enumerate(self.briefs):
            pos_1a = brief.find("## 1a. SERP Intent Context")
            pos_1 = brief.find("## 1. The Core Conflict")
            self.assertLess(pos_1a, pos_1,
                            f"Brief {i + 1}: 1a must appear before Section 1")

    def test_no_literal_none_in_1a(self):
        for i, brief in enumerate(self.briefs):
            idx = brief.find("## 1a. SERP Intent Context")
            end = brief.find("## 1. The Core Conflict", idx)
            section = brief[idx:end] if end > idx else brief[idx:idx + 400]
            self.assertNotIn("None", section,
                             f"Brief {i + 1}: 1a must not render literal 'None'")
            self.assertNotIn(": null", section.lower(),
                             f"Brief {i + 1}: 1a must not render literal 'null'")

    def test_1a_section_count_in_combined_report(self):
        # Count 1a across all briefs combined — one per recommendation
        combined = "\n".join(self.briefs)
        count = len(re.findall(r"1a\. SERP Intent Context", combined))
        self.assertEqual(count, 3,
                         f"Expected 3 occurrences of '1a. SERP Intent Context', got {count}")


@unittest.skipUnless(os.path.exists(FIXTURE_PATH), "fixture JSON not present")
class TestCleanupC1SectionPrefix(unittest.TestCase):
    """C.1 — Section 5b must have the '5b.' prefix."""

    @classmethod
    def setUpClass(cls):
        data = _load_fixture()
        cls.report = generate_insight_report.generate_report(data)

    def test_c11_section_5b_prefix_present(self):
        count = len(re.findall(r"## 5b\. Per-Keyword SERP Intent", self.report))
        self.assertEqual(count, 1,
                         "## 5b. Per-Keyword SERP Intent must appear exactly once")

    def test_c12_no_unprefixed_section_5b(self):
        self.assertNotIn("## Per-Keyword SERP Intent", self.report,
                         "Header without '5b.' prefix must not appear")


@unittest.skipUnless(os.path.exists(FIXTURE_PATH), "fixture JSON not present")
class TestCleanupC2PatternIntentContext(unittest.TestCase):
    """C.2 — SERP Intent Context line in each Section 4 pattern block."""

    PATTERN_NAMES = [
        "The Medical Model Trap",
        "The Fusion Trap",
        "The Resource Trap",
    ]

    @classmethod
    def setUpClass(cls):
        data = _load_fixture()
        cls.report = generate_insight_report.generate_report(data)

    def _get_pattern_block(self, pattern_name: str) -> str:
        idx = self.report.find(f"### 🌉 {pattern_name}")
        if idx == -1:
            return ""
        rest = self.report[idx + len(pattern_name):]
        next_header = re.search(r"\n(##|###) ", rest)
        return rest[:next_header.start()] if next_header else rest[:800]

    def test_c21_all_active_patterns_have_intent_context(self):
        for name in self.PATTERN_NAMES:
            block = self._get_pattern_block(name)
            matches = re.findall(r"\*SERP intent context", block)
            self.assertEqual(len(matches), 1,
                             f"Pattern '{name}' must have exactly one *SERP intent context line")

    def test_c22_medical_model_intent_context_has_real_keyword(self):
        block = self._get_pattern_block("The Medical Model Trap")
        match = re.search(r"\*SERP intent context \(most relevant keyword: ([^)]+)\)", block)
        self.assertIsNotNone(match, "Medical Model Trap must name a specific keyword")
        kw = match.group(1)
        self.assertNotIn("<keyword>", kw)
        self.assertGreater(len(kw), 3)

    def test_c23_mixed_intent_segment_when_applicable(self):
        # "couples counselling" is mixed: informational + local
        # whichever pattern selects it must include the mixed segment
        for name in self.PATTERN_NAMES:
            block = self._get_pattern_block(name)
            if "most relevant keyword: couples counselling" in block:
                self.assertIn("mixed: informational + local", block,
                              f"Pattern '{name}' selects couples counselling — must show mixed components")

    def test_c24_no_template_placeholders_leak(self):
        for name in self.PATTERN_NAMES:
            block = self._get_pattern_block(name)
            for placeholder in ("None", "null", "<keyword>", "<primary_intent>"):
                self.assertNotIn(placeholder, block,
                                 f"Pattern '{name}' must not render literal '{placeholder}'")


class TestFeasibilityLocalPackHonesty(unittest.TestCase):
    """Chip B, B.2 — generate_insight_report renders the local-pack signal
    honestly. It consumes the same keyword_feasibility rows run_feasibility
    writes back (which now carry Client_In_Local_Pack=None on fetch failure),
    so a failed validation must NEVER render as "✗ not in local pack" here
    either (P5/P11: fix the whole class through the read-back layer).
    """

    def _report(self, client_in_local_pack, pivot_status="Not Measured"):
        data = {
            "keyword_feasibility": [
                {"Keyword": "couples counselling", "Query_Label": "A", "client_da": 20,
                 "avg_serp_da": 90.0, "gap": 70.0, "feasibility_score": 0.0,
                 "feasibility_status": "Low Feasibility",
                 "pivot_status": "Pivoting to Hyper-Local",
                 "suggested_keyword": "couples counselling Lonsdale",
                 "all_variants": ["couples counselling Lonsdale"]},
                {"Keyword": "couples counselling Lonsdale", "Query_Label": "P",
                 "Source_Keyword": "couples counselling", "client_da": 20,
                 "avg_serp_da": None, "gap": None, "feasibility_score": None,
                 "feasibility_status": pivot_status,
                 "Client_In_Local_Pack": client_in_local_pack},
            ]
        }
        return generate_insight_report.generate_report(data)

    def test_b2_failed_fetch_renders_not_measured(self):
        report = self._report(None)
        self.assertIn("not measured", report.lower())
        self.assertNotIn("✗ not in local pack", report)

    def test_b2_measured_absence_still_renders_x(self):
        report = self._report(0, pivot_status="Low Feasibility")
        self.assertIn("✗ not in local pack", report)

    def test_b2_informational_keyword_renders_extraction_seam(self):
        data = {
            "keyword_feasibility": [
                {"Keyword": "how does birth order affect personality", "Query_Label": "A",
                 "client_da": 20, "avg_serp_da": 90.0, "gap": 70.0, "feasibility_score": 0.0,
                 "feasibility_status": "Low Feasibility",
                 "pivot_status": "No pivot — informational",
                 "suggested_keyword": None, "all_variants": []},
            ]
        }
        report = generate_insight_report.generate_report(data)
        self.assertIn("informational", report.lower())
        self.assertNotIn("✗ not in local pack", report)


class TestAioExposureSection(unittest.TestCase):
    """D1 / AV.1 — the AI Overview Exposure section is wired into generate_report
    (P21: the call fires on the real report path) and labels its estimates."""

    def _report(self):
        data = {
            "keyword_profiles": {
                "exposed kw": {"has_ai_overview": True, "client_rank": 1,
                               "client_aio_cited": False,
                               "aio_top_sources": [("rival.com", 2)]},
                "cited kw": {"has_ai_overview": True, "client_rank": 1,
                             "client_aio_cited": True,
                             "aio_top_sources": [("livingsystems.ca", 1)]},
                "no aio kw": {"has_ai_overview": False, "client_rank": 4},
            }
        }
        return generate_insight_report.generate_report(data)

    def test_av1_11b_section_present_in_report(self):
        self.assertIn("## 5d. AI Overview Exposure", self._report())

    def test_av1_4b_report_labels_estimates(self):
        report = self._report()
        # estimates flagged as estimates, and the multiplier is named as config
        self.assertIn("estimate", report.lower())
        self.assertIn("aio_ctr_multiplier", report)

    def test_av1_8b_at_risk_queue_orders_noncited_first(self):
        # Scope to the 5d section — both keywords also appear in 5b (alphabetical).
        report = self._report()
        section = report[report.index("## 5d. AI Overview Exposure"):]
        nxt = section.find("\n## ", 1)
        if nxt != -1:
            section = section[:nxt]
        self.assertLess(section.index("exposed kw"), section.index("cited kw"))


class TestCommoditySection(unittest.TestCase):
    """D4 / AV.4 — the Query Commodity section is wired into generate_report (P21)."""

    def _report(self):
        data = {
            "keyword_profiles": {
                "what is anxiety": {
                    "has_ai_overview": True,
                    "entity_distribution": {"directory": 6},
                    "title_patterns": {"pattern_counts": {"what_is": 6}},
                    "recommended_play": {"play": "extraction_play"},
                    "top5_organic": [],
                },
            },
            "organic_results": [
                {"Root_Keyword": "what is anxiety", "Title": "what is anxiety",
                 "Snippet": "what is anxiety"} for _ in range(3)
            ],
        }
        return generate_insight_report.generate_report(data)

    def test_av4_section_present_in_report(self):
        self.assertIn("## 5e. Query Commodity", self._report())

    def test_av4_labels_indicative_and_config(self):
        report = self._report()
        self.assertIn("Indicative", report)
        self.assertIn("commodity.weights", report)


class TestDemandDashboardSection(unittest.TestCase):
    """D3 / AV.3 — the Demand vs Clicks snapshot is wired into generate_report (P21)."""

    def test_av3_section_present_and_degrades(self):
        data = {"keyword_profiles": {
            "anxiety therapy": {"has_ai_overview": True, "client_rank": 1,
                                "client_aio_cited": False, "aio_top_sources": []}}}
        report = generate_insight_report.generate_report(data)   # no db → GSC not connected
        self.assertIn("## 5f. Demand vs Clicks", report)
        self.assertIn("Snapshot only", report)                   # trend deferral documented


class TestSectionIsolation(unittest.TestCase):
    """Sweep — one AI-era section raising must NOT drop the whole report; it degrades
    to a placeholder while the siblings still render (_safe_section)."""

    def test_one_section_failure_degrades_to_placeholder(self):
        from unittest.mock import patch
        data = {"keyword_profiles": {
            "kw": {"has_ai_overview": True, "client_rank": 1,
                   "client_aio_cited": False, "aio_top_sources": []}}}
        with patch("commodity_score.build_commodity_report",
                   side_effect=RuntimeError("boom")):
            report = generate_insight_report.generate_report(data)
        self.assertIn("## 5e. Query Commodity", report)         # placeholder header
        self.assertIn("Section unavailable this run", report)   # degraded, not crashed
        self.assertIn("## 5d. AI Overview Exposure", report)    # sibling still rendered
        self.assertIn("## 5f. Demand vs Clicks", report)        # sibling still rendered


if __name__ == "__main__":
    unittest.main()
