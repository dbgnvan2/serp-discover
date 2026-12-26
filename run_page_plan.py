"""run_page_plan.py - which pages to improve and which to write.

Reads the latest saved run, the client's own site and Search Console, and
writes ``page_plan_<topic>_<timestamp>.md`` and ``.json`` to the reports
folder. Makes no paid call unless ``--depth --yes`` asks SerpAPI for more
detail on the main phrases; ``--depth`` alone only says what that would use.

    python run_page_plan.py [--json RUN.json] [--out REPORT.md]
                            [--depth [--phrase "couples counselling"] [--yes]]

Spec: page_plan_spec_v1.md (PP.6-PP.10, PP.13, PP.16)
Tests: tests/test_page_plan.py
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import date, datetime, timedelta

import db_connect
import gsc_client
import page_plan
import profile_questions
import report_paths
import run_gsc_analysis
import serp_depth
import serp_provider
import site_pages
from url_enricher import UrlEnricher

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")


def fetch_search_console(config: dict, rules: dict, db_path: str) -> dict:
    """``rows`` is None when Search Console was not read; ``reason`` says why."""
    ok, message = run_gsc_analysis.check_preconditions(config)
    if not ok:
        return {"rows": None, "reason": message}
    cfg = rules["search_console"]
    filters = gsc_client.resolve_query_filters(
        {**config, "gsc": {**(config.get("gsc") or {}),
                           "country": cfg["country"], "device": cfg["device"]}})
    for warning in filters["warnings"]:
        logger.warning("%s", warning)
    end = date.today() - timedelta(days=cfg["lag_days"])
    start = end - timedelta(days=cfg["lookback_days"])
    try:
        client = gsc_client.GscClient(
            property_url=config["gsc"].get("property", ""), db_path=db_path,
            filters=filters)
        rows, complete = client.get_page_query_rows(start.isoformat(), end.isoformat())
    except Exception as exc:      # credentials and token errors come in many types
        logger.exception("Search Console was not read")
        return {"rows": None, "reason": f"{type(exc).__name__}: {exc}"}
    if not rows and not complete:
        return {"rows": None, "reason": "the request failed"}
    return {"rows": rows, "complete": complete, "start": start.isoformat(),
            "end": end.isoformat(), "filters": gsc_client.filters_text(filters)}


def client_cities(domain: str) -> list[str]:
    """The cities in this client's profile (client_profiles.yml), or none."""
    for profile in profile_questions.load_client_profiles().values():
        if str(profile.get("domain") or "").lower() == domain.lower():
            return profile_questions._cities(profile)
    return []


def _run_date(data: dict) -> str:
    rows = data.get("overview") or [{}]
    return str(rows[0].get("Created_At") or "date not recorded")[:10]


def _run_provider(data: dict) -> str:
    """The provider the run recorded, never the one configured today."""
    name = (data.get("fetch_summary") or {}).get("search_provider")
    return serp_provider.label(name) if name else "provider not recorded"


def build(data: dict, config: dict, rules: dict, search_console: dict,
          site: dict, source: str) -> dict:
    domain = (config.get("analysis_report") or {}).get("client_domain") or ""
    plan = page_plan.Plan(data, site, search_console, rules, domain,
                          client_cities(domain))
    return {
        "schema_version": 1, "source_run": os.path.basename(source),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "provider": _run_provider(data), "run_date": _run_date(data),
        "phrases": len(data.get("overview") or []),
        "site": {k: site.get(k) for k in ("status", "reason", "known",
                                          "attempted", "read", "unread",
                                          "gone")},
        "search_console": {k: search_console.get(k) for k in (
            "reason", "complete", "start", "end", "filters")},
        **plan.build(),
    }


# --- the report --------------------------------------------------------------

def _shown(row: dict) -> str:
    clicks = row["clicks"]
    return (f"\"{row['search']}\": position {row['position']}, shown "
            f"{row['impressions']}, {clicks} click{'' if clicks == 1 else 's'}")


