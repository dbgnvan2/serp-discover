"""Finish chunk 3: editorial content out of Python, dead code out.

Spec: finish_spec_v1.md#FN.16-FN.19.
"""
import json
import os

import yaml

import brief_rendering
import classifiers
import config_tab_models
import feasibility
import generate_content_brief
import generate_insight_report as gir

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(name):
    with open(os.path.join(REPO, name), encoding="utf-8") as f:
        return f.read()


# --- FN.16 -------------------------------------------------------------------

def test_no_editorial_literals():
    assert "Pursue with effort" not in _src("generate_insight_report.py")
    assert "ubc.ca" not in _src("classifiers.py")
    assert "Legal-dominant intent" not in _src("brief_rendering.py")


def test_action_labels_come_from_yaml():
    labels = gir._load_directives()["keyword_actions"]
    assert set(labels) == set(gir.ACTION_ORDER)
    assert gir._action_label("pursue_with_effort") == labels["pursue_with_effort"]


def test_intent_text_comes_from_yaml():
    rules = brief_rendering.load_brief_pattern_routing()["intent_text"]
    assert brief_rendering._infer_intent_text("child custody", [], []) == rules["rules"][0][0]
    assert brief_rendering._infer_intent_text("zzz", [], []) == rules["default"]


def test_intent_text_is_optional(tmp_path):
    raw = yaml.safe_load(_src("brief_pattern_routing.yml"))
    raw.pop("intent_text")
    path = tmp_path / "r.yml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    loaded = brief_rendering.load_brief_pattern_routing(path=str(path))
    assert loaded["intent_text"] == {"rules": [], "default": ""}


# --- FN.17 -------------------------------------------------------------------

def test_single_routing_loader():
    assert (generate_content_brief.load_brief_pattern_routing
            is brief_rendering.load_brief_pattern_routing)
    assert "free tier" not in _src("config_manager.py")
    assert "enable_domain_age" not in _src("config.yml")


class _Tab:
    def __init__(self, name, data, dirty=False):
        self.file_name = name
        self.file_path = os.path.join(REPO, name)
        self.load_error = None
        self._data = data
        self._dirty = dirty
        self.saved = False

    def has_unsaved_changes(self):
        return self._dirty

    def save_blocker(self):
        return None

    def validate(self):
        return True, [], []

    def get_edited_data(self):
        return self._data

    def save_to_disk(self):
        self.saved = True
        return True, "ok"


def test_cross_file_check_runs_on_save():
    rules = json.loads(_src("classification_rules.json"))
    bad = _Tab("domain_overrides.yml", {"x.ca": "not_a_type"}, dirty=True)
    ok, saved, problems = config_tab_models.save_changed_tabs(
        [bad, _Tab("classification_rules.json", rules)])
    assert not ok and not bad.saved and saved == []
    assert any("not_a_type" in p for p in problems)


def test_cross_file_check_passes_the_real_files():
    good = _Tab("domain_overrides.yml",
                yaml.safe_load(_src("domain_overrides.yml")), dirty=True)
    ok, saved, problems = config_tab_models.save_changed_tabs([good])
    assert ok and good.saved, problems


# --- FN.18 -------------------------------------------------------------------

def test_classification_rules_entries():
    patterns = json.loads(_src("classification_rules.json"))["entity_patterns"]
    for key, entries in patterns.items():
        if key.endswith("_domains"):
            # The entity classifier sees the host only; a path never matches.
            assert not [e for e in entries if "/" in e], key
    assert "amazon.ca" not in patterns["media_domains"]
    entity, _conf, _ev = classifiers.EntityClassifier().classify("www.sfu.ca", None)
    assert entity == "education"


# --- FN.19 -------------------------------------------------------------------

def test_one_city_source():
    feas = {"non_profit_location": "North Vancouver"}
    assert feasibility.resolve_client_location(feas, {"location": "Burnaby"}) == "Burnaby"
    assert feasibility.resolve_client_location(feas, {}) == "North Vancouver"
    assert feasibility.resolve_client_location({}, {}) == ""
    assert feasibility.city_of("North Vancouver,British Columbia,Canada") == "North Vancouver"
    assert "resolve_client_location" in _src("serp_audit.py")
    assert "resolve_client_location" in _src("run_feasibility.py")
    assert '"non_profit_location", "North Vancouver"' not in _src("run_feasibility.py")
    assert "city_of(" in _src("serp_audit.py")
    assert "city_of(" in _src("generate_insight_report.py")


def test_unreadable_file_does_not_block_other_saves():
    broken = _Tab("intent_mapping.yml", None)
    broken.load_error = "bad yaml"
    good = _Tab("domain_overrides.yml",
                yaml.safe_load(_src("domain_overrides.yml")), dirty=True)
    ok, saved, problems = config_tab_models.save_changed_tabs([broken, good])
    assert ok and good.saved
    assert any("intent_mapping.yml could not be read" in p for p in problems)


def test_loaded_files_are_still_checked_when_one_is_unreadable():
    broken = _Tab("intent_mapping.yml", None)
    broken.load_error = "bad yaml"
    rules = json.loads(_src("classification_rules.json"))
    bad = _Tab("domain_overrides.yml", {"x.ca": "not_a_type"}, dirty=True)
    ok, _saved, problems = config_tab_models.save_changed_tabs(
        [broken, bad, _Tab("classification_rules.json", rules)])
    assert not ok and not bad.saved
    assert any("not_a_type" in p for p in problems)
