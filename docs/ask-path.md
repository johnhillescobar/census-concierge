# Ask path — live behavior

`docs/ARCHITECTURE.md` is the short inventory. This file is the execution record for `POST /ask` after slice 3 ([CC-2](https://johnhillescobar.atlassian.net/browse/CC-2) Done).

## Loop

`run_ask` is a hand-rolled loop: `_openai_complete` then `dispatch`. Not a
graph, not `create_agent`. The model stops by emitting text; there is no
`finish` tool.

Four tools:

| tool | module | does |
|---|---|---|
| `search_tables` | `tools.py` | The app sets `POOL_DEPTH` (30) for `index.search` on the model's `topic` (the question if none). The tool filters by publication and uses `rerank.choose` over the full question, keeping the pick and up to nine other hits. An accepted URL retains the first pool containing its table for display and measure guards. The latest search governs permission to build another URL. |
| `resolve_geography` | `geo.py` | ordered `GeoSpec` list from that vintage's `geography.json` |
| `build_url` | `tools.py` | availability matrix; empty `variables` → `001E` paired with `001M`; structured `years` carries a series; over 50 `get` columns fails, with each unsent URL in `refused_urls[]` |
| `fetch_data` | `fetch.py` | Sends years and comparison geographies through `census_http.census_get` (60s wall clock, one identical hedge). Eligibility probes and data calls share five slots. Up to 12 years are fetched. Name listings use the same GET. |

`assemble()` builds `AskResponse` from the execution record. `guards.evaluate()`
attaches warning codes from `docs/requirements.md`. None of them block. Answer figures: `docs/ARCHITECTURE.md`.

## Finish path

Model failure returns collected artifacts and fetches an unattempted accepted plan, preserving its URLs and statuses.
`finish_tools()` in `api/src/finish.py` handles a missing URL, the wrong listing
level, an incomplete comparison, or an ACS1 request that never built `/acs/acs1`.
It retries search (only if the pool is empty), then resolves geography
(listing rewrite; ACS1 dataset; nationwide fallback on universe mismatch);
build, unless `geo_status.nested` is False or a build was refused over the get limit and none succeeded; then fetch. Non-expressible
containment stops — it does not invent nested `for`/`in`.

A listing that names several parents ("all counties in A and B") that the loop resolved to one
parent, the wrong level, or nothing gets one extra model call
([CC-103](https://johnhillescobar.atlassian.net/browse/CC-103)). It needs only the question, so
`run_ask` starts it as a task beside the loop (`plan_split` in `finish.py`) and `finish_tools` uses its
finished result; the end of the request never calls the model. The model returns
`{parents, unit, listing}`; `resolve_geography` re-runs with all parents. The result must be a closed
unit, 2+ parents, and a legal, nested, all-wildcard resolution that is not already one wildcard per parent. A failed call or repair never fails the
answer and restores the loop's own resolution; the task is always cancelled when the request ends.

An "incomplete comparison" is detected two ways
([CC-100](https://johnhillescobar.atlassian.net/browse/CC-100)).
`geo.split_comparison()` recognizes the "versus"/"compared to"/"compare X to Y" keyword shape
directly in the question text: a literal split, not prose-boundary inference. For an "and"/comma-list
comparison the model segments the places: `resolve_geography` takes `places`, each already
canonicalized (see Geography), so no regex guesses a name boundary. If the model instead resolves each
leg with its own `query` call, `ExecutionRecord.geo_queries` (`ask.py`) tracks those calls (a
same-place refinement, "Springfield" then "Springfield, Illinois", replaces its entry) and finish
replays them as one `places` call. Either way, `geo_status`'s `compare_count` (genuine per-place picks;
later entries are ambiguous candidates) reading below the legs attempted warrants a repair.
`fetch_data` retries when `record.fetch is None or not record.fetch.ok`, not bare `is None`.

If a tool fails twice in a row, `run_ask` catches that. Two fresh `build_url`
limit refusals show that refusal's detail even when no rows were recovered.
When `finish_tools` recovered rows after another double failure, the raw
`"<tool> failed twice"` string becomes a sentence from the record. When
nothing was recovered, that raw failure stays visible.

## Contract

`AskResponse`: `answer` (framing, then the figures code renders), `urls[]` (one key-redacted URL per
attempted request; never one `build_url` refused: those are `refused_urls[]`, not sent), `legs[]` (`for_spec` identifies the geography), year buckets (`requested` /
`attempted` / `succeeded` / `failed` / `omitted`), `rows`, `moe`, `geoid`, `universe` (the returned releases’ published universes, labeled by year when they differ), `table_id`,
`plan` (`ResultPlan`: selected table, estimate IDs from the URL and fetched rows, attempted years, requested years,
ordered `GeoSpec`s, `allow_overlapping_acs5`; an oversized selection stays editable in the plan form), `alternatives[]` (table ID, published title, universe,
why they differ), `comparisons[]`, `warnings[]`, optional `chart` (`ChartSpec`: `type`, `x`, `y`,
`series_by`, `title`, `show_moe`; no Vega/SVG/code) and `chart_unavailable` when a model chart failed
validation. Rows are dicts. There is no `http_ok`. Empty `urls` means no legal URL was produced by
`build_url` or an attempted fetch — not that finish cleared the current pointer.

`CensusURL` redacts `&key=` in `__str__` / the response; `with_key()` is the
httpx site. Missing `CENSUS_API_KEY` / `OPENAI_API_KEY` raise `ValueError`.

## Years

An override pins the years. Otherwise explicit fetch years supersede build years. An explicit vintage fixes the build template. With requested years, the newest requested release carrying all selected estimates supplies the template. Recovery preserves the selection, including an implicit table total. When a build cannot produce a URL, each requested year carries its omission reason. When build omits years and vintage,
the parallel model call supplies end years to both paths. Missing reports prompt the loop for years; absent a correction, fetch identifies the template default with `vintage_unverified`. ACS1 when Census publishes every listed member with rows; else non-overlapping ACS5
end years. Unpublished points stay omitted (`omission_reasons[]`, `vintage_gap_2020`,
`acs1_geography_ineligible`). A variable absent or redefined mid-range — including unpublished years
before a table’s first in-matrix vintage when any dataset has a published hole in the requested span —
is `variable_not_in_vintage`, recorded on the fetch artifact, not inferred from question text at
assemble. Tract / block-group series that cross 2020 emit `boundary_change_2020`. An ACS1-ineligible
comparison leg destaggers **all** comparison legs to non-overlapping ACS5. A 204/404 ACS1 geography
falls back to ACS5 and sets `acs1_geography_ineligible` even when the requested years are not a series.

`allow_overlapping_acs5` is on `ResultPlan`, fetch / `plan_years`, and an optional `AskRequest.plan`
override. Consecutive ACS5 still warns `overlapping_vintage`. Geography overrides are rebound from
GEOID; submitted `for`/`in` is not authority. Invalid overrides are HTTP 422 before `run_ask`.

## Geography

`resolve_geography` returns metadata-backed `for`/`in`, never model prose. NAME listing ranks by place
class, population, then GEO_ID; `specs[0]` is selected. A leading token matches the NAME head or that
head plus a Census class, not an unrelated compound (`Queens` is not `Queens Gate CDP`). A token that
misses the NAME head is not retried as its last word (`valley` is not a Valley county). A county token
is the name before `county`, not the sentence (`population of Harris County` and `what is harris county`
are Harris). A full-sentence query extracts the capitalized name after `in` / `for` / `of` (lowercase
`of` / `the` / `and` stay inside that name), not the whole question. An unspecified place with no NAME
hit falls back to the county listing; a query that already named city/place does not. `ambiguous_place`
carries ranked `GeoSpec` candidates (level, GEOID, dataset/vintage, `for`/`in`).
`versus` / `compared to` / `compare … to` emits one executable spec per side.
A 2+ way comparison instead names every place in `places` — each already
canonicalized as "Place, ST" by the model itself, regardless of whether the
question named a state — resolved concurrently and merged the same way.
A wildcard listing naming 2+ parents ("all counties in Texas and Louisiana")
takes `parents` instead — a field distinct from `places` so a wildcard clause
and a comparison list can never be routed into each other's branch (CC-101).
Each parent substitutes into the same query as its own leg; a single bad
parent name fails the whole call rather than silently keeping the others.
A named-county parent of a tract wildcard is `for=tract:*` without listing
tracts. A named ACS5 ZCTA is `for=zip code tabulation area:<code>` with no
`in=`. ACS1 has no ZCTA row and fail-closes. Non-expressible containment is
`geography_not_nested` with no invented fetch, except tracts in one named place (ACS5): the `county (or part)` row names its counties and their tracts are fetched county-wide with `geography_not_nested` naming the counties (`geo_within.py`; the place boundary is not applied). A `:*` wildcard stays one GET.

A question must carry what its level needs ([CC-102](https://johnhillescobar.atlassian.net/browse/CC-102)).
The split call (`plan_split`) also reports the question's `level`, the places it `named`, those identified only
`numbered` inside another, whether a county is named (`county_named`), phrases that point at a place without
naming it (`pointing`), and whether it `asks_for` `tables` (which table holds something: never stopped) or
`data`. On the first turn (by index), before any tool runs, `finish.incomplete` compares that with `_NEEDS`,
the minimum the API accepts (ACS5 2023): every tract or block group, the state; one county or place
by its number, the state; one tract, state and county; one block group, state, county and tract.
Names count as reported, not matched against the question's words ("Calif." and "Penn" were
refused); a pointing phrase refuses only if the question has it. Short of it, `run_ask` returns at
once: `geography_unsupported`, a code-written answer, no search, fetch, URL or candidates. Any
failure, a missing report or a late one fails open.

The level is the model's statement, not a reading of the question
([CC-114](https://johnhillescobar.atlassian.net/browse/CC-114)). `resolve_geography.level` is required:
a published level name, or null when the question names none; `levels` pairs one per place with
comparison legs (else refused for repair). A call without `level` is refused for repair (two refusals
stop the tool). Code runs the stated level exactly. A name not published for the dataset fails with the
published names and that refusal stands: finish neither re-resolves nor falls back to nationwide, so no
URL is built; a resend at another level leaves the refused level unmet, so the mismatch names it.
`asked_levels` keeps one stated level per leg; a call that resolved nothing, and finish's repair calls
(`"origin": "repair"`), never change it. A level the model stated that could not be served (an
unsupported, refused, empty or partial result, or the call raised) stays unmet until a legal call serves it.
`geography_level_mismatch` fires when a fetched `for=` level was not stated, or a stated or unmet level
has no URL (an override is held to its own plan's levels). `geography_level_unverified` fires when no
level was stated, or code inferred one (query-word scan, county fallback, nationwide guess, finish's
listing redo). A bare name with a stated null resolves to a state or place by NAME match, unflagged.
Removing the word-reading paths is CC-162's (single geographies, listings), CC-163's (comparisons) and
CC-165's (recovery handoff) work.

Runtime legality scans **all** matching `geography.json` rows
(`geo_entries()` / `legal_predicate()`). Do not use `geo_levels()`: that dict
is last-wins. `geo_levels()["county"]` is summary level 324; all counties in a
state is level 050.

An unsupported tract or block-group listing can still ship a **candidate**
wildcard URL (`legal=False`, `for=block group:*` / `tract:*`) with
`geography_unsupported`. That is not an empty `urls[]`. Empty `urls[]` means
no legal URL was produced, or the question was incomplete. A get-limit `build_url` still ran; its URL is in `refused_urls[]`.

## Comparisons and aggregation

`comparisons[]` carries both estimates, both MOEs, `MOE_diff`, and the 90%
conclusion. Pairing is skipped before any pair is built when row pairs x estimate columns
exceeds `MAX_COMPARISON_WORK` (`comparison_too_large`); rows, URL and MOE still return.
Place-vs-parent emits `shared_sample`. `combined_rows[]` carries calculated totals and their
`sqrt(Σ MOEᵢ²)` margins. The approximation warns past five areas (`moe_aggregation_degraded`).
Published medians cannot be combined (`median_not_aggregatable`).

## UI

Two Vite panes: chat (form and answer) and one active canvas dataset.
After `npm --prefix web run build`, FastAPI serves `web/dist`
at `/` from the same origin as `POST /ask`. Census URLs are visible and
copyable (redacted). Sentinels render as `—`. The active dataset is one
normalized table (GEOID, estimate, matching MOE) from `AskResponse` rows;
a one-row scalar uses that same table. The canvas plan strip shows the
executed `ResultPlan` (dataset, requested vs fetched years, table,
geographies with GEOID, overlapping ACS5). Edits and alternative clicks
POST that plan with the original question; they do not rewrite prompt
text. Geography is a picker over returned `GeoSpec`s. A 422 or network
failure keeps the prior dataset and shows the error on the strip.
`ChartSpec` and CSV also read this `AskResponse`. A validated `chart` renders
as frontend Vega-Lite SVG over the normalized rows; a failed spec, embed, or
over-limit series notices and keeps the table. Geography series are keyed by GEOID.