def _console_line(result: dict, lines: dict) -> str:
    gsc = result["search_console"]
    if gsc.get("start") is None:
        return lines["gsc_missing"].format(reason=gsc.get("reason"))
    return lines["gsc_ok" if gsc["complete"] else "gsc_incomplete"].format(**gsc)


def _improve(item: dict, number: int, lines: dict) -> list[str]:
    title = f" - {item['title']}" if item.get("title") else ""
    out = [f"### {number}. `{item['page']}`{title}", ""]
    if item.get("reason"):
        out.append(f"- {item['reason']}")
    if item["searches"]:
        out.append(f"- **Appears for** ({len(item['searches'])} of "
                   f"{item['searches_total']} searches):")
        out.extend(f"  - {_shown(row)}" for row in item["searches"])
    out.append("- **Change:**")
    if not item["page_read"]:
        out.append("  - Not known: this page could not be read.")
    else:
        out.extend(f"  - {c}" for c in item["changes"] or [lines["change_none"]])
    if item["also_shown"]:
        out.append("- **Also appears for these searches, so link it here:** "
                   + ", ".join(f"`{p}`" for p in item["also_shown"]))
    return [*out, ""]


def _write(item: dict, number: int, lines: dict, top: int) -> list[str]:
    out = [f"### {number}. {item['main_phrase']}", "",
           f"- **Covers {len(item['phrases'])} phrase"
           f"{'' if len(item['phrases']) == 1 else 's'}:** "
           + ", ".join(item["phrases"]),
           f"- **Why:** {item['reason']}"]
    for row in item["general_searches"][:1]:
        out.append("- " + lines["home_appears"].format(**row))
    if item["closest_page"]:
        out.append("- " + lines["closest"].format(
            page=item["closest_page"], kind=item["closest_kind"]))
    out.append(f"- **Page type:** {item['page_type']}")
    if item["length"]:
        out.append("- **Length of the {count} ranking pages read:** {low} to "
                   "{high} words, middle {middle}".format(**item["length"]))
    if item["average_da"] is not None:
        out.append(f"- **Average Domain Authority of the top results:** {item['average_da']}")
    if item["questions"]:
        out.append("- **Questions to answer:**")
        out.extend(f"  - {q}" for q in item["questions"])
    else:
        out.append("- **Questions to answer:** Google showed none for these phrases.")
    out.append("- **Link from:** " + (", ".join(
        [*(f"the new \"{m}\" page" for m in item["link_from_new"]),
         *(f"`{p}`" for p in item["link_from"])]) or "no general page was read"))
    for near in item["could_be_one_with"]:
        out.append("- " + lines["could_be_one"].format(
            other=near["main_phrase"], shared=near["shared"], top=top))
    return [*out, ""]


