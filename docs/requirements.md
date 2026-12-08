# Response contract and guards

The short copy lives in `.claude/DESIGN.md` §4. This file is the catalog of the product we want (owner,
2026-11-26); `docs/ask-path.md` describes `/ask` as it runs, and a gap between them is a ticket's work
(the ambiguous-place and unclear-level stop: CC-162, CC-163, CC-164, CC-165).
None of these block except an incomplete geography (below): warn (or decline a computation) and ship the answer.

## Every response

| field | rule |
|---|---|
| **URLs** | Full Census API URL per attempted request (`urls[]`): variables, geography, vintage. Present even when the fetch fails, except for an incomplete geography (below). Every planned leg is listed, including one a guard refused to fetch. A URL `build_url` refused over the get limit is never in `urls[]`; it is in `refused_urls[]`, never sent. `&key=` redacted. |
| **Margins of error** | Fetch `M` beside every `E`. Census missing sentinels are null, never zero. |
| **GEOID** | AFFGEOID `GEO_ID` on fetched `rows[]`. Calculated totals have no Census GEOID and travel in `combined_rows[]`. |
| **Universe** | Display the published universe. Households ≠ families ≠ population ≠ housing units. |
| **Alternatives** | Related tables with title, universe, and why they differ, on every complete answer: retrieval can miss the right table (`CLAUDE.md`, Alternatives). An incomplete question gets none. |
| **Plan** | `ResultPlan` from executed artifacts (table, estimate IDs, years, `GeoSpec`s). Never parsed from answer prose. Optional `AskRequest.plan` pins the next `POST /ask`. |

Dropped years, geographies, or variables are named with a reason. A later fetch reports replaced selections in `selection_replaced` and missing chunk estimates per leg in `selection_incomplete`. `vintage_unverified` identifies the template vintage used when no year instruction was confirmed. Refusals name each omitted vintage and reason, including skipped overlapping years (`refusal_years_omitted`). When every year is omitted, the displayed URL is identified as the as-built template.

## Geography completeness

A question must carry the minimum its level takes (`finish._NEEDS`, measured live): every tract or block
group needs the state; one county or place by its number, the state; one tract, state and county;
one block group, state, county and tract. One that carries less, or points at a place without naming
it ("my county"), is not answered: `geography_unsupported` (`ambiguous_place` for a shared name), an
answer saying what is missing and asking for it, and empty
`urls[]`, `rows` and `alternatives`. No guess, table search or fetch. The same holds for a place name several
states share with no state the user wrote ("population of Springfield", Cook County; a state the model adds
is not the user's) and for a question whose geography level is unclear. A unique place (Chicago, Washington
DC) needs nothing more. A question asking which table holds something is answered. The model reports
level, places, county, pointing phrases and ask; code compares, no word scan. A follow-up is a question
typed after an answer in the same chat; a question on its own is never one.

## Slice 1 warning codes

| code | condition |
|---|---|
| `overlapping_vintage` | ACS5 periods sharing sample years are not comparable. |
| `moe_not_significant` | A difference inside the 90% MOE is indistinguishable, not a ranking. |
| `geography_unsupported` | The table is not published at the requested level, or the question lacks what its level needs (a tract number with no county, say). Do not substitute. |
| `comparison_too_large` | Row pairs x estimate columns is over `MAX_COMPARISON_WORK`; no pairwise comparison was computed. Rows, URL and MOE are unaffected. |
| `ambiguous_place` | A named place can denote several geographies (same name, different states) and the user wrote no state. It is an incomplete question (Geography completeness, above): never guessed (no largest match, no population dominance), no table search, no URL, no fetch. Scope ("which counties?") is not ambiguity. Eval labels: `scripts/label_grid_ambiguity.py`. |
| `universe_mismatch` | The question crosses households × families × population × housing units. |
| `answer_figures_unverified` | The model's text or chart title stated a number the response does not carry; the rendered figures (or the table ID, for a title) replace it. |
| `variable_limit_exceeded` | The `get` clause would pass Census's 50 (`NAME`, `GEO_ID`, each E and its M: at most 24 estimates). `build_url` fails before HTTP, an ordinary failure in its two strikes. A refusal is never fetched and never clears or replaces the built URL, rows or series: a refusal after a fetch leaves that fetch as the answer, and no default is fetched in its place. One warning per answer states every refusal's counts only (no URL). `refused_urls[]` holds each key-redacted URL as `fetch_data` would have sent it (at each place only in a comparison); the page shows it labelled not sent, with a Copy button. With nothing built, the table, universe and plan are the latest refusal's, the plan without variables, and no default URL replaces it unless a build succeeded. |

## Slice 3 warning codes — years

| code | condition |
|---|---|
| `measure_unavailable` | Census does not measure it. Offer the nearest real thing and name its universe. Not raised today: CC-117 removed its phrase trigger. |
| `acs1_geography_ineligible` | ACS1 is published only for places of 65,000+. |
| `vintage_gap_2020` | No standard 2020 ACS1 release. Show a gap; never interpolate. |
| `boundary_change_2020` | Tract / block-group geometry was redrawn across 2020. |
| `variable_not_in_vintage` | Absent or redefined in part of the requested range. |

## Slice 3 warning codes — geographies

| code | condition |
|---|---|
| `zcta_not_zip` | ZIPs are USPS routes; ZCTAs are block-built. ~10% of ZIPs have no ZCTA. No ACS1. |
| `geography_not_nested` | Containment is not expressible in Census `for`/`in`. Tracts asked for inside one named place are the exception that still fetches: the tracts of the counties Census says it lies in (ACS5), county-wide, the counties named. |
| `geography_level_mismatch` | A fetched URL's `for=` level is not the level the model stated, or a level it stated (or that could not be served) has no URL. The URL is shown; its rows answer another geography. |
| `geography_level_unverified` | The model stated no level for a question whose level is clear, or code inferred one. Check the URL's `for=`. A question whose level is unclear is not answered (Geography completeness). |
| `median_not_aggregatable` | Medians cannot be combined across areas. Decline the computation. |
| `moe_aggregation_degraded` | `sqrt(Σ MOEᵢ²)` degrades past a handful of areas. |
| `shared_sample` | Place-vs-parent (and other nested pairs) share ACS sample. |

Trap questions for these codes live in `evals/golden_questions.toml`.
Some codes exist on the contract but do not yet fire on every trial; residual work is epic [CC-91](https://johnhillescobar.atlassian.net/browse/CC-91).
