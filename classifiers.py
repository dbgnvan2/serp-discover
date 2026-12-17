"""
classifiers.py
Rules-based classifiers for Content Type (URL/Page level) and Entity Type (Domain level).
"""
import os
import re
import yaml

from domain_utils import normalize_domain

import json

RULES_PATH = os.path.join(os.path.dirname(__file__), "classification_rules.json")
URL_PATTERN_RULES_PATH = os.path.join(os.path.dirname(__file__), "url_pattern_rules.yml")

def load_rules():
    if os.path.exists(RULES_PATH):
        with open(RULES_PATH, 'r') as f:
            return json.load(f)
    return {}


def load_url_pattern_rules():
    """Load url_pattern_rules.yml. Returns list of rule dicts (empty on error)."""
    if not os.path.exists(URL_PATTERN_RULES_PATH):
        return []
    try:
        with open(URL_PATTERN_RULES_PATH, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return data.get("url_pattern_rules", [])
    except Exception:
        return []


_URL_PATTERN_RULES = load_url_pattern_rules()


def classify_url_from_patterns(url: str, entity_type: str) -> str | None:
    """Apply url_pattern_rules.yml to a URL+entity_type pair.

    Returns the content_type string if a rule matches, else None.
    Only called as a fallback when HTML classification produced 'other',
    'unknown', or 'N/A'.
    """
    url_lower = (url or "").lower()
    entity_lower = (entity_type or "").lower()
    for rule in _URL_PATTERN_RULES:
        allowed = [e.lower() for e in rule.get("entity_types", ["any"])]
        if "any" not in allowed and entity_lower not in allowed:
            continue
        pattern = rule.get("pattern", "")
        if pattern and re.search(pattern, url_lower):
            return rule.get("content_type")
    return None


RULES = load_rules()
ENTITY_TYPES = RULES.get("entity_types", [])
ENTITY_TYPE_DESCRIPTIONS = RULES.get("entity_type_descriptions", {})

class ContentClassifier:
    def classify(self, url, soup, headers, entity_type=None):
        """
        Classifies content type based on URL, HTML content (BeautifulSoup object), and Headers.
        Returns: (content_type, confidence, evidence_list)

        When soup is None and the URL matches a url_pattern_rules.yml rule, the
        URL-pattern classification is returned instead of 'unknown'.
        """
        evidence = []
        patterns = RULES.get("content_patterns", {})

        # 1. PDF Check (High Confidence)
        if url.lower().endswith('.pdf') or (headers and 'application/pdf' in headers.get('Content-Type', '')):
            return 'pdf', 1.0, ["url_extension_or_header"]

        # 2. Directory / Listing (High Confidence)
        # URL patterns
        if any(x in url.lower() for x in patterns.get("directory_url", [])):
            evidence.append("url_pattern_directory")
            return 'directory', 0.8, evidence

        if not soup:
            # Fix 5b: apply URL pattern fallback rules before giving up.
            url_pattern_ct = classify_url_from_patterns(url, entity_type or "")
            if url_pattern_ct:
                return url_pattern_ct, 0.6, ["url_pattern_rule"]
            return 'unknown', 0.0, ["no_content"]

        text = soup.get_text(" ", strip=True).lower()
        title = soup.title.string.lower() if soup.title and soup.title.string else ""

        # Content patterns for directories
        if "top 10" in title or ("best " in title and " in " in title):
            evidence.append("title_list_pattern")
            return 'directory', 0.7, evidence

        # 3. News (High Confidence)
        if soup.find("meta", property="article:published_time"):
            evidence.append("meta_article_published")
            return 'news', 0.8, evidence

        # 4. Service Page (Medium Confidence)
        service_signals = patterns.get("service_signals", [])
        # Check top of page
        service_matches = [s for s in service_signals if s in text[:5000]]
        if len(service_matches) >= 2:
            evidence.append(f"service_keywords:{','.join(service_matches)}")
            return 'service', 0.7, evidence

        # 5. Guide / Resource (Medium Confidence)
        guide_titles = patterns.get("guide_titles", [])
        if any(t in title for t in guide_titles):
            evidence.append("title_informational")
            return 'guide', 0.8, evidence

        # Heuristic: Long content often indicates a guide
        word_count = len(text.split())
        if word_count > 1500:
            evidence.append("high_word_count")
            return 'guide', 0.6, evidence

        # Default
        return 'other', 0.5, ["fallback"]


def resolve_overrides_path(path="domain_overrides.yml"):
    """Where the domain-overrides file is. A relative *path* is the repo's
    file, never one beside the working directory: run from elsewhere, every
    override was dropped with no warning (finish chunk 3 review, 2026-12-16).
    Every reader and writer of the file goes through this, so an approval is
    written where the pipeline reads it."""
    if os.path.isabs(path):
        return path
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), path)