def render(result: dict, rules: dict) -> str:
    lines, site = rules["lines"], result["site"]
    topic = re.sub(r"^market_analysis_|(_\d{8}_\d{4})?\.json$", "", result["source_run"])
    out = [lines["title"].format(topic=topic.replace("_", " ")), "",
           lines["sources"].format(
               provider=result["provider"], run_date=result["run_date"],
               phrases=result["phrases"], topics=result["topics"],
               read=site["read"], known=site["known"],
               gsc=_console_line(result, lines)), "",
           lines["shown"], "", lines["private"], ""]
    if site["status"] != "read":
        out += ["**" + lines["site_missing"].format(reason=site["reason"]) + "**", ""]
    if site["unread"]:
        out += [lines["pages_unread"].format(
            count=len(site["unread"]), pages=", ".join(site["unread"])), ""]
    if site["known"] > site["attempted"]:
        out += [lines["pages_capped"].format(read=site["attempted"],
                                             known=site["known"]), ""]
    out += ["## Pages to improve", ""]
    for n, item in enumerate(result["improve"], 1):
        out += _improve(item, n, lines)
    if not result["improve"]:
        out += [lines["none"], ""]
    out += ["## Pages to write", ""]
    for n, item in enumerate(result["write"], 1):
        out += _write(item, n, lines, rules["grouping"]["top_results"])
    if not result["write"]:
        out += [lines["none"], ""]
    out += ["## Your decision", ""]
    asks = [f"**{d['main_phrase']}** ({', '.join(d['phrases'])}): {d['reason']}"
            for d in result["decide"]]
    asks += [f"**{d['search']}** (position {d['position']}, shown "
             f"{d['impressions']}, page `{d['page']}`): {d['reason']}"
             for d in result["decide_searches"]]
    out += [f"{n}. {ask}" for n, ask in enumerate(asks, 1)] or [lines["none"]]
    out += ["", "## Left out", ""]
    if result["search_console"].get("start"):
        out.append("- " + lines["dropped"].format(**result["dropped_searches"]))
    out += [f"- **{s['main_phrase']}**: {s['reason']}" for s in result["skip"]]
    if result["not_grouped"]:
        out.append("- " + lines["not_grouped"].format(
            phrases=", ".join(result["not_grouped"])))
    return "\n".join(out).rstrip() + "\n"


def _depth_phrase(item: dict, result: dict, data: dict, rules: dict,
                  domain: str) -> list[str]:
    """One phrase of the SerpAPI section: only what the first run lacked."""
    lines, most = rules["lines"], rules["depth"]["max_listed"]
    out = [f"### {item['phrase']}", ""]
    if item["status"] in (serp_depth.STATUS_NOT_RUN, serp_depth.STATUS_FAILED):
        return [*out, "- " + lines["depth_not_run"].format(reason=item["reason"]), ""]
    out.append("- " + lines["depth_reused" if item["reused"] else "depth_date"].format(
        date=item["fetched_at"][:10]))
    if item["status"] == serp_depth.STATUS_PARTIAL:
        out.append("- " + lines["depth_partial"].format(reason=item["reason"]))
    known = {str(r.get("Term") or "").lower() for r in data.get("related_searches") or []}
    known |= {str(r.get("Question") or "").lower() for r in data.get("paa_questions") or []}
    for label, key in (("Related searches", "related_searches"), ("Questions", "questions")):
        new = [v for v in item[key] if v.lower() not in known]
        count = f" ({min(len(new), most)} of {len(new)})" if len(new) > most else ""
        out.append(f"- **{label} not in the first run{count}:** "
                   + ("; ".join(new[:most]) or lines["depth_no_new"]))
    overview = item["ai_overview"]
    if not overview["shown"]:
        return [*out, "- " + lines["depth_no_overview"], ""]
    if not overview["text"] and not overview["sources"]:
        return [*out, "- " + lines["depth_overview_empty"], ""]
    sites = list(dict.fromkeys(page_plan.normal_url(s["link"]).split("/")[0]
                               for s in overview["sources"]))
    cited = domain.lower().removeprefix("www.") in sites
    out.append("- **AI Overview cites:** " + (", ".join(sites) or "no site")
               + ". " + lines["depth_cited" if cited else "depth_not_cited"])
    if overview["text"]:
        # SerpAPI marks the words Google highlights; the marks are not text.
        text = re.sub(r"\s*\[Highlight (?:start|end)\]\s*", " ", overview["text"])
        out.append(f"- **AI Overview text:** {text.strip()}")
    return [*out, ""]


def render_depth(result: dict, data: dict, rules: dict, domain: str) -> str:
    depth, lines = result["depth"], rules["lines"]
    left = depth["searches_left_before"]
    out = ["", lines["depth_title"], "", lines["depth_intro"].format(
        used=depth["searches_used"],
        left=lines["depth_left_unknown"] if left is None else left), ""]
    for item in depth["phrases"]:
        out += _depth_phrase(item, result, data, rules, domain)
    return "\n".join(out).rstrip() + "\n"


