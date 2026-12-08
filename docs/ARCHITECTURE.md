# ARCHITECTURE — the system as it IS

This file is not a design document. Intent: `.claude/DESIGN.md`. Plan:
`.claude/PLAN.md`. Status: Jira. **When they disagree, this file is right.** A shape-changing
PR updates it in the same commit.

Live ask-path behavior: `docs/ask-path.md`. Retrieval measurements:
`docs/retrieval.md`. Contract and guards: `docs/requirements.md`.

## What exists today

```
budgets.toml                 enforced complexity limits
scripts/check_budgets.py     exits 1 on violation
scripts/check_invariants.py  named anti-patterns; --base catches a weakened budget
scripts/closure.py           AC/TC closure manifest check (evidence/closure/CC-N.toml); `ticket`
                             reads the key from a <type>/...cc-N... branch for CI; hashes evidence
                             as git commits it (CRLF made LF where .gitattributes says so)
scripts/brief.py             one phase's brief for a ticket; opens with the two status commands,
                             stops when the Jira criteria differ from the ones approved at pre-flight
                             or another account than JIRA_OWNER_ACCOUNT_ID last edited them;
                             implement also needs the owner's `Approved:` comment after that edit
scripts/fetch_metadata.py    ACS metadata → data/raw/ (no key)
scripts/verify_golden.py     golden fixtures vs that metadata
scripts/build_index.py       builds index_store/ (needs OPENAI_API_KEY)
scripts/eval_retrieval.py    retrieval scoreboard; --rerank, --holdout
scripts/run_demo.py          POST /ask scoreboard; --repeat, --tier
scripts/e2e_capture.py       make e2e: a separate eval + demo capture → evidence/slice-<N>/ that
                             skips run_grid.py and verify_golden_places.py; not the brief's E2E
                             transcript (evidence/cc-N/e2e-pre.txt)
scripts/e2e_setup.py         `check`: first step of make eval / demo / e2e and of eval_retrieval,
                             run_demo and run_grid; loads .env, stops when a needed file is missing
                             where the app reads it (lexical, semantic: $INDEX_STORE, else
                             index_store/; availability: index_store/) or data/raw/ lacks one;
                             `provision`: refuses INDEX_STORE, overlapping or linked paths; copies
                             index_store/ and data/raw/ from the main checkout's .e2e-reference/
                             (or --from) into temporary siblings, checks every file's sha256,
                             must hash as anchor L's runs in evidence/metrics/references.json
                             (read at run time), then swaps them into place
scripts/plot_e2e_latency.py  pre vs post demo latency histogram + ECDF
scripts/score_synthetic.py   generated-question quality
scripts/jira_fetch.py        read-only Jira; --md adds the last comments (.env, or the main checkout's);
                             whoami, can-edit. Jira scripts sign in as the agent; jira_gate_line --apply, as the owner
scripts/jira_transition.py   Jira status + comments
scripts/generate_client.py   OpenAPI → packages/client; --check is the drift gate
scripts/diagnose.py          BM25 vs semantic vs fused (not the live path)
evals/golden_questions.toml  4 core, 40 long-tail, 18 trap, 8 holdout
evidence/latest.json         last measured run
evidence/retrieval_steps.md  slice-0 ladder
api/src/main.py              FastAPI; POST /ask + 3 conversation routes (CC-41); serves web/dist; pool in lifespan (app.state.pool)
api/src/store.py             conversations in Postgres: create/load/append/purge, plus the Turn/Conversation response models
api/src/loop.py              selector event loop factory (Windows, psycopg async)
api/src/ask.py               hand-rolled loop with GPT-6.2 Sol (low effort) on the Responses API
api/src/finish.py            fills required fields if the model stops early; re-resolves multi-parent listings (CC-103); refuses a question that lacks what its geography level needs (CC-102)
api/src/guards.py            warning codes; evaluated at assemble
api/src/compare.py           comparisons[]
api/src/vintages.py          ACS1 vs non-overlapping ACS5
api/src/tools.py             search_tables, build_url
api/src/census_http.py       one Census GET: 60s wall clock, one identical hedge at 10s or on connection error
api/src/fetch.py             fetch_data; year/geo fan-out, cap 5
api/src/figures.py           the figure sentences in an answer, and the digits-only check on the model's text
api/src/geo.py               resolve_geography → GeoSpec list
api/src/geo_level.py         the level the model stated per resolve_geography call (required; null = none named), kept on the record; guards `geography_level_mismatch` (URL level ≠ stated) and `geography_level_unverified` (none stated, or code inferred one) (CC-114)
api/src/geo_within.py        tracts inside one named place: the place's counties come from Census (`county (or part)`, ACS5), their tracts are fetched county-wide with `geography_not_nested` naming the counties (CC-114)
api/src/geo_list.py          state FIPS + NAME listings
api/src/census_url.py        CensusURL; default form never carries &key=
api/src/prompts.py           one system prompt
api/src/contract.py          AskRequest.plan; AskResponse; ResultPlan; ChartSpec; GeoSpec
web/                         Vite + React two-pane workspace
packages/client/             generated; CI fails if stale
```

## Retrieval — `api/src/retrieval/`, 9 modules

`metadata.py` `availability.py` `text.py` `bm25.py` `embedding.py`
`synthetic.py` `build.py` `index.py` `rerank.py`.

**`build.py` reaches OpenAI; `index.py` does not.** Nothing builds an index at
import or request time. The loaded index is the one sanctioned module-level
cache (read-only).

