# SerpAPI and DataForSEO, same-day comparison (DS.9)

Run 2026-12-24, both providers started together at 17:10, North Vancouver, desktop. Three
keywords from `keywords_Couples Counselling Keywords.csv`, through the full audit with Moz off.
Run in temporary copies, so neither run is in the history database.

| | SerpAPI | DataForSEO |
|---|---|---|
| Time | 2 minutes | 6 minutes |
| Use | 17 of 250 free monthly searches | $0.0425 |

## Per keyword (SerpAPI / DataForSEO)

| | couples therapy | couples counselling vancouver | couples counselling for trust issues |
|---|---|---|---|
| Top-10 sites shared | 9 of 10 | 10 of 10 | 7 of 10 |
| Questions (shared) | 4 / 6 (3) | 4 / 6 (3) | 4 / 6 (4) |
| Related searches (shared) | 9 / 8 (0) | 14 / 5 (3) | 8 / 0 (0) |
| AI Overview present | yes / yes | yes / yes | yes / yes |
| AI Overview sources (shared) | 7 / 3 (0) | 1 / 2 (1) | 14 / 8 (5) |
| Local businesses (shared) | 23 / 23 (15) | 23 / 23 (15) | 23 / 23 (16) |
| Autocomplete (shared) | 15 / 15 (13) | 15 / 15 (15) | 10 / 10 (10) |

For "couples therapy" the two AI Overviews had different subjects: SerpAPI's described the TV
series, DataForSEO's described local clinics.

## Fields SerpAPI filled and DataForSEO did not

| Field | Reason |
|---|---|
| Total results | Left out on purpose. DataForSEO's figure counts pages fetched. SerpAPI gave 117 and 166 for two of the three keywords, also not a market size. |
| Search filters ("Open now", "Top rated") | DataForSEO returns them as `refinement_chips`; our conversion does not read them. Can be added. |
| Knowledge panel (1), video carousel (1) | Not in DataForSEO's response. |
| Related-search links | DataForSEO returns the words only. |
| AI Overview follow-up times | Not applicable: DataForSEO makes no follow-up call. |

A second DataForSEO request for each keyword gave the same picture for related searches: 6, 2
and 0. The shortfall is in its response, not in our conversion.

## Against the proposed bar

- At least 6 of 10 top sites shared on two of three keywords: **met** (9, 10, 7).
- Every field populated that SerpAPI populates: **not met**. The loss that matters is related
  searches, 13 against 31.
