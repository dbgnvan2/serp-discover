"""serp_provider.py — which service answers the search calls, and what it cost.

``config.yml serp_provider`` selects SerpAPI or DataForSEO. This module holds
that choice, the DataForSEO settings and the run's cost tally. It imports
nothing from the pipeline, so `storage` and `serp_fetch` can both read it.

Spec: dataforseo_serp_spec_v1.md (DS.7, DS.8, DS.11, DS.12)
Tests: tests/test_dataforseo_serp.py
"""
from __future__ import annotations

import contextlib
import os

import timeouts

SERPAPI = "serpapi"
DATAFORSEO = "dataforseo"
LABELS = {SERPAPI: "SerpAPI", DATAFORSEO: "DataForSEO"}

#: Defaults for `config.yml dataforseo_serp`. The two locations have none: a
#: guessed market would be measured and reported as the client's.
DEFAULTS = {
    "location_name": "",
    "location_code": None,
    "autocomplete_location_code": None,
    "depth": 30,
    "maps_depth": 20,
    "people_also_ask_click_depth": 1,
    "load_async_ai_overview": True,
    "resolve_poisoned_results": True,
}
DEFAULT_TIMEOUT_SECONDS = 180.0

_provider = SERPAPI
_settings = dict(DEFAULTS)
_timeout = DEFAULT_TIMEOUT_SECONDS
_usage = {"requests": 0, "cost": 0.0, "unreported": 0}


def apply(cfg) -> None:
    """Set the provider and its settings from a loaded config.

    An unknown name is kept as written, not replaced by a default: `preflight`
    then stops the run and names it.
    """
    global _provider, _settings, _timeout
    cfg = cfg if isinstance(cfg, dict) else {}
    _provider = str(cfg.get("serp_provider") or SERPAPI).strip().lower()
    section = cfg.get("dataforseo_serp")
    section = section if isinstance(section, dict) else {}
    _settings = {k: section[k] if section.get(k) is not None else default
                 for k, default in DEFAULTS.items()}
    _timeout = timeouts.seconds_from_config(
        section.get("timeout_seconds"), DEFAULT_TIMEOUT_SECONDS,
        "dataforseo_serp.timeout_seconds")


@contextlib.contextmanager
def using(provider: str):
    """Answer the calls inside the block from *provider*, then restore the
    configured one (page_plan_spec_v1.md PP.9)."""
    global _provider
    before, _provider = _provider, provider
    try:
        yield
    finally:
        _provider = before


def name() -> str:
    return _provider


def label(provider=None) -> str:
    """The provider's name as a reader should see it."""
    provider = provider or _provider
    return LABELS.get(provider, provider)


def is_dataforseo() -> bool:
    return _provider == DATAFORSEO


def is_known() -> bool:
    return _provider in LABELS


def settings() -> dict:
    return dict(_settings)


def timeout_seconds() -> float:
    return _timeout


def has_credentials() -> bool:
    """True when the selected provider's credentials are in the environment."""
    if _provider == SERPAPI:
        return bool(os.environ.get("SERPAPI_KEY", "").strip())
    if _provider == DATAFORSEO:
        return bool(os.environ.get("DATAFORSEO_LOGIN", "").strip()
                    and os.environ.get("DATAFORSEO_PASSWORD", "").strip())
    return False


def credentials_name() -> str:
    return ("DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD" if is_dataforseo()
            else "SERPAPI_KEY")


def _positive_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def preflight(cfg, *, serpapi_installed, serpapi_key):
    """The reason this run cannot fetch, or None. Makes no call (DS.12)."""
    if not is_known():
        return (f"config.yml serp_provider is '{_provider}'. "
                f"Use one of: {', '.join(LABELS)}.")
    if _provider == SERPAPI:
        if not serpapi_installed:
            return ("Missing dependency: google-search-results (serpapi client). "
                    "Run: pip install -r requirements.txt")
        if not serpapi_key:
            return ("SERPAPI_KEY environment variable not set. Please run: "
                    "export SERPAPI_KEY='your_key'")
        return None
    if not has_credentials():
        return (f"serp_provider is dataforseo but {credentials_name()} are not "
                "set in .env.")
    for key in ("location_code", "autocomplete_location_code", "depth", "maps_depth"):
        if not _positive_int(_settings[key]):
            return (f"config.yml dataforseo_serp.{key} is {_settings[key]!r}; "
                    "it must be a positive whole number.")
    # The code is what is sent, so a changed serpapi.location with an old code
    # would measure the previous market under the new one's name.
    wanted = str(((cfg or {}).get("serpapi") or {}).get("location") or "").strip()
    if wanted != str(_settings["location_name"]).strip():
        return (f"config.yml serpapi.location is '{wanted}' but "
                f"dataforseo_serp.location_name is '{_settings['location_name']}'. "
                "Set location_name to the same place and location_code to its code.")
    return None


def request_params(params) -> dict:
    """*params* as the selected provider's request identity (DS.7).

    SerpAPI's are returned unchanged, so its stored responses keep their key.
    DataForSEO's carry the provider and settings, and never SerpAPI's key.
    """
    if not is_dataforseo():
        return params
    out = {k: v for k, v in params.items() if k != "api_key"}
    return {**out, "provider": DATAFORSEO, "provider_settings": settings()}


def record_request(cost) -> None:
    """Count one DataForSEO request; None means no cost came back."""
    _usage["requests"] += 1
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        _usage["cost"] += cost
    else:
        _usage["unreported"] += 1


def reset_usage() -> None:
    _usage.update(requests=0, cost=0.0, unreported=0)


def cost_line():
    """What DataForSEO charged, or None under SerpAPI (DS.11)."""
    if not is_dataforseo():
        return None
    asked, missing = _usage["requests"], _usage["unreported"]
    if asked and missing == asked:
        amount = "cost not reported"
    else:
        amount = f"cost ${_usage['cost']:.4f}"
        if missing:
            amount += (f", plus {missing} request(s) whose cost was not reported "
                       "(they may have been charged)")
    return f"--- DataForSEO: {asked} requests including link look-ups; {amount} ---"