def depth_phrases(result: dict, chosen: list | None) -> list[str]:
    """The main phrases to look at more closely: those asked for, or all but
    the topics not worth a page."""
    mains = [t["main_phrase"] for t in [*result["write"], *result["decide"]]]
    mains += [i["topic"] for i in result["improve"] if i["topic"]]
    if not chosen:
        return mains
    unknown = [p for p in chosen if p not in mains]
    if unknown:
        raise ValueError(f"not a main phrase of this plan: {', '.join(unknown)}. "
                         f"Main phrases: {', '.join(mains)}")
    return chosen


def add_depth(result, args, config, rules, db_path) -> bool:
    """Ask SerpAPI, or say what asking would use. True when it was asked."""
    result["depth"] = None
    if not args.depth:
        return False
    plan = serp_depth.estimate(depth_phrases(result, args.phrase), config, rules, db_path)
    left = plan["searches_left"]
    print(rules["lines"]["depth_estimate"].format(
        count=len(plan["fetch"]), at_most=plan["at_most"], limit=plan["limit"],
        left=rules["lines"]["depth_left_unknown"] if left is None else left,
        kept=len(plan["kept"])))
    if not args.yes:
        print(rules["lines"]["depth_confirm"])
        return False
    result["depth"] = serp_depth.run(plan, config, rules, db_path)
    return True


def main(argv: list[str] | None = None) -> int:
    run_gsc_analysis._load_env()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", help="market_analysis_*.json (default: latest)")
    parser.add_argument("--out", help="output .md path (the .json sits beside it)")
    parser.add_argument("--config", help="config path")
    parser.add_argument("--depth", action="store_true",
                        help="more detail from SerpAPI for the main phrases")
    parser.add_argument("--phrase", action="append",
                        help="with --depth: only this main phrase (repeatable)")
    parser.add_argument("--yes", action="store_true",
                        help="with --depth: spend the searches")
    args = parser.parse_args(argv)
    config = run_gsc_analysis._load_config(args.config)
    report_paths.apply_reports_dir(config)
    domain = (config.get("analysis_report") or {}).get("client_domain")
    if not domain:
        logger.error("config.yml analysis_report.client_domain is not set.")
        return 1
    source = args.json or run_gsc_analysis._latest_analysis_json(config)
    if not source or not os.path.exists(source):
        logger.error("No market_analysis_*.json found: run the pipeline first or pass --json.")
        return 1
    with open(source, encoding="utf-8") as f:
        data = json.load(f)
    rules, db_path = page_plan.load_rules(), db_connect.database_path()
    console = fetch_search_console(config, rules, db_path)
    enrichment = config.get("enrichment") or {}
    site = site_pages.read_site(
        domain, [r["page"] for r in console["rows"] or []], db_path=db_path,
        max_age_days=rules["site_cache_days"], max_pages=rules["max_site_pages"],
        enricher=UrlEnricher(enrichment.get("user_agent", "MarketIntelligenceBot/1.0")))
    result = build(data, config, rules, console, site, source)
    report = render(result, rules)
    try:
        if add_depth(result, args, config, rules, db_path):
            report += render_depth(result, data, rules, domain)
    except ValueError as exc:
        logger.error("%s", exc)
        return 1
    base = (args.out or "").removesuffix(".md") or (
        run_gsc_analysis._derive_output_base(source).replace(
            "gsc_analysis_", "page_plan_"))
    with open(f"{base}.json", "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
    with open(f"{base}.md", "w", encoding="utf-8") as f:
        f.write(report)
    logger.info("%d to improve, %d to write, %d for you to decide.",
                len(result["improve"]), len(result["write"]),
                len(result["decide"]) + len(result["decide_searches"]))
    print(f"PAGE_PLAN_OUT={base}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
