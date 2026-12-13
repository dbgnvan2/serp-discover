"""A seed question with an unfilled placeholder is never sent to an engine.

Spec: profile_placeholder_fix_spec_v1.md#PP.1-PP.4
"""
import os
import unittest

import yaml

import probe_ai_visibility
import profile_questions

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _shipped_profile() -> dict:
    profiles = profile_questions.load_client_profiles(
        os.path.join(_REPO_ROOT, "client_profiles.yml"))
    return profiles["living_systems"]


class TestShippedProfile(unittest.TestCase):

    def test_shipped_profile_has_no_unfilled_placeholder(self):
        # PP.1
        rows = profile_questions.generate(_shipped_profile())
        bad = [r["question"] for r in rows
               if "{" in r["question"] or "}" in r["question"]]
        self.assertEqual(bad, [])

    def test_shipped_selection_covers_personas_without_placeholder(self):
        # PP.2 — the shipped config's cap, through the real selection code.
        with open(os.path.join(_REPO_ROOT, "config.yml"),
                  encoding="utf-8") as f:
            av = (yaml.safe_load(f) or {}).get("ai_visibility") or {}
        cap = int(av.get("max_questions",
                         probe_ai_visibility.DEFAULT_MAX_QUESTIONS))
        selected = probe_ai_visibility.build_question_set(
            {}, [], "North Vancouver", cap,
            profile_questions=profile_questions.generate(_shipped_profile()))
        self.assertEqual(
            {q["persona"] for q in selected},
            {"prospective_client", "clinician_trainee", "referrer"})
        self.assertFalse([q["query"] for q in selected if "{" in q["query"]])

    def test_moved_questions_expand_per_city(self):
        # PP.4
        questions = {r["question"]
                     for r in profile_questions.generate(_shipped_profile())}
        for city in ("North Vancouver", "West Vancouver", "Vancouver"):
            for expected in (
                f"clinical supervision family systems {city}",
                f"where to refer a family for counselling in {city}",
                f"family counselling services for GP referral {city}",
            ):
                self.assertIn(expected, questions)


class TestSeedGuard(unittest.TestCase):

    def test_seed_with_placeholder_dropped_and_logged(self):
        # PP.3 — {city} and any other {name} are dropped; plain seeds stay.
        profile = {
            "primary_city": "North Vancouver",
            "personas": [{
                "label": "p",
                "seed_questions": [
                    "plain seed question",
                    "counselling in {city}",
                    "help with {service}",
                ],
            }],
        }
        with self.assertLogs("profile_questions", level="WARNING") as logs:
            rows = profile_questions.generate(profile)
        self.assertEqual([r["question"] for r in rows],
                         ["plain seed question"])
        joined = "\n".join(logs.output)
        self.assertIn("counselling in {city}", joined)
        self.assertIn("help with {service}", joined)
        self.assertIn("templates", joined)


class TestDropIsReported(unittest.TestCase):
    """The drop is reported where the profile is edited and where a run is
    planned, not only logged by the generator."""

    _PROFILE = {
        "personas": [{
            "label": "referrer",
            "seed_questions": ["plain seed", "refer in {city}"],
            "intents": {"tier": {"seed_questions": ["help with {service}"]}},
        }],
    }

    def test_placeholder_seeds_lists_persona_and_tier_seeds(self):
        self.assertEqual(
            profile_questions.placeholder_seeds(self._PROFILE),
            [("referrer", "refer in {city}"),
             ("referrer", "help with {service}")])

    def test_gui_validator_warns_on_placeholder_seed(self):
        import config_manager
        ok, errors, warnings = config_manager.validate_client_block(
            self._PROFILE)
        self.assertTrue(ok)
        self.assertEqual(len([w for w in warnings if "placeholder" in w]), 2)


if __name__ == "__main__":
    unittest.main()