class EntityClassifier:
    def __init__(self, override_file="domain_overrides.yml"):
        self.overrides = {}
        override_file = resolve_overrides_path(override_file)
        self.override_file = override_file
        if not os.path.exists(override_file):
            print(f"Warning: domain overrides file {override_file} not found — "
                  "no overrides applied.")
        else:
            try:
                with open(override_file, 'r') as f:
                    raw = yaml.safe_load(f) or {}
            except Exception as e:
                print(f"Warning: Could not load domain overrides: {e}")
            else:
                # Both sides of the lookup are normalised, so an override
                # written either way answers for a host arriving either way
                # (D2c.2, finding D-C-08). Because normalisation collapses
                # keys, two entries can land on one host: say so rather
                # than let file order pick the winner silently (P2). A key
                # that normalises to nothing is dropped — an empty key
                # would otherwise answer for every unparseable host.
                for key, value in raw.items():
                    host = normalize_domain(key)
                    if not host:
                        print("Warning: domain override key "
                              f"{key!r} is not a host — ignored.")
                        continue
                    if host in self.overrides and self.overrides[host] != value:
                        print(f"Warning: domain overrides disagree on {host}: "
                              f"{self.overrides[host]!r} then {value!r} "
                              f"(from {key!r}); using {value!r}.")
                    self.overrides[host] = value

    def classify(self, domain, soup):
        """
        Classifies entity type based on domain and HTML content.
        Returns: (entity_type, confidence, evidence_list)
        """
        evidence = []
        patterns = RULES.get("entity_patterns", {})
        # One host, one answer: `www.x.ca` and `x.ca` are the same site, and
        # 35 of the 121 overrides used to be applied to only one of them
        # (D-C-08). The normalised host is what both the override lookup and
        # the pattern matching below see.
        domain_l = normalize_domain(domain)
        text = soup.get_text(" ", strip=True).lower() if soup else ""

        # 0. Manual Override
        if domain_l in self.overrides:
            return self.overrides[domain_l], 1.0, ["manual_override"]

        # 1. TLD Signals
        if (
            domain_l.endswith('.gov')
            or '.gov.' in domain_l
            or domain_l.endswith('.gc.ca')
            or domain_l.endswith('canada.ca')
        ):
            return 'government', 1.0, ["tld_gov"]
        if domain_l.endswith('.edu') or any(
                d in domain_l for d in patterns.get("education_domains", [])):
            return 'education', 1.0, ["tld_edu"]
        if domain_l.endswith('.org'):
            evidence.append("tld_org")  # Weak signal, need more

        # 2. Job boards, checked BEFORE directories. A job board is a
        # listing site like a directory, and calling one a directory would
        # put an employment SERP in the same bucket as a therapist directory
        # — the report could then no longer tell "ten clinics to compare"
        # from "Google read this as a jobs query" (2026-11-19).
        if any(d in domain_l for d in patterns.get("job_board_domains", [])):
            return 'job_board', 0.9, ["known_job_board_domain"]

        # 2. Directory Signals (Domain level)
        if any(d in domain_l for d in patterns.get("directory_domains", [])):
            return 'directory', 0.9, ["known_directory_domain"]

        if any(d in domain_l for d in patterns.get("professional_association_domains", [])):
            return 'professional_association', 0.95, ["known_professional_association_domain"]

        if any(d in domain_l for d in patterns.get("publisher_domains", [])):
            return 'publisher', 0.9, ["known_publisher_domain"]

        if any(d in domain_l for d in patterns.get("media_domains", [])):
            return 'media', 0.9, ["known_media_domain"]

        if any(term in domain_l for term in patterns.get("legal_terms", [])):
            return 'legal', 0.85, ["domain_legal_pattern"]

        if any(term in domain_l for term in patterns.get("counselling_terms", [])):
            return 'counselling', 0.8, ["domain_counselling_pattern"]

        if not soup:
            if "tld_org" in evidence:
                return 'nonprofit', 0.6, evidence
            return 'N/A', 0.0, ["fallback_no_content"]

        # 2. Nonprofit Signals
        if any(k in text[:5000] for k in patterns.get("nonprofit_keywords", [])):
            evidence.append("nonprofit_keywords")
            return 'nonprofit', 0.8, evidence

        if any(k in text[:5000] for k in patterns.get("association_keywords", [])):
            return 'professional_association', 0.8, ["association_keywords"]

        if any(k in text[:5000] for k in patterns.get("legal_keywords", [])):
            return 'legal', 0.75, ["legal_keywords"]

        if any(k in text[:5000] for k in patterns.get("counselling_keywords", [])):
            return 'counselling', 0.7, ["counselling_keywords"]

        return 'N/A', 0.0, ["fallback_unknown"]