`search()` ranks embeddings. BM25 is in `lexical.json.gz` and unused while
`semantic.npz` exists. `search_tables(question, topic, dataset, k)` searches the model's
`topic`, keeps tables the dataset's latest vintage publishes, and calls `rerank.choose()` over
the user's own question (dispatch supplies it); `search()` does not. Detail: `docs/retrieval.md`.

636 family documents (from 1,458). Synthetics committed, not embedded.
Availability: `index_store/availability.json.gz` (not parquet).

## HTTP

`POST /ask` → `run_ask`. Conversations (`X-User-Id` header owns a thread; 503 without `DATABASE_URL`): `POST /conversations`, `POST /conversations/{id}/turns` (runs the same `answer()` as `/ask`, checks ownership, expiry and fullness first, stores the turn), `GET /conversations/{id}`. Four tools. `AskResponse` fields and the
series/geo/comparison rules: `docs/ask-path.md`. `plan` is the executed table,
estimate variables, years, and `GeoSpec`s — not parsed from answer prose.
An optional `AskRequest.plan` pins those fields on the next `POST /ask`; the
four-tool loop still runs, and model args cannot undo the pin.
`Alternative` carries title and universe. Optional `chart` is a `ChartSpec` (line/bar roles over
`rows`); invalid model chart output is discarded (`chart_unavailable`).

`ambiguous_place` carries ranked `GeoSpec` candidates. Start:
`uv run uvicorn src.main:app --reload` (from `api/`, or with `PYTHONPATH=api`).

`make demo` is `scripts/verify_golden_places.py` (every golden and phrasing-grid cell that names a shared place
carries its state, checked against live Census listings), then `scripts/run_demo.py --repeat 3` (golden set except
holdout) and `scripts/run_grid.py --repeat 3`.

### Answer figures (CC-121)

The model writes framing only; the prompt bars every figure. `figures.py` reads `rows` and `combined_rows`
to render each estimate (first 20, then "k of n shown"): label, `E` and `M`, place, GEOID, dataset and
vintage, a sentinel estimate as "not available" (a sentinel margin as "not published"), then each vintage's table title and universe. They follow the
framing in `answer`. `fetch_data` looks the labels up (one thread per vintage, a read of the variables
metadata) and keeps them on its artifact.

`take_chart` reads every number in the framing with `float()`. A number the response does not carry
drops the framing, leaves the rendered figures alone and adds `answer_figures_unverified` (one warning
per response). Carried: row cells, years asked and built (and, when nothing was fetched, the published vintages), HTTP
status codes, the dataset's digits, the table IDs and the titles and universes of the pool tables, the
fetch's omission reasons, the quoted URL and geography clause, and the numbers in labels, title and
universe. A token with a digit that `float()` cannot read counts as not carried unless the whole token
is. A model chart title gets the same test and is replaced by the table ID when it fails.

The check proves every number is in the response, not that it describes the right place or year (a
state FIPS of 17 carries "17 percent"); a number written in words is not read, the prompt bars those. The sign is ignored, and a hyphen
splits a token. The notice names at most five stray numbers.
No model call, no regex.

## Chat UI

Two panes. Chat keeps the question form and the natural-language answer.
The canvas is one active `AskResponse`: idle / loading / result / error.
A new submit leaves the current dataset visible until a successful response
replaces it; a failed request keeps that dataset and surfaces the failure
in chat. Refresh is not persistence. Narrow viewports stack chat above
canvas (`overflow-x: hidden` on the workspace); from `48rem` the panes sit
side by side. Dev server proxies `/ask` to `:8000`. Built `web/dist` is
served at `GET /` from the same origin.

The canvas renders one frontend-normalized table from `AskResponse`
(`normalizeActiveDataset` in `web/src/display.ts`): one visible row per
geography × year/period × estimate variable, with GEOID, dataset, vintage,
period, table, variable, raw estimate, and matching 90% MOE. Scalar and
multi-row answers share that model. Census sentinels and missing MOE are
unavailable (`—`), never zero. A `ChartSpec` on that response is translated
into Vega-Lite SVG (`web/src/chart.ts`) over the same rows, with one shared x
domain so comparison series overlay (lines) or cluster (bars); `chart_unavailable`
or an over-limit series count or embed failure shows a notice and keeps the table.
Homonymous Census NAMEs stay separate series (GEOID in the label); a `ChartSpec`
that omits `series_by` is inferred from the rows or declined if both geography
and variable vary. The plan
strip reads `AskResponse.plan` and
related `alternatives` / `ambiguous_place` candidates; apply POSTs the original
question plus that `ResultPlan`. CSV consumes that same `AskResponse`;
it must not keep a second copy.

## Data

```
data/raw/                      ACS5/ACS1 2016–2024 (no ACS1 2020). Gitignored.
data/synthetic_questions.json  committed; not fed to the embedding.
index_store/lexical.json.gz    636 families + BM25 postings. Gitignored.
index_store/semantic.npz       636 × 3072.
index_store/availability.json.gz
```

## What each open slice adds here

| slice | adds |
|---|---|
| 4 (CC-11) | canvas, ChartSpec, plan strip, CSV |
| CC-91 | residual warning/URL determinism — not a new component |
| *CC-9 spike* | a decision in DESIGN §9, not code |
| 5 | Postgres, thread_id |
| 6 | follow-up resolution |
| 7 | report worker + object storage |
| 8 | auth, container, baked index |
| CC-77 | phase 1 intermediary epic; CC-11 foundations shipped, not yet built |
