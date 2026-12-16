"""Finish chunk 4: the suite records how many tests it skips.

Spec: finish_spec_v1.md#FN.22-FN.24.
"""
import os

import conftest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_skip_ceiling():
    assert conftest.skip_ceiling_breach(10, None) is None
    assert conftest.skip_ceiling_breach(10, "10") is None
    assert "11 tests skipped" in conftest.skip_ceiling_breach(11, "10")


def test_ci_sets_the_ceiling():
    with open(os.path.join(REPO, ".github", "workflows", "tests.yml"), encoding="utf-8") as f:
        assert "SERP_MAX_SKIPPED" in f.read()


def test_no_machine_paths_in_tests():
    for folder in (REPO, os.path.join(REPO, "tests")):
        for name in os.listdir(folder):
            if name.startswith("test_") and name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    text = f.read()
                assert "/Users/" + "davemini2" not in text, name
