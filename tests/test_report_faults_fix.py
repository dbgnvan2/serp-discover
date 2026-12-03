"""Tests for report_faults_fix_spec_v1.md (RF.1-RF.6).

Each fault was seen in the 2026-12-02 couples-counselling report.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pattern_matching


class TestRF1RF2DisplayPhrases:
    """F1: "Terms to work in" listed phone numbers, ratings and off-topic searches."""

    def test_rf1_numeric_tokens_dropped(self):
        spans = pattern_matching.get_display_ngrams(
            "Call 1 604 555 today. Rated 5 0 by clients. Couples Therapy Season 5.", 2)
        spans += pattern_matching.get_display_ngrams(
            "Call 1 604 555 today. Rated 5 0 by clients. Couples Therapy Season 5.", 3)
        assert not [s for s in spans if any(tok.isdigit() for tok in s.split())], spans
        assert not [s for s in pattern_matching.get_display_ngrams(
            "Visit us at 15th st Lonsdale", 2) if "15th" in s]

    def test_rf2_exclusion_list_applied(self):
        excluded = set(pattern_matching.SERP_VOCAB["display_phrase_exclusions"])
        assert {"rating", "bcbs", "netflix", "protocol"} <= excluded
        text = ("marriage counseling bcbs coverage. near protocol price. "
                "couples counselling vancouver reddit thread.")
        spans = pattern_matching.get_display_ngrams(text, 2) + \
            pattern_matching.get_display_ngrams(text, 3)
        assert not [s for s in spans if set(s.split()) & excluded], spans
        # A real phrase in the same text still survives.
        assert "couples counselling" in spans

    def test_rf2_list_must_be_strings(self, tmp_path):
        """A bare YAML boolean would silently disable an entry."""
        src = open(pattern_matching._SERP_VOCAB_PATH, encoding="utf-8").read()
        bad = tmp_path / "serp_vocab.yml"
        bad.write_text(src.replace("display_phrase_exclusions:\n",
                                   "display_phrase_exclusions:\n  - no\n", 1))
        with pytest.raises(ValueError, match="display_phrase_exclusions"):
            pattern_matching.load_serp_vocab(str(bad))


class TestRF3RefusedPivotCell:
    """F2: the Pivot cell named "extraction play" beside a Rank play row."""

    def test_rf3_refused_pivot_names_no_play(self):
        import feasibility
        row = {"pivot_status": feasibility.NO_PIVOT_PREFIX + "informational"}
        cell = feasibility.pivot_cell(row, None)
        assert "informational" in cell
        assert "play" not in cell.lower()

    def test_rf3_both_reports_use_the_helper(self):
        """One renderer: neither report builds the cell itself any more."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("generate_insight_report.py", "run_feasibility.py"):
            src = open(os.path.join(root, name), encoding="utf-8").read()
            assert "extraction play)*" not in src, name
            assert "pivot_cell(" in src, name

    def test_rf3_pivot_with_local_pack_result(self):
        import feasibility
        row = {"pivot_status": "Pivoting to Hyper-Local",
               "suggested_keyword": "couples therapy Lonsdale"}
        cell = feasibility.pivot_cell(
            row, {"Client_In_Local_Pack": 0, "feasibility_status": "Moderate Feasibility"})
        assert cell.startswith("**couples therapy Lonsdale**")
        assert "not in local pack" in cell
        assert "not measured" in feasibility.pivot_cell(
            row, {"Client_In_Local_Pack": None, "feasibility_status": ""})


class TestRF5StrengthWording:
    """F4: "High Feasibility" printed beside "they are stronger than you" at gap +2."""

    def _why(self, status, gap):
        import generate_insight_report as gir
        return gir._why_this_keyword(
            {"feasibility_status": status, "client_da": 32,
             "avg_serp_da": 32 + gap, "gap": gap, "da_count": 10, "da_missing": 0},
            {})

    def test_rf5_gap_at_noise_floor_is_level(self):
        why = self._why("High Feasibility", 2.0)
        assert "effectively level" in why
        assert "stronger than you" not in why

    def test_rf5_high_status_wording(self):
        why = self._why("High Feasibility", 4.0)
        assert "slightly stronger, within the range rated High" in why
        assert "so they are stronger than you" not in why

    def test_rf5_moderate_status_keeps_plain_wording(self):
        assert "so they are stronger than you" in self._why("Moderate Feasibility", 8.0)


class TestRF6LocalPageType:
    """F5: every keyword with a map pack got "Local service page"."""

    def _local(self, keyword, intent="informational", mixed=None):
        import generate_insight_report as gir
        profile = {"has_local_pack": True,
                   "serp_intent": {"primary_intent": intent,
                                   "mixed_components": mixed or []}}
        return gir._keyword_is_local(keyword, profile, city="North Vancouver")

    def test_rf6_map_pack_alone_is_not_local(self):
        assert self._local("couples counselling for trust issues") is False

    def test_rf6_local_intent_or_words_make_it_local(self):
        assert self._local("couples therapy", intent="local") is True
        assert self._local("couples therapy", intent="mixed",
                           mixed=["local", "informational"]) is True
        assert self._local("marriage counsellor near me") is True
        assert self._local("couples counselling vancouver") is True


class TestRF4PivotNeighbourhood:
    """F3: the pivot named West Vancouver and claimed physical presence there."""

    def _pivot(self, neighborhoods, location="North Vancouver"):
        import feasibility
        return feasibility.generate_hyper_local_pivot(
            "couples therapy", location,
            {"status": "Low Feasibility", "avg_competitor_da": 53},
            neighborhoods, is_service_like=True,
            serp_intent={"primary_intent": "local"})

    def test_rf4_sentence_claims_no_presence(self):
        pivot = self._pivot(["Lonsdale", "Lynn Valley"])
        assert pivot["suggested_keyword"] == "couples therapy Lonsdale"
        assert "physically" not in pivot["strategy"]
        assert "an area you serve" in pivot["strategy"]

    def test_rf4_home_city_is_not_a_pivot(self):
        pivot = self._pivot(["North Vancouver", "Lonsdale"])
        assert pivot["suggested_keyword"] == "couples therapy Lonsdale"

    def test_rf4_empty_list_suggests_nothing(self):
        import feasibility
        pivot = self._pivot(["North Vancouver"])
        assert pivot["suggested_keyword"] is None
        assert pivot["pivot_status"] == feasibility.NO_NEIGHBOURHOOD
        assert "feasible" not in pivot["strategy"].lower()
        assert "neighborhoods" in pivot["strategy"]
        assert "no neighbourhood" in feasibility.pivot_cell(pivot, None).lower()


class TestReviewFixes:
    """Cold-review findings on the RF batch."""

    def test_home_city_not_in_variants_and_matched_before_comma(self):
        import feasibility
        pivot = feasibility.generate_hyper_local_pivot(
            "couples therapy", "North Vancouver, BC",
            {"status": "Low Feasibility", "avg_competitor_da": 53},
            ["North Vancouver", "Lonsdale"], is_service_like=True,
            serp_intent={"primary_intent": "local"})
        assert pivot["suggested_keyword"] == "couples therapy Lonsdale"
        assert pivot["all_variants"] == ["couples therapy Lonsdale"]

    def test_empty_phrase_list_names_the_filter(self):
        import generate_insight_report as gir
        stats = {}
        phrases = pattern_matching.get_display_phrases(
            ["Rated 5 0 stars", "Rated 5 0 stars"], stats=stats)
        assert phrases == []
        assert stats["filtered"] > 0
        assert "display_phrase_exclusions" in gir._no_phrases_message(stats)
