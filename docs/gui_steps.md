# GUI step reference — serp-me.py

| Step | Script | When to run |
|------|--------|-------------|
| 1. Full Pipeline | `run_pipeline.py` | Fresh SERP fetch for a keyword set |
| 2. Fetch SERPs Only | `serp_audit.py` | Fetch without pipeline validation |
| 3. Content Brief | `generate_content_brief.py` | After a pipeline run |
| 4. Refresh Outputs | `refresh_analysis_outputs.py` | Re-classify stored rows, rebuild `keyword_profiles`, without re-fetching |
| 5. Export History | `export_history.py` | Export DB to CSV |
| 6. Domain Overrides | — | Review/approve entity type overrides |
| 7. Feasibility Analysis | `run_feasibility.py` | DA scoring from existing JSON (cached — free to re-run) |

## Edit Keywords

**Edit Keywords…**, beside the Keyword File box, opens the selected keyword
file one keyword per row (Add / Replace / Remove / Move up / Move down). It is
disabled for `<New / none>` and while a run is going. Save rewrites the file in
one step (`keyword_run_plan.write_keyword_rows`). A header row stays first; a
file's other columns stay with their keyword, and a new keyword gets them
empty; blank lines are dropped and the window says how many beforehand.

## Configuration Manager tabs

Opened via **Edit Configuration**. The pages are listed on the left, each
with its file name in brackets, **Settings (config.yml)** first and **Neighbourhoods** second (the
`feasibility.neighborhoods` list on a page of its own, saved with config.yml
by Save All); there is no
tab strip, because nineteen tabs did not fit across the window. The Settings
page has a **Go to section** box and scrolls with the mouse wheel. Each page
edits one editorial file with validation. The tabs and their files are listed in
`docs/config_reference.md` ("Configuration Manager GUI"), which splits them
into the nine that have a **form** and the ten edited as **source** — the ten
editorial files that had no editor at all until review chunk Y15. A source tab
checks the file's syntax before writing it, runs its validator, joins Save All
and Discard, and keeps the comments exactly as you write them. Where a file's
own loader can tell a usable rule table from valid YAML that is not one, it is
run too (`play_routing.yml`, `brief_validation_rules.yml`). A source tab is
also the one kind of tab that can repair a file that was already broken when
the window opened: the raw text loads either way, and the save re-parses it, so
a still-broken repair is refused and the file on disk is untouched. One tab is
neither a form over a single file's fields nor a source editor:

**Client Profile & Queries** (`client_profiles.yml`, yoast_geo_upgrade Y.13)
edits the **selected client's** profile — brand, domain, location, cities, and
its personas with named funnel/intent tiers (each tier's verbatim
`seed_questions` and per-city `templates`). A **Preview generated questions**
button runs `profile_questions.generate` for the selected client and lists the
exact questions (with persona / tier / city tags) that a probe would ask — a
**no-cost** action, no API calls. Save is atomic and validated: it round-trips
through the Y.1 loader, rejects malformed input (empty persona label, bad
tier) with an inline message, and never touches other clients' blocks.

WHY it exists: this is a multi-client tool, and the queries are the app's job
to manage **per client, in the GUI** — top-of-funnel and progression tiers are
configured here, not in a keyword CSV, and a non-developer never has to edit
YAML by hand.
